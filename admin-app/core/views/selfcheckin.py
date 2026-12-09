"""Self check-in page (public, no login — the signed link sent to the guest): every guest's ID proof (ID type and a photo or document).
See core/selfcheckin.py."""

from django.contrib import messages
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from cluster.current import local

from .. import drivequeue, files, idcheck
from .. import selfcheckin as sc
from ..db import atomic
from ..models import AuditLog, IdPhoto, Stay, StayGuest, StayIdPhoto
from .photos import _fingerprint, _link, photo_name, save_id


CLOSED_VERIFIED = ("Your IDs have been verified by the hotel ✓ — they can’t be changed here any more. "
                   "If anything needs changing, please contact the reception.")


def _stay(token) -> Stay:
    stay = sc.stay_for_token(token)
    if stay is None or stay.is_void:
        raise Http404
    return stay


def _drop(stay: Stay, p: IdPhoto) -> None:
    """Take a file off this stay: deleted for good (Drive too) if it was sent for this stay and no other stay uses
    it; otherwise (an earlier stay's file) only unticked here."""
    if sc.guest_may_delete(stay, p) and not p.links.exclude(stay=stay).exists():
        drivequeue.delete(p)
    else:
        StayIdPhoto.objects.filter(stay=stay, photo=p).delete()


def page(request, token):
    stay = _stay(token)
    if request.method == "POST":
        if not sc.is_open(stay):
            messages.error(request, CLOSED_VERIFIED if stay.self_checkin_verified_at
                           else "This stay is complete — the IDs can’t be changed any more.")
        else:
            action = request.POST.get("action", "")
            handler = {"save": _save, "use": _use, "delete": _delete, "send": _send}.get(action)
            if handler:
                handler(request, stay)
        return redirect(request.path + ("?sent=1" if getattr(request, "sc_sent", False) else ""))
    all_slots = sc.slots(stay)
    unclaimed = sc.unclaimed_earlier(stay, all_slots)
    for s in all_slots:  # an ID on record: "please verify" first, uploading a new one only if it isn't theirs
        s.on_record = bool(s.earlier or (not s.named and unclaimed))
    return render(request, "core/selfcheckin.html", {
        "stay": stay, "token": token, "slots": all_slots, "unclaimed": unclaimed,
        "done": sum(s.done for s in all_slots), "all_done": all(s.done for s in all_slots),
        "open": sc.is_open(stay), "verified": stay.self_checkin_verified_at is not None, "id_types": sc.ID_TYPES, "min_age": sc.MIN_AGE, "max_files": sc.MAX_FILES_EACH,
        "first_name": stay.guest.name.split()[0] if stay.guest.name else "",
        "today": timezone.localdate(),
        "just_sent": request.GET.get("sent") == "1" and stay.self_checkin_at is not None,
        "unsent": IdPhoto.objects.filter(stay=stay, sent=False).exists(),
    })


def _slot(request, stay):
    try:
        n = int(request.POST.get("n", ""))
    except ValueError:
        return None, []
    all_slots = sc.slots(stay)
    return next((s for s in all_slots if s.n == n), None), all_slots


def _details(request, stay, slot, all_slots) -> bool:
    """Only the ID type is asked — name, date of birth and address are on the ID itself (the desk reads them there).
    A name comes only with "Yes — Sita" (guest 2 is a companion on record). False (and told why) if wrong."""
    name = slot.person
    typed = " ".join(request.POST.get("name", "").split())[:120] if slot.n > 1 else ""
    if typed:
        if any(s.person.lower() == typed.lower() for s in all_slots if s.n != slot.n):
            messages.error(request, f"{typed} is already on this booking.")
            return False
        name = typed
    id_type = request.POST.get("id_type", slot.id_type)
    if id_type not in {v for v, _ in sc.ID_TYPES}:
        id_type = slot.id_type if slot.id_type in {v for v, _ in sc.ID_TYPES} else sc.ID_TYPES[0][0]
    if slot.n == 1:
        g = stay.guest
        g.id_type = id_type
        g.save(update_fields=["id_type", "updated_at"])
    else:
        o = slot.other or StayGuest(stay=stay, position=slot.n)
        old = slot.person
        if typed:
            o.name = typed
        o.id_type = id_type
        if slot.dob and not o.dob:
            o.dob = slot.dob
        o.save()
        slot.other = o
        if old != name:  # this stay's files sent under "Guest 2" (or the old name) follow the name
            IdPhoto.objects.filter(guest=stay.guest, stay=stay, person=old).update(person=name)
            slot.person = name
    return True


def _save(request, stay):
    slot, all_slots = _slot(request, stay)
    if slot is None:
        return
    uploads = request.FILES.getlist("files")
    checks = idcheck.checks_from(request.POST.get("checks", ""))
    if len(uploads) > sc.MAX_FILES_EACH:
        messages.error(request, f"Up to {sc.MAX_FILES_EACH} files for each guest (front and back of the ID).")
        return
    try:
        files.check_batch(uploads)
    except files.BadFile as exc:
        messages.error(request, str(exc))
        return
    if not uploads and not slot.files:
        messages.error(request, f"{slot.person}: please add a photo or document of the ID.")
        return
    with atomic():
        if not _details(request, stay, slot, all_slots):
            return
    if uploads:  # a re-upload replaces what this person sent before for this stay
        for p in slot.files:
            _drop(stay, p)
        saved, results = 0, []
        for i, upload in enumerate(uploads):
            sha = _fingerprint(upload)
            if same := stay.guest.id_photos.filter(Q(sent=True) | Q(stay=stay), sha256=sha).first():
                _link(stay, same)
                if same.person != slot.person and same.stay_id == stay.pk:
                    IdPhoto.objects.filter(pk=same.pk).update(person=slot.person)
                saved += 1
                continue
            r = idcheck.evaluate(checks[i] if i < len(checks) else None)
            if save_id(request, upload, stay, slot.person, photo_name(stay, slot.person, saved + 1), sha,
                       sent=False,  # kept back until "Send to the hotel"
                       checked=r.check, check_note=r.note[:200], dob_read=r.dob) is None:
                continue  # told the guest what went wrong
            results.append(r)
            saved += 1
        _learn(stay, slot, results)
        if saved:
            AuditLog.record("stay", f"Self check-in: {slot.person} sent their ID ({saved} file{'s' if saved > 1 else ''})",
                            stay=stay)
            messages.success(request, f"Saved — {slot.person}’s ID.")
    else:
        messages.success(request, f"Saved — {slot.person}’s ID type.")


def _learn(stay, slot, results) -> None:
    """What the ID itself says, for the person: a UIDAI-signed Aadhaar QR gives the real date of birth (and the name
    of a "Guest 2", the main guest's address if none); a photo's text reading only fills a date of birth nobody gave."""
    best = max(results, key=lambda r: idcheck.RANK[r.check], default=None)
    if best is None or best.dob is None:
        return
    verified = best.check == idcheck.VERIFIED
    if slot.n == 1:
        g = stay.guest
        if verified or g.dob is None:
            g.dob = best.dob
            if verified and best.address and not g.address.strip():
                g.address = best.address[:500]
            g.save(update_fields=["dob", "address", "updated_at"])
        return
    o = slot.other or StayGuest(stay=stay, position=slot.n)
    if verified or o.dob is None:
        o.dob = best.dob
    if best.check in (idcheck.VERIFIED, idcheck.QR_READ) and best.name and not o.name:
        o.name = best.name[:120]
        IdPhoto.objects.filter(guest=stay.guest, stay=stay, person=slot.person).update(person=o.name)
    o.save()


def _use(request, stay):
    """A returning guest: "Yes, it's still right" — the ID on record from an earlier stay is used for this one."""
    slot, all_slots = _slot(request, stay)
    if slot is None:
        return
    person = request.POST.get("person", "")
    if slot.named:
        earlier = slot.earlier if person == slot.person else []
    else:
        earlier = sc.unclaimed_earlier(stay, all_slots).get(person, [])
    if not earlier:
        messages.error(request, "That ID isn’t on record any more — please upload a photo of it.")
        return
    if not slot.named:  # guest 2 is this companion from an earlier stay: their name (and birth date) come with it
        request.POST = request.POST.copy()
        request.POST["name"] = person
        slot.dob = slot.dob or (StayGuest.objects.filter(stay__guest=stay.guest, name__iexact=person, dob__isnull=False)
                                .order_by("-pk").values_list("dob", flat=True).first())
    with atomic():
        if not _details(request, stay, slot, all_slots):
            return
        for p in earlier:
            _link(stay, p)
    AuditLog.record("stay", f"Self check-in: {person} confirmed the ID on record from an earlier stay", stay=stay)
    messages.success(request, f"Thank you — {person}’s ID on record is used for this stay.")


def _delete(request, stay):
    """A wrong file: the guest deletes it (from Drive too, if it was sent for this stay)."""
    try:
        pk = int(request.POST.get("photo", ""))
    except ValueError:
        return
    link = StayIdPhoto.objects.filter(stay=stay, photo_id=pk).select_related("photo").first()
    if link is None:
        return
    if not sc.guest_may_delete(stay, link.photo):
        messages.error(request, "This ID is on record with the hotel and can’t be deleted here — upload a new one "
                                "instead, or contact the reception.")
        return
    name = link.photo.name
    _drop(stay, link.photo)
    AuditLog.record("stay", f"Self check-in: guest deleted ID file {name}", stay=stay)
    messages.success(request, "File deleted.")


def _send(request, stay):
    all_slots = sc.slots(stay)
    missing = [s.person if s.named else f"Guest {s.n}" for s in all_slots if not s.done]
    if missing:
        messages.error(request, f"Still needed: {', '.join(missing)}.")
        return
    if request.POST.get("consent") != "1":
        messages.error(request, "Please tick the box to agree, then send.")
        return
    again = stay.self_checkin_at is not None
    with atomic():
        IdPhoto.objects.filter(stay=stay, sent=False).update(sent=True)  # now the desk sees them…
        Stay.objects.filter(pk=stay.pk).update(self_checkin_at=timezone.now())
        drivequeue.schedule()  # …and they go to Drive (in the background)
    n = len(all_slots)
    flags = [f"{s.person} under {sc.MIN_AGE}" for s in all_slots if s.age is not None and not s.ok_age]
    unchecked = sum(not s.check_ok for s in all_slots)
    if unchecked:
        flags.append(f"{unchecked} ID{'s' if unchecked > 1 else ''} not checked")
    AuditLog.record("stay", f"Self check-in: ID proofs {'sent again' if again else 'sent'} for {n} guest{'s' if n > 1 else ''}",
                    stay=stay)
    item = getattr(request, "item", None)
    if item is not None:
        from tickets.services import tell_owners
        tell_owners(item, None, f"🪪 {stay.guest.name} (Room {stay.room.number}) {'updated' if again else 'sent'} "
                                f"ID proofs for {n} guest{'s' if n > 1 else ''}"
                                f"{' · ⚠ ' + ', '.join(flags) if flags else ''} — tap to check",
                    local(f"/stays/{stay.pk}/#id-photos"))
    request.sc_sent = True  # the "Sent" popup


def file(request, token, pk):
    """The guest sees the booking guest's ID files: this stay's, and — while the stay is open, to verify them — the
    ones on record from earlier stays. Never anyone else's."""
    stay = _stay(token)
    p = get_object_or_404(IdPhoto, pk=pk, guest=stay.guest)
    if not (sc.is_open(stay) or p.links.filter(stay=stay).exists()):
        raise Http404
    return files.response(drivequeue.content(p), p.name)
