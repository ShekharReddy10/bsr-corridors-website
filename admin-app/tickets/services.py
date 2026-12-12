"""What happens to a ticket, and who hears about it.

Every change (status, person, note, file, date) is written into the ticket's notes, and the people on the ticket —
whoever raised it and whoever has it — get a notice, except the one who made the change. So when Ramesh marks it
resolved, Satish (who raised it) hears; when Satish replies, Ramesh hears.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from cluster import current
from cluster.models import Item, Membership

from .models import Note, Notice, Ticket

S = Ticket.Status


def name(user) -> str:
    return (user.get_full_name() or user.username) if user else "Someone"


def items_for(user) -> list[Item]:
    from cluster.views import items_for as all_items
    return [i for i in all_items(user) if not i.archived]


def people_for(item: Item):
    """Who a ticket at this property can be given to: everyone who may open it (and the main admins)."""
    U = get_user_model()
    return (U.objects.filter(is_active=True).filter(Q(memberships__item=item) | Q(is_superuser=True))
            .distinct().order_by("first_name", "username"))


def can_open(user, ticket: Ticket) -> bool:
    return user.is_superuser or Membership.objects.filter(user=user, item_id=ticket.item_id).exists()


def visible(user, item: Item | None = None):
    qs = Ticket.objects.select_related("item", "assigned_to", "created_by")
    if item is not None:
        return qs.filter(item=item)
    return qs.filter(item__in=items_for(user))


def pending_for(user):
    """Tickets given to this person and not resolved yet, at every property they work at: overdue first, then the
    most urgent, then the soonest due."""
    return sorted(visible(user).filter(assigned_to=user, status__in=Ticket.ACTIVE),
                  key=lambda t: (not t.overdue, t.urgency, t.due_at))


def watchers(item: Item) -> list:
    """Who hears about everything at a property: its owners (Owner role), the person it's managed by, and the main
    admin."""
    U = get_user_model()
    return list(U.objects.filter(is_active=True).filter(
        Q(memberships__item=item, memberships__role=Membership.Role.OWNER) | Q(pk=item.managed_by_id or 0)
        | Q(is_superuser=True)).distinct())


def notify(ticket: Ticket, actor, text: str, also=()) -> int:
    """A notice to everyone on the ticket — and the property's owners — but the one who did it."""
    people = {u for u in (ticket.created_by, ticket.assigned_to, *also, *watchers(ticket.item)) if u is not None}
    people.discard(actor)
    made = Notice.objects.bulk_create([Notice(user=u, ticket=ticket, text=text[:200]) for u in people])
    from . import push
    push.send(made)
    return len(people)


def tell_owners(item: Item, actor, text: str, url: str) -> int:
    """Something at the property that isn't a ticket (a caretaker updated a room): a notice to its owners."""
    people = [u for u in watchers(item) if u != actor]
    made = Notice.objects.bulk_create([Notice(user=u, item=item, url=url[:200], text=text[:200]) for u in people])
    from . import push
    push.send(made)
    return len(people)


def tell_owners_and_managers(item: Item, actor, text: str, url: str) -> int:
    """A guest transfer / money between properties: a notice to the property's owners, its managers (Manager role and
    the person it's managed by) and the main admin — not the one who did it."""
    U = get_user_model()
    people = [u for u in U.objects.filter(is_active=True).filter(
        Q(memberships__item=item, memberships__role__in=[Membership.Role.OWNER, Membership.Role.MANAGER])
        | Q(pk=item.managed_by_id or 0) | Q(is_superuser=True)).distinct() if u != actor]
    made = Notice.objects.bulk_create([Notice(user=u, item=item, url=url[:200], text=text[:200]) for u in people])
    from . import push
    push.send(made)
    return len(people)


def event(ticket: Ticket, actor, text: str) -> Note:
    return Note.objects.create(ticket=ticket, by=actor, text=text, event=True)


# ── Room blocked while the ticket is open (hotels) ──

def block(ticket: Ticket, by) -> str:
    """Keep the ticket's room out of bookings until it's closed. Returns what went wrong, or ""."""
    if not ticket.room_id or ticket.item.kind != Item.Kind.HOTEL:
        return ""
    from core import services as core
    from core.models import Room
    with current.using(ticket.item):
        room = Room.objects.filter(pk=ticket.room_id).first()
        if room is None:
            return ""
        t = core.today()
        try:
            b = core.block_room(room, t, max(timezone.localdate(ticket.due_at), t) + timedelta(days=1),
                                reason=f"{ticket.number} {ticket.title}", by=name(by))
        except core.StayConflict:
            return f"Room {room.number} has a booking before {ticket.due_at:%d-%m}, so it couldn’t be blocked."
    ticket.block_id = b.pk
    ticket.save(update_fields=["block_id"])
    return ""


def unblock(ticket: Ticket) -> None:
    """The job is done: the room can be booked again from today."""
    if not ticket.block_id:
        return
    from core import services as core
    from core.models import AuditLog, RoomBlock
    with current.using(ticket.item):
        b = RoomBlock.objects.filter(pk=ticket.block_id).first()
        if b is not None:
            t = core.today()
            if b.start >= t:
                b.delete()
            elif b.end > t:
                b.end = t
                b.save(update_fields=["end"])
            AuditLog.record("rooms", f"Room {b.room} free again — {ticket.number} closed")
    ticket.block_id = None
    ticket.save(update_fields=["block_id"])


def keep_blocks() -> int:
    """Nightly: a ticket still not closed past its date keeps its room blocked (one more night at a time)."""
    from core import services as core
    from core.models import RoomBlock
    n = 0
    for t in Ticket.objects.select_related("item").filter(block_id__isnull=False).exclude(status=S.CLOSED):
        with current.using(t.item):
            b = RoomBlock.objects.filter(pk=t.block_id).first()
            tomorrow = core.today() + timedelta(days=1)
            if b is not None and b.end < tomorrow:
                b.end = tomorrow
                b.save(update_fields=["end"])
                n += 1
    return n


# ── Changes ──

@transaction.atomic
def create(item: Item, by, *, kind, description, assigned_to, due_at, urgency=Ticket.Urgency.NORMAL, other="",
           room_id=None, room_label="", repeat="", block_room=False) -> tuple[Ticket, str]:
    t = Ticket.objects.create(item=item, kind=kind, other=other.strip()[:60] if kind == "other" else "",
                              description=description.strip(), assigned_to=assigned_to, created_by=by, due_at=due_at,
                              urgency=urgency, room_id=room_id, room_label=room_label, repeat=repeat)
    gave = "" if assigned_to == by else f" and gave it to {name(assigned_to)}"
    event(t, by, f"{name(by)} raised the ticket{gave}")
    notify(t, by, f"{name(by)} gave you {t.number} {t.title}: {t.description[:80]}")
    problem = block(t, by) if block_room else ""
    if t.block_id:
        event(t, by, f"Room {room_label} blocked for bookings until the ticket is closed")
    return t, problem


STATUS_WORDS = {S.OPEN: "opened it again", S.PROGRESS: "started work (In progress)", S.RESOLVED: "marked it resolved",
                S.CLOSED: "closed it"}


@transaction.atomic
def set_status(t: Ticket, by, status: str, note: str = "") -> Ticket | None:
    """Move the ticket on. Returns the next ticket when a repeating one is closed."""
    if status not in S.values or status == t.status:
        return None
    t.status = status
    now = timezone.now()
    if status == S.RESOLVED:
        t.resolved_at = now
    elif status == S.CLOSED:
        t.closed_at = now
        t.resolved_at = t.resolved_at or now
    else:
        t.resolved_at = t.closed_at = None
    t.save()
    words = STATUS_WORDS[status]
    event(t, by, f"{name(by)} {words}")
    if note.strip():
        Note.objects.create(ticket=t, by=by, text=note.strip())
    extra = f" — “{note.strip()[:60]}”" if note.strip() else ""
    notify(t, by, f"{name(by)} {words}: {t.number} {t.title}{extra}")
    nxt = None
    if status == S.CLOSED:
        unblock(t)
        if t.repeat and not Ticket.objects.filter(notes__text__startswith=f"Repeats {t.number} —").exists():
            nxt = Ticket.objects.create(item=t.item, kind=t.kind, other=t.other, description=t.description,
                                        room_id=t.room_id, room_label=t.room_label, assigned_to=t.assigned_to,
                                        created_by=t.created_by, due_at=t.next_due(), urgency=t.urgency, repeat=t.repeat)
            event(nxt, by, f"Repeats {t.number} — {t.get_repeat_display().lower()}")
            event(t, by, f"Next one: {nxt.number}, due {timezone.localtime(nxt.due_at):%d-%m-%Y}")
            notify(nxt, by, f"Next {nxt.title} due {timezone.localtime(nxt.due_at):%d-%m-%Y}: {nxt.number}")
    elif status == S.OPEN and t.room_id and not t.block_id and t.notes.filter(text__contains="blocked for bookings").exists():
        block(t, by)
    return nxt


@transaction.atomic
def reassign(t: Ticket, by, user) -> bool:
    if user is None or user == t.assigned_to:
        return False
    before = t.assigned_to
    t.assigned_to = user
    t.save()
    event(t, by, f"{name(by)} gave it to {name(user)}" + (f" (was {name(before)})" if before else ""))
    notify(t, by, f"{name(by)} gave {t.number} {t.title} to {name(user)}", also=[before] if before else ())
    return True


@transaction.atomic
def add_note(t: Ticket, by, text: str = "", file=("", "", "")) -> Note:
    file_id, kind, file_name = file
    n = Note.objects.create(ticket=t, by=by, text=text.strip(), file_id=file_id, file_kind=kind, file_name=file_name)
    t.save(update_fields=["updated_at"])
    what = f"“{text.strip()[:80]}”" if text.strip() else f"added a file ({file_name})"
    notify(t, by, f"{name(by)} on {t.number} {t.title}: {what}")
    return n


@transaction.atomic
def change(t: Ticket, by, **fields) -> list[str]:
    """Edit: description, type, urgency, date, room. Returns what changed (written into the notes)."""
    said = []
    labels = {"description": "description", "kind": "type", "other": "type", "urgency": "urgency", "due_at": "date",
              "room_label": "room", "repeat": "repeat"}
    for k, v in fields.items():
        if getattr(t, k) != v:
            setattr(t, k, v)
            if labels.get(k) and labels[k] not in said:
                said.append(labels[k])
    if not said:
        return []
    t.save()
    if "date" in said and t.block_id:
        from core.models import RoomBlock
        with current.using(t.item):
            b = RoomBlock.objects.filter(pk=t.block_id).first()
            if b is not None:
                b.end = max(b.end, timezone.localdate(t.due_at) + timedelta(days=1))
                b.save(update_fields=["end"])
    text = f"{name(by)} changed the {', '.join(said)}"
    if "date" in said:
        text += f" — resolve by {timezone.localtime(t.due_at):%d-%m-%Y %I:%M %p}"
    event(t, by, text)
    notify(t, by, f"{text}: {t.number}")
    return said
