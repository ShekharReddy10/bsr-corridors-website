"""Receipt and ID photos: upload to Google Drive (ID files in the background, see core/drivequeue.py), view through the
app (so any signed-in host can see them without Drive access), remove."""

import hashlib
import logging

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from cluster.current import local

from .. import drivequeue, files, gdrive
from ..middleware import current_user_name
from ..models import AuditLog, Expense, IdPhoto, PendingFile, Stay, StayIdPhoto
from .revenue import revenue_unlocked

log = logging.getLogger(__name__)


def store(request, upload, kind: str, name: str, target: str, attach) -> bool:
    """Save a photo, PDF, video or any other file for Google Drive — in the background, so nobody waits for Drive.
    `name` is without its extension (added from what the file really is). attach(file_id, kind, file_name) puts it
    in its record (target "app.Model.field" names where): a "pending:<n>" ID until the background upload swaps in the
    Drive one. False after telling the user what went wrong."""
    if not gdrive.is_configured():
        messages.error(request, "Files are kept in Google Drive, which isn’t connected yet (see Backups).")
        return False
    try:
        f = files.prepare(upload)
    except files.BadFile as exc:
        messages.error(request, str(exc))
        return False
    full = f"{name}.{f.ext}"
    attach(drivequeue.queue(f.data, f.mime, full, kind, target), f.kind, full)
    drivequeue.schedule()
    return True


def save_id(request, upload, stay, person: str, name: str, sha: str, sent: bool = True, **extra) -> IdPhoto | None:
    """An ID file: checked (and shrunk) now, saved at once and ticked for the stay; it goes to Google Drive in the
    background (core/drivequeue.py), so nobody waits for Drive. sent=False: a guest's self check-in draft — kept
    back (not shown at the desk, not in Drive) until they send. None after telling the user what went wrong."""
    if not gdrive.is_configured():
        messages.error(request, "Files are kept in Google Drive, which isn’t connected yet (see Backups).")
        return None
    try:
        f = files.prepare(upload)
    except files.BadFile as exc:
        messages.error(request, str(exc))
        return None
    p = IdPhoto.objects.create(guest=stay.guest, stay=stay, person=person, file_id="", name=f"{name}.{f.ext}",
                               sha256=sha, kind=f.kind, sent=sent, **extra)
    PendingFile.objects.create(photo=p, data=f.data, mime=f.mime)
    _link(stay, p)
    if sent:
        drivequeue.schedule()
    return p


def _image(file_id: str, name: str = "file") -> HttpResponse:
    return files.response(gdrive.fetch(file_id), name)


def _back(request, fallback):
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect(fallback)


@revenue_unlocked
def receipt(request, pk):
    e = get_object_or_404(Expense, pk=pk)
    return _image(e.receipt_id, f"receipt-{e.pk}") if e.receipt_id else redirect("expense_edit", pk=pk)


@revenue_unlocked
@require_POST
def receipt_delete(request, pk):
    e = get_object_or_404(Expense, pk=pk)
    if e.receipt_id:
        gdrive.delete_file(e.receipt_id)
        e.receipt_id = ""
        e.save(update_fields=["receipt_id"])
        AuditLog.record("expense", f"Removed receipt photo of expense: {e}")
        messages.success(request, "Receipt photo removed.")
    return redirect("expense_edit", pk=pk)




def people(stay) -> list[str]:
    """Whose ID photos a stay can have: the main guest, then guest 2, 3, … — one per guest on the stay, named or not."""
    names = [stay.guest.name] + [o.name or f"Guest {o.position}" for o in stay.other_guests.all()]
    names += [f"Guest {n}" for n in range(len(names) + 1, stay.num_guests + 1) if f"Guest {n}" not in names]
    return names


def locked(stay) -> bool:
    """A checked-out stay's ID photos are the record of what was shown — they can't be unticked any more."""
    return stay.status == Stay.Status.CHECKED_OUT


def photo_rows(stay) -> list[dict]:
    """For each person on the stay (then anyone else the guest has ID photos of, e.g. a companion from an earlier
    booking): the photos ticked for this stay, and the guest's other photos of that person that can be ticked."""
    used = set(stay.photo_links.values_list("photo_id", flat=True))
    by_person = {}
    for p in stay.guest.id_photos.filter(sent=True):  # not the guest's self check-in files until they send them
        by_person.setdefault(p.person, []).append(p)
    names = people(stay)
    names += [n for n in by_person if n not in names]
    return [{"person": n, "used": [p for p in by_person.get(n, []) if p.pk in used],
             "earlier": [p for p in by_person.get(n, []) if p.pk not in used]} for n in names]


def _fingerprint(upload) -> str:
    h = hashlib.sha256()
    for chunk in upload.chunks():
        h.update(chunk)
    upload.seek(0)
    return h.hexdigest()


def _link(stay, photo) -> bool:
    _, created = StayIdPhoto.objects.get_or_create(stay=stay, photo=photo, defaults={"added_by": current_user_name()})
    return created


def photo_name(stay, person: str, n: int) -> str:
    """Name_stayID_check-in date, with _2, _3, … for a person's further files (the extension is added on upload)."""
    clean = " ".join(person.replace("/", " ").replace("_", " ").split()) or "Guest"
    return f"{clean}_{stay.pk}_{stay.check_in:%d-%m-%Y}{f'_{n}' if n > 1 else ''}"


def id_photo(request, pk):
    p = get_object_or_404(IdPhoto.objects.select_related("stay"), pk=pk)  # opening a file isn't logged (owner's call)
    return files.response(drivequeue.content(p), p.name)


@require_POST
def id_photos_upload(request, pk):
    """New ID files for the people on this stay, all in one go ("Upload all"): person-N names the person whose files
    are in photo-N. Each file is saved once for the guest and ticked for this stay; one already saved for this guest
    (same file) isn't stored again — the saved one is ticked instead."""
    stay = get_object_or_404(Stay.objects.select_related("guest"), pk=pk)
    batches = []  # (person, uploads)
    for key in sorted(k for k in request.POST if k.startswith("person-")):
        uploads = request.FILES.getlist("photo-" + key.split("-", 1)[1])
        if uploads:
            batches.append((request.POST[key], uploads))
    if request.POST.get("person") and request.FILES.getlist("photo"):  # older page: one person at a time
        batches.append((request.POST["person"], request.FILES.getlist("photo")))
    allowed = set(people(stay)) | set(stay.guest.id_photos.values_list("person", flat=True))
    try:
        files.check_batch([u for _, ups in batches for u in ups])
        too_many = ""
    except files.BadFile as exc:
        too_many = str(exc)
    if not batches:
        messages.error(request, "Choose a file first.")
    elif any(person not in allowed for person, _ in batches):
        messages.error(request, "Choose whose ID this is.")
    elif too_many:
        messages.error(request, too_many)
    else:
        done, already = [], []
        for person, uploads in batches:
            n = stay.guest.id_photos.filter(person=person, stay=stay).count()
            saved = 0
            for upload in uploads:
                sha = _fingerprint(upload)
                if same := stay.guest.id_photos.filter(sha256=sha, sent=True).first():
                    _link(stay, same)
                    already.append(same.name)
                    continue
                name = photo_name(stay, person, n + saved + 1)
                if save_id(request, upload, stay, person, name, sha) is None:
                    continue  # told the user; the others still go
                saved += 1
            if saved:
                done.append(f"{saved} for {person}")
        if done:
            AuditLog.record("stay", f"ID files saved: {', '.join(done)}", stay=stay)
            messages.success(request, f"ID files saved: {', '.join(done)}. Tap each number to check the photo is clear "
                                      f"and nothing is cut off — while the guest is still at the desk.")
        if already:
            AuditLog.record("stay", f"ID photo sent again, not stored twice — ticked for this stay: "
                                    f"{', '.join(already)}", stay=stay)
            messages.info(request, f"Already saved for this guest, so not stored again — ticked for this stay: "
                                   f"{', '.join(already)}.")
    return _back(request, local(f"/stays/{pk}/"))


@require_POST
def id_photo_remove(request, pk, photo_pk):
    """A wrong file: delete it for good (Drive too) — or, if another stay uses it too, only take it off this one.
    Not once this stay is checked out (its files are the record)."""
    stay = get_object_or_404(Stay, pk=pk)
    link = get_object_or_404(StayIdPhoto.objects.select_related("photo"), stay=stay, photo_id=photo_pk)
    p = link.photo
    if locked(stay):
        messages.error(request, "This stay is checked out — its ID files are kept as the record.")
    elif p.links.exclude(stay=stay).exists():
        link.delete()
        AuditLog.record("stay", f"ID file taken off this stay (used on another stay too): {p.name}", stay=stay)
        messages.success(request, f"{p.name} taken off this stay (another stay still uses it).")
    else:
        drivequeue.delete(p)
        AuditLog.record("stay", f"Deleted wrong ID file {p.name}", stay=stay)
        messages.success(request, f"{p.name} deleted.")
    return _back(request, local(f"/stays/{pk}/"))


@require_POST
def id_photos_use(request, pk):
    """Tick the guest's saved photos for this stay."""
    stay = get_object_or_404(Stay.objects.select_related("guest"), pk=pk)
    chosen = stay.guest.id_photos.filter(pk__in=request.POST.getlist("photo"), sent=True)
    added = [p.name for p in chosen if _link(stay, p)]
    if added:
        AuditLog.record("stay", f"Ticked ID photo{'s' if len(added) > 1 else ''} for this stay: {', '.join(added)}",
                        stay=stay)
        messages.success(request, f"{len(added)} saved photo{'s' if len(added) > 1 else ''} ticked for this stay.")
    else:
        messages.error(request, "Tick at least one photo.")
    return _back(request, local(f"/stays/{pk}/"))


@require_POST
def id_photo_unuse(request, pk, photo_pk):
    """Untick a photo for this stay (it stays saved for the guest). Not once the stay is checked out."""
    stay = get_object_or_404(Stay, pk=pk)
    link = get_object_or_404(StayIdPhoto.objects.select_related("photo"), stay=stay, photo_id=photo_pk)
    if locked(stay):
        messages.error(request, "This stay is checked out — its ID photos are kept as the record.")
    else:
        link.delete()
        AuditLog.record("stay", f"Unticked ID photo for this stay: {link.photo.name}", stay=stay)
        messages.success(request, "Photo unticked for this stay (still saved for the guest).")
    return _back(request, local(f"/stays/{pk}/"))


@require_POST
def id_photo_person(request, pk, photo_pk):
    """Change whose ID a photo is (e.g. guest 2's ID was added under the main guest). Not once it is the record for a
    checked-out stay."""
    stay = get_object_or_404(Stay.objects.select_related("guest"), pk=pk)
    p = get_object_or_404(IdPhoto, pk=photo_pk, guest=stay.guest)
    person = request.POST.get("person", "")
    if person not in people(stay) and not stay.guest.id_photos.filter(person=person).exists():
        messages.error(request, "Choose whose ID this is.")
    elif p.stays.filter(status=Stay.Status.CHECKED_OUT).exists():
        messages.error(request, "This photo is the ID record of a checked-out stay — it can’t be changed.")
    elif person != p.person:
        AuditLog.record("stay", f"ID photo {p.name}: changed from {p.person} to {person}", stay=stay)
        p.person = person
        p.save(update_fields=["person"])
        messages.success(request, f"Photo is now {person}’s ID.")
    return _back(request, local(f"/stays/{pk}/"))


@require_POST
def id_photo_delete(request, pk):
    """Delete a photo for good (Drive too). Not if it is the record for a checked-out stay."""
    p = get_object_or_404(IdPhoto, pk=pk)
    used_on = p.stays.filter(status=Stay.Status.CHECKED_OUT).order_by("check_in")
    if used_on:
        messages.error(request, f"{p.name} can’t be deleted — it’s the ID record for checked-out stay"
                                f"{'s' if len(used_on) > 1 else ''} {', '.join(f'#{s.pk}' for s in used_on)}.")
        return _back(request, local(f"/guests/{p.guest_id}/"))
    drivequeue.delete(p)
    AuditLog.record("guest", f"Deleted ID photo {p.name}")
    messages.success(request, "ID photo deleted.")
    return _back(request, local(f"/guests/{p.guest_id}/"))
