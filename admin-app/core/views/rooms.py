from django.contrib import messages

from django.db.models import Count
from django.http import JsonResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from cluster.current import local

from ..db import atomic
from ..forms import MaintenanceLogForm, RoomForm, RoomTypeForm
from ..models import AuditLog, Expense, MaintenanceLog, Room, RoomType
from ..services import today

KINDS = {
    "type": (RoomType, RoomTypeForm, "room type"),
    "room": (Room, RoomForm, "room"),
}


def rooms_home(request):
    return render(request, "core/rooms.html", {
        "types": RoomType.objects.annotate(room_count=Count("rooms")),
        "rooms": Room.objects.select_related("room_type").annotate(stay_count=Count("stays")),
    })


def edit(request, kind, pk=None):
    model, form_class, label = KINDS[kind]
    obj = get_object_or_404(model, pk=pk) if pk else None
    if kind == "room" and not obj and not RoomType.objects.filter(is_active=True).exists():
        messages.info(request, "Add a room type first.")
        return redirect("roomtype_new")
    form = form_class(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        AuditLog.record("rooms", f"{'Updated' if obj else 'Added'} {label}: {saved}")
        messages.success(request, f"{label.capitalize()} “{saved}” saved.")
        return redirect("rooms")
    return render(request, "core/simple_form.html", {
        "form": form,
        "title": f"{'Edit' if obj else 'Add'} {label}",
        "back": "rooms",
        "delete_url": local(f"/rooms/{kind}/{obj.pk}/delete/") if obj else "",
    })


@require_POST
def delete(request, kind, pk):
    if kind not in KINDS:
        raise Http404
    model, _, label = KINDS[kind]
    obj = get_object_or_404(model, pk=pk)
    in_use = obj.stays.exists() if kind == "room" else obj.rooms.exists()
    if in_use:
        obj.is_active = False
        obj.save(update_fields=["is_active"])
        AuditLog.record("rooms", f"Deactivated {label}: {obj}")
        messages.info(request, f"“{obj}” has history, so it was deactivated instead of deleted.")
    else:
        AuditLog.record("rooms", f"Deleted {label}: {obj}")
        obj.delete()
        messages.success(request, f"{label.capitalize()} deleted.")
    return redirect("rooms")


def room_log(request, pk):
    """A room's upkeep: services (with the next one due), repairs and problems."""
    room = get_object_or_404(Room, pk=pk)
    form = MaintenanceLogForm(request.POST or None, initial={"date": today()})
    if request.method == "POST" and form.is_valid():
        entry = form.save(commit=False)
        entry.room = room
        entry.done = entry.kind == MaintenanceLog.Kind.REPAIR
        with atomic():
            entry.save()
            if entry.kind == MaintenanceLog.Kind.SERVICE:  # a new service replaces the earlier "next due" reminders
                room.maintenance.filter(kind=MaintenanceLog.Kind.SERVICE, done=False).exclude(pk=entry.pk).update(done=True)
            if entry.cost and form.cleaned_data["add_expense"]:
                Expense.objects.create(date=entry.date, category=Expense.Category.REPAIRS, amount=entry.cost,
                                       reason=f"{entry.what} — room {room.number}", room=room,
                                       notes="Added from the room’s maintenance log")
            AuditLog.record("maintenance", f"{room}: {entry.get_kind_display()} — {entry.what}")
        messages.success(request, "Saved to the room’s log.")
        return redirect("room_log", pk=pk)
    return render(request, "core/room_log.html", {"room": room, "form": form, "entries": room.maintenance.all()})


@require_POST
def log_done(request, pk):
    entry = get_object_or_404(MaintenanceLog, pk=pk)
    entry.done = True
    entry.save(update_fields=["done"])
    AuditLog.record("maintenance", f"{entry.room}: marked done — {entry.what}")
    messages.success(request, f"Marked done: {entry.what} ({entry.room}).")
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect("room_log", pk=entry.room_id)


@require_POST
def log_delete(request, pk):
    entry = get_object_or_404(MaintenanceLog, pk=pk)
    AuditLog.record("maintenance", f"{entry.room}: deleted log entry — {entry.what}")
    entry.delete()
    return redirect("room_log", pk=entry.room_id)


@require_POST
def cleaned(request, pk):
    """Housekeeping: the room is clean and ready again — or, with dirty=1, back on the list to clean (undo, or a room
    that needs cleaning again). From the page's script it answers without reloading the page."""
    room = get_object_or_404(Room, pk=pk)
    dirty = request.POST.get("dirty") == "1"
    Room.objects.filter(pk=pk).update(needs_cleaning=dirty)
    AuditLog.record("rooms", f"{room} marked to clean" if dirty else f"{room} cleaned")
    if request.headers.get("X-Requested-With") == "fetch":
        return JsonResponse({"ok": True, "room": room.number, "clean": not dirty})
    messages.success(request, f"{room} is on the list to clean." if dirty else f"{room} is clean and ready.")
    nxt = request.POST.get("next", "")
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else local("/"))


def blocks(request):
    """Block a room for some nights (repairs, painting, owner's use) — and the list of blocks from today."""
    from datetime import date as _date
    from django.utils.dateparse import parse_date
    from .. import services
    from ..models import RoomBlock
    if request.method == "POST":
        if request.POST.get("sync"):
            from .. import ical
            errors = ical.sync_all()
            for e in errors:
                messages.error(request, e)
            if not errors:
                messages.success(request, "Booking sites’ calendars brought in.")
            return redirect(local("/rooms/blocks/"))
        if request.POST.get("delete"):
            b = get_object_or_404(RoomBlock, pk=request.POST["delete"])
            AuditLog.record("rooms", f"Unblocked {b.room} {b.start:%d-%m-%Y} → {b.end:%d-%m-%Y}")
            b.delete()
            messages.success(request, f"{b.room} is no longer blocked for those nights.")
        else:
            room = Room.objects.filter(pk=request.POST.get("room") or 0).first()
            start, end = parse_date(request.POST.get("start") or ""), parse_date(request.POST.get("end") or "")
            try:
                if not (room and start and end):
                    raise ValueError("Choose the room and both dates.")
                services.block_room(room, start, end, request.POST.get("reason", ""),
                                    by=request.user.get_full_name() or request.user.get_username())
                messages.success(request, f"{room} blocked {start:%d-%m} → {end:%d-%m-%Y}.")
            except (services.StayConflict, ValueError) as exc:
                messages.error(request, str(exc))
        return redirect(local("/rooms/blocks/"))
    t = services.today()
    return render(request, "core/room_blocks.html", {
        "blocks": RoomBlock.objects.filter(end__gt=t).select_related("room"),
        "rooms": Room.objects.filter(is_active=True), "today": t,
        "room_pk": request.GET.get("room", ""),
        "feeds": [(r, request.build_absolute_uri(local(f"/ical/{_ical_token(r)}.ics"))) for r in Room.objects.filter(is_active=True)],
        "synced": Room.objects.filter(is_active=True).exclude(ical_url="").exists(),
    })


def _ical_token(room):
    from .. import ical
    return ical.token(room)


def ical_feed(request, token):
    """Public, private-link calendar of one room's taken nights — for Airbnb / Booking.com / MakeMyTrip to import."""
    from django.http import Http404, HttpResponse
    from cluster.current import name as hotel_name
    from .. import ical
    room = ical.room_for(token.removesuffix(".ics"))
    if room is None:
        raise Http404
    return HttpResponse(ical.export(room, hotel_name()), content_type="text/calendar; charset=utf-8")
