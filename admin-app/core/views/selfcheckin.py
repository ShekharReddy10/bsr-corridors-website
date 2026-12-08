"""Self check-in page (public, no login — the signed link sent to the guest): every guest's ID proof and date of birth.
See core/selfcheckin.py."""

from datetime import date

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date

from cluster.current import local

from .. import drivequeue, files
from .. import selfcheckin as sc
from ..db import atomic
from ..models import AuditLog, IdPhoto, Stay, StayGuest, StayIdPhoto
from .photos import _fingerprint, _link, photo_name, save_id


def _stay(token) -> Stay:
    stay = sc.stay_for_token(token)
    if stay is None or stay.is_void:
        raise Http404
    return stay


def _drop(stay: Stay, p: IdPhoto) -> None:
    """Take a file off this stay: deleted for good (Drive too) if it was sent for this stay and no other stay uses
    it; otherwise (an earlier stay's file) only unticked here."""
    if p.stay_id == stay.pk and not p.links.exclude(stay=stay).exists():
        drivequeue.delete(p)
    else:
        StayIdPhoto.objects.filter(stay=stay, photo=p).delete()


def _dob(request, slot) -> tuple[date | None, str]:
    raw = request.POST.get("dob", "")
    dob = parse_date(raw) if raw else slot.dob
    if dob is None:
        return None, "Please enter the date of birth (as on the ID)."
    if dob > timezone.localdate() or dob.year < 1900:
        return None, "That date of birth doesn’t look right."
    return dob, ""


def page(request, token):
    stay = _stay(token)
    if request.method == "POST":
        if not sc.is_open(stay):
            messages.error(request, "This stay is complete — the IDs can’t be changed any more.")
        else:
            action = request.POST.get("action", "")
            handler = {"save": _save, "use": _use, "delete": _delete, "send": _send}.get(action)
            if handler:
                handler(request, stay)
        return redirect(request.path)
    all_slots = sc.slots(stay)
    unclaimed = sc.unclaimed_earlier(stay, all_slots)
    for s in all_slots:  # an ID on record: "please verify" first, uploading a new one only if it isn't theirs
        s.on_record = bool(s.earlier or (not s.named and unclaimed))
    return render(request, "core/selfcheckin.html", {
        "stay": stay, "token": token, "slots": all_slots, "unclaimed": unclaimed,
        "done": sum(s.done for s in all_slots), "all_done": all(s.done for s in all_slots),
        "open": sc.is_open(stay), "id_types": sc.ID_TYPES, "min_age": sc.MIN_AGE, "max_files": sc.MAX_FILES_EACH,
        "first_name": stay.guest.name.split()[0] if stay.guest.name else "",
        "today": timezone.localdate(),
    })


def _slot(request, stay):
    try:
        n = int(request.POST.get("n", ""))
    except ValueError:
        return None, []
    all_slots = sc.slots(stay)
    return next((s for s in all_slots if s.n == n), None), all_slots


def _details(request, stay, slot, all_slots, verifying: bool = False) -> bool:
    """Name (guest 2…), ID type, date of birth (21+), address (main guest). Saved; False (and told why) if wrong.
    Verifying the ID on record: date of birth and address aren't asked — they're on the ID the hotel already has."""
    name = " ".join(request.POST.get("name", "").split())[:120] if slot.n > 1 else slot.person
    if slot.n > 1 and not name:
        messages.error(request, f"Guest {slot.n}: please type their name (as on the ID).")
        return False
    if slot.n > 1 and any(s.person.lower() == name.lower() for s in all_slots if s.n != slot.n):
        messages.error(request, f"{name} is already on this booking — please type guest {slot.n}’s own name.")
        return False
    if verifying and not request.POST.get("dob"):
        dob, problem = slot.dob, ""
    else:
        dob, problem = _dob(request, slot)
    if problem:
        messages.error(request, f"{name}: {problem}")
        return False
    age = sc.age_on(dob, stay.check_in)
    if age is not None and age < sc.MIN_AGE:
        messages.error(request, f"{name}: all guests must be {sc.MIN_AGE} or older (hotel policy) — "
                                f"please call the hotel.")
        return False
    id_type = request.POST.get("id_type", slot.id_type)
    if id_type not in {v for v, _ in sc.ID_TYPES}:
        id_type = slot.id_type if slot.id_type in {v for v, _ in sc.ID_TYPES} else sc.ID_TYPES[0][0]
    if slot.n == 1:
        g = stay.guest
        address = request.POST.get("address", "").strip()
        if not (address or g.address.strip() or verifying):
            messages.error(request, f"{name}: please type your address (as on the ID).")
            return False
        g.dob, g.id_type = dob, id_type
        if address:
            g.address = address[:500]
        g.save(update_fields=["dob", "id_type", "address", "updated_at"])
    else:
        o = slot.other or StayGuest(stay=stay, position=slot.n)
        old = slot.person
        o.name, o.dob, o.id_type = name, dob, id_type
        o.save()
        if old != name:  # this stay's files sent under "Guest 2" (or the old name) follow the name
            IdPhoto.objects.filter(guest=stay.guest, stay=stay, person=old).update(person=name)
            slot.person = name
    return True


def _save(request, stay):
    slot, all_slots = _slot(request, stay)
    if slot is None:
        return
    uploads = request.FILES.getlist("files")
    if len(uploads) > sc.MAX_FILES_EACH:
        messages.error(request, f"Up to {sc.MAX_FILES_EACH} files for each guest (front and back of the ID).")
        return
    try:
        files.check_batch(uploads)
    except files.BadFile as exc:
        messages.error(request, str(exc))
        return
    if not uploads and not slot.files:
        messages.error(request, f"{slot.person if slot.named else f'Guest {slot.n}'}: please add a photo of the ID.")
        return
    with atomic():
        if not _details(request, stay, slot, all_slots):
            return
    if uploads:  # a re-upload replaces what this person sent before for this stay
        for p in slot.files:
            _drop(stay, p)
        saved = 0
        for upload in uploads:
            sha = _fingerprint(upload)
            if same := stay.guest.id_photos.filter(sha256=sha).first():
                _link(stay, same)
                if same.person != slot.person and same.stay_id == stay.pk:
                    IdPhoto.objects.filter(pk=same.pk).update(person=slot.person)
                saved += 1
                continue
            if save_id(request, upload, stay, slot.person, photo_name(stay, slot.person, saved + 1), sha) is None:
                continue  # told the guest what went wrong
            saved += 1
        if saved:
            AuditLog.record("stay", f"Self check-in: {slot.person} sent their ID ({saved} file{'s' if saved > 1 else ''})",
                            stay=stay)
            messages.success(request, f"Saved — {slot.person}’s ID.")
    else:
        messages.success(request, f"Saved — {slot.person}’s details.")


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
        if not _details(request, stay, slot, all_slots, verifying=True):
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
    Stay.objects.filter(pk=stay.pk).update(self_checkin_at=timezone.now())
    n = len(all_slots)
    AuditLog.record("stay", f"Self check-in: ID proofs {'sent again' if again else 'sent'} for {n} guest{'s' if n > 1 else ''}",
                    stay=stay)
    item = getattr(request, "item", None)
    if item is not None:
        from tickets.services import tell_owners
        tell_owners(item, None, f"🪪 {stay.guest.name} (Room {stay.room.number}) {'updated' if again else 'sent'} "
                                f"ID proofs for {n} guest{'s' if n > 1 else ''} — tap to check",
                    local(f"/stays/{stay.pk}/#id-photos"))
    messages.success(request, "Sent to the hotel. Thank you — see you soon!")


def file(request, token, pk):
    """The guest sees the booking guest's ID files: this stay's, and — while the stay is open, to verify them — the
    ones on record from earlier stays. Never anyone else's."""
    stay = _stay(token)
    p = get_object_or_404(IdPhoto, pk=pk, guest=stay.guest)
    if not (sc.is_open(stay) or p.links.filter(stay=stay).exists()):
        raise Http404
    return files.response(drivequeue.content(p), p.name)
