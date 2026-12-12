"""Tickets pages: the list (one property, or every property from the group pages), raise / edit, the ticket with its
notes and files, and the bell (updates), the live feed and the "waiting for you" pop-up."""

import time
from datetime import timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from cluster.models import Item

from . import services
from .models import Note, Notice, Ticket, remind_every

S = Ticket.Status
# Quick buttons on the list (name + count); "active", "overdue", "today" still work from links (pop-up, bell…).
CHIPS = [("mine", "Assigned to me"), ("open", "Open"), ("progress", "In progress"), ("resolved", "Resolved"),
         ("closed", "Closed"), ("all", "All")]
SHOWS = [("mine", "Assigned to me"), ("active", "Everyone’s active"), ("overdue", "Overdue"), ("today", "Due today"), ("open", "Open"),
         ("progress", "In progress"), ("resolved", "Resolved"), ("closed", "Closed"), ("all", "All")]
SORTS = {"urgency": ("Priority, then due date", ["urgency", "due_at", "pk"]),
         "due": ("Due date first", ["due_at", "urgency", "pk"]), "new": ("Newest first", ["-created_at", "-pk"])}
CREATED = {"7": "Last 7 days", "30": "Last 30 days", "90": "Last 3 months"}
GROUPS = [(S.OPEN, "Open"), (S.PROGRESS, "In progress"), (S.RESOLVED, "Resolved — waiting to be closed"),
          (S.CLOSED, "Closed")]


def _ticket(request, pk) -> Ticket:
    t = get_object_or_404(Ticket.objects.select_related("item", "assigned_to", "created_by"), pk=pk)
    if request.item is None or t.item_id != request.item.pk:
        if services.can_open(request.user, t):
            raise _Moved(t)
        raise Http404
    return t


class _Moved(Exception):
    def __init__(self, t):
        self.ticket = t


def _show(qs, show, user):
    now = timezone.now()
    if show == "active":
        return qs.exclude(status=S.CLOSED)
    if show == "mine":
        return qs.filter(assigned_to=user, status__in=Ticket.ACTIVE)
    if show == "overdue":
        return qs.filter(status__in=Ticket.ACTIVE, due_at__lt=now)
    if show == "today":
        return qs.filter(status__in=Ticket.ACTIVE, due_at__date=timezone.localdate())
    if show in S.values:
        return qs.filter(status=show)
    return qs


def ticket_list(request):
    item = request.item
    if request.path_info.startswith("/properties/"):
        item = None  # the group's list: every property they work at
    base = services.visible(request.user, item)
    show = request.GET.get("show", "mine")
    show = show if show in dict(SHOWS) else "mine"
    qs = base
    q = request.GET.get("q", "").strip()
    if q:
        n = q.upper().removeprefix("T-").removeprefix("#T-").strip()
        qs = qs.filter(pk=int(n)) if n.isdigit() else qs.filter(Q(description__icontains=q) | Q(other__icontains=q)
                                                                 | Q(room_label__iexact=q))
    kind = request.GET.get("type", "")
    if kind in Ticket.Kind.values:
        qs = qs.filter(kind=kind)
    who = request.GET.get("who", "")
    if who.isdigit():
        qs = qs.filter(assigned_to_id=int(who))
    created = request.GET.get("created", "")
    if created in CREATED:
        qs = qs.filter(created_at__gte=timezone.now() - timedelta(days=int(created)))
    prop = request.GET.get("property", "")
    if item is None and prop:
        qs = qs.filter(item__code=prop)
    counts = {k: _show(qs, k, request.user).count() for k, _ in SHOWS}  # after type / search / … filters
    qs = _show(qs, show, request.user)
    sort = request.GET.get("sort", "urgency")
    sort = sort if sort in SORTS else "urgency"
    keep = request.GET.copy()
    for k in ("show", "page"):
        keep.pop(k, None)
    rest = keep.urlencode()
    chips = [(k, label, counts[k], f"?show={k}" + (f"&{rest}" if rest else "")) for k, label in CHIPS]
    page = Paginator(qs.order_by(*SORTS[sort][1]), 60).get_page(request.GET.get("page"))
    tickets = list(page)
    groups = [(label, [t for t in tickets if t.status == st]) for st, label in GROUPS]
    groups = [(label, ts) for label, ts in groups if ts]
    items = services.items_for(request.user)
    people = {u.pk: u for i in ([item] if item else items) for u in services.people_for(i)}
    hidden = counts["closed"] if show == "active" else 0
    return render(request, "tickets/list.html", {
        "groups": groups, "page": page, "show": show, "chips": chips,
        "q": q, "kind": kind, "kinds": Ticket.Kind.choices, "who": who, "people": sorted(people.values(), key=services.name),
        "created": created, "createds": CREATED, "sort": sort, "sorts": {k: v[0] for k, v in SORTS.items()},
        "group_view": item is None, "items": items, "prop": prop, "hidden_closed": hidden,
        "filtered": bool(q or kind or who or created or prop), "more": bool(who or created or prop or sort != "urgency"),
        "show_label": dict(SHOWS)[show],
    })


def pick_property(request):
    items = services.items_for(request.user)
    if len(items) == 1:
        return redirect(f"{items[0].prefix}tickets/new/")
    return render(request, "tickets/pick.html", {"items": items})


def _rooms(item):
    if item.kind != Item.Kind.HOTEL:
        return []
    from core.models import Room
    return list(Room.objects.select_related("room_type").order_by("number"))


def _when(value: str):
    d = parse_datetime(value or "")
    if d is None:
        return None
    return timezone.make_aware(d) if timezone.is_naive(d) else d


def ticket_form(request, pk=None):
    try:
        t = _ticket(request, pk) if pk else None
    except _Moved as m:
        return redirect(m.ticket.url() + "edit/")
    item = request.item
    if t and not (request.user in (t.created_by, t.assigned_to) or "manage" in request.caps):
        messages.error(request, "Only whoever raised it, whoever has it, or a manager can edit this ticket.")
        return redirect("ticket_detail", pk=t.pk)
    rooms = _rooms(item)
    people = list(services.people_for(item))
    now = timezone.localtime()
    default_due = (now + timedelta(days=1)).replace(hour=11, minute=0, second=0, microsecond=0)
    data = {"kind": t.kind if t else "", "other": t.other if t else "", "description": t.description if t else "",
            "room": str(t.room_id or t.room_label) if t else request.GET.get("room", ""),
            "assigned_to": str(t.assigned_to_id or "") if t else "",
            "due_at": timezone.localtime(t.due_at if t else default_due).strftime("%Y-%m-%dT%H:%M"),
            "urgency": str(t.urgency if t else Ticket.Urgency.NORMAL), "repeat": t.repeat if t else "",
            "block": "", "tell": "on"}
    errors = {}
    if request.method == "POST":
        data = {k: request.POST.get(k, "").strip() for k in data}
        if data["kind"] not in Ticket.Kind.values:
            errors["kind"] = "Pick what it is about."
        elif data["kind"] == "other" and not data["other"]:
            errors["other"] = "Say what it is about (e.g. Lift, Internet)."
        if not data["description"]:
            errors["description"] = "Say what needs doing."
        due = _when(data["due_at"])
        if due is None:
            errors["due_at"] = "When should it be done by?"
        who = next((u for u in people if str(u.pk) == data["assigned_to"]), None)
        if not t and who is None:
            errors["assigned_to"] = "Who will check it and close it?"
        urgency = int(data["urgency"]) if data["urgency"] in ("1", "2", "3") else Ticket.Urgency.NORMAL
        repeat = data["repeat"] if data["repeat"] in Ticket.Repeat.values else ""
        room_id, room_label = None, ""
        if rooms:
            r = next((r for r in rooms if str(r.pk) == data["room"]), None)
            room_id, room_label = (r.pk, r.number) if r else (None, "")
        else:
            room_label = data["room"][:40]
        uploads = request.FILES.getlist("files")
        if not errors:
            if t:
                services.change(t, request.user, kind=data["kind"], other=data["other"] if data["kind"] == "other" else "",
                                description=data["description"], due_at=due, urgency=urgency, repeat=repeat,
                                room_id=room_id, room_label=room_label)
                if who is not None:
                    services.reassign(t, request.user, who)
                messages.success(request, f"{t.number} saved.")
            else:
                t, problem = services.create(item, request.user, kind=data["kind"], other=data["other"],
                                             description=data["description"], assigned_to=who, due_at=due,
                                             urgency=urgency, room_id=room_id, room_label=room_label, repeat=repeat,
                                             block_room=bool(data["block"]))
                if problem:
                    messages.warning(request, problem)
                messages.success(request, f"{t.number} raised and given to {services.name(who)}.")
            _store_files(request, t, uploads)
            url = redirect("ticket_detail", pk=t.pk)
            if not pk and data["tell"] and who != request.user:
                url["Location"] += "?tell=1"
            return url
    return render(request, "tickets/form.html", {
        "ticket": t, "data": data, "errors": errors, "kinds": Ticket.Kind.choices, "icons": Ticket.ICONS,
        "rooms": rooms, "people": people, "repeats": Ticket.Repeat.choices, "is_hotel": item.kind == Item.Kind.HOTEL,
        "quick": [("Today", now.replace(hour=18, minute=0)), ("Tomorrow", default_due),
                  ("In 3 days", default_due + timedelta(days=2)), ("Next week", default_due + timedelta(days=6))],
    })


def _store_files(request, t, uploads):
    from core import files
    from core.views.photos import store
    if not uploads:
        return
    try:
        files.check_batch(uploads)
    except files.BadFile as exc:
        messages.error(request, str(exc))
        return
    for i, up in enumerate(uploads, 1):  # each goes to Drive in the background
        store(request, up, "tickets", f"{t.number} {t.title} {timezone.localtime():%Y-%m-%d %H%M} {i}",
              "tickets.Note.file_id",
              lambda file_id, kind, full: services.add_note(t, request.user, file=(file_id, kind, full)))


def ticket_detail(request, pk):
    try:
        t = _ticket(request, pk)
    except _Moved as m:
        return redirect(m.ticket.url())
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "status":
            nxt = services.set_status(t, request.user, request.POST.get("status", ""), request.POST.get("note", ""))
            messages.success(request, f"{t.number}: {t.get_status_display()}.")
            if nxt:
                messages.info(request, f"Repeats: {nxt.number} is due {timezone.localtime(nxt.due_at):%d-%m-%Y}.")
        elif action == "assign":
            who = next((u for u in services.people_for(t.item) if str(u.pk) == request.POST.get("to", "")), None)
            if services.reassign(t, request.user, who):
                messages.success(request, f"{t.number} given to {services.name(who)}.")
        elif action == "note":
            text = request.POST.get("text", "")
            uploads = request.FILES.getlist("files")
            if text.strip():
                services.add_note(t, request.user, text)
            _store_files(request, t, uploads)
        return redirect("ticket_detail", pk=t.pk)
    Notice.objects.filter(user=request.user, ticket=t, read=False).update(read=True)
    notes = list(t.notes.select_related("by"))
    link = request.build_absolute_uri(t.url())
    share = (f"{t.number} · {t.title}{' · Room ' + t.room_label if t.room_label else ''}\n{t.description}\n"
             f"Resolve by {timezone.localtime(t.due_at):%d-%m-%Y %I:%M %p}\n{link}")
    return render(request, "tickets/detail.html", {
        "t": t, "notes": [n for n in notes if n.text or not n.file_id], "files": [n for n in notes if n.file_id],
        "people": services.people_for(t.item), "share": share, "tell": request.GET.get("tell") == "1",
        "back": _back_to_list(request),
        "can_edit": request.user in (t.created_by, t.assigned_to) or "manage" in request.caps,
    })


def _back_to_list(request) -> str:
    """Back to the list they came from (with its filters), else this property's list."""
    from urllib.parse import urlparse
    ref = urlparse(request.META.get("HTTP_REFERER", ""))
    if ref.netloc == request.get_host() and ref.path.rstrip("/").endswith("tickets"):
        return ref.path + (f"?{ref.query}" if ref.query else "")
    from django.urls import reverse
    return reverse("ticket_list")


def ticket_file(request, pk, note):
    from core import files, gdrive
    try:
        t = _ticket(request, pk)
    except _Moved as m:
        return redirect(m.ticket.url())
    n = get_object_or_404(Note, pk=note, ticket=t)
    if not n.file_id:
        raise Http404
    return files.response(gdrive.fetch(n.file_id), n.file_name or "file")


# ── Bell, live feed and the pop-up ──

def popup_due(request) -> bool:
    """The "waiting for you" pop-up: when they open the app (a new sign-in), then again every 4 hours."""
    return time.time() - request.session.get("tickets_popup_at", 0) >= remind_every().total_seconds()


def popup_tickets(request) -> list:
    """The person's tickets for the pop-up — and it counts as shown (next one in 4 hours). [] when not due or none."""
    if not request.user.is_authenticated or not popup_due(request):
        return []
    pending = services.pending_for(request.user)
    request.session["tickets_popup_at"] = time.time()
    return pending


def feed(request):
    after = request.GET.get("after", "")
    mine = Notice.objects.filter(user=request.user)
    fresh = list(mine.filter(pk__gt=int(after)).select_related("ticket__item")[:5]) if after.isdigit() else []
    last = mine.order_by("-pk").values_list("pk", flat=True).first() or 0
    return JsonResponse({
        "unread": mine.filter(read=False).count(), "last": last, "popup": popup_due(request),
        "new": [{"id": n.pk, "text": n.text, "url": f"/properties/tickets/updates/{n.pk}/"} for n in reversed(fresh)],
    })


def popup(request):
    pending = popup_tickets(request)
    if not pending:
        return JsonResponse({"html": ""})
    from django.template.loader import render_to_string
    return JsonResponse({"html": render_to_string("tickets/_popup.html", {"pending": pending, "user": request.user,
                                                                          "request": request})})


def updates(request):
    mine = Notice.objects.filter(user=request.user).select_related("ticket__item", "item")
    if request.method == "POST":
        mine.filter(read=False).update(read=True)
        return redirect("ticket_updates")
    notices = list(mine[:100])
    from django.utils.timesince import timesince
    now = timezone.now()
    for n in notices:
        n.ago = "just now" if (now - n.at).total_seconds() < 60 else f"{timesince(n.at, now)} ago"
    return render(request, "tickets/updates.html", {"notices": notices,
                                                    "unread": sum(1 for n in notices if not n.read)})


def open_notice(request, pk):
    n = get_object_or_404(Notice.objects.select_related("ticket__item", "item"), pk=pk, user=request.user)
    if not n.read:
        n.read = True
        n.save(update_fields=["read"])
    return redirect(n.target())


# ── Alerts on this device (Web Push) ──

def push_key(request):
    from . import push
    return JsonResponse({"key": push.key().public})


@require_POST
def push_subscribe(request):
    import json
    from . import push
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"ok": False}, status=400)
    if data.get("off"):
        from .models import PushDevice
        PushDevice.objects.filter(user=request.user, endpoint=data.get("endpoint", "")).delete()
        return JsonResponse({"ok": True})
    d = push.save_device(request.user, data, request.build_absolute_uri("/"), request.headers.get("User-Agent", ""))
    return JsonResponse({"ok": d is not None}, status=200 if d else 400)


@require_POST
def push_test(request):
    """'Send a test alert' on the Updates page: a notice to yourself, pushed like any other."""
    from . import push
    n = Notice.objects.create(user=request.user, url=reverse_lazy_home(), text="Test alert — alerts work on this device ✓")
    push.send([n])
    return JsonResponse({"ok": True})


def reverse_lazy_home() -> str:
    from django.urls import reverse
    return reverse("ticket_updates")
