import hmac
from datetime import timedelta

from django.conf import settings
from django.contrib import messages

from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from ..db import atomic
from .. import invoice, gdrive, services
from ..exports import build_workbook
from ..forms import DateRangeForm
from ..models import AppSetting, AuditLog, BackupRun, Guest, Stay
from ..services import HOSTS_KEY, host_names, partner_shares, today
from .revenue import revenue_unlocked

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@revenue_unlocked
def export(request):
    t = today()
    form = DateRangeForm(request.POST or None, initial={"start": t.replace(day=1), "end": t})
    if request.method == "POST" and form.is_valid():
        start, end, full = form.cleaned_data["start"], form.cleaned_data["end"], form.cleaned_data["include_full_ids"]
        AuditLog.record("export", f"Exported stays {start:%d-%m-%Y} → {end:%d-%m-%Y}{' with full IDs' if full else ''}")
        if request.POST.get("action") == "register":
            from cluster.current import name as hotel_name
            from .. import register
            response = HttpResponse(register.build(start, end, hotel_name(), full), content_type="application/pdf")
            response["Content-Disposition"] = f'attachment; filename="guest-register-{start:%Y%m%d}-{end:%Y%m%d}.pdf"'
            return response
        if request.POST.get("action") == "drive":
            run = gdrive.export_to_drive(start, end, full)
            (messages.success if run.ok else messages.error)(request, run.message)
            return redirect("export")
        response = HttpResponse(build_workbook(start, end, full), content_type=XLSX)
        response["Content-Disposition"] = f'attachment; filename="bsr-stays-{start:%Y%m%d}-{end:%Y%m%d}.xlsx"'
        return response
    return render(request, "core/export.html", {
        "form": form,
        "drive_ready": gdrive.is_configured(),
        "recent": BackupRun.objects.filter(kind=BackupRun.Kind.EXPORT)[:10],
    })


def backups(request):
    if request.method == "POST":
        run = gdrive.run_backup()
        (messages.success if run.ok else messages.error)(request, run.message)
        return redirect("backups")
    return render(request, "core/backups.html", {
        "runs": BackupRun.objects.filter(kind=BackupRun.Kind.BACKUP)[:30],
        "drive_ready": gdrive.is_configured(),
        "keep": {"daily": gdrive.KEEP_DAILY, "weekly": gdrive.KEEP_WEEKLY, "monthly": gdrive.KEEP_MONTHLY,
                 "exports": gdrive.EXPORT_KEEP_DAYS},
    })


@csrf_exempt
@require_POST
def backup_hook(request):
    """Called nightly by GitHub Actions with the X-Backup-Token header: every cluster item in turn — its monthly
    fixed expenses, then (if its Google Drive is connected) its backup, last month's report and invoice clean-up.
    BSR Corridors first, exactly as before; its backup also holds the cluster's logins, access and items."""
    token = request.headers.get("X-Backup-Token", "")
    if not settings.BACKUP_TOKEN or not hmac.compare_digest(token, settings.BACKUP_TOKEN):
        return HttpResponseForbidden("bad token")
    from cluster import current
    from cluster.models import Item
    results, ok = {}, True
    for item in Item.objects.filter(archived=False).order_by("-is_default", "sort_order", "name"):
        try:
            with current.using(item):
                services.add_recurring_expenses()
                try:  # cleaning records: only the last 7 days are kept
                    from .care import prune_cleanings
                    prune_cleanings()
                except Exception:
                    pass
                if item.kind == "hotel":
                    try:  # booking sites' calendars → blocked nights (never stops the backup)
                        from .. import ical
                        ical.sync_all()
                    except Exception:
                        pass
                if not gdrive.is_configured():
                    results[item.code] = "Google Drive not connected — no backup"
                    ok = ok and not item.is_default  # BSR Corridors without Drive is a failure, as before
                    continue
                try:  # ID files whose background upload failed earlier
                    from .. import drivequeue
                    drivequeue.drain()
                    drivequeue.drop_stale_drafts()
                except Exception:
                    pass
                run = gdrive.run_backup()
                results[item.code] = run.message
                ok = ok and run.ok
                if run.ok:
                    for job in (lambda: gdrive.save_last_months_report_if_missing(today()), invoice.tidy):
                        try:
                            job()
                        except Exception:  # the backup itself succeeded; retried the next night
                            pass
        except Exception as exc:  # one item failing never stops the others
            results[item.code], ok = f"failed: {exc}"[:300], False
    try:  # rooms kept blocked for tickets not closed yet: one more night
        from tickets.services import keep_blocks
        keep_blocks()
    except Exception:
        pass
    message = " | ".join(f"{code}: {msg}" for code, msg in results.items())
    return JsonResponse({"ok": ok, "message": message, "items": results}, status=200 if ok else 500)


def settings_page(request):
    years = request.POST.get("years", "3")
    name_lists = {"hosts": (HOSTS_KEY, "Hosts")}  # partners: set on the property's page (main admin)
    item = getattr(request, "item", None)
    is_pg = item is not None and item.kind != "hotel"  # no stays: hosts and the stays purge don't apply
    if request.method == "POST" and is_pg:
        raise Http404
    if request.method == "POST" and request.POST.get("action") in name_lists:
        action = request.POST["action"]
        key, label = name_lists[action]
        names = [n.strip() for n in request.POST.get(action, "").replace("\n", ",").split(",") if n.strip()]
        names = list(dict.fromkeys(n[:40] for n in names))
        AppSetting.put(key, ", ".join(names))
        AuditLog.record("settings", f"{label}: {', '.join(names) or '(empty)'}")
        messages.success(request, f"{label} saved.")
        return redirect("settings")
    if request.method == "POST":
        if request.POST.get("confirm", "").strip().upper() != "PURGE" or not years.isdigit() or int(years) < 1:
            messages.error(request, "Type PURGE and choose at least 1 year to delete old records.")
        else:
            cutoff = today() - timedelta(days=365 * int(years))
            with atomic():
                old = Stay.objects.filter(check_out__lt=cutoff).exclude(status__in=[Stay.Status.UPCOMING, Stay.Status.CHECKED_IN])
                count = old.count()
                old.delete()
                orphans = Guest.objects.filter(stays__isnull=True)
                guests = orphans.count()
                orphans.delete()
                AuditLog.record("purge", f"Deleted {count} stay(s) and {guests} guest(s) that ended before {cutoff:%d-%m-%Y}")
            messages.success(request, f"Deleted {count} old stay(s) and {guests} guest record(s).")
        return redirect("settings")
    return render(request, "core/settings.html", {
        "drive_ready": gdrive.is_configured(),
        "encryption_set": bool(settings.FIELD_ENCRYPTION_KEY),
        "backup_hook_set": bool(settings.BACKUP_TOKEN),
        "hosts": ", ".join(host_names()),
        "partners": partner_shares(), "is_pg": is_pg,
        "logs": AuditLog.objects.select_related("stay")[:100],
    })
