"""ID files go to Google Drive in the background: the upload (desk or the guest's self check-in page) is checked and
shrunk at once and kept in the database (PendingFile), so nobody waits for Drive. A thread started after the request's
transaction commits moves it to Drive; anything that fails (Drive down, not connected) is tried again with the next
upload and by the nightly backup run."""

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


def drain(limit: int = 100) -> int:
    """Upload waiting files of the current item. One at a time, each row locked while it goes up so two runners never
    send the same file twice and a delete waits for it. Returns how many went to Drive."""
    from .models import IdPhoto, PendingFile
    if not gdrive.is_configured():
        return 0
    done = 0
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
