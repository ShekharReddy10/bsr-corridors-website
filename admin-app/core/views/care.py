"""The caretaker's pages (/care/…), big and simple, in English or Hindi: rooms to clean (cleaned / guest said no /
clean later, with the time), room problems (photos and a voice note → a ticket given to the property's owner), and
their own day-by-day history. Also the owner's day-by-day Housekeeping page, from which a guest can be told on
WhatsApp that their room was cleaned — or why it wasn't.
"""

from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from cluster.models import Item, Membership
from tickets import services as tickets
from tickets.models import Ticket

from .. import whatsapp
from ..care_text import COOKIE, EN, LANGS, date_str, fmt, text, time_str, time_str_t
from ..models import AuditLog, Cleaning, Room, Stay, StaffAdvance, StaffSalary
from ..services import today
from .whatsapp import MOBILE

K = Cleaning.Kind
KEEP_DAYS = 7  # cleaning records are kept this many days (today included); older ones are deleted each night
LINEN_NIGHTS = 3  # bedsheets, covers and duvet: changed every 3 nights from the check-in or the last change

# What's wrong → the ticket's type (and the words the owner reads).
PROBLEMS = {
    "power": ("💡", Ticket.Kind.ELECTRICAL, "", "Light / power"),
    "water": ("🚰", Ticket.Kind.PLUMBING, "", "Water / tap"),
    "ac": ("❄️", Ticket.Kind.MAINTENANCE, "", "AC / fan"),
    "bed": ("🛏", Ticket.Kind.MAINTENANCE, "", "Bed / furniture"),
    "tv": ("📺", Ticket.Kind.OTHER, "TV / Wi-Fi", "TV / Wi-Fi"),
    "other": ("❓", Ticket.Kind.OTHER, "Other", "Other"),
}
REASONS = {"dnd": "r_dnd", "no": "r_no", "noanswer": "r_noanswer", "later": "r_later", "locked": "r_locked"}


def _name(user) -> str:
    return user.get_full_name() or user.username


def owner_for(item: Item):
    """Who a caretaker's problem goes to: the property's manager (set on the property), else its first owner, else the
    main admin."""
    if item.managed_by_id and item.managed_by.is_active:
        return item.managed_by
    m = (Membership.objects.filter(item=item, role=Membership.Role.OWNER, user__is_active=True)
         .select_related("user").order_by("pk").first())
    if m:
        return m.user
    return get_user_model().objects.filter(is_superuser=True, is_active=True).order_by("pk").first()


def _hotel_only(request, t):
    if request.item.kind != Item.Kind.HOTEL:
        return render(request, "care/message.html", {"t": t, "message": t["pg_only"]})
    return None


# ── Rooms and their cleaning today ──

def linen_next(stay):
    """The day the guest's bedsheets, covers and duvet are to be changed next: 3 nights after the check-in, or after
    the last change (whenever it was — a change after 2 nights counts from then)."""
    return (stay.linen_at or stay.check_in) + timedelta(days=LINEN_NIGHTS)


def prune_cleanings(days: int = KEEP_DAYS) -> int:
    """Delete cleaning records older than the last `days` days (and their photos in Drive). Run each night."""
    old = Cleaning.objects.filter(day__lte=today() - timedelta(days=days))
    photos = [p for p in old.exclude(photo_id="").values_list("photo_id", flat=True)]
    n = old.delete()[0]
    if photos:
        from .. import gdrive
        for p in photos:
            gdrive.delete_file(p)
    return n

def room_states(t: dict, day=None) -> list[dict]:
    """Every active room with what it needs today: clean (after a check-out, the daily cleaning while a guest stays,
    or the daily cleaning of an empty room), done, the guest said no, or ready. A room cleaned today stays done for the
    day — also when a guest checks in after the cleaning (they were given a clean room)."""
    day = day or today()
    rooms = list(Room.objects.filter(is_active=True, status=Room.Status.ACTIVE).select_related("room_type"))
    in_house = {s.room_id: s for s in Stay.objects.occupying().filter(status=Stay.Status.CHECKED_IN).select_related("guest")}
    logs = {}
    for c in Cleaning.objects.filter(day=day).order_by("at", "pk"):
        logs[c.room_id] = c  # the latest of the day counts
    arriving = set(Stay.objects.live().filter(status=Stay.Status.UPCOMING, check_in=day).values_list("room_id", flat=True))
    left = {}
    for s in (Stay.objects.filter(status=Stay.Status.CHECKED_OUT, checked_out_at__date__gte=day - timedelta(days=2))
              .order_by("checked_out_at")):
        left[s.room_id] = s.checked_out_at
    from ..services import leave_time, usual_check_out
    usual = usual_check_out()
    out = []
    for r in rooms:
        stay, log = in_house.get(r.pk), logs.get(r.pk)
        leaving = stay is not None and stay.check_out == day  # past their date and not checked out: still inside
        daily = stay is not None and stay.check_in < day and not leaving
        empty = stay is None and not r.needs_cleaning  # nobody inside: dusted every day too (cleaned yesterday ≠ today)
        leaves, late = leave_time(stay, usual) if leaving else (None, False)
        if leaving and log is not None and log.kind == K.CLEANED and log.stay_id == stay.pk:
            k = "done"  # the guest has gone and the room is cleaned already
        elif leaving:
            k = "out"
        elif daily and stay.no_cleaning and not r.needs_cleaning:
            k = "skip"  # the guest asked: no cleaning until further notice
        elif r.needs_cleaning or daily:
            if log is not None and log.kind == K.DECLINED:
                k = "no"
            elif log is not None and log.kind == K.CLEANED and not r.needs_cleaning:
                k = "done"
            else:
                k = "clean"
        elif log is not None and log.kind == K.CLEANED:
            k = "done"  # cleaned today (e.g. after a check-out, then the next guest checked in): not again today
        elif empty:
            k = "clean"
        else:
            k = "ready"
        if k == "out":
            note = (fmt(t, "late_at", time=time_str_t(leaves)) if late else fmt(t, "checkout_at", time=time_str_t(leaves)))
        elif k == "skip":
            note = t["skip_note"]
        elif k == "done":
            note = fmt(t, "cleaned_at", time=time_str(timezone.localtime(log.at)))
        elif k == "no":
            note = fmt(t, "said_no_at", reason=t[REASONS.get(log.reason, "r_no")], time=time_str(timezone.localtime(log.at)))
        elif log is not None and log.kind == K.LATER:
            note = fmt(t, "later_at", time=time_str(timezone.localtime(log.at)))
        elif k == "clean" and r.needs_cleaning:
            note = fmt(t, "left_at", time=time_str(timezone.localtime(left[r.pk]))) if r.pk in left else t["left"]
        elif k == "clean" and empty:
            note = t["empty_daily"]
        elif stay is not None:
            note = (fmt(t, "daily", date=f"{stay.check_out.day} {t['months'][stay.check_out.month - 1]}")
                    if stay.check_out and stay.check_out > day else t["daily_open"] if not stay.check_out
                    else t["clean_daily"])
        else:
            note = t["ready"]
        linen = None
        if stay is not None and not leaving and k != "skip":
            nxt = linen_next(stay)
            linen = {"due": nxt <= day, "next": nxt, "late": (day - nxt).days,
                     "done": log is not None and log.kind == K.CLEANED and log.linen and log.stay_id == stay.pk}
            if linen["done"]:
                linen["due"] = False
            linen["text"] = (t["linen_done"] if linen["done"] else fmt(t, "linen_late", n=linen["late"]) if linen["due"]
                             and linen["late"] > 0 else t["linen_due"] if linen["due"]
                             else fmt(t, "linen_next", date=f"{nxt.day} {t['months'][nxt.month - 1]}"))
        out.append({"room": r, "k": k, "note": note, "inside": stay is not None, "stay": stay, "log": log, "linen": linen,
                    "arriving": r.pk in arriving, "daily": daily and not r.needs_cleaning, "empty": empty and k == "clean",
                    "leaves": leaves, "late": late})
    order = {"out": 0, "clean": 1, "no": 2, "done": 3, "skip": 4, "ready": 5}
    out.sort(key=lambda s: (order[s["k"]], s["leaves"] or usual, not s["arriving"], s["empty"], s["daily"], s["room"].sort_order,
                            s["room"].number))
    return out


def _linen_due(state) -> bool:
    return bool(state["linen"] and state["linen"]["due"])


def home(request):
    t = text(request)
    if (stop := _hotel_only(request, t)):
        return stop
    states = room_states(t)
    mine = list(Ticket.objects.filter(item=request.item, created_by=request.user).order_by("-created_at")[:5])
    return render(request, "care/home.html", {
        "t": t, "hello": fmt(t, "hello", name=request.user.first_name or request.user.username),
        "date": date_str(t, today()), "to_clean": (n := sum(1 for s in states if s["k"] in ("clean", "out"))),
        "clean_sub": fmt(t, "clean_sub", n=n),
        "leaving": (m := sum(1 for s in states if s["k"] == "out")), "leaving_sub": t["checkout_one"] if m == 1 else fmt(t, "checkouts_today", n=m),
        "linen": (q := sum(1 for s in states if _linen_due(s))), "linen_sub": f"{q} · {t['linen_count']}",
        "mine": [(x, _status(t, x)) for x in mine],
    })


def _status(t, ticket) -> tuple[str, str]:
    if ticket.status == Ticket.Status.OPEN:
        return t["st_open"], "amber"
    if ticket.status == Ticket.Status.PROGRESS:
        return t["st_progress"], "amber"
    return t["st_done"], "green"


def rooms(request):
    t = text(request)
    if (stop := _hotel_only(request, t)):
        return stop
    states = room_states(t)
    tab = request.GET.get("tab", "clean")
    if tab not in ("clean", "done", "all"):
        tab = "clean"
    shown = [s for s in states if tab == "all" or (tab == "clean" and (s["k"] in ("clean", "out") or _linen_due(s)))
             or (tab == "done" and s["k"] in ("done", "no"))]
    return render(request, "care/rooms.html", {
        "t": t, "tab": tab, "states": shown,
        "counts": {"clean": sum(1 for s in states if s["k"] in ("clean", "out")),
                   **{k: sum(1 for s in states if s["k"] == k) for k in ("done", "no")}},
    })


def _when(value: str):
    """'11:52' today → that time (never later than now); anything else → now."""
    now = timezone.localtime()
    try:
        h, m = (int(x) for x in value.split(":")[:2])
        at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    except (ValueError, TypeError):
        return now
    return min(at, now)


def room(request, pk):
    t = text(request)
    if (stop := _hotel_only(request, t)):
        return stop
    r = get_object_or_404(Room, pk=pk, is_active=True)
    state = next((s for s in room_states(t) if s["room"].pk == r.pk), None)
    stay = state["stay"] if state else None
    if request.method == "POST":
        kind = request.POST.get("kind", "")
        if kind not in K.values:
            messages.error(request, t["pick_one"])
            return redirect("care_room", pk=r.pk)
        reason = request.POST.get("reason", "") if kind == K.DECLINED else ""
        if reason not in REASONS:
            reason = "no" if kind == K.DECLINED else ""
        at = _when(request.POST.get("time", ""))
        linen = kind == K.CLEANED and stay is not None and bool(request.POST.get("linen"))
        c = Cleaning.objects.create(room=r, stay=stay, kind=kind, reason=reason, at=at, by_id=request.user.pk,
                                    by=_name(request.user)[:60], linen=linen,
                                    note=request.POST.get("note", "").strip()[:200])
        if request.FILES.get("photo"):  # goes to Drive in the background: the caretaker doesn't wait
            from .photos import store
            store(request, request.FILES["photo"], "cleaning", f"Room {r.number} cleaned {at:%Y-%m-%d %H%M}",
                  "core.Cleaning.photo_id",
                  lambda file_id, *_: Cleaning.objects.filter(pk=c.pk).update(photo_id=file_id))
        if kind == K.CLEANED:
            Room.objects.filter(pk=r.pk).update(needs_cleaning=False)
        if linen:
            Stay.objects.filter(pk=stay.pk).update(linen_at=timezone.localdate(at))
        words = {K.CLEANED: "cleaned", K.DECLINED: f"not cleaned — {Cleaning.Reason(reason).label.lower()}",
                 K.LATER: "to be cleaned later"}[kind]
        if linen:
            words += " · bedsheets, covers & duvet changed"
        AuditLog.record("rooms", f"{r} {words} ({at:%I:%M %p})", stay=stay)
        icon = {K.CLEANED: "✓", K.DECLINED: "✋", K.LATER: "⏳"}[kind]
        tickets.tell_owners(request.item, request.user,
                            f"{icon} {_name(request.user)}: Room {r.number} {words} · {time_str(at)}",
                            f"{request.item.prefix}housekeeping/")
        messages.success(request, fmt(t, "saved", room=r.number))
        return redirect("care_rooms")
    now = timezone.localtime()
    return render(request, "care/room.html", {
        "t": t, "r": r, "state": state, "stay": stay, "now": now, "now_str": time_str(now),
        "reasons": [(k, t[v]) for k, v in REASONS.items()],
    })


# ── Room problems → a ticket for the owner ──

def problem(request):
    t = text(request)
    if (stop := _hotel_only(request, t)):
        return stop
    rooms_ = list(Room.objects.filter(is_active=True))
    if request.method == "POST":
        fetch = request.headers.get("X-Requested-With") == "fetch"
        where, what = request.POST.get("room", ""), request.POST.get("what", "")
        r = next((x for x in rooms_ if str(x.pk) == where), None)
        problem_ = None if where != "other" and r is None else ("" if where == "other" else "room")
        error = t["need_room"] if problem_ is None else t["need_what"] if what not in PROBLEMS else ""
        if error:
            if fetch:
                return JsonResponse({"ok": False, "error": error}, status=400)
            messages.error(request, error)
            return redirect("care_problem")
        _, kind, other, words = PROBLEMS[what]
        urgent = request.POST.get("urgent") == "1"
        place = f"Room {r.number}" if r else "Other place (not a room)"
        note = request.POST.get("note", "").strip()
        uploads = request.FILES.getlist("photos") + request.FILES.getlist("voice")
        description = f"{words} — {place}. Reported by {_name(request.user)} (caretaker)."
        if note:
            description += f"\n{note}"
        if request.FILES.getlist("voice"):
            description += "\nListen to the voice note below."
        now = timezone.now()
        ticket, _ = tickets.create(request.item, request.user, kind=kind, other=other, description=description,
                                   assigned_to=owner_for(request.item),
                                   due_at=now + (timedelta(hours=4) if urgent else timedelta(days=1)),
                                   urgency=Ticket.Urgency.URGENT if urgent else Ticket.Urgency.NORMAL,
                                   room_id=r.pk if r else None, room_label=r.number if r else "")
        from tickets.views import _store_files
        _store_files(request, ticket, uploads)
        nxt = reverse("care_sent", kwargs={"pk": ticket.pk})
        return JsonResponse({"ok": True, "next": nxt}) if fetch else redirect(nxt)
    return render(request, "care/problem.html", {
        "t": t, "rooms": rooms_, "room_pk": request.GET.get("room", ""),
        "problems": [(k, v[0], t["p_" + k]) for k, v in PROBLEMS.items()],
    })


def sent(request, pk):
    t = text(request)
    ticket = get_object_or_404(Ticket, pk=pk, item=request.item, created_by=request.user)
    files = list(ticket.notes.exclude(file_id=""))
    photos = sum(1 for n in files if n.file_kind == "image")
    voice = any(n.file_kind == "video" for n in files)  # a recorded voice note is audio in a video box
    step = 1 if ticket.status == Ticket.Status.OPEN else 2 if ticket.status == Ticket.Status.PROGRESS else 3
    owner = _name(ticket.assigned_to) if ticket.assigned_to else t["owner"]
    return render(request, "care/sent.html", {
        "t": t, "ticket": ticket, "photos": fmt(t, "n_photos", n=photos) if photos else "", "voice": voice,
        "owner": owner, "sub": fmt(t, "sent_sub", owner=owner), "step": step,
        "what": problem_words(t, ticket),
    })


# ── History, day by day ──

def _day(request):
    from django.utils.dateparse import parse_date
    d = parse_date(request.GET.get("d", "") or "") or today()
    return max(min(d, today()), _oldest())


def _oldest():
    """The first day still kept (cleaning records older than KEEP_DAYS days are deleted)."""
    return today() - timedelta(days=KEEP_DAYS - 1)


def _strip(t, d, make_url) -> list[dict]:
    """The days kept, to tap: the last seven, up to today."""
    days = [today() - timedelta(days=i) for i in range(KEEP_DAYS - 1, -1, -1)]
    return [{"d": x, "num": x.day, "on": x == d, "url": make_url(x),
             "top": t["today"] if x == today() else t["days"][x.weekday()]} for x in days]


def problem_key(ticket) -> str:
    """Which picture the caretaker tapped (the description starts with its words); 'other' for any other ticket."""
    return next((k for k, v in PROBLEMS.items() if ticket.description.startswith(v[3] + " — ")), "other")


def problem_words(t, ticket) -> str:
    key = problem_key(ticket)
    return f"{PROBLEMS[key][0]} {t['p_' + key]}"


def _ticket_row(t, x):
    status, _ = _status(t, x)
    return {"at": timezone.localtime(x.created_at), "k": "p", "room": x.room_label or "—", "icon": "🔧",
            "label": t["l_problem"], "note": f"{problem_words(t, x)} · {status}", "ticket": x}


def history(request):
    t = text(request)
    if (stop := _hotel_only(request, t)):
        return stop
    d = _day(request)
    rows = []
    for c in Cleaning.objects.filter(day=d, by_id=request.user.pk).select_related("room"):
        rows.append(_cleaning_row(t, c))
    for x in Ticket.objects.filter(item=request.item, created_by=request.user, created_at__date=d):
        rows.append(_ticket_row(t, x))
    rows.sort(key=lambda r: r["at"], reverse=True)
    base = reverse("care_history")
    return render(request, "care/history.html", {
        "t": t, "rows": rows, "day": d, "strip": _strip(t, d, lambda x: f"{base}?d={x:%Y-%m-%d}"),
        "title": t["today"] if d == today() else t["yesterday"] if d == today() - timedelta(days=1) else t["days"][d.weekday()],
        "sub": date_str(t, d),
        "prev": f"{base}?d={d - timedelta(days=1):%Y-%m-%d}" if d > _oldest() else "",
        "next": f"{base}?d={d + timedelta(days=1):%Y-%m-%d}" if d < today() else "",
        "count": {k: sum(1 for r in rows if r["k"] == k) for k in ("c", "n", "p", "l")},
    })


def _cleaning_row(t, c) -> dict:
    k = {K.CLEANED: "c", K.DECLINED: "n", K.LATER: "l"}[c.kind]
    label = {K.CLEANED: t["l_cleaned"], K.DECLINED: t["l_declined"], K.LATER: t["l_later"]}[c.kind]
    icon = {K.CLEANED: "✓", K.DECLINED: "✋", K.LATER: "⏳"}[c.kind]
    if c.kind == K.DECLINED:
        note = t[REASONS.get(c.reason, "r_no")]
    else:
        note = t["daily_clean"] if c.stay_id else t["after_out"]
    if c.linen:
        note += " · 🛏 " + t["linen_done"]
    if c.photo_id:
        note += " · 📷"
    return {"at": timezone.localtime(c.at), "k": k, "room": c.room.number, "icon": icon, "label": label, "note": note,
            "cleaning": c}


def set_lang(request):
    to = request.GET.get("to", "")
    nxt = request.GET.get("next", "")
    resp = redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else reverse("care_home"))
    if to in LANGS:
        resp.set_cookie(COOKIE, to, max_age=400 * 24 * 3600, samesite="Lax")
    return resp


# ── The owner's view: housekeeping, day by day, and telling the guest ──

GUEST_REASONS = {"dnd": "the “Do not disturb” sign was on", "no": "you asked us not to clean it just then",
                 "later": "you asked us to come later", "locked": "the room was locked when we came",
                 "noanswer": "nobody answered the door when we knocked"}


def housekeeping(request):
    t = EN
    d = _day(request)
    caretakers = {m.user_id: m.user for m in Membership.objects.filter(item=request.item, role=Membership.Role.CARETAKER)
                  .select_related("user")}
    logs = list(Cleaning.objects.filter(day=d).select_related("room", "stay", "stay__guest"))
    people = {c.by_id: c.by for c in logs if c.by_id}
    people.update({pk: _name(u) for pk, u in caretakers.items()})
    who = request.GET.get("by", "")
    who_id = int(who) if who.isdigit() else None
    rows = []
    mobile = bool(MOBILE.search(request.headers.get("User-Agent", "")))
    for c in logs:
        if who_id and c.by_id != who_id:
            continue
        row = _cleaning_row(t, c)
        row["by"] = c.by or "—"
        stay = c.stay
        if c.day == today() and stay is not None and stay.status == Stay.Status.CHECKED_IN and stay.guest.phone:
            row["tell"] = {
                "id": c.pk, "kind": "cleaned" if c.kind == K.CLEANED else "not", "reason": c.reason or "later",
                "guest": stay.guest.name, "room": c.room.number, "time": time_str(row["at"]),
                "phone": whatsapp.wa_number(stay.guest.phone), "till": f"{stay.check_out:%d %b}" if stay.check_out else "",
                "told": bool(c.guest_told_at),
            }
        rows.append(row)
    tq = Ticket.objects.filter(item=request.item, created_at__date=d, created_by_id__in=list(caretakers))
    if who_id:
        tq = tq.filter(created_by_id=who_id)
    for x in tq.select_related("created_by"):
        row = _ticket_row(t, x)
        row["by"] = _name(x.created_by)
        row["note"] = f"{x.number} {x.title} · {x.get_status_display()}"
        rows.append(row)
    rows.sort(key=lambda r: r["at"], reverse=True)
    base = reverse("housekeeping")
    keep = f"&by={who_id}" if who_id else ""
    states = room_states(t) if d == today() else []
    return render(request, "core/housekeeping.html", {
        "rows": rows, "day": d, "strip": _strip(t, d, lambda x: f"{base}?d={x:%Y-%m-%d}{keep}"),
        "title": "Today" if d == today() else f"{d:%A}", "people": sorted(people.items(), key=lambda p: p[1]),
        "who": who_id, "prev": f"{base}?d={d - timedelta(days=1):%Y-%m-%d}{keep}" if d > _oldest() else "",
        "next": f"{base}?d={d + timedelta(days=1):%Y-%m-%d}{keep}" if d < today() else "",
        "count": {k: sum(1 for r in rows if r["k"] == k) for k in ("c", "n", "p", "l")},
        "leaving": [s for s in states if s["k"] == "out"],
        "skipped": [s for s in states if s["k"] == "skip"],
        "pending": (pending := [s for s in states if s["k"] == "clean"]),
        "pending_out": [s for s in pending if not s["daily"] and not s["empty"]],
        "pending_daily": [s for s in pending if s["daily"]], "pending_empty": [s for s in pending if s["empty"]],
        "mobile": mobile, "can_tell": "work" in request.caps,
        "msg": ({
            "cleaned": whatsapp.with_footer("Hello {guest}, your room {room} was cleaned today at {time}. "
                                            "Need anything else? Just reply here."),
            "not": whatsapp.with_footer("Hello {guest}, we could not clean your room {room} today ({time}) because "
                                        "{reason}. Reply here or call the front desk whenever you’d like it cleaned."),
            "reasons": GUEST_REASONS,
        }),  # filled in on the page (json_script)
        "reason_choices": [(k, Cleaning.Reason(k).label) for k in GUEST_REASONS],
        "url_base": base,
        "linen_due": [s for s in states if _linen_due(s)],
        "advances": advance_totals(_advance_people(request)) if "expenses" in request.caps else None,
    })


@require_POST
def told(request, pk):
    c = get_object_or_404(Cleaning, pk=pk)
    c.guest_told_at = timezone.now()
    c.guest_told_by = _name(request.user)[:60]
    c.save(update_fields=["guest_told_at", "guest_told_by"])
    AuditLog.record("whatsapp", f"Told the guest in {c.room} about cleaning ({c.get_kind_display().lower()})", stay=c.stay)
    return JsonResponse({"ok": True})


def photo(request, pk):
    from .. import files, gdrive
    c = get_object_or_404(Cleaning, pk=pk)
    if not c.photo_id:
        raise Http404
    return files.response(gdrive.fetch(c.photo_id), f"Room {c.room.number} {c.day:%Y-%m-%d}.jpg")


# ── Money given to staff (taken off their salary): noted through the month, settled at salary time ──

def _advance_people(request) -> list[tuple[int, str]]:
    return sorted(((m.user_id, _name(m.user)) for m in Membership.objects.filter(
        item=request.item, role=Membership.Role.CARETAKER).select_related("user")), key=lambda p: p[1].lower())


def advance_totals(staff=()) -> list[dict]:
    """Each person — every caretaker, and anyone else with money not settled yet: all they were given since the last
    settle, combined, and what's left of their salary to pay (when the salary is noted)."""
    people: dict[str, dict] = {}

    def one(name):
        return people.setdefault(name.lower(), {"name": name, "entries": [], "total": 0, "salary": None, "left": None})
    for _, name in staff:
        one(name)
    for a in StaffAdvance.objects.filter(settled_at__isnull=True).order_by("day", "pk"):
        p = one(a.person)
        p["entries"].append(a)
        p["total"] += a.amount
    for sal in StaffSalary.objects.filter(key__in=list(people)):
        p = people[sal.key]
        p["salary"], p["left"] = sal.monthly, sal.monthly - p["total"]
    return sorted(people.values(), key=lambda p: (not p["entries"], p["name"].lower()))


def advances(request):
    from decimal import Decimal, InvalidOperation

    from django.utils.dateparse import parse_date
    staff = _advance_people(request)
    if request.method == "POST":
        action = request.POST.get("action", "")
        who = _name(request.user)[:60]
        if action == "add":
            pid = request.POST.get("person", "")
            person = next((n for pk, n in staff if str(pk) == pid), None) or request.POST.get("other", "").strip()[:60]
            try:
                amount = Decimal(request.POST.get("amount", "").replace(",", "").strip())
            except InvalidOperation:
                amount = Decimal(0)
            day = parse_date(request.POST.get("day", "") or "") or today()
            if not person or amount <= 0:
                messages.error(request, "Pick who you gave it to and enter the amount.")
                return redirect("staff_advances")
            a = StaffAdvance.objects.create(person=person, person_id=int(pid) if pid.isdigit() else None,
                                            amount=amount.quantize(Decimal("0.01")), day=min(day, today()),
                                            reason=request.POST.get("reason", "").strip()[:200], by=who)
            AuditLog.record("expense", f"Money given to {a.person}: ₹{a.amount} on {a.day:%d-%m-%Y}"
                                       f"{' — ' + a.reason if a.reason else ''}")
            messages.success(request, f"Noted: ₹{a.amount:,.0f} given to {a.person}.")
        elif action == "settle":
            name = request.POST.get("name", "")
            open_ = StaffAdvance.objects.filter(settled_at__isnull=True, person__iexact=name)
            total = sum(a.amount for a in open_)
            n = open_.update(settled_at=timezone.now(), settled_by=who)
            if n:
                sal = StaffSalary.objects.filter(key=name.lower()).first()
                pay = f" — salary ₹{sal.monthly:,.0f}, paid ₹{sal.monthly - total:,.0f}" if sal else ""
                AuditLog.record("expense", f"Settled money given to {name}: ₹{total} ({n} entries), taken off the salary{pay}")
                messages.success(request, f"Settled ₹{total:,.0f} for {name}{pay} — their balance is ₹0 now.")
        elif action == "salary":
            name = request.POST.get("name", "").strip()[:60]
            try:
                monthly = Decimal(request.POST.get("salary", "").replace(",", "").strip() or "0")
            except InvalidOperation:
                monthly = Decimal(-1)
            if name and monthly > 0:
                pid = next((pk for pk, n in staff if n.lower() == name.lower()), None)
                StaffSalary.objects.update_or_create(key=name.lower(), defaults={
                    "person": name, "person_id": pid, "monthly": monthly.quantize(Decimal("0.01"))})
                AuditLog.record("expense", f"Monthly salary of {name} noted: ₹{monthly}")
                messages.success(request, f"Salary of {name} saved.")
            elif name and monthly == 0:
                StaffSalary.objects.filter(key=name.lower()).delete()
            else:
                messages.error(request, "Enter the monthly salary.")
        elif action == "delete" and "delete" in request.caps:
            a = StaffAdvance.objects.filter(pk=request.POST.get("pk", ""), settled_at__isnull=True).first()
            if a is not None:
                a.delete()
                AuditLog.record("expense", f"Deleted money given to {a.person}: ₹{a.amount} on {a.day:%d-%m-%Y}")
                messages.success(request, "Entry deleted.")
        return redirect("staff_advances")
    settled: dict[tuple, dict] = {}
    for a in StaffAdvance.objects.filter(settled_at__isnull=False).order_by("-settled_at", "day")[:200]:
        g = settled.setdefault((a.person.lower(), a.settled_at), {"name": a.person, "at": a.settled_at,
                                                                  "by": a.settled_by, "entries": [], "total": 0})
        g["entries"].append(a)
        g["total"] += a.amount
    return render(request, "core/staff_advances.html", {
        "open": (open_ := advance_totals(staff)), "grand": sum(p["total"] for p in open_),
        "settled": list(settled.values())[:20], "staff": staff, "today": today(),
        "can_delete": "delete" in request.caps,
    })
