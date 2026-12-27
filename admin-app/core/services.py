"""Business rules for stays: availability, safe saves, extensions, check-in/out."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db import IntegrityError
from django.db.models import Q, Sum
from django.utils import timezone

from .db import atomic
from .models import AppSetting, AuditLog, Guest, IdPhoto, Payment, Room, Stay

HOSTS_KEY = "hosts"
DEFAULT_HOSTS = "Shekhar, Mounika, Satish"
PARTNERS_KEY = "partners"
DEFAULT_PARTNERS = "Shekhar, Satish"


class StayConflict(Exception):
    """The room is already occupied for some of the requested nights."""

    def __init__(self, conflicts):
        self.conflicts = list(conflicts)
        names = ", ".join(f"{s.guest.name} ({s.dates_label})" for s in self.conflicts)
        super().__init__(f"Room is already booked for some of these nights: {names or 'another stay'}.")


class RoomBlocked(StayConflict):
    """The room is blocked (repairs, owner's use) for some of the nights."""

    def __init__(self, blocks):
        self.conflicts = []
        self.blocks = list(blocks)
        Exception.__init__(self, "Room is blocked for some of these nights: " + ", ".join(
            f"{b.start:%d-%m} → {b.end:%d-%m}{' (' + b.reason + ')' if b.reason else ''}" for b in self.blocks) + ".")


def blocks(room: Room, start: date, end: date | None):
    from .models import RoomBlock
    qs = RoomBlock.objects.filter(room=room, end__gt=start)
    return qs.filter(start__lt=end) if end else qs


def today() -> date:
    return timezone.localdate()


def parse_time(text: str):
    """The first time in a text: '10:00 AM' / '10 am' / '11:00 AM – 10:00 PM' / '14:30' → a time; None if there's none."""
    import re
    from datetime import time
    m = re.search(r"(\d{1,2})(?:[:.](\d{2}))?\s*([AaPp])?\.?[Mm]?", text or "")
    if not m:
        return None
    h, mins, half = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if half == "p" and h < 12:
        h += 12
    elif half == "a" and h == 12:
        h = 0
    return time(h, mins) if h < 24 and mins < 60 else None


def usual_check_out():
    """The hotel's usual check-out time (WhatsApp page → Check-out time; else the property's; else 10 AM)."""
    from datetime import time
    from cluster import current
    from . import whatsapp
    item = current.get()
    return (parse_time(whatsapp.hotel_info().get("check_out_time", ""))
            or parse_time(getattr(item, "check_out_time", "") if item else "") or time(10, 0))


def leave_time(stay, usual=None) -> tuple:
    """(time the guest leaves on their check-out day, late?)"""
    if stay.late_check_out:
        return stay.late_check_out, True
    return usual or usual_check_out(), False


def clock(t) -> str:
    """10:00 AM"""
    return t.strftime("%I:%M %p").lstrip("0")


def host_names() -> list[str]:
    """Names offered in the stay form's "Host" list (edited on the Settings page)."""
    return _names(HOSTS_KEY, DEFAULT_HOSTS)


def partner_names() -> list[str]:
    """Who shares the profit at settlement (not the same as the hosts)."""
    return [p.name for p in partner_shares()]


@dataclass
class PartnerShare:
    name: str
    pct: Decimal  # percent of the profit
    phone: str = ""
    pay_to: str = ""

    def of(self, amount) -> Decimal:
        return (Decimal(amount) * self.pct / 100).quantize(Decimal("1"))


def partner_shares() -> list[PartnerShare]:
    """The property's partners and their shares (set on the property's page). Before any are set there: the names
    from the old Settings list, sharing equally."""
    from cluster import current
    item = current.get()
    rows = list(item.partners.all()) if item is not None and item.pk else []
    if rows:
        given = [p.share for p in rows if p.share is not None]
        if len(given) == len(rows):
            return [PartnerShare(p.name, p.share, p.phone, p.pay_to) for p in rows]
        return [PartnerShare(p.name, Decimal(100) / len(rows), p.phone, p.pay_to) for p in rows]
    names = _names(PARTNERS_KEY, DEFAULT_PARTNERS if item is None or item.is_default else "")
    return [PartnerShare(n, Decimal(100) / len(names)) for n in names]  # empty list: no partners


def share_text(shares: list[PartnerShare]) -> str:
    """For a settlement's note: "Shared equally – A, B" or "Shared – A 60%, B 40%"."""
    if not shares:
        return ""
    if len({round(s.pct, 2) for s in shares}) == 1:
        return "Shared equally – " + ", ".join(s.name for s in shares)
    return "Shared – " + ", ".join(f"{s.name} {s.pct.normalize():f}%" for s in shares)


def phone_regex(digits: str) -> str:
    """A database pattern that finds these digits inside a phone however it was typed — "+91 91829 21165",
    "91829-21165" and "9182921165" all match "9182921165" (spaces, dashes, brackets and the country code ignored)."""
    return r"[^0-9]*".join(digits)


def _names(key: str, default: str) -> list[str]:
    return [n.strip() for n in AppSetting.get(key, default).split(",") if n.strip()]


def conflicts(room: Room, start: date, end: date | None, exclude_ids=()):
    return (
        Stay.objects.occupying()
        .overlapping(start, end)
        .filter(room=room)
        .exclude(pk__in=[i for i in exclude_ids if i])
        .select_related("guest")
        .order_by("check_in")
    )


def free_rooms(start: date, end: date | None, *, room_type=None, exclude_room=None, exclude_ids=()):
    """Active rooms with no live stay in [start, end) (ignoring the stays in exclude_ids)."""
    busy = Stay.objects.occupying().overlapping(start, end).exclude(pk__in=[i for i in exclude_ids if i]).values("room_id")
    from .models import RoomBlock
    held = RoomBlock.objects.filter(end__gt=start, **({"start__lt": end} if end else {})).values("room_id")
    rooms = Room.objects.filter(is_active=True, status=Room.Status.ACTIVE).exclude(pk__in=busy).exclude(pk__in=held)
    if room_type is not None:
        rooms = rooms.filter(room_type=room_type)
    if exclude_room is not None:
        rooms = rooms.exclude(pk=exclude_room.pk)
    return rooms.select_related("room_type")


def _lock_room(room: Room) -> None:
    """Serialise writes per room (Postgres row lock; no-op on SQLite)."""
    Room.objects.select_for_update().filter(pk=room.pk).first()


def save_stay(stay: Stay, *, action: str, summary: str) -> Stay:
    """Save a stay only if its room is free for all its nights. Raises StayConflict."""
    with atomic():
        _lock_room(stay.room)
        if not stay.is_void and not stay.room_released_at:  # a released room may have a new guest: fine
            clash = conflicts(stay.room, stay.check_in, stay.check_out, exclude_ids=[stay.pk])
            if clash.exists():
                raise StayConflict(clash)
            held = blocks(stay.room, stay.check_in, stay.check_out)
            if not stay.is_direct_booking:  # the booking site's own booking being entered: it replaces its block
                held.filter(source="ical").delete()
            if held.exists():
                raise RoomBlocked(held)
        try:
            with atomic():
                stay.save()
        except IntegrityError as exc:  # Postgres exclusion constraint caught a race
            raise StayConflict([]) from exc
        _record_paid_change(stay, action)
        AuditLog.record(action, summary, stay)
    return stay


def switch_guest(stay: Stay, old: Guest) -> None:
    """The stay was just saved under another, already saved guest ("Use saved details"). Its linked parts (room moves)
    and the ID photos added for it follow; a booking-only entry (name, no phone) left without stays is removed."""
    new, ids = stay.guest, [s.pk for s in stay.chain()]
    Stay.objects.filter(pk__in=ids, guest=old).update(guest=new)
    photos = IdPhoto.objects.filter(guest=old)
    if old.stays.exists():  # their other stays keep their photos
        photos = photos.filter(stay__in=ids).exclude(pk__in=IdPhoto.objects.filter(stays__in=old.stays.all()))
    photo_ids = list(photos.values_list("pk", flat=True))
    IdPhoto.objects.filter(pk__in=photo_ids, person=old.name).update(person=new.name)
    IdPhoto.objects.filter(pk__in=photo_ids).update(guest=new)
    if not old.phone_key and not old.stays.exists():
        if old.id_number and not new.id_number:
            new.id_type, new.id_number = old.id_type, old.id_number
        new.passport_number = new.passport_number or old.passport_number
        new.dob = new.dob or old.dob
        new.save()
        old.delete()
    AuditLog.record("update", f"Guest changed from {old.name} to {new.name} (saved details used)", stay)


def _record_paid_change(stay: Stay, action: str) -> None:
    """Keep the payment history in step with stay.amount_paid: a change becomes a dated payment entry.
    add_payment passes the details (date, mode, who collected it) through stay._payment."""
    recorded = stay.payments.aggregate(s=Sum("amount"))["s"] or Decimal(0)
    diff = (stay.amount_paid or Decimal(0)) - recorded
    info = getattr(stay, "_payment", None) or {}
    stay._payment = None
    if diff:
        default_note = {"create": "", "payment": "", "update": "Changed on the stay form"}.get(action, action.replace("_", " "))
        Payment.objects.create(stay=stay, amount=diff, date=info.get("date") or today(),
                               mode=info.get("mode", stay.payment_mode), collected_by=info.get("collected_by", stay.host),
                               note=info.get("note", default_note))


# ── Extension ────────────────────────────────────────────────


@dataclass
class ExtensionPlan:
    stay: Stay
    new_check_out: date
    free: bool
    blocking: list = field(default_factory=list)
    split_rooms: list = field(default_factory=list)  # same type, free for the extra nights only
    move_rooms: list = field(default_factory=list)  # free from move_start to the new check-out
    move_start: date | None = None
    # Room-type check: nights on which every room of this type is taken, and future bookings
    # that can be moved to another room of the same type so the guest can stay in their room.
    full_nights: list = field(default_factory=list)
    moves: list | None = None  # [(blocking_stay, new_room), …] or None if not possible

    @property
    def extra_nights(self) -> int:
        return (self.new_check_out - self.stay.check_out).days

    @property
    def can_extend_in_place(self) -> bool:
        return self.free or self.moves is not None


def _rooms_of_type(room_type):
    return Room.objects.filter(room_type=room_type, is_active=True, status=Room.Status.ACTIVE)


def type_full_nights(stay: Stay, start: date, end: date) -> list[date]:
    """Nights in [start, end) on which all rooms of the stay's type are taken by other stays."""
    capacity = _rooms_of_type(stay.room.room_type).count()
    others = list(
        Stay.objects.occupying().overlapping(start, end).filter(room__room_type=stay.room.room_type)
        .exclude(pk=stay.pk).values_list("check_in", "check_out")
    )
    full, d = [], start
    while d < end:
        taken = sum(1 for ci, co in others if ci <= d and (co is None or d < co))
        if taken + 1 > capacity:
            full.append(d)
        d += timedelta(days=1)
    return full


def _nearest_first(room: Room, rooms) -> list[Room]:
    """Rooms on the same floor first, then by calendar order."""
    return sorted(rooms, key=lambda r: (r.floor != room.floor, r.sort_order, r.number))


def _reassign_blocking(room: Room, blocking: list, *, in_house_too: bool = False) -> list | None:
    """Find rooms of the same type for the stays blocking `room`, so they can be moved out of it.
    Guests already in-house are only moved when in_house_too (then it's the user's explicit choice)."""
    if not in_house_too and any(b.status != Stay.Status.UPCOMING for b in blocking):
        return None
    candidates = _nearest_first(room, _rooms_of_type(room.room_type).exclude(pk=room.pk))
    planned: dict[int, list] = {}
    moves = []
    for b in sorted(blocking, key=lambda x: x.check_in):
        def fits(room, b=b):
            if conflicts(room, b.check_in, b.check_out, exclude_ids=[b.pk]).exists():
                return False
            return not any(b.check_in < (co or date.max) and ci < (b.check_out or date.max)
                           for ci, co in planned.get(room.pk, []))
        room = next((r for r in candidates if fits(r)), None)
        if room is None:
            return None
        planned.setdefault(room.pk, []).append((b.check_in, b.check_out))
        moves.append((b, room))
    return moves


@dataclass
class Clash:
    """A new or edited stay wants a room that other stays already hold for some of its nights. Two ways out:
    move those stays to free rooms of the same type (moves), or put this stay in another free room (rooms)."""
    room: Room
    blocking: list
    moves: list | None  # [(blocking_stay, new_room), …] or None if they can't all be moved
    rooms: list  # same-type rooms free for the whole stay
    # Third way (new bookings): this room until it is next taken (split_until), then another room for the rest.
    split_until: date | None = None
    split_rooms: list = field(default_factory=list)


def plan_clash(room: Room, start: date, end: date | None, stay_id=None, split: bool = False) -> Clash:
    blocking = list(conflicts(room, start, end, exclude_ids=[stay_id]))
    clash = Clash(room=room, blocking=blocking,
                  moves=_reassign_blocking(room, blocking, in_house_too=True) if blocking else None,
                  rooms=_nearest_first(room, free_rooms(start, end, room_type=room.room_type, exclude_room=room,
                                                        exclude_ids=[stay_id])))
    if split and blocking and end is not None:
        until = min(b.check_in for b in blocking)
        if start < until < end:
            clash.split_until = until
            clash.split_rooms = same_type_first(room, free_rooms(until, end, exclude_room=room, exclude_ids=[stay_id]))
    return clash


def same_type_first(room: Room, rooms) -> list[Room]:
    """Rooms of the same type first (nearest first), then the others."""
    return sorted(rooms, key=lambda r: (r.room_type_id != room.room_type_id, r.floor != room.floor, r.sort_order, r.number))


def continue_booking(stay: Stay, room: Room, end: date, amount: Decimal) -> Stay:
    """A booking split in two: `stay` holds its room until its check-out, then the guest continues in `room` until
    `end` (a linked stay with its own price, on the same invoice). Paid money beyond the first part goes with it."""
    with atomic():
        cont = Stay(guest=stay.guest, room=room, check_in=stay.check_out, check_out=end, num_guests=stay.num_guests,
                    kind=stay.kind, total_amount=amount, amount_paid=Decimal(0), payment_mode=stay.payment_mode,
                    source=stay.source, source_ref=stay.source_ref, host=stay.host, status=Stay.Status.UPCOMING,
                    form_c_filed=stay.form_c_filed, linked_to=stay.root, notes=f"Continues from {stay.room}.")
        save_stay(cont, action="create", summary=f"Booking continues in {room} {cont.dates_label} "
                                                 f"({stay.room} is taken) · ₹{amount:,.0f}")
        _copy_people(stay, cont)
        surplus = (stay.amount_paid or Decimal(0)) - stay.total
        if surplus > 0:
            _move_paid(stay, cont, surplus)
    return cont


def move_blocking(stay: Stay) -> list:
    """Move the stays blocking stay.room to free rooms of the same type (call inside a transaction, then save stay)."""
    clash = plan_clash(stay.room, stay.check_in, stay.check_out, stay.pk)
    if clash.blocking and clash.moves is None:
        raise StayConflict(clash.blocking)
    for b, room in clash.moves or []:
        old = b.room
        b.room = room
        save_stay(b, action="move", summary=f"Room changed {old} → {room} to make way for {stay.guest.name} "
                                            f"({stay.dates_label})")
    return clash.moves or []


def swap_candidates(stay: Stay):
    """Other upcoming / in-house stays, in another room, whose nights overlap this one's — the ones it can swap rooms
    with (e.g. guest A was put in B's room by mistake)."""
    if not stay.is_active:
        return Stay.objects.none()
    return (Stay.objects.filter(status__in=[Stay.Status.UPCOMING, Stay.Status.CHECKED_IN])
            .overlapping(stay.check_in, stay.check_out).exclude(pk=stay.pk).exclude(room=stay.room)
            .select_related("guest", "room").order_by("room__sort_order", "room__number"))


def swap_rooms(a: Stay, b: Stay) -> None:
    """Swap the rooms of two stays: a goes to b's room and b to a's. Dates, amounts and payments stay with the guest.
    Raises StayConflict if either room is taken by a third stay for some of the other guest's nights."""
    if a.pk == b.pk or a.room_id == b.room_id or not (a.is_active and b.is_active):
        raise ValueError("These two stays can’t swap rooms.")
    with atomic():
        for room in sorted([a.room, b.room], key=lambda r: r.pk):
            _lock_room(room)
        clash = (list(conflicts(b.room, a.check_in, a.check_out, exclude_ids=[a.pk, b.pk]))
                 + list(conflicts(a.room, b.check_in, b.check_out, exclude_ids=[a.pk, b.pk])))
        if clash:
            raise StayConflict(clash)
        room_a, room_b, now = a.room, b.room, timezone.now()
        # The no-overlap rule is checked row by row, so a steps aside (as if cancelled) while b moves into its room.
        Stay.objects.filter(pk=a.pk).update(status=Stay.Status.CANCELLED)
        Stay.objects.filter(pk=b.pk).update(room=room_a, updated_at=now)
        Stay.objects.filter(pk=a.pk).update(room=room_b, status=a.status, updated_at=now)
        a.room, b.room = room_b, room_a
        AuditLog.record("move", f"Rooms swapped with {b.guest.name}: {room_a} → {room_b}", a)
        AuditLog.record("move", f"Rooms swapped with {a.guest.name}: {room_b} → {room_a}", b)


def plan_extension(stay: Stay, new_check_out: date) -> ExtensionPlan:
    if stay.is_open_ended:
        raise ValueError("Monthly stays have no check-out to extend — use “Add month’s rent”, or set a check-out date.")
    if new_check_out <= stay.check_out:
        raise ValueError("The new check-out date must be after the current one.")
    blocking = list(conflicts(stay.room, stay.check_out, new_check_out, exclude_ids=[stay.pk]))
    plan = ExtensionPlan(stay=stay, new_check_out=new_check_out, free=not blocking, blocking=blocking)
    if blocking:
        plan.full_nights = type_full_nights(stay, stay.check_out, new_check_out)
        if not plan.full_nights:
            plan.moves = _reassign_blocking(stay.room, blocking)
    if not plan.can_extend_in_place:
        plan.split_rooms = same_type_first(stay.room, free_rooms(stay.check_out, new_check_out, exclude_room=stay.room))
        # The guest moves from today (never before check-in, never after the current check-out).
        plan.move_start = min(max(stay.check_in, today()), stay.check_out)
        rooms = free_rooms(plan.move_start, new_check_out, exclude_room=stay.room)
        # Same room type first, then the rest.
        plan.move_rooms = sorted(rooms, key=lambda r: (r.room_type_id != stay.room.room_type_id, r.sort_order, r.number))
    return plan


def _money(amount: Decimal, paid: Decimal) -> str:
    text = f" · +₹{amount:,.0f} added to total"
    return text + (f" · ₹{paid:,.0f} paid" if paid else "")


def _apply_payment(stay: Stay, paid: Decimal, mode: str) -> None:
    if paid:
        stay.amount_paid = (stay.amount_paid or Decimal(0)) + paid
        if mode:
            stay.payment_mode = mode


def _mark_direct(stay: Stay, start: date, amount, direct: bool) -> None:
    """A platform booking (Airbnb, …) extended directly with us: the nights from `start` are ours, and payments
    recorded from now on were paid to us — only these go on the guest's invoice. Walk-in / Direct: nothing to mark."""
    if not direct or stay.is_direct_booking:
        return
    if stay.direct_from is None:
        stay.direct_from = start
        stay.direct_since = timezone.now()
        stay.direct_amount = Decimal(0)
    stay.direct_amount = (stay.direct_amount or Decimal(0)) + (amount or Decimal(0))


def extend_in_place(stay: Stay, new_check_out: date, amount=Decimal(0), paid=Decimal(0), mode="",
                    direct=False) -> Stay:
    old = stay.check_out
    stay.check_out = new_check_out
    stay.total_amount = (stay.total_amount or Decimal(0)) + amount
    _mark_direct(stay, old, amount, direct)
    _apply_payment(stay, paid, mode)
    return save_stay(stay, action="extend",
                     summary=f"Extended in {stay.room}: check-out {old:%d-%m-%Y} → {new_check_out:%d-%m-%Y}{_money(amount, paid)}")


def extend_with_moves(stay: Stay, new_check_out: date, moves: list, amount=Decimal(0), paid=Decimal(0), mode="",
                      direct=False) -> Stay:
    """Move future bookings out of the guest's room (to rooms of the same type), then extend in place."""
    with atomic():
        for b, room in moves:
            old = b.room
            b.room = room
            save_stay(b, action="move", summary=f"Room changed {old} → {room} so {stay.guest.name} could extend in {old}")
        return extend_in_place(stay, new_check_out, amount, paid, mode, direct)


def extend_split(stay: Stay, new_check_out: date, room: Room, amount=Decimal(0), paid=Decimal(0), mode="",
                 direct=False) -> Stay:
    """Keep the current room until its check-out, then continue in `room` for the extra nights."""
    with atomic():
        continuation = Stay(
            guest=stay.guest,
            room=room,
            check_in=stay.check_out,
            check_out=new_check_out,
            num_guests=stay.num_guests,
            total_amount=amount,
            amount_paid=paid or Decimal(0),
            payment_mode=mode or stay.payment_mode,
            source=stay.source,
            source_ref=stay.source_ref,
            status=Stay.Status.UPCOMING,
            form_c_filed=stay.form_c_filed,
            linked_to=stay.root,
            notes=f"Continuation of stay in {stay.room}.",
        )
        _mark_direct(continuation, continuation.check_in, amount, direct)
        save_stay(
            continuation,
            action="extend",
            summary=f"Extended by moving to {room} for {stay.check_out:%d-%m-%Y} → {new_check_out:%d-%m-%Y} ({stay.room} was booked){_money(amount, paid)}",
        )
        AuditLog.record("extend", f"Continues in {room} from {stay.check_out:%d-%m-%Y} to {new_check_out:%d-%m-%Y}", stay)
        _copy_people(stay, continuation)
    return continuation


def extend_move(stay: Stay, new_check_out: date, room: Room, move_start: date,
                amount=Decimal(0), paid=Decimal(0), mode="", direct=False) -> Stay:
    """Move the guest to `room` from `move_start` until the new check-out."""
    if move_start >= stay.check_out:
        return extend_split(stay, new_check_out, room, amount, paid, mode, direct)
    with atomic():
        if move_start <= stay.check_in:
            old_room = stay.room
            stay.room = room
            _mark_direct(stay, stay.check_out, amount, direct)
            stay.check_out = new_check_out
            stay.total_amount = (stay.total_amount or Decimal(0)) + amount
            _apply_payment(stay, paid, mode)
            return save_stay(stay, action="extend",
                             summary=f"Moved {old_room} → {room} and extended to {new_check_out:%d-%m-%Y}{_money(amount, paid)}")

        continuation = Stay(
            guest=stay.guest,
            room=room,
            check_in=move_start,
            check_out=new_check_out,
            num_guests=stay.num_guests,
            total_amount=amount,
            amount_paid=paid or Decimal(0),
            payment_mode=mode or stay.payment_mode,
            source=stay.source,
            source_ref=stay.source_ref,
            status=stay.status,
            checked_in_at=timezone.now() if stay.status == Stay.Status.CHECKED_IN else None,
            form_c_filed=stay.form_c_filed,
            linked_to=stay.root,
            notes=f"Moved from {stay.room}.",
        )
        _mark_direct(continuation, stay.check_out, amount, direct)
        old_check_out = stay.check_out
        stay.check_out = move_start
        if stay.status == Stay.Status.CHECKED_IN:
            stay.status = Stay.Status.CHECKED_OUT
            stay.checked_out_at = timezone.now()
        save_stay(stay, action="move", summary=f"Moved out of {stay.room} on {move_start:%d-%m-%Y} (was until {old_check_out:%d-%m-%Y})")
        save_stay(continuation, action="extend",
                  summary=f"Moved in from {stay.room}; stays until {new_check_out:%d-%m-%Y}{_money(amount, paid)}")
        _copy_people(stay, continuation)
    return continuation


# ── Shifting room / adding a room during a stay ─────────────


def split_amount(stay: Stay, at: date) -> tuple[Decimal, Decimal]:
    """The stay's total shared by nights: (nights before `at`, nights from `at`), rounded to the rupee."""
    total = stay.total
    if not stay.check_out or stay.nights <= 0:
        return total, Decimal(0)
    before = max(0, min((at - stay.check_in).days, stay.nights))
    first = (total * before / stay.nights).quantize(Decimal("1"))
    return first, total - first


def _copy_people(src: Stay, dst: Stay) -> None:
    """The other guests and the ID files go with the guest to the new room."""
    from .models import StayGuest, StayIdPhoto
    for g in src.other_guests.all():
        StayGuest.objects.create(stay=dst, position=g.position, name=g.name, phone=g.phone, id_type=g.id_type,
                                 id_number=g.id_number)
    for link in src.photo_links.all():
        StayIdPhoto.objects.get_or_create(stay=dst, photo=link.photo, defaults={"added_by": link.added_by})


def _move_paid(src: Stay, dst: Stay, amount: Decimal) -> None:
    """Move `amount` of what was paid on src to dst — whole payment entries, newest first, splitting one if needed —
    so each room shows what was paid for it, with the real dates (no correction entries)."""
    left = amount
    for p in src.payments.filter(amount__gt=0).order_by("-date", "-pk"):
        if left <= 0:
            break
        if p.amount <= left:
            p.stay = dst
            p.save(update_fields=["stay"])
            left -= p.amount
        else:
            p.amount -= left
            p.save(update_fields=["amount"])
            Payment.objects.create(stay=dst, amount=left, date=p.date, mode=p.mode, collected_by=p.collected_by,
                                   note=(p.note + " · " if p.note else "") + f"part of a payment for {src.room}")
            left = Decimal(0)
    moved = amount - left
    Stay.objects.filter(pk=src.pk).update(amount_paid=(src.amount_paid or Decimal(0)) - moved)
    Stay.objects.filter(pk=dst.pk).update(amount_paid=(dst.amount_paid or Decimal(0)) + moved)
    src.amount_paid = (src.amount_paid or Decimal(0)) - moved
    dst.amount_paid = (dst.amount_paid or Decimal(0)) + moved


def shift_room(stay: Stay, room: Room, at: date, amount_before: Decimal | None = None,
               amount_after: Decimal | None = None, until: date | None = None, extra: Decimal = Decimal(0)) -> Stay:
    """The guest moves to `room` from `at` (the night of `at` is in the new room) until their check-out.
    The nights before stay in the old room: the stay is split in two linked stays, each with its own price, so the
    invoice shows both rooms with their dates and amounts. Paid money beyond the old room's part goes with the guest.
    Shifting on (or before) the arrival day just changes the room. `until` later than the check-out also extends the
    stay in the new room (`extra` = the amount for those extra nights) — e.g. leaving today, staying 2 more nights
    elsewhere because the room is booked. Returns the stay now holding the guest."""
    end = until if until and stay.check_out and until > stay.check_out else stay.check_out
    extra = extra if end != stay.check_out else Decimal(0)
    if not stay.is_active:
        raise ValueError("Only an upcoming or checked-in stay can shift room.")
    if room.pk == stay.room_id:
        raise ValueError("Choose a different room.")
    if stay.check_out and (at > stay.check_out or (at == stay.check_out and end == stay.check_out)):
        raise ValueError("The shift date must be before the check-out date (or set a later “Stays until”).")
    if stay.status == Stay.Status.CHECKED_IN and at < today():
        raise ValueError("A guest in the room shifts today or later.")
    if amount_before is None or amount_after is None:
        amount_before, amount_after = split_amount(stay, at)
    with atomic():
        if at <= stay.check_in:  # before any night was spent: the same stay, another room
            old, old_co = stay.room, stay.check_out
            stay.room = room
            stay.total_amount = amount_before + amount_after + extra
            if end != old_co:
                _mark_direct(stay, old_co, extra, True)
                stay.check_out = end
            return save_stay(stay, action="move", summary=f"Room changed {old} → {room}"
                             + (f", extended to {end:%d-%m-%Y} · +₹{extra:,.0f}" if end != old_co else ""))
        _lock_room(room)
        clash = conflicts(room, at, end, exclude_ids=[stay.pk])
        if clash.exists():
            raise StayConflict(clash)
        now_moving = stay.status == Stay.Status.CHECKED_IN and at <= today()
        old_check_out = stay.check_out
        stay.check_out = at
        stay.total_amount = amount_before
        if now_moving:
            stay.status = Stay.Status.CHECKED_OUT
            stay.checked_out_at = timezone.now()
        save_stay(stay, action="move", summary=f"Shifted to {room} from {at:%d-%m-%Y}: {stay.room} until then"
                                               f" · ₹{amount_before:,.0f}")
        new = Stay(guest=stay.guest, room=room, check_in=at, check_out=end, num_guests=stay.num_guests,
                   kind=stay.kind, monthly_rent=stay.monthly_rent, total_amount=amount_after + extra, amount_paid=Decimal(0),
                   payment_mode=stay.payment_mode, source=stay.source, source_ref=stay.source_ref, host=stay.host,
                   status=Stay.Status.CHECKED_IN if now_moving else Stay.Status.UPCOMING,
                   checked_in_at=timezone.now() if now_moving else None, form_c_filed=stay.form_c_filed,
                   linked_to=stay.root, notes=f"Shifted from {stay.room}.")
        if end != old_check_out:
            _mark_direct(new, old_check_out, extra, True)
        save_stay(new, action="move", summary=f"Shifted in from {stay.room} on {at:%d-%m-%Y}"
                                              f" · ₹{amount_after + extra:,.0f}"
                                              + (f" (extended {old_check_out:%d-%m} → {end:%d-%m-%Y}, +₹{extra:,.0f})"
                                                 if end != old_check_out else ""))
        _copy_people(stay, new)
        surplus = (stay.amount_paid or Decimal(0)) - amount_before
        if surplus > 0:
            _move_paid(stay, new, surplus)
    return new


def add_room(stay: Stay, room: Room, start: date, end: date | None, amount: Decimal = Decimal(0),
             num_guests: int = 1) -> Stay:
    """Another room for the same guest (e.g. family joins): its own dates and price, linked to the stay so it is on
    the same invoice. To give it up early, check it out (or cancel it) like any stay."""
    if not stay.is_active:
        raise ValueError("Rooms can be added only to an upcoming or checked-in stay.")
    if end is not None and end <= start:
        raise ValueError("The room’s last date must be after its first.")
    if room.pk == stay.room_id:
        raise ValueError("Choose another room — the guest already has this one.")
    in_now = stay.status == Stay.Status.CHECKED_IN and start <= today()
    extra = Stay(guest=stay.guest, room=room, check_in=start, check_out=end, num_guests=max(1, num_guests),
                 kind=stay.kind if end is None else Stay.Kind.DAILY, total_amount=amount, amount_paid=Decimal(0),
                 payment_mode=stay.payment_mode, source=stay.source, source_ref=stay.source_ref, host=stay.host,
                 status=Stay.Status.CHECKED_IN if in_now else Stay.Status.UPCOMING,
                 checked_in_at=timezone.now() if in_now else None, form_c_filed=stay.form_c_filed,
                 linked_to=stay.root, notes=f"Extra room for {stay.guest.name} (with {stay.room}).")
    with atomic():
        save_stay(extra, action="create", summary=f"Extra room {room} added to {stay.guest.name}’s stay "
                                                  f"({extra.dates_label}) · ₹{amount:,.0f}")
        AuditLog.record("move", f"Added {room} for {extra.dates_label}", stay)
    return extra


# ── Check-in / check-out / payments ──────────────────────────


def previous_part(stay: Stay) -> Stay | None:
    """The room the guest is in before moving to this one (a shifted / split / extended-elsewhere stay)."""
    if not stay.linked_to_id:
        return None
    return (Stay.objects.filter(Q(pk=stay.linked_to_id) | Q(linked_to_id=stay.linked_to_id), guest_id=stay.guest_id,
                                check_out=stay.check_in).exclude(pk=stay.pk).exclude(room_id=stay.room_id)
            .exclude(status__in=[Stay.Status.CANCELLED, Stay.Status.TRANSFERRED]).select_related("room").first())


def next_part(stay: Stay) -> Stay | None:
    """The room the guest moves to when this one ends (still to check in)."""
    if not stay.check_out:
        return None
    return (Stay.objects.filter(linked_to_id=stay.root.pk, guest_id=stay.guest_id, check_in=stay.check_out,
                                status=Stay.Status.UPCOMING).exclude(pk=stay.pk).exclude(room_id=stay.room_id)
            .select_related("room").first())


def check_in(stay: Stay, move_on: bool = True) -> Stay:
    """Check in. Moving on from another room of the same stay (shift / split): that room is checked out too."""
    prev = previous_part(stay) if move_on else None
    if prev and prev.status == Stay.Status.CHECKED_IN and stay.check_in <= today():
        check_out(prev, move_on=False)
        stay._moved_from = prev
    stay.status = Stay.Status.CHECKED_IN
    stay.checked_in_at = timezone.now()
    return save_stay(stay, action="check_in", summary=f"Checked in to {stay.room}"
                     + (f" (moved from {prev.room})" if getattr(stay, "_moved_from", None) else ""))


def block_room(room: Room, start: date, end: date, reason: str = "", by: str = ""):
    """Keep a room out of use from `start` until `end` (free again that day). Refused if a booking has those nights."""
    from .models import RoomBlock
    if end <= start:
        raise ValueError("“Until” must be after “From”.")
    clash = conflicts(room, start, end)
    if clash.exists():
        raise StayConflict(clash)
    b = RoomBlock.objects.create(room=room, start=start, end=end, reason=reason.strip()[:120], by=by)
    AuditLog.record("rooms", f"Blocked {room} {start:%d-%m-%Y} → {end:%d-%m-%Y}{' — ' + b.reason if b.reason else ''}")
    return b


def check_out(stay: Stay, move_on: bool = True) -> Stay:
    """Check out now. If the guest leaves before the booked date, the stay is shortened (early checkout).
    If the stay continues in another room from today (shift / split), the guest is checked in there: stay._moved_to."""
    note = ""
    t = today()
    if stay.is_open_ended:
        stay.check_out = max(t, stay.check_in + timedelta(days=1))
        note = f" — monthly stay ended {stay.check_out:%d-%m-%Y}"
    elif stay.check_in < t < stay.check_out:
        note = f" — early checkout, was booked until {stay.check_out:%d-%m-%Y}"
        stay.check_out = t
    stay.status = Stay.Status.CHECKED_OUT
    stay.checked_out_at = timezone.now()
    if stay.check_out and stay.check_out > t:  # left on the day they came: the room is free again for tonight
        stay.room_released_at = stay.checked_out_at
        note += f" — left the same day; room free again from {timezone.localtime(stay.checked_out_at):%I:%M %p}"
    with atomic():
        save_stay(stay, action="check_out", summary=f"Checked out of {stay.room}{note}")
        # Housekeeping: the room is to be cleaned — unless the caretaker already cleaned it after the guest left
        # (marked Cleaned today, before the check-out was done in the app): their word counts, no second tap needed.
        from .models import Cleaning
        if not Cleaning.objects.filter(stay=stay, kind=Cleaning.Kind.CLEANED, day=t).exists():
            Room.objects.filter(pk=stay.room_id).update(needs_cleaning=True)
        cont = next_part(stay) if move_on else None
        if cont and cont.check_in <= t:
            check_in(cont, move_on=False)
            stay._moved_to = cont
    return stay


def charge_nights_stayed(stay: Stay) -> Decimal:
    """Left early: the total becomes the nights actually stayed at the booked rate per night. Returns the new total."""
    booked = booked_check_out(stay)
    if stay.status != Stay.Status.CHECKED_OUT or not booked or not stay.check_out or booked <= stay.check_out:
        raise ValueError("This stay didn’t end early.")
    booked_nights = (booked - stay.check_in).days
    stayed = max(1, (stay.check_out - stay.check_in).days)
    new_total = (stay.total * stayed / booked_nights).quantize(Decimal("1"))
    old = stay.total
    stay.total_amount = new_total
    save_stay(stay, action="update", summary=f"Charged only the {stayed} night{'s' if stayed != 1 else ''} stayed "
                                             f"(booked {booked_nights}): ₹{old:,.0f} → ₹{new_total:,.0f}")
    return new_total


def booked_check_out(stay: Stay) -> date | None:
    """The check-out date the stay had before it was checked out (early checkout shortens it).
    Read back from the check-out log; None means it was an open (monthly) stay."""
    log = stay.logs.filter(action__in=["check_out", "transfer"]).order_by("-at").first()
    text = log.summary if log else ""
    if "monthly stay ended" in text:
        return None
    m = re.search(r"was booked until (\d{2}-\d{2}-\d{4}|open)", text)
    if not m:
        return stay.check_out
    return None if m[1] == "open" else datetime.strptime(m[1], "%d-%m-%Y").date()


def undo_check_out(stay: Stay, check_out: date | None) -> Stay:
    """Checked out by mistake: back to checked in, with the given check-out date (None = open monthly stay)."""
    if stay.status != Stay.Status.CHECKED_OUT:
        raise ValueError("Only checked-out stays can be undone.")
    if check_out is None and stay.kind != Stay.Kind.MONTHLY:
        raise ValueError("Pick the check-out date.")
    if check_out is not None and check_out <= stay.check_in:
        raise ValueError("The check-out date must be after check-in.")
    old = stay.check_out
    stay.status = Stay.Status.CHECKED_IN
    stay.check_out = check_out
    stay.checked_out_at = None
    stay.room_released_at = None  # holds the room again (refused if someone else has it now)
    stay.transferred_to = stay.transfer_reason = ""
    until = f"{check_out:%d-%m-%Y}" if check_out else "open (monthly)"
    return save_stay(stay, action="undo_check_out",
                     summary=f"Check-out undone — back in {stay.room}, check-out {old:%d-%m-%Y} → {until}")


def undo_check_in(stay: Stay) -> Stay:
    if stay.status != Stay.Status.CHECKED_IN:
        raise ValueError("Only checked-in stays can be undone.")
    stay.status = Stay.Status.UPCOMING
    stay.checked_in_at = None
    return save_stay(stay, action="undo_check_in", summary="Check-in undone — back to upcoming")


def shorten(stay: Stay, new_check_out: date) -> Stay:
    """Set an earlier check-out (or, for a monthly stay, its leaving date)."""
    if new_check_out <= stay.check_in or (stay.check_out and new_check_out >= stay.check_out):
        raise ValueError("The leaving date must be after check-in and before the current check-out.")
    old = f"{stay.check_out:%d-%m-%Y}" if stay.check_out else "open"
    stay.check_out = new_check_out
    return save_stay(stay, action="shorten", summary=f"Check-out set: {old} → {new_check_out:%d-%m-%Y}")


def add_month_rent(stay: Stay) -> Stay:
    """Monthly guests: add one month's rent to the stay total."""
    if not stay.monthly_rent:
        raise ValueError("Set the monthly rent on the stay first (Edit).")
    stay.total_amount = (stay.total_amount or Decimal(0)) + stay.monthly_rent
    return save_stay(stay, action="rent", summary=f"Added a month’s rent ₹{stay.monthly_rent:,.0f} to the total")


def add_due_rents(t: date) -> list[Stay]:
    """Monthly guests: each month's rent is added to the bill when the month starts (like the fixed expenses) — no
    more forgotten "Add month's rent". Returns the stays changed."""
    from .revenue import rent_not_added
    done = []
    for s, n, missing in rent_not_added(t):
        s.total_amount = (s.total_amount or Decimal(0)) + missing
        save_stay(s, action="rent", summary=f"Rent for month {n} added automatically: +₹{missing:,.0f}")
        done.append(s)
    return done


def add_payment(stay: Stay, amount: Decimal, mode: str, collected_by: str = "", day: date | None = None,
                note: str = "") -> Stay:
    if amount <= 0:
        raise ValueError("Payment must be more than zero.")
    stay.amount_paid = (stay.amount_paid or Decimal(0)) + amount
    if mode:
        stay.payment_mode = mode
    stay._payment = {"mode": mode, "collected_by": collected_by, "date": day or today(), "note": note}
    label = dict(Stay.PaymentMode.choices).get(mode, "")
    by = f", collected by {collected_by}" if collected_by else ""
    return save_stay(stay, action="payment", summary=f"Payment received ₹{amount:,.2f}{f' ({label})' if label else ''}{by}")


def delete_payment(payment: Payment) -> Stay:
    """Remove a payment entered by mistake; the stay's paid amount goes down with it."""
    stay = payment.stay
    with atomic():
        payment.delete()
        stay.amount_paid = stay.payments.aggregate(s=Sum("amount"))["s"] or Decimal(0)
        return save_stay(stay, action="payment",
                         summary=f"Deleted payment of ₹{payment.amount:,.0f} from {payment.date:%d-%m-%Y}")


CHARGES = {"late_checkout": "Late check-out", "early_checkin": "Early check-in", "extra_bed": "Extra bed / guest",
           "food": "Food / laundry", "damage": "Damage", "other": "Other charge", "discount": "Discount"}


def add_charge(stay: Stay, kind: str, amount: Decimal, note: str = "") -> Stay:
    """Late check-out, early check-in, extra bed, food, damage… added to the bill — or a discount taken off it — with
    what it was for, so the price and the reason stay on record."""
    if kind not in CHARGES or amount <= 0:
        raise ValueError("Choose what it is for and enter the amount.")
    sign = -1 if kind == "discount" else 1
    if sign < 0 and amount > stay.total:
        raise ValueError("A discount can’t be more than the total.")
    old = stay.total
    stay.total_amount = old + sign * amount
    label = CHARGES[kind] + (f" ({note.strip()})" if note.strip() else "")
    return save_stay(stay, action="charge", summary=f"{label}: {'−' if sign < 0 else '+'}₹{amount:,.0f} "
                                                    f"(total ₹{old:,.0f} → ₹{stay.total_amount:,.0f})")


def refund(stay: Stay, amount: Decimal, mode: str = "", reason: str = "", by: str = "") -> Stay:
    """Money given back to the guest (advance, deposit, early leaving): a minus entry in the payments, with the reason."""
    if amount <= 0:
        raise ValueError("Enter the amount given back.")
    if amount > (stay.amount_paid or Decimal(0)):
        raise ValueError(f"Only ₹{stay.amount_paid or 0:,.0f} was paid — a refund can’t be more than that.")
    stay.amount_paid = (stay.amount_paid or Decimal(0)) - amount
    note = f"Refund{': ' + reason.strip() if reason.strip() else ''}"
    stay._payment = {"mode": mode, "collected_by": by, "date": today(), "note": note[:200]}
    return save_stay(stay, action="payment", summary=f"Refunded ₹{amount:,.0f}{f' — {reason.strip()}' if reason.strip() else ''}")


def mark_no_show(stay: Stay, keep: Decimal, by: str = "") -> Stay:
    """The guest never came. The room is free again; what the hotel keeps (e.g. the advance, or one night) is charged
    as one night on the arrival date, so it stays in the revenue. Any of the advance not kept is refunded."""
    if stay.status != Stay.Status.UPCOMING or stay.check_in > today():
        raise ValueError("No-show is for a booking whose arrival day has come and who hasn’t checked in.")
    paid = stay.amount_paid or Decimal(0)
    keep = max(Decimal(0), keep)
    with atomic():
        if keep < paid:
            refund(stay, paid - keep, reason="no-show, rest of the advance", by=by)
        booked = stay.dates_label
        stay.no_show = True
        stay.total_amount = keep
        stay.check_out = stay.check_in + timedelta(days=1)
        stay.status = Stay.Status.CHECKED_OUT
        stay.checked_out_at = timezone.now()
        stay.room_released_at = stay.checked_out_at
        return save_stay(stay, action="no_show",
                         summary=f"No-show (booked {booked}) — {stay.room} free again; ₹{keep:,.0f} kept")


def cancel(stay: Stay) -> Stay:
    stay.status = Stay.Status.CANCELLED
    return save_stay(stay, action="cancel", summary="Stay cancelled")


def transfer_out(stay: Stay, hotel: str, reason: str = "", item=None) -> Stay:
    """Send the guest to another hotel and free the room — one of our own (item: a cluster item) or one outside the group.
    If they have already stayed some nights, those are kept (early checkout today); otherwise the
    whole booking is marked transferred and the room is free for all its dates."""
    hotel, reason = (item.name if item is not None else hotel).strip(), reason.strip()
    if not hotel:
        raise ValueError("Enter the name of the hotel the guest was sent to.")
    if not stay.is_active:
        raise ValueError("Only upcoming or checked-in stays can be transferred.")
    stay.transferred_to, stay.transfer_reason = hotel, reason
    stay.transfer_item = item.code if item is not None else ""
    why = f" ({reason})" if reason else ""
    t = today()
    if stay.status == Stay.Status.CHECKED_IN and stay.check_in < t:
        old = f"{stay.check_out:%d-%m-%Y}" if stay.check_out else "open"
        if stay.check_out is None or stay.check_out > t:
            stay.check_out = t
        stay.status = Stay.Status.CHECKED_OUT
        stay.checked_out_at = timezone.now()
        summary = f"Transferred to {hotel}{why} — checked out of {stay.room} today (was booked until {old})"
    else:
        stay.status = Stay.Status.TRANSFERRED
        summary = f"Transferred to {hotel}{why} — {stay.room} is free again"
    return save_stay(stay, action="transfer", summary=summary)


# ── Monthly fixed expenses ───────────────────────────────────


def add_recurring_expenses(t: date | None = None) -> list:
    """Add this month's fixed expenses whose day has come and that aren't added yet (safe to call any time:
    the Today and Expenses pages and the nightly backup call it)."""
    from .models import Expense, RecurringExpense

    t = t or today()
    month = t.replace(day=1)
    added = []
    for r in RecurringExpense.objects.filter(is_active=True, day__lte=t.day):
        if Expense.objects.filter(recurring=r, date__gte=month).exists():
            continue
        e = Expense.objects.create(
            date=month.replace(day=r.day), category=r.category, reason=r.reason, amount=r.amount,
            payment_mode=r.payment_mode, paid_to=r.paid_to, room=r.room, recurring=r,
            notes="Added automatically (monthly fixed expense)")
        AuditLog.record("expense", f"Added monthly fixed expense: {e} — {e.reason}")
        added.append(e)
    return added
