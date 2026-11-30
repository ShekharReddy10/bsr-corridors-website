"""Calendar links with the booking sites (Airbnb, Booking.com, MakeMyTrip…), so a room is never sold twice.

Out: each room has a private iCal link listing its booked / blocked nights — paste it into the booking site.
In: paste the site's iCal link into the room (Rooms → room → "Booking site calendar link"); its nights become blocks
here (refreshed with the nightly backup, or "Sync now" on the Block a room page)."""

import logging
import re
import urllib.request
from datetime import date, datetime, timedelta

from django.core import signing
from django.utils import timezone

from .models import Room, RoomBlock, Stay

log = logging.getLogger(__name__)
SALT = "room-ical"


def token(room: Room) -> str:
    return signing.Signer(salt=SALT).sign(str(room.pk)).replace(":", "-")


def room_for(value: str) -> Room | None:
    try:
        pk = int(signing.Signer(salt=SALT).unsign(value.replace("-", ":", 1) if value.count(":") == 0 else value))
    except (signing.BadSignature, ValueError):
        return None
    return Room.objects.filter(pk=pk).first()


def export(room: Room, hotel: str) -> str:
    """The room's taken nights as an iCalendar (all-day events, no guest names)."""
    t = timezone.localdate()
    stamp = timezone.now().strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{hotel}//Admin//EN", "CALSCALE:GREGORIAN"]
    for s in Stay.objects.occupying().overlapping(t - timedelta(days=30)).filter(room=room):
        end = s.check_out or max(t, s.check_in) + timedelta(days=365)
        lines += _event(f"stay-{s.pk}", s.check_in, end, "Booked", stamp)
    for b in RoomBlock.objects.filter(room=room, end__gt=t - timedelta(days=30)).exclude(source="ical"):
        lines += _event(f"block-{b.pk}", b.start, b.end, "Not available", stamp)
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def _event(uid, start: date, end: date, summary: str, stamp: str) -> list[str]:
    return ["BEGIN:VEVENT", f"UID:{uid}@bsr-admin", f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{start:%Y%m%d}",
            f"DTEND;VALUE=DATE:{end:%Y%m%d}", f"SUMMARY:{summary}", "END:VEVENT"]


def parse(text: str) -> list[tuple[date, date, str]]:
    """(start, end, summary) of each event in an iCalendar text (dates only — that's what booking sites send)."""
    text = re.sub(r"\r?\n[ \t]", "", text)  # unfold long lines
    out = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        def val(name):
            m = re.search(rf"^{name}[^:\n]*:(.*)$", block, re.M)
            return m.group(1).strip() if m else ""
        try:
            start = datetime.strptime(val("DTSTART")[:8], "%Y%m%d").date()
            end = datetime.strptime(val("DTEND")[:8], "%Y%m%d").date() if val("DTEND") else start + timedelta(days=1)
        except ValueError:
            continue
        if end > start:
            out.append((start, end, val("SUMMARY")[:80]))
    return out


def sync(room: Room) -> tuple[int, str]:
    """Bring in the booking site's nights for one room as blocks. Returns (nights blocks made, error or "")."""
    from . import services
    if not room.ical_url:
        return 0, ""
    try:
        req = urllib.request.Request(room.ical_url, headers={"User-Agent": "Mozilla/5.0 (calendar sync)"})
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 — a link the admin pasted
            text = resp.read(2_000_000).decode("utf-8", "replace")
    except Exception as exc:
        log.warning("iCal sync %s: %s", room, exc)
        return 0, f"{room}: couldn’t read the booking site’s calendar ({str(exc)[:80]})"
    t = timezone.localdate()
    RoomBlock.objects.filter(room=room, source="ical", end__gt=t).delete()
    made = 0
    for start, end, summary in parse(text):
        if end <= t:
            continue
        start = max(start, t)
        if services.conflicts(room, start, end).exists():
            continue  # already booked here (e.g. the site's booking was entered as a stay)
        RoomBlock.objects.create(room=room, start=start, end=end, source="ical",
                                 reason=f"Booking site: {summary}" if summary else "Booking site")
        made += 1
    return made, ""


def sync_all() -> list[str]:
    errors = []
    for room in Room.objects.filter(is_active=True).exclude(ical_url=""):
        _, err = sync(room)
        if err:
            errors.append(err)
    return errors
