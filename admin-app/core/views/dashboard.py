from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .. import checks, revenue, services
from ..models import AuditLog, BackupRun, MaintenanceLog, Room, Stay, StayIdPhoto
from .. import services
from ..services import today


def ids_missing(in_house) -> list[tuple]:
    """Checked-in stays with fewer people's ID photos ticked than guests: (stay, people with an ID, guests)."""
    have = {}
    for stay_id, person in StayIdPhoto.objects.filter(stay__in=in_house, photo__sent=True).values_list("stay_id", "photo__person"):
        have.setdefault(stay_id, set()).add(person)
    out = []
    for s in in_house:
        n, need = len(have.get(s.pk, ())), max(s.num_guests, 1)
        if n < need:
            out.append((s, n, need))
    return out


def _drive_health():
    from .. import gdrive
    try:
        return gdrive.health()
    except Exception:  # never let the check break the Today page
        return {"ok": True}


def dashboard(request):
    t = today()
    services.add_recurring_expenses(t)  # monthly fixed expenses, on their day
    if "pay" in getattr(request, "caps", set()):
        for s in services.add_due_rents(t):  # monthly guests: the new month's rent goes on the bill by itself
            messages.info(request, f"Month’s rent added to {s.guest.name}’s bill ({s.room}).")
    live = Stay.objects.live().select_related("guest", "room", "room__room_type")
    in_house = live.filter(status=Stay.Status.CHECKED_IN).order_by("check_out", "room__number")
    tomorrow = t + timedelta(days=1)
    holding = Stay.objects.occupying()
    occupied = set(holding.overlapping(t, tomorrow).values_list("room_id", flat=True))
    occupied_tomorrow = set(holding.overlapping(tomorrow, tomorrow + timedelta(days=1)).values_list("room_id", flat=True))
    rooms = list(Room.objects.filter(is_active=True).select_related("room_type"))

    unpaid = [
        s for s in live.filter(Q(check_out__gte=t - timedelta(days=365)) | Q(check_out__isnull=True))
        .exclude(status=Stay.Status.UPCOMING, check_in__gt=t)
        if s.balance > 0
    ]
    arrivals = list(live.filter(status=Stay.Status.UPCOMING, check_in=t).order_by("room__number"))
    late_arrivals = list(live.filter(status=Stay.Status.UPCOMING, check_in__lt=t, check_out__gt=t).order_by("check_in"))
    for s in arrivals + late_arrivals:  # the next room of a shifted / split stay: a move, not a new arrival
        prev = services.previous_part(s) if s.linked_to_id else None
        s.moves_from = prev.room.number if prev else ""
    in_house = list(in_house)
    departures = [s for s in in_house if s.check_out == t]
    for s in departures:  # goes on in another room of the same stay: Check out moves them there
        nxt = services.next_part(s) if (s.linked_to_id or s.continuations.exists()) else None
        s.moves_to = nxt.room.number if nxt else ""
    overdue_departures = [s for s in in_house if s.check_out and s.check_out < t]
    usual = services.usual_check_out()
    for s in departures:  # today's only (an overdue one's time has passed)
        s.leaves_at, s.leaves_late = services.leave_time(s, usual)
    day_after = t + timedelta(days=2)
    departing_tomorrow = list(
        live.filter(status__in=[Stay.Status.UPCOMING, Stay.Status.CHECKED_IN], check_out=t + timedelta(days=1)).order_by("room__number")
    )
    for s in departing_tomorrow:  # their check-out time (late check-out if the owner set one), next to the reminder
        s.leaves_at, s.leaves_late = services.leave_time(s, usual)
    upcoming = live.filter(status=Stay.Status.UPCOMING)
    from .. import payments
    context = {
        "today": t,
        "pay_verify": list(payments.to_verify()),
        "test_stays": Stay.objects.filter(room__number="TEST").exists(),
        "arrivals": arrivals,
        "late_arrivals": late_arrivals,
        "arriving_count": len(arrivals) + len(late_arrivals),
        "in_house": in_house,
        "departures": departures,
        "overdue_departures": overdue_departures,
        "departing_count": len(departures) + len(overdue_departures),
        "checked_out_today": list(Stay.objects.filter(status=Stay.Status.CHECKED_OUT)
                                  .filter(Q(check_out=t) | Q(checked_out_at__date=t))
                                  .select_related("guest", "room", "room__room_type").order_by("room__number")),
        "vacant": sorted([r for r in rooms if r.pk not in occupied and r.status == Room.Status.ACTIVE],
                         key=lambda r: r.needs_cleaning),  # clean rooms first
        "to_clean": [r for r in rooms if r.needs_cleaning],
        "tomorrow": tomorrow,
        "day_after": day_after,
        "arriving_tomorrow": list(upcoming.filter(check_in=tomorrow).order_by("room__number")),
        "arriving_day_after": list(upcoming.filter(check_in=day_after).order_by("room__number")),
        "upcoming_count": upcoming.filter(check_in__gte=t).count(),
        "departing_tomorrow": departing_tomorrow,
        "vacant_tomorrow": [r for r in rooms if r.pk not in occupied_tomorrow and r.status == Room.Status.ACTIVE],
        "maintenance": [r for r in rooms if r.status == Room.Status.MAINTENANCE],
        "occupied_count": len(occupied),
        "room_count": len(rooms),
        "unpaid": sorted(unpaid, key=lambda s: s.check_in),
        "unpaid_total": sum((s.balance for s in unpaid), Decimal(0)),
        "form_c_due": [s for s in in_house if s.form_c_due],
        "ids_missing": ids_missing(in_house),
        # Money that could slip through: monthly rent not added to the bill, and bookings whose dates have passed
        # without a check-in (their advance sits in "yet to receive" until they're checked in or cancelled).
        "rent_due": revenue.rent_not_added(t),
        "flags": checks.stay_flags(t),
        "upkeep": list(MaintenanceLog.objects.filter(done=False).filter(
            Q(kind=MaintenanceLog.Kind.PROBLEM) | Q(next_due__lte=t + timedelta(days=7))).select_related("room")
            .order_by("next_due", "date")),
        "missed": list(upcoming.filter(check_out__lte=t).order_by("check_in")),
        # WhatsApp sent today, per stay: the Today lists tick those guests off (nobody messaged twice or missed)
        "wa_sent": set(AuditLog.objects.filter(action="whatsapp", at__date=t, stay__isnull=False)
                       .values_list("stay_id", flat=True)),
        "last_backup": BackupRun.objects.filter(kind=BackupRun.Kind.BACKUP).first(),
        "last_good_backup": BackupRun.objects.filter(kind=BackupRun.Kind.BACKUP, ok=True).first(),
        "drive": _drive_health(),
    }
    from tickets.models import Ticket  # glass look: "Tickets for you" on Today
    context["my_tickets"] = list(Ticket.objects.filter(item=request.item, assigned_to=request.user, status__in=Ticket.ACTIVE)
                                 .order_by("urgency", "due_at")[:4]) if request.user.is_authenticated else []
    return render(request, "core/dashboard.html", context)


@require_POST
def confirm_check(request):
    """ "Looks right" on a double-check warning: don't ask again unless the figures change."""
    key = request.POST.get("key", "")
    if key:
        checks.confirm(key)
        AuditLog.record("check", f"Marked as correct: {request.POST.get('title', key)}")
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect("dashboard")
