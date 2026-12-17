import calendar as pycal
from datetime import date, timedelta

from django.shortcuts import get_object_or_404, render
from django.utils.dateparse import parse_date

from .. import revenue
from ..models import Room, RoomType, Stay
from ..services import today

RANGES = {"7": 7, "14": 14, "31": 31}


def _bar_class(stay: Stay) -> str:
    classes = [f"bar-{stay.status}"]
    if stay.room_released_at:
        classes.append("bar-released")  # left the same day: a thin strip, the room's next guest shows too
    if stay.balance > 0 and stay.status != Stay.Status.UPCOMING:
        classes.append("bar-unpaid")
    return " ".join(classes)


def _nights(stay: Stay, start: date, end: date):
    d, last = max(stay.check_in, start), min(stay.check_out or end, end)
    while d < last:
        yield d
        d += timedelta(days=1)


def _free_after_checkout(stays, start: date, end: date, t: date) -> dict[int, set]:
    """Nights (today onwards) a room is free again because its guest checked out that day — left early, or on the
    day they came (room released): the calendar offers "+ Add stay" there. {room_id: {dates}}"""
    held: dict[int, set] = {}
    for s in stays:
        if not s.room_released_at:
            held.setdefault(s.room_id, set()).update(_nights(s, start, end))
    out: dict[int, set] = {}
    for s in stays:
        if s.status != Stay.Status.CHECKED_OUT:
            continue
        if s.room_released_at:  # left on the day they came: the nights they had booked
            days = set(_nights(s, start, end))
        else:  # left (early or on time): from their check-out day
            days = {s.check_out} if s.check_out and start <= s.check_out < end else set()
        free = {d for d in days if d >= t and d not in held.get(s.room_id, set())}
        if free:
            out.setdefault(s.room_id, set()).update(free)
    return out


def tape_chart(request):
    """Rooms (rows) × dates (columns) with stays drawn as bars."""
    t = today()
    days = RANGES.get(request.GET.get("days", ""), 14)
    start = parse_date(request.GET.get("start") or "") or (t - timedelta(days=1))
    end = start + timedelta(days=days)
    type_id = request.GET.get("type", "")

    rooms = Room.objects.filter(is_active=True).select_related("room_type")
    if type_id.isdigit():
        rooms = rooms.filter(room_type_id=int(type_id))
    rooms = list(rooms)

    stays = (
        Stay.objects.live()
        .overlapping(start, end)
        .filter(room__in=rooms)
        .select_related("guest")
        .order_by("check_in")
    )
    bars: dict[int, list] = {r.pk: [] for r in rooms}
    for s in stays:
        first, last = max(s.check_in, start), min(s.check_out or end, end)
        bars[s.room_id].append(
            {
                "stay": s,
                "col": (first - start).days + 2,  # column 1 is the room label
                "span": (last - first).days,
                "cls": _bar_class(s),
                "cut_left": s.check_in < start,
                "cut_right": s.check_out is None or s.check_out > end,
            }
        )

    from ..models import RoomBlock
    held = {}
    for b in RoomBlock.objects.filter(room__in=rooms, end__gt=start, start__lt=end):
        first, last = max(b.start, start), min(b.end, end)
        held.setdefault(b.room_id, []).append({"block": b, "col": (first - start).days + 2, "span": (last - first).days})
    plus = _free_after_checkout(stays, start, end, t)
    day_list = [
        {"date": d, "is_today": d == t, "is_weekend": d.weekday() >= 5, "col": i + 2}
        for i, d in enumerate(start + timedelta(days=n) for n in range(days))
    ]
    context = {
        "days": day_list,
        "day_count": days,
        "rows": [{"room": r, "bars": bars[r.pk], "blocks": held.get(r.pk, []),
                  "plus": [{"date": d, "col": (d - start).days + 2} for d in sorted(plus.get(r.pk, ()))]} for r in rooms],
        "start": start,
        "prev": start - timedelta(days=days),
        "next": start + timedelta(days=days),
        "today": t,
        "range": str(days),
        "ranges": RANGES,
        "types": RoomType.objects.filter(is_active=True),
        "type_id": type_id,
    }
    return render(request, "core/calendar.html", context)


def room_month(request, pk):
    """One room, one month — a phone-friendly month calendar."""
    room = get_object_or_404(Room.objects.select_related("room_type"), pk=pk)
    t = today()
    try:
        y, m = (int(x) for x in request.GET.get("month", "").split("-"))
        first = date(y, m, 1)
    except ValueError:
        first = t.replace(day=1)
    weeks = pycal.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    grid_start, grid_end = weeks[0][0], weeks[-1][-1] + timedelta(days=1)
    stays = list(Stay.objects.live().overlapping(grid_start, grid_end).filter(room=room).select_related("guest"))

    def stay_on(d):  # a guest who left on their arrival day doesn't hold the night: the room shows free
        return next((s for s in stays if not s.room_released_at
                     and s.check_in <= d and (s.check_out is None or d < s.check_out)), None)

    freed = {d for days in _free_after_checkout(stays, grid_start, grid_end, t).values() for d in days}
    for s in stays:  # each night shows its equal share of what was paid: ₹4,000 paid for 5 nights → ₹800 a night
        s.paid_per_night = (s.amount_paid or 0) / s.nights if s.nights > 0 else None

    prev_month = (first - timedelta(days=1)).replace(day=1)
    next_month = (first + timedelta(days=32)).replace(day=1)
    received = revenue.received_by_room(first)
    context = {
        "room": room,
        "month": first,
        "is_current": first == t.replace(day=1),
        "room_received": received.get(room.pk, 0),
        "all_received": sum(received.values()),
        "weeks": [
            [{"date": d, "in_month": d.month == first.month, "is_today": d == t, "stay": stay_on(d),
              "starts": (s := stay_on(d)) is not None and s.check_in == d, "freed": d in freed} for d in week]
            for week in weeks
        ],
        "prev": prev_month.strftime("%Y-%m"),
        "next": next_month.strftime("%Y-%m"),
        "rooms": Room.objects.filter(is_active=True),
        "month_stays": [s for s in stays if s.check_in < next_month and (s.check_out is None or s.check_out > first)],
    }
    return render(request, "core/room_month.html", context)
