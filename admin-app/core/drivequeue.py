"""Files go to Google Drive in the background: the upload is checked and shrunk at once and kept in the database, so
nobody waits for Drive. ID files (desk or the guest's self check-in page) wait as PendingFile; every other file
(receipts, cleaning photos, ticket files, PG documents) as PendingUpload — its record holds "pending:<pk>" until then.
A thread started after the request's transaction commits moves them to Drive; anything that fails (Drive down, not
connected) is tried again with the next upload and by the nightly backup run."""

import logging
import threading

from django.conf import settings
from django.db import connections, transaction

from cluster import current

from . import gdrive
from .db import atomic

log = logging.getLogger(__name__)


def schedule() -> None:
    """Upload what is waiting for the current item — after this request's changes are saved (right away in tests)."""
    if getattr(settings, "DRIVE_INLINE", False):
        drain()
        return
    item = current.get()
    transaction.on_commit(lambda: threading.Thread(target=_run, args=(item,), daemon=True).start(),
                          using=current.alias())


def _run(item):
    try:
        with current.using(item):
            drain()
    except Exception:
        log.exception("Background Drive upload failed")
    finally:
        connections.close_all()


PENDING = "pending:"


def is_pending(file_id: str) -> bool:
    return bool(file_id) and file_id.startswith(PENDING)


def queue(data: bytes, mime: str, name: str, folder: str, target: str) -> str:
    """Keep a checked file for the background upload; returns the placeholder ("pending:<pk>") to save in the record
    (target: "app.Model.field"). Call schedule() once the record holds it."""
    from .models import PendingUpload
    return PendingUpload.objects.create(data=data, mime=mime, name=name[:200], folder=folder, target=target).placeholder


def pending_bytes(file_id: str) -> bytes | None:
    from .models import PendingUpload
    pk = file_id[len(PENDING):]
    if not pk.isdigit():
        return None
    data = PendingUpload.objects.filter(pk=int(pk)).values_list("data", flat=True).first()
    return bytes(data) if data is not None else None


def drop_pending(file_id: str) -> None:
    """The record let go of a waiting file (deleted, or replaced by another): it never goes to Drive. Waits for an
    upload in progress; the drain then sees the record no longer holds it and deletes the Drive copy."""
    from .models import PendingUpload
    pk = file_id[len(PENDING):]
    if pk.isdigit():
        PendingUpload.objects.filter(pk=int(pk)).delete()


def _drain_uploads(limit: int) -> int:
    from django.apps import apps
    from .models import PendingUpload
    done = 0
    for pk in list(PendingUpload.objects.values_list("pk", flat=True)[:limit]):
        with atomic():
            pu = PendingUpload.objects.select_for_update(skip_locked=True).filter(pk=pk).first()
            if pu is None:
                continue
            try:
                app, model, field = pu.target.split(".")
                Model = apps.get_model(app, model)
            except (ValueError, LookupError):
                log.error("Pending upload %s has an unknown target %r — dropped", pk, pu.target)
                pu.delete()
                continue
            if not Model.objects.filter(**{field: pu.placeholder}).exists():
                pu.delete()  # the record went (or holds another file) before the upload: nothing to send
                continue
            try:
                file_id = gdrive.upload_file(bytes(pu.data), pu.name, pu.mime, pu.folder)
            except Exception as exc:
                log.warning("Drive upload of %s failed (will retry): %s", pu.name, exc)
                PendingUpload.objects.filter(pk=pk).update(tries=pu.tries + 1, error=str(exc)[:300])
                continue
            if not Model.objects.filter(**{field: pu.placeholder}).update(**{field: file_id}):
                gdrive.delete_file(file_id)  # let go of while it was going up
            pu.delete()
            done += 1
    return done


def drain(limit: int = 100) -> int:
    """Upload waiting files of the current item. One at a time, each row locked while it goes up so two runners never
    send the same file twice and a delete waits for it. Returns how many went to Drive."""
    from .models import IdPhoto, PendingFile
    if not gdrive.is_configured():
        return 0
    done = _drain_uploads(limit)
    for pk in list(PendingFile.objects.filter(photo__sent=True).values_list("pk", flat=True)[:limit]):
        with atomic():
            pf = PendingFile.objects.select_for_update(skip_locked=True).filter(pk=pk).first()
            if pf is None:  # being uploaded by another runner, or deleted
                continue
            photo = IdPhoto.objects.filter(pk=pf.photo_id).values_list("name", "file_id").first()
            if photo is None:
                continue
            name, file_id = photo
            if not file_id:
                try:
                    file_id = gdrive.upload_file(bytes(pf.data), name, pf.mime, "ids")
                except Exception as exc:
                    log.warning("Drive upload of %s failed (will retry): %s", name, exc)
                    PendingFile.objects.filter(pk=pk).update(tries=pf.tries + 1, error=str(exc)[:300])
                    continue
                IdPhoto.objects.filter(pk=pf.photo_id).update(file_id=file_id)
            pf.delete()
            done += 1
    return done


def drop_stale_drafts(days: int = 7) -> int:
    """Self check-in files a guest uploaded but never sent: deleted after a week (nightly)."""
    from datetime import timedelta
    from django.utils import timezone
    from .models import IdPhoto
    old = list(IdPhoto.objects.filter(sent=False, created_at__lt=timezone.now() - timedelta(days=days)))
    for p in old:
        delete(p)
    return len(old)


def delete(photo) -> None:
    """Delete an ID file for good: its waiting copy and/or its Drive file. Waits for an upload in progress, so the
    file it just put in Drive is deleted too."""
    from .models import IdPhoto, PendingFile
    PendingFile.objects.filter(photo_id=photo.pk).delete()
    file_id = IdPhoto.objects.filter(pk=photo.pk).values_list("file_id", flat=True).first() or photo.file_id
    if file_id:
        try:
            gdrive.delete_file(file_id)
        except Exception:
            log.exception("Couldn't delete %s from Drive", file_id)
    photo.delete()


def content(photo) -> bytes:
    """The file's bytes: from Drive, or the waiting copy if it isn't there yet."""
    from .models import PendingFile
    if not photo.file_id:
        data = PendingFile.objects.filter(photo_id=photo.pk).values_list("data", flat=True).first()
        if data is not None:
            return bytes(data)
        photo.refresh_from_db(fields=["file_id"])  # uploaded just now
    return gdrive.fetch(photo.file_id)
