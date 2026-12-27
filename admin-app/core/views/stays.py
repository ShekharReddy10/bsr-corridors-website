from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator

from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from cluster.current import local
from cluster.models import Item

from ..db import atomic
from .. import gdrive, invoice, checks, payments, services, whatsapp
from ..fields import mask
from ..forms import ExtendForm, GuestForm, PaymentForm, ShortenForm, StayForm, other_guests_formset
from ..models import AuditLog, Guest, MessageTemplate, Payment, PaymentRequest, Room, Stay
from .photos import locked as photos_locked, photo_rows


def stay_list(request):
    stays = Stay.objects.select_related("guest", "room", "room__room_type")
    q = request.GET.get("q", "").strip()
    if q:
        digits = "".join(c for c in q if c.isdigit())
        cond = Q(guest__name__icontains=q) | Q(source_ref__icontains=q) | Q(room__number__iexact=q)
        if len(digits) >= 3:
            # Any way of typing the number: "+91 91829 21165" is found by 9182921165, 91829 21165 or 21165 — the
            # booking guest's number, or guest 2, 3, …'s
            like = services.phone_regex(digits[-10:])
            cond |= Q(guest__phone_key__contains=digits[-10:]) | Q(other_guests__phone__regex=like)
        stays = stays.filter(cond).distinct()
    status = request.GET.get("status", "")
    if status in Stay.Status.values:
        stays = stays.filter(status=status)
    room = request.GET.get("room", "")
    if room.isdigit():
        stays = stays.filter(room_id=int(room))
    source = request.GET.get("source", "")
    from cluster.live_config import source_choices, source_label
    sources = source_choices()  # this property's list, plus any other value its stays have (e.g. taken off the list)
    used = set(Stay.objects.order_by().values_list("source", flat=True).distinct()) - set(dict(sources))
    sources += sorted(((c, source_label(c)) for c in used if c), key=lambda x: x[1].lower())
    if source in dict(sources):
        stays = stays.filter(source=source)
    start, end = parse_date(request.GET.get("start") or ""), parse_date(request.GET.get("end") or "")
    if start:
        stays = stays.filter(Q(check_out__gt=start) | Q(check_out__isnull=True))
    if end:
        stays = stays.filter(check_in__lte=end)

    page = Paginator(stays.order_by("-check_in", "room__number"), 25).get_page(request.GET.get("page"))
    context = {"page": page, "q": q, "book_btn": "work" in getattr(request, "caps", set()), "status": status, "room": room, "source": source, "start": start, "end": end,
               "statuses": Stay.Status.choices, "sources": sources, "rooms": Room.objects.all()}
    template = "partials/stay_rows.html" if request.headers.get("HX-Request") else "core/stay_list.html"
    return render(request, template, context)


def guest_lookup(request):
    """Returning-guest autofill: the guest saved under this phone number (last 10 digits)."""
    phone = request.GET.get("phone", "")
    if sum(c.isdigit() for c in phone) < 10:
        return JsonResponse({"found": False})
    g = Guest.objects.filter(phone_key=Guest.key_for(phone)).first()
    if g:
        last = g.stays.order_by("-check_in").first()
        return JsonResponse({
            "found": True,
            "guest_id": g.pk,
            "name": g.name,
            "address": g.address,
            "nationality": g.nationality,
            "id_type": g.id_type,
            "id_masked": mask(g.id_number),
            "passport_masked": mask(g.passport_number),
            "visa_number": g.visa_number,
            "visa_type": g.visa_type,
            "arrival_in_india": g.arrival_in_india.isoformat() if g.arrival_in_india else "",
            "stays": g.stays.count(),
            "last_stay": f"{last.check_in:%d-%m-%Y}" if last else "",
        })
    return JsonResponse({"found": False})


def free_rooms(request):
    """New / edit stay: the rooms free for the chosen check-in and check-out (shown in green beside "Room")."""
    start, end = parse_date(request.GET.get("check_in") or ""), parse_date(request.GET.get("check_out") or "")
    if not start or (end and end <= start):
        return JsonResponse({"rooms": [], "all": []})
    stay = request.GET.get("stay", "")
    rooms = services.free_rooms(start, end, exclude_ids=[int(stay)] if stay.isdigit() else ())
    free = {r.pk for r in rooms}
    every = sorted(Room.objects.filter(is_active=True).select_related("room_type"), key=_room_order)  # glass look: tiles, booked ones crossed out
    return JsonResponse({"rooms": [{"id": r.pk, "number": r.number} for r in sorted(rooms, key=_room_order)],
                         "all": [{"id": r.pk, "number": r.number, "free": r.pk in free, "ac": r.room_type.is_ac} for r in every]})


def _room_order(room):
    n = room.number
    return (0, int(n), n) if n.isdigit() else (1, 0, n)


def _guest_instance(request, stay: Stay | None):
    """Edit the stay's guest, or a returning guest picked by phone, or a new guest."""
    guest_id = request.POST.get("g-guest_id", "")
    if stay:
        # "Use saved details" on an existing stay: the guest already saved under the number now typed in
        key = Guest.key_for(request.POST.get("g-phone", ""))
        if guest_id.isdigit() and int(guest_id) != stay.guest_id and len(key) == 10:
            return Guest.objects.filter(pk=int(guest_id), phone_key=key).first() or stay.guest
        return stay.guest
    if guest_id.isdigit():
        return Guest.objects.filter(pk=int(guest_id)).first()
    return None


def stay_form(request, pk=None):
    stay = get_object_or_404(Stay.objects.select_related("guest", "room"), pk=pk) if pk else None
    # Checking in (or already in-house): the guest's phone and address are required.
    checking_in = (request.GET.get("checkin") or request.POST.get("checkin")) == "1"
    require_contact = checking_in or (stay is not None and stay.status == Stay.Status.CHECKED_IN)
    clash = None
    if request.method == "POST":
        # Room clash popup: "move" = move the stays in the way to other rooms; "room:<pk>" = use that room instead.
        resolve = request.POST.get("resolve", "")
        data = request.POST
        if resolve.startswith("room:") and resolve[5:].isdigit():
            data = request.POST.copy()
            data["s-room"] = resolve[5:]
        # "split:<room pk>:<date>": this room until <date>, then the other room for the rest of the dates.
        split = None
        parts = resolve.split(":")
        if not stay and len(parts) == 3 and parts[0] == "split" and parts[1].isdigit() and parse_date(parts[2]):
            split = (get_object_or_404(Room, pk=parts[1]), parse_date(parts[2]))
        old_guest = stay.guest if stay else None
        guest = _guest_instance(request, stay)
        gform = GuestForm(data, instance=guest, prefix="g", require_contact=require_contact)
        sform = StayForm(data, instance=stay or Stay(), prefix="s")
        others = other_guests_formset(sform.instance, data)
        # Only rows for guests 2…N count; rows beyond the number of guests are ignored.
        n = request.POST.get("s-num_guests", "1")
        wanted = max(0, int(n) - 1) if n.isdigit() else 0
        others_ok = wanted == 0 or (others.management_form.is_valid() and all(f.is_valid() for f in others.forms[:wanted]))
        if gform.is_valid() and sform.is_valid() and others_ok:
            new_guest, moved = gform.instance.pk is None, []
            try:
                with atomic():
                    guest = gform.save()
                    new = sform.save(commit=False)
                    new.guest = guest
                    if resolve == "move":
                        moved = services.move_blocking(new)
                    if split:
                        end, (split_room, until) = new.check_out, split
                        if not end or not new.check_in < until < end:
                            raise ValueError("Those dates changed — choose again.")
                        before, after = services.split_amount(new, until)
                        before = _money_in(request.POST.get("split_before"), before)
                        after = _money_in(request.POST.get("split_after"), after)
                        new.check_out, new.total_amount = until, before
                    services.save_stay(new, action="update" if stay else "create",
                                       summary=f"{'Updated' if stay else 'Created'} stay: {new.room}, "
                                               f"{new.dates_label}, ₹{new.amount_paid:,.0f} paid")
                    if old_guest and old_guest.pk != guest.pk:
                        services.switch_guest(new, old_guest)
                    _save_other_guests(new, others.forms if others.management_form.is_valid() else [], wanted)
                    if checking_in and new.status == Stay.Status.UPCOMING:
                        services.check_in(new)
                    if split:
                        cont = services.continue_booking(new, split_room, end, after)
                messages.success(request, f"{guest.name} checked in to {new.room}." if checking_in else f"Stay for {guest.name} saved.")
                if split:
                    messages.info(request, f"{new.room} {new.dates_label} (₹{new.total:,.0f}), then {cont.room} "
                                           f"{cont.dates_label} (₹{cont.total:,.0f}) — one invoice. On "
                                           f"{cont.check_in:%d-%m-%Y}, use Check in on the {cont.room} stay.")
                for b, room in moved:
                    messages.info(request, f"{b.guest.name} ({b.dates_label}) moved to {room}.")
                for reason in checks.check_stay(new):
                    messages.warning(request, f"Please double-check: {reason}")
                if checking_in:
                    return redirect(local(f"/stays/{new.pk}/?welcome=1"))
                return redirect("stay_detail", pk=new.pk)
            except (services.StayConflict, ValueError) as exc:
                c = sform.cleaned_data
                clash = services.plan_clash(c["room"], c["check_in"], c.get("check_out"), stay.pk if stay else None,
                                            split=not stay)
                if clash.split_until:
                    clash.split_before, clash.split_after = services.split_amount(
                        Stay(check_in=c["check_in"], check_out=c["check_out"], total_amount=c.get("total_amount") or 0),
                        clash.split_until)
                sform.add_error("room", str(exc))
                if new_guest:  # its save was rolled back
                    gform.instance.pk = None
    else:
        initial = {}
        if not stay:
            room = Room.objects.filter(pk=request.GET.get("room") or 0).select_related("room_type").first()
            check_in = parse_date(request.GET.get("check_in") or "") or services.today()
            check_out = parse_date(request.GET.get("check_out") or "")
            guests = request.GET.get("guests", "")
            initial = {"check_in": check_in, "check_out": check_out if check_out and check_out > check_in
                       else check_in + timedelta(days=1), "num_guests": int(guests) if guests.isdigit() and 0 < int(guests) < 20 else 1}
            if room:
                initial["room"] = room
            # A guest transferred here from another of our hotels (the alert's link): their details filled in
            src = Item.objects.filter(code=request.GET.get("from", "")).first() if request.GET.get("from") else None
            if src is not None:
                initial["notes"] = f"Transferred from {src.name}"
        guest = stay.guest if stay else Guest.objects.filter(pk=request.GET.get("guest") or 0).first()
        if guest is None and not stay and request.GET.get("phone"):
            guest = Guest.objects.filter(phone_key=Guest.key_for(request.GET["phone"])).first()  # been here before
        g_initial = {} if guest else {k: request.GET[k][:120] for k in ("name", "phone") if request.GET.get(k)}
        gform = GuestForm(instance=guest, initial=g_initial, prefix="g", require_contact=require_contact)
        sform = StayForm(instance=stay, initial=initial, prefix="s")
        others = other_guests_formset(stay or Stay())
    # Rates per room (from its type) — the page fills in the total of a new booking: nights × rate (+ extra guests)
    rates = {} if stay else {str(r.pk): {"rate": float(r.room_type.rate), "weekend": float(r.room_type.weekend_rate),
                                         "extra": float(r.room_type.extra_guest_rate), "included": r.room_type.max_guests}
                             for r in Room.objects.filter(is_active=True).select_related("room_type") if r.room_type.rate}
    return render(request, "core/stay_form.html",
                  {"stay": stay, "gform": gform, "sform": sform, "others": others, "checking_in": checking_in,
                   "today": services.today(), "clash": clash, "room_rates": rates})


def upcoming(request):
    """Every future booking, grouped by arrival date."""
    t = services.today()
    stays = (Stay.objects.filter(status=Stay.Status.UPCOMING).select_related("guest", "room", "room__room_type")
             .order_by("check_in", "room__number"))
    return render(request, "core/upcoming.html", {
        "late": [s for s in stays if s.check_in < t],
        "future": [s for s in stays if s.check_in >= t],
        "today": t,
    })


def _save_other_guests(stay: Stay, forms, wanted: int) -> None:
    """Save rows for guests 2…(wanted+1); remove blank rows and any beyond the number of guests."""
    kept, position = [], 2
    for f in forms[:wanted]:
        if f.is_blank:
            continue
        obj = f.save(commit=False)
        obj.stay, obj.position = stay, position
        obj.save()
        kept.append(obj.pk)
        position += 1
    stay.other_guests.exclude(pk__in=kept).delete()


def _payment_message():
    """The thank-you message for a payment: the one named Payment done, else any with {amount}."""
    with_amount = [t for t in MessageTemplate.objects.all() if "{amount}" in t.body]
    return next((t for t in with_amount if t.name.strip().lower() == "payment done"),
                with_amount[0] if with_amount else None)


def _invoice_message():
    """The WhatsApp message sent with the "WhatsApp invoice" button: the one named Invoice, else any with the link."""
    with_link = [t for t in MessageTemplate.objects.all() if "{invoice_link}" in t.body]
    return next((t for t in with_link if t.name.strip().lower() == "invoice"), with_link[0] if with_link else None)


def _self_checkin(request, stay) -> dict:
    """The stay page's self check-in box: the guest's link (to send on WhatsApp or copy) and what they sent."""
    from .. import selfcheckin as sc
    if not sc.is_open(stay):
        return {"sc_open": False, "sc_slots": sc.slots(stay, sent_only=True) if stay.self_checkin_at else [],
                "sc_min_age": sc.MIN_AGE,
                "sc_reopen": stay.self_checkin_verified_at is not None and not stay.is_void
                             and stay.status != Stay.Status.CHECKED_OUT}
    link = sc.url(stay, request.build_absolute_uri(local("/")))
    first = stay.guest.name.split()[0] if stay.guest.name else ""
    text = (f"Hello {first}, welcome to {whatsapp.hotel_name()}! To save time at the desk, please send the ID proof "
            f"(Aadhaar, passport, driving licence or voter ID) of every guest here before you arrive: {link}")
    from urllib.parse import urlencode
    # Through the app's own WhatsApp route, like every other WhatsApp button (same tab, WhatsApp Web on a computer):
    # the saved "Self check-in" message (the one with {checkin_link}, editable under Edit messages), else a plain one
    saved = next((t for t in MessageTemplate.objects.all() if "{checkin_link}" in t.body), None)
    query = urlencode({"t": saved.pk} if saved else {"text": text})
    return {"sc_open": True, "sc_link": link, "sc_slots": sc.slots(stay, sent_only=True), "sc_min_age": sc.MIN_AGE,
            "sc_wa": f"{local(f'/stays/{stay.pk}/whatsapp/')}?{query}" if stay.guest.phone_digits else ""}


def stay_detail(request, pk):
    stay = get_object_or_404(Stay.objects.select_related("guest", "room", "room__room_type", "linked_to"), pk=pk)
    chain = stay.chain()
    context = {
        "stay": stay,
        "chain": chain if len(chain) > 1 else [],
        "chain_total": sum(s.total for s in chain if not s.is_void),  # a cancelled extra room doesn't count
        "chain_paid": sum(s.amount_paid for s in chain if not s.is_void),
        "chain_balance": sum(s.balance for s in chain if not s.is_void),
        "logs": AuditLog.objects.filter(stay__in=chain).order_by("-at")[:50],
        "payment_form": PaymentForm(),
        "payments": list(stay.payments.all()),
        "id_photo_rows": (rows := photo_rows(stay)),
        "has_earlier_photos": any(r["earlier"] for r in rows),
        "photos_locked": photos_locked(stay),
        "has_stay_photos": stay.photo_links.filter(photo__sent=True).exists(),
        **_self_checkin(request, stay),
        "hosts": services.host_names(),
        "collector": request.user.first_name if request.user.first_name in services.host_names() else stay.host,
        "shorten_form": ShortenForm(initial={"new_check_out": services.today()}),
        "today": services.today(),
        "transfer_targets": _transfer_targets(request) if stay.is_active else [],
        "can_pass_on": _money_visible(request),
        "swap_with": list(services.swap_candidates(stay)),
        "pay_ready": payments.configured(),
        "pay_requests": list(stay.payment_requests.all()[:5]),
        "pay_verify": [r for r in stay.payment_requests.all() if r.status == PaymentRequest.Status.CLAIMED],
        "invoice_ok": not stay.is_void,  # any stay: automatic for Walk-in / Direct, by hand for platform bookings
        "invoice_auto": invoice.eligible(stay),
        "invoice_pending": invoice.pending(stay),
        "invoice_msgs": [t.pk for t in MessageTemplate.objects.all() if "{invoice_link}" in t.body or "{invoice_no}" in t.body],
        "invoice_no": invoice.number(stay, invoice.parts(stay, manual=True)),
        "invoice_drive": invoice.drive_link(stay),
        "invoice_at": invoice.generated_at(stay),
        "wa_invoice": _invoice_message(),
        # After check-in: the caretaker's contact as a second message (the WhatsApp message named "Caretaker …").
        "wa_caretaker": next((t for t in MessageTemplate.objects.all() if "caretaker" in t.name.lower()), None),
        "drive_ready": gdrive.is_configured(),
        "wa_templates": MessageTemplate.objects.all(),
        "extended": whatsapp.extension(stay) is not None,  # the “Stay extended” button shows once it was extended
        "last_payment": stay.payments.order_by("-date", "-pk").first(),
        "just_paid": int(request.GET["paid"]) if request.GET.get("paid", "").isdigit() else None,
        "just_checked_in": request.GET.get("welcome") == "1" and stay.status == Stay.Status.CHECKED_IN,
        "just_checked_out": request.GET.get("departed") == "1" and stay.status == Stay.Status.CHECKED_OUT,
        "wa_shifted": whatsapp.shift_message() if request.GET.get("shifted") == "1" and whatsapp.shift(stay) else None,
        # "Room shifted" is sent from the stay in the room the guest moved to
        "charges": services.CHARGES,
        "night_rate": (stay.total / stay.nights).quantize(Decimal("1")) if stay.check_out and stay.nights else None,
        "next_room": services.next_part(stay) if stay.status == Stay.Status.CHECKED_IN else None,
        "now_part": next((p for p in reversed(stay.chain()) if not p.is_void
                          and p.room.number == (whatsapp.shift(stay) or {}).get("to")), stay),
    }
    context["checkout_confirm"] = _checkout_confirm(stay, context["next_room"])
    context["usual_check_out"] = services.usual_check_out()
    if stay.status == Stay.Status.CHECKED_OUT:
        context["booked_check_out"] = booked = services.booked_check_out(stay)
        if booked and stay.check_out and booked > stay.check_out and not stay.no_show:
            booked_nights = (booked - stay.check_in).days
            stayed = max(1, (stay.check_out - stay.check_in).days)
            fair = (stay.total * stayed / booked_nights).quantize(Decimal("1"))
            if fair < stay.total:
                context["left_early"] = {"booked": booked_nights, "stayed": stayed, "fair": fair}
    return render(request, "core/stay_detail.html", context)


def _checkout_confirm(stay, next_room) -> str:
    """The question asked before Check out: early / late check-out, and money still due for the whole stay."""
    from cluster import money
    if stay.status != Stay.Status.CHECKED_IN or next_room:
        return ""
    t, parts = services.today(), []
    if stay.check_out and stay.check_in < t < stay.check_out:
        parts.append(f"Guest is booked until {stay.check_out:%d-%m-%Y}. Check out today (early checkout)?")
    elif stay.check_out and t > stay.check_out:
        parts.append(f"Guest was booked only until {stay.check_out:%d-%m-%Y}. If they stayed the extra nights, tap "
                     f"Cancel and use Extend first so those nights are charged.")
    due = whatsapp.due(stay)
    if due > 0:
        amount = f"₹{due:,.0f}" if money.visible() else "Money"
        parts.append(f"{amount} is still due for this stay. Tap Cancel to record the payment or send a UPI link first.")
    if parts:
        parts.append("Check out anyway?" if due > 0 or len(parts) > 1 else "")
    return " ".join(p for p in parts if p)


@require_POST
def stay_action(request, pk, action):
    stay = get_object_or_404(Stay.objects.select_related("guest", "room"), pk=pk)
    try:
        if action == "check-in":
            if not stay.guest.has_contact_details:
                messages.info(request, f"Add {stay.guest.name}’s phone and address to check in.")
                return redirect(local(f"/stays/{stay.pk}/edit/?checkin=1"))
            services.check_in(stay)
            prev = getattr(stay, "_moved_from", None)
            if prev:  # moving on from the room before (shift / split): no welcome message again
                messages.success(request, f"{stay.guest.name} moved from {prev.room} to {stay.room}. "
                                          f"{prev.room} is checked out.")
                return redirect("stay_detail", pk=stay.pk)
            messages.success(request, f"{stay.guest.name} checked in to {stay.room}.")
            return redirect(local(f"/stays/{stay.pk}/?welcome=1"))
        elif action == "add-rent":
            services.add_month_rent(stay)
            messages.success(request, f"Added a month’s rent ₹{stay.monthly_rent:,.0f}. Total is now ₹{stay.total:,.0f}.")
        elif action == "check-out":
            services.check_out(stay)
            fetch = request.headers.get("X-Requested-With") == "fetch"  # page script: WhatsApp after the invoice
            cont = getattr(stay, "_moved_to", None)
            if cont:  # the stay goes on in another room from today: not a departure
                messages.success(request, f"{stay.guest.name} checked out of {stay.room} and checked in to "
                                          f"{cont.room} (the next room of this stay).")
                if fetch:
                    return JsonResponse({"ok": True, "wa": "", "next": local(f"/stays/{cont.pk}/")})
                return redirect("stay_detail", pk=cont.pk)
            messages.success(request, f"{stay.guest.name} checked out of {stay.room}.")
            made = invoice.on_check_out(request, stay)  # made (or updated) before WhatsApp opens, so its link is ready
            if fetch:
                wa = (local(f"/stays/{stay.pk}/whatsapp/?t=checkout")
                      if stay.guest.phone and MessageTemplate.objects.filter(on_check_out=True).exists() else "")
                from django.utils import timezone
                return JsonResponse({
                    "ok": True, "wa": wa, "next": local(f"/stays/{stay.pk}/?departed=1"), "room": stay.room.number,
                    "at": timezone.localtime().strftime("%I:%M %p").lstrip("0"),
                    "invoice": {"no": invoice.number(stay), "url": local(f"/stays/{stay.pk}/invoice/"), "saved": made}
                    if made else None,
                })
            return redirect(local(f"/stays/{stay.pk}/?departed=1"))
        elif action == "cancel":
            services.cancel(stay)
            invoice.remove_from_drive(stay)
            messages.success(request, "Stay cancelled. The room is free again.")
            if stay.amount_paid:
                messages.info(request, f"₹{stay.amount_paid:,.0f} was paid on this booking — it is treated as refunded "
                                       f"and no longer counts in revenue.")
        elif action == "undo-check-out":
            services.undo_check_out(stay, parse_date(request.POST.get("check_out") or ""))
            messages.success(request, f"Check-out undone. {stay.guest.name} is checked in to {stay.room} again.")
        elif action == "late-checkout":
            from django.utils.dateparse import parse_time
            was = stay.late_check_out
            stay.late_check_out = parse_time(request.POST.get("time", "") or "") if request.POST.get("time") else None
            if stay.late_check_out != was:
                Stay.objects.filter(pk=stay.pk).update(late_check_out=stay.late_check_out)
                if stay.late_check_out:
                    text = f"Late check-out until {services.clock(stay.late_check_out)}"
                else:
                    text = f"Back to the usual check-out time ({services.clock(services.usual_check_out())})"
                AuditLog.record("stay", f"{stay.room}: {text}", stay=stay)
                messages.success(request, f"{text} for {stay.guest.name}. The caretaker sees it too.")
        elif action == "no-cleaning":
            from django.utils import timezone as _tz
            on = request.POST.get("on") == "1"
            if on != stay.no_cleaning:
                by = (request.user.get_full_name() or request.user.get_username())[:60]
                Stay.objects.filter(pk=stay.pk).update(no_cleaning=on, no_cleaning_since=_tz.now() if on else None,
                                                       no_cleaning_by=by if on else "")
                text = ("No cleaning until further notice — the guest asked" if on else "Daily cleaning again")
                AuditLog.record("stay", f"{stay.room}: {text}", stay=stay)
                messages.success(request, f"{stay.room}: {text}. The caretaker’s list shows it now.")
        elif action in ("sc-verify", "sc-reopen"):
            from django.utils import timezone as _tz
            by = (request.user.get_full_name() or request.user.get_username())[:60]
            if action == "sc-verify":
                Stay.objects.filter(pk=stay.pk).update(self_checkin_verified_at=_tz.now(), self_checkin_verified_by=by)
                AuditLog.record("stay", "Self check-in IDs verified — the guest’s link is closed", stay=stay)
                messages.success(request, "IDs verified. The guest’s self check-in link is closed — they can’t change "
                                          "anything there now.")
            else:
                Stay.objects.filter(pk=stay.pk).update(self_checkin_verified_at=None, self_checkin_verified_by="")
                AuditLog.record("stay", "Self check-in link opened again for the guest", stay=stay)
                messages.success(request, "The guest’s self check-in link is open again.")
            return redirect(local(f"/stays/{stay.pk}/#id-photos"))
        elif action == "undo-check-in":
            services.undo_check_in(stay)
            messages.success(request, "Check-in undone. The stay is upcoming again.")
        elif action == "transfer":
            _transfer(request, stay)
        elif action == "undo-cancel":
            was = "Transferred" if stay.status == Stay.Status.TRANSFERRED else "Cancelled"
            if stay.transfer_item:  # to one of our hotels: what it was owed for this guest goes too (unless settled)
                from cluster.models import Due
                Due.objects.filter(stay_item=request.item, stay_id=stay.pk, kind=Due.Kind.TRANSFER,
                                   settled_at__isnull=True).delete()
            stay.status = Stay.Status.UPCOMING
            stay.transferred_to = stay.transfer_reason = stay.transfer_item = ""
            services.save_stay(stay, action="restore", summary=f"{was} stay restored")
            messages.success(request, "Stay restored.")
        elif action == "form-c":
            stay.form_c_filed = not stay.form_c_filed
            services.save_stay(stay, action="form_c", summary=f"Form C marked {'filed' if stay.form_c_filed else 'not filed'}")
        elif action == "payment":
            data = request.POST.copy()
            if (pr := data.get("pay_request")) and not data.get("amount"):  # confirming a UPI link: its own amount
                link = stay.payment_requests.filter(pk=pr).first()
                if link is not None:
                    data["amount"] = f"{link.amount:.0f}"
            form = PaymentForm(data)
            if not form.is_valid():
                messages.error(request, "Enter a valid payment amount.")
                if request.headers.get("X-Requested-With") == "fetch":
                    return JsonResponse({"ok": False, "wa": ""})
            else:
                c = form.cleaned_data
                from datetime import timedelta as _td
                from django.utils import timezone as _tz
                same = stay.payments.filter(amount=c["amount"], mode=c["mode"] or "",
                                            created_at__gte=_tz.now() - _td(seconds=90)).exists()
                if same and not request.POST.get("again"):  # a second tap (slow network): not recorded twice
                    messages.warning(request, f"₹{c['amount']:,.0f} was just recorded a moment ago — not added again. "
                                              f"If the guest really paid twice, record it once more after a minute.")
                    if request.headers.get("X-Requested-With") == "fetch":
                        return JsonResponse({"ok": True, "wa": ""})
                    return redirect(local(f"/stays/{stay.pk}/#payment"))
                services.add_payment(stay, c["amount"], c["mode"], c["collected_by"], c["date"], c["note"])
                messages.success(request, f"Payment of ₹{c['amount']:,.0f} recorded.")
                req = stay.payment_requests.filter(pk=request.POST.get("pay_request") or 0).first()
                if req:  # the guest's "I have paid", now checked in the UPI app
                    payments.mark_paid(req)
                if request.headers.get("X-Requested-With") == "fetch":  # stay page: WhatsApp opens with the thanks
                    t = _payment_message()
                    wa = (local(f"/stays/{stay.pk}/whatsapp/?t={t.pk}&amount={c['amount']:.0f}")
                          if t and stay.guest.phone and stay.paid_to_us else "")
                    return JsonResponse({"ok": True, "wa": wa})
                if not request.POST.get("next"):
                    return redirect(local(f"/stays/{stay.pk}/?paid={c['amount']:.0f}#payment"))
        elif action == "pay-not-received":
            req = get_object_or_404(PaymentRequest, pk=request.POST.get("pay_request") or 0, stay=stay)
            payments.not_received(req)
            messages.info(request, "Marked as not received — the guest’s payment link works again.")
        elif action == "swap":
            other = get_object_or_404(Stay.objects.select_related("guest", "room"), pk=request.POST.get("other") or 0)
            services.swap_rooms(stay, other)
            messages.success(request, f"Rooms swapped: {stay.guest.name} is now in {stay.room}, "
                                      f"{other.guest.name} in {other.room}.")
        elif action == "make-invoice":
            if stay.is_void:
                messages.error(request, "A cancelled or transferred stay has no invoice.")
            else:
                again = bool(invoice.generated_at(stay))
                result = invoice.generate(stay, manual=True)  # platform bookings: the whole stay, by hand
                no = invoice.number(stay)
                AuditLog.record("invoice", f"Invoice {no} {'updated' if again else 'generated'}", stay)
                done = "updated" if again else "generated"
                if result == "saved":
                    messages.success(request, f"Invoice {no} {done} and saved in Google Drive"
                                              f"{' (same file)' if again else ''}.")
                elif result == "no-drive":
                    messages.success(request, f"Invoice {no} {done}. (Google Drive isn’t connected, so it isn’t "
                                              f"saved there.)")
                else:
                    messages.warning(request, f"Invoice {no} {done}, but couldn’t be saved to Google Drive — "
                                              f"please try Update invoice again.")
        elif action == "no-show":
            keep = _money_in(request.POST.get("keep"), stay.amount_paid or Decimal(0))
            services.mark_no_show(stay, keep, by=request.user.get_full_name() or request.user.get_username())
            messages.success(request, f"Marked as no-show. {stay.room} is free again.")
        elif action == "charge":
            amount = _money_in(request.POST.get("amount"), Decimal(0))
            services.add_charge(stay, request.POST.get("kind", ""), amount, request.POST.get("note", ""))
            messages.success(request, f"{services.CHARGES.get(request.POST.get('kind'), 'Charge')} of ₹{amount:,.0f} "
                                      f"{'taken off' if request.POST.get('kind') == 'discount' else 'added'}.")
        elif action == "charge-stayed":
            total = services.charge_nights_stayed(stay)
            messages.success(request, f"Total is now ₹{total:,.0f} for the nights stayed."
                             + (" Use Refund if money is to be given back." if stay.balance < 0 else ""))
        elif action == "refund":
            amount = _money_in(request.POST.get("amount"), Decimal(0))
            services.refund(stay, amount, request.POST.get("mode", ""), request.POST.get("reason", ""),
                            by=request.user.get_full_name() or request.user.get_username())
            messages.success(request, f"Refund of ₹{amount:,.0f} recorded.")
        elif action == "shorten":
            form = ShortenForm(request.POST)
            if form.is_valid():
                services.shorten(stay, form.cleaned_data["new_check_out"])
                messages.success(request, "Stay shortened.")
            else:
                messages.error(request, "Pick a valid date.")
        elif action == "delete":
            label = str(stay)
            AuditLog.record("delete", f"Deleted stay: {label}")
            stay.delete()
            messages.success(request, "Stay deleted.")
            return redirect("stay_list")
        else:
            raise Http404
    except (services.StayConflict, ValueError) as exc:
        messages.error(request, str(exc))
        if action == "check-out" and request.headers.get("X-Requested-With") == "fetch":
            return JsonResponse({"ok": False, "wa": "", "next": local(f"/stays/{stay.pk}/")})
    nxt = request.POST.get("next", "")  # e.g. "Add month's rent" tapped on the Today page
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect("stay_detail", pk=stay.pk)


@require_POST
def reveal_id(request, pk):
    """Show a guest's full ID number (logged)."""
    stay = get_object_or_404(Stay.objects.select_related("guest"), pk=pk)
    field = request.POST.get("field", "id_number")
    if field.startswith("other:"):
        other = get_object_or_404(stay.other_guests, pk=field.split(":", 1)[1])
        AuditLog.record("reveal_id", f"Viewed full ID number of guest {other.position} ({other.name or 'no name'})", stay)
        return HttpResponse(f'<span class="id-full">{escape(other.id_number)}</span>')
    if field not in {"id_number", "passport_number"}:
        raise Http404
    AuditLog.record("reveal_id", f"Viewed full {field.replace('_', ' ')} of {stay.guest.name}", stay)
    return HttpResponse(f'<span class="id-full">{escape(getattr(stay.guest, field))}</span>')


def _transfer_targets(request) -> list:
    from cluster import dues
    return dues.transfer_targets(request.item) if getattr(request, "item", None) is not None else []


def _money_visible(request) -> bool:
    from cluster import money
    return "money" in getattr(request, "caps", set()) and money.unlocked(request)


def _transfer(request, stay: Stay) -> None:
    """Transfer the guest: to one of our other hotels (chosen from the list — same type only) or to a hotel outside the
    group. To one of ours: what the guest paid here is owed to that hotel (Transfers & dues), and the owners and
    managers of both hotels get an alert; the other hotel's opens a new booking filled in for the guest."""
    from urllib.parse import urlencode
    from cluster import dues, money
    from cluster.models import Due
    from tickets.services import tell_owners_and_managers
    from ..middleware import user_name
    here, code = request.item, request.POST.get("to", "other")
    target = None
    if code != "other":
        target = next((i for i in dues.transfer_targets(here) if i.code == code), None)
        if target is None:
            raise ValueError("Choose one of our hotels from the list.")
    room, guest, paid = stay.room, stay.guest, stay.amount_paid
    whole = not (stay.status == Stay.Status.CHECKED_IN and stay.check_in < services.today())  # no nights stayed here
    dates = stay.dates_label
    check_in, check_out, guests = max(stay.check_in, services.today()), stay.check_out, stay.num_guests
    services.transfer_out(stay, request.POST.get("hotel", ""), request.POST.get("reason", ""), item=target)
    invoice.remove_from_drive(stay)
    messages.success(request, f"{guest.name} transferred to {stay.transferred_to}. {room} is free again.")
    if target is None:
        return
    who = user_name(request.user)
    # Money: typed in by someone who can see it; otherwise what the guest paid here (nothing if nights were stayed —
    # then it's added on Transfers & dues by hand)
    if "money" in request.caps and money.unlocked(request) and "pass_on" in request.POST:
        owed = _money_in(request.POST.get("pass_on"), 0)
    else:
        owed = paid if whole else 0
    if owed > 0:
        dues.add(debtor=here, creditor=target, amount=owed, kind=Due.Kind.TRANSFER,
                 reason=f"Guest transfer: {guest.name} ({dates})", at=here, by=who, stay_item=here, stay_id=stay.pk)
        AuditLog.record("dues", f"{here} owes {target} ₹{owed:,.0f} — guest transfer", stay=stay)
        messages.info(request, f"₹{owed:,.0f} the guest paid here is noted as owed to {target.name} (Transfers & dues).")
    why = f" · {stay.transfer_reason}" if stay.transfer_reason else ""
    text = f"↪ {guest.name} transferred from {here.name} to {target.name} · {dates}{why}"
    tell_owners_and_managers(here, request.user, text, f"{here.prefix}stays/{stay.pk}/")
    book = urlencode({k: v for k, v in {
        "name": guest.name[:40], "phone": guest.phone, "check_in": f"{check_in:%Y-%m-%d}",
        "check_out": f"{check_out:%Y-%m-%d}" if check_out else "", "guests": guests, "from": here.code}.items() if v})
    tell_owners_and_managers(target, request.user, text + " — tap to book them", f"{target.prefix}stays/new/?{book}")


def _money_in(value, default):
    """An amount typed on the page (₹, whole rupees), or the default when it was left empty / hidden."""
    from decimal import Decimal, InvalidOperation
    try:
        v = Decimal(str(value).replace(",", "").strip())
        return v if v >= 0 else default
    except (InvalidOperation, ValueError):
        return default


def shift_room(request, pk):
    """Shift the guest to another room from a date: the nights before stay in the old room, the rest in the new one —
    two linked stays, both on the invoice with their dates and prices."""
    from cluster import money
    stay = get_object_or_404(Stay.objects.select_related("guest", "room", "room__room_type"), pk=pk)
    if not stay.is_active:
        messages.error(request, "Only an upcoming or checked-in stay can shift room.")
        return redirect("stay_detail", pk=pk)
    t = services.today()
    earliest = max(stay.check_in, t) if stay.status == Stay.Status.CHECKED_IN else stay.check_in
    data = request.POST if request.method == "POST" else request.GET
    co = stay.check_out
    # "Stays until": a later date also extends the stay in the new room (e.g. leaving today but staying on elsewhere)
    until = parse_date(data.get("until") or "") or (co + timedelta(days=1) if co and earliest >= co else co)
    if co and (until is None or until < co):
        until = co
    at = parse_date(data.get("at") or "") or earliest
    last_at = co if co and until > co else (co - timedelta(days=1) if co else None)
    if at < earliest or (last_at and at > last_at):
        at = min(earliest, last_at) if last_at else earliest
    extra_nights = (until - co).days if co else 0
    rate = (stay.total / stay.nights).quantize(Decimal("1")) if co and stay.nights else Decimal(0)
    rooms = list(services.free_rooms(at, until, exclude_room=stay.room, exclude_ids=[stay.pk]))
    before, after = services.split_amount(stay, at)
    extra = rate * extra_nights
    if request.method == "POST":
        room = next((r for r in rooms if str(r.pk) == request.POST.get("room")), None)
        if room is None:
            messages.error(request, "Choose a room that is free for those dates.")
        else:
            if money.visible():
                before = _money_in(request.POST.get("amount_before"), before)
                after = _money_in(request.POST.get("amount_after"), after)
                extra = _money_in(request.POST.get("extra"), extra)
            try:
                old_room, due_before = stay.room.number, whatsapp.due(stay)
                now = services.shift_room(stay, room, at, before, after, until, extra)
                whatsapp.record_shift(now, old_room, at)
                if extra_nights:
                    whatsapp.record_extension(now, co, until, extra, due_before)
                messages.success(request, f"{stay.guest.name} shifts to {room} from {at:%d-%m-%Y}"
                                          + (f" and stays until {until:%d-%m-%Y} (+{extra_nights} night"
                                             f"{'s' if extra_nights != 1 else ''})" if extra_nights else "")
                                          + ". The invoice shows both rooms.")
                return redirect(local(f"/stays/{now.pk}/?shifted=1"))
            except (services.StayConflict, ValueError) as exc:
                messages.error(request, str(exc))
    return render(request, "core/stay_rooms.html", {
        "stay": stay, "mode": "shift", "rooms": rooms, "at": at, "earliest": earliest, "until": until,
        "last_at": last_at, "before": before, "after": after, "extra": extra, "extra_nights": extra_nights,
        "nights_before": max(0, (at - stay.check_in).days),
        "nights_after": (until - at).days if until else None,
    })


def add_room(request, pk):
    """Another room for the same guest, for some or all of their nights: linked, on the same invoice."""
    from cluster import money
    stay = get_object_or_404(Stay.objects.select_related("guest", "room", "room__room_type"), pk=pk)
    if not stay.is_active:
        messages.error(request, "Rooms can be added only to an upcoming or checked-in stay.")
        return redirect("stay_detail", pk=pk)
    t = services.today()
    data = request.POST if request.method == "POST" else request.GET
    start = parse_date(data.get("start") or "") or max(stay.check_in, t)
    end = parse_date(data.get("end") or "") or stay.check_out
    if end and end <= start:
        end = start + timedelta(days=1)
    rooms = list(services.free_rooms(start, end, exclude_room=stay.room))
    nights = (end - start).days if end else None
    if request.method == "POST":
        picked = set(request.POST.getlist("room"))  # a group: several rooms at once, each with the same price
        chosen = [r for r in rooms if str(r.pk) in picked]
        if not chosen:
            messages.error(request, "Choose a room that is free for those dates.")
        else:
            amount = _money_in(request.POST.get("amount"), Decimal(0)) if money.visible() else Decimal(0)
            guests = int(request.POST.get("num_guests") or 1) if (request.POST.get("num_guests") or "1").isdigit() else 1
            try:
                with atomic():
                    for room in chosen:
                        services.add_room(stay, room, start, end, amount, guests)
                names = ", ".join(str(r) for r in chosen)
                messages.success(request, f"{names} added for {stay.guest.name} ({start:%d-%m-%Y} → "
                                          f"{end:%d-%m-%Y}). All on the same invoice." if end else f"{names} added.")
                return redirect("stay_detail", pk=pk)
            except (services.StayConflict, ValueError) as exc:
                messages.error(request, str(exc))
    return render(request, "core/stay_rooms.html", {
        "stay": stay, "mode": "add", "rooms": rooms, "start": start, "end": end, "nights": nights,
    })


def extend(request, pk):
    stay = get_object_or_404(Stay.objects.select_related("guest", "room", "room__room_type"), pk=pk)
    if not stay.is_active:
        messages.error(request, "Only upcoming or checked-in stays can be extended.")
        return redirect("stay_detail", pk=pk)
    if stay.is_open_ended:
        messages.info(request, "This is a monthly stay with no check-out yet — use “Add month’s rent”, or set a leaving date.")
        return redirect("stay_detail", pk=pk)

    plan = None
    fetch = request.headers.get("X-Requested-With") == "fetch"  # page script: opens the "Stay extended" message
    if request.method == "POST":
        form = ExtendForm(request.POST, stay=stay)
        old_co, before = stay.check_out, whatsapp.due(stay)
        if not form.is_valid() and fetch:
            return JsonResponse({"ok": False})  # the script sends the form again normally, to show what's wrong
        if form.is_valid():
            new_co = form.cleaned_data["new_check_out"]
            money = (form.cleaned_data["amount"], form.cleaned_data["paid_now"] or 0, form.cleaned_data["payment_mode"],
                     form.cleaned_data.get("via", "direct") == "direct")
            choice = request.POST.get("choice", "")
            try:
                if choice in {"split", "move"}:
                    room = get_object_or_404(Room, pk=request.POST.get("room"))
                    old_room = stay.room.number
                    if choice == "split":
                        cont = services.extend_split(stay, new_co, room, *money)
                        messages.success(request, f"Extended: {stay.guest.name} moves to {room} on {cont.check_in:%d-%m-%Y}.")
                    else:
                        move_start = min(max(stay.check_in, services.today()), stay.check_out)
                        cont = services.extend_move(stay, new_co, room, move_start, *money)
                    whatsapp.record_shift(cont, old_room, cont.check_in)  # for the "Room shifted" message too
                    if choice != "split":
                        messages.success(request, f"Extended: {stay.guest.name} moved to {room}, until {new_co:%d-%m-%Y}.")
                    return _extended(request, stay, old_co, new_co, money[0], before, stay.root.pk, fetch, shifted=True)
                plan = services.plan_extension(stay, new_co)
                if plan.can_extend_in_place:
                    nights = f"+{plan.extra_nights} night{'s' if plan.extra_nights != 1 else ''}"
                    if plan.free:
                        services.extend_in_place(stay, new_co, *money)
                        messages.success(request, f"Extended in {stay.room} until {new_co:%d-%m-%Y} ({nights}).")
                    else:
                        moved = [f"{b.guest.name}’s booking moved from {b.room} to {r}" for b, r in plan.moves]
                        services.extend_with_moves(stay, new_co, plan.moves, *money)
                        messages.success(request, f"Extended in {stay.room} until {new_co:%d-%m-%Y} ({nights}). "
                                                  + "; ".join(moved) + ".")
                    return _extended(request, stay, old_co, new_co, money[0], before, stay.pk, fetch)
                if fetch:
                    return JsonResponse({"ok": False})  # choices to make (other room): shown by the normal page
            except (services.StayConflict, ValueError) as exc:
                if fetch:
                    return JsonResponse({"ok": False})
                messages.error(request, f"{exc} Please choose again.")
                plan = services.plan_extension(stay, new_co)
    else:
        form = ExtendForm(stay=stay)
    quick = [(n, stay.check_out + timedelta(days=n)) for n in (1, 2, 7)]
    return render(request, "core/extend.html", {"stay": stay, "form": form, "plan": plan, "quick": quick})


@require_POST
def _extended(request, stay, old_co, new_co, amount, before, show_pk, fetch, shifted=False):
    """After an extension: remember it for the “Stay extended” message, and open that message (page script)."""
    stay.refresh_from_db()
    whatsapp.record_extension(stay, old_co, new_co, amount, before)
    template = whatsapp.extension_message()
    last = [s for s in stay.chain() if not s.is_void][-1]  # after a room move, the room the guest is in now
    wa = local(f"/stays/{last.pk}/whatsapp/?t={template.pk}") if template and stay.guest.phone else ""
    nxt = local(f"/stays/{show_pk}/" + ("?shifted=1" if shifted else ""))  # moved: offer "Room shifted" too
    if fetch:
        return JsonResponse({"ok": True, "next": nxt, "wa": wa})
    if wa:
        messages.info(request, "Tap “Stay extended” under WhatsApp to send the guest the new dates and amount.")
    return redirect(nxt)


def payment_delete(request, pk, payment_pk):
    payment = get_object_or_404(Payment.objects.select_related("stay"), pk=payment_pk, stay_id=pk)
    services.delete_payment(payment)
    messages.success(request, f"Payment of ₹{payment.amount:,.0f} from {payment.date:%d-%m-%Y} deleted.")
    return redirect("stay_detail", pk=pk)
