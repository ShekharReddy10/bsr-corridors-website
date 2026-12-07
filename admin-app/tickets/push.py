"""Web Push: a notice reaches the person's phone or computer even when the app isn't open.

Each browser where they tap "Turn on alerts" gives an address at its push service (Google's for Chrome / Android,
Apple's for an iPhone home-screen app, Mozilla's for Firefox). We send each notice there, signed with this app's own key
(made once, kept encrypted in the database). Sent in the background so nobody's tap waits for it. A device whose
address has gone (alerts switched off, browser data cleared) is forgotten.
"""

import base64
import json
import logging
import threading

from django.conf import settings
from django.db import close_old_connections, connections
from django.utils import timezone

from .models import PushDevice, PushKey

log = logging.getLogger(__name__)


def key() -> PushKey:
    k = PushKey.objects.order_by("pk").first()
    if k is None:
        from cryptography.hazmat.primitives import serialization
        from py_vapid import Vapid02
        v = Vapid02()
        v.generate_keys()
        raw = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        k = PushKey.objects.create(private_pem=v.private_pem().decode(),
                                   public=base64.urlsafe_b64encode(raw).rstrip(b"=").decode())
    return k


def save_device(user, data: dict, origin: str, agent: str = "") -> PushDevice | None:
    sub_keys = data.get("keys") or {}
    endpoint, p256dh, auth = data.get("endpoint", ""), sub_keys.get("p256dh", ""), sub_keys.get("auth", "")
    if not (endpoint.startswith("https://") and p256dh and auth):
        return None
    d, _ = PushDevice.objects.update_or_create(endpoint=endpoint, defaults={
        "user": user, "p256dh": p256dh[:200], "auth": auth[:100], "origin": origin[:200], "agent": agent[:200]})
    return d


def _payload(notice) -> str:
    place = notice.place
    return json.dumps({"title": notice.text, "body": f"{place.name} · tap to open" if place else "Tap to open",
                       "url": f"/properties/tickets/updates/{notice.pk}/", "tag": f"notice-{notice.pk}"})


def _send_now(notice_ids: list[int]) -> int:
    from py_vapid import Vapid02
    from pywebpush import WebPushException, webpush
    from .models import Notice
    notices = list(Notice.objects.filter(pk__in=notice_ids).select_related("ticket__item", "item"))
    users = {n.user_id for n in notices}
    devices = list(PushDevice.objects.filter(user_id__in=users))
    if not devices:
        return 0
    vapid = Vapid02.from_pem(key().private_pem.encode())
    sent = 0
    for n in notices:
        for d in (d for d in devices if d.user_id == n.user_id):
            try:
                webpush({"endpoint": d.endpoint, "keys": {"p256dh": d.p256dh, "auth": d.auth}}, data=_payload(n),
                        vapid_private_key=vapid, vapid_claims={"sub": d.origin.rstrip("/") or "https://localhost"},
                        ttl=24 * 3600, timeout=8)
                PushDevice.objects.filter(pk=d.pk).update(last_ok_at=timezone.now())
                sent += 1
            except WebPushException as exc:
                status = getattr(exc.response, "status_code", 0)
                if status in (404, 410):  # gone: alerts switched off there
                    PushDevice.objects.filter(pk=d.pk).delete()
                else:
                    log.warning("Push to device %s failed: %s", d.pk, exc)
            except Exception:
                log.exception("Push to device %s failed", d.pk)
    return sent


def _run(notice_ids):
    try:
        _send_now(notice_ids)
    finally:
        connections.close_all()


def send(notices) -> None:
    """Push these notices to their people's devices — in the background (right away in tests)."""
    ids = [n.pk for n in notices if n.pk]
    if not ids:
        return
    if getattr(settings, "PUSH_INLINE", False):
        _send_now(ids)
        return
    from django.db import transaction
    transaction.on_commit(lambda: threading.Thread(target=_run, args=(ids,), daemon=True).start())
