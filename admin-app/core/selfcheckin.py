"""Self check-in: a link the hotel sends the guest (WhatsApp), where every guest on the booking sends their ID proof
before arriving — the ID type and a photo or document of a government ID (with photo, date of birth and address).
Nothing else is typed: the desk reads name, age (21+) and address on the ID.

The link is signed (like the invoice and payment links): only the stay it was made for, nothing else. Guests who
stayed before are offered the ID already on file ("Is this still right?") instead of uploading again. Every file
goes to the stay's ID files (Google Drive), the same ones the desk uploads — a re-upload replaces the person's
earlier files on this stay, and a wrong file can be deleted (from Drive too). When they send it, the owners get a
notice that opens the stay."""

from dataclasses import dataclass, field
from datetime import date

from django.core import signing

from .models import Guest, IdPhoto, Stay, StayGuest

SALT = "self-checkin"
MIN_AGE = 21
MAX_FILES_EACH = 4  # front + back of an ID, or a couple of pages
ID_TYPES = [  # government ID with photo, date of birth and address (PAN has no address)
    (Guest.IdType.AADHAAR, "Aadhaar"),
    (Guest.IdType.PASSPORT, "Passport"),
    (Guest.IdType.DRIVING_LICENCE, "Driving licence"),
    (Guest.IdType.VOTER_ID, "Voter ID"),
    (Guest.IdType.OTHER, "Other government photo ID"),
]


def token(stay: Stay) -> str:
    return signing.Signer(salt=SALT).sign(str(stay.pk))


def stay_for_token(value: str) -> Stay | None:
    try:
        pk = int(signing.Signer(salt=SALT).unsign(value))
    except (signing.BadSignature, ValueError):
        return None
    return Stay.objects.filter(pk=pk).select_related("guest", "room").first()


def url(stay: Stay, base_url: str) -> str:
    """The short link to send (https://…/s/Kp7xQ2a). base_url: the property's address, https://…/ or …/p/<code>/."""
    from .shortlinks import shorten
    return shorten(f"{base_url.rstrip('/')}/checkin/{token(stay)}/")


def is_open(stay: Stay) -> bool:
    """The guest can still send or change their IDs: not once the desk marked them verified, not after check-out,
    and not for a cancelled booking."""
    return not stay.is_void and stay.status != Stay.Status.CHECKED_OUT and stay.self_checkin_verified_at is None


def guest_may_delete(stay: Stay, p: IdPhoto) -> bool:
    """Only what the guest sent from this link for this stay. IDs on record from earlier stays (theirs or another
    guest's) and files the desk uploaded are never deleted from the link — a new upload is added instead."""
    return p.stay_id == stay.pk and bool(p.checked)


def age_on(dob: date | None, day: date) -> int | None:
    if dob is None:
        return None
    return day.year - dob.year - ((day.month, day.day) < (dob.month, dob.day))


@dataclass
class Slot:
    """One guest on the booking: the main guest (n=1, the booking's name) or guest 2, 3, …"""
    n: int
    person: str  # whose ID files these are (IdPhoto.person) — the name, or "Guest 2" until they type one
    named: bool
    dob: date | None
    id_type: str
    other: StayGuest | None = None
    files: list = field(default_factory=list)  # this stay's ID files of this person
    earlier: list = field(default_factory=list)  # files on record from earlier stays (same person)
    age: int | None = None

    @property
    def id_type_label(self) -> str:
        return dict(Guest.IdType.choices).get(self.id_type, "")

    @property
    def ok_age(self) -> bool:
        return self.age is not None and self.age >= MIN_AGE

    @property
    def on_record_only(self) -> bool:
        """Verified the ID on record from an earlier stay (nothing new sent): the hotel already has it."""
        return bool(self.files) and all(getattr(p, "_earlier", False) for p in self.files)

    @property
    def best(self):
        """The best-checked of this person's files for this stay (core/idcheck.py), or None."""
        from .idcheck import RANK
        return max(self.files, key=lambda p: RANK.get(p.checked, 0), default=None)

    @property
    def check_ok(self) -> bool:
        """The ID could be checked (read as an ID), or it's an ID on record from an earlier stay / the desk."""
        b = self.best
        return b is None or b.checked != "unchecked"

    @property
    def done(self) -> bool:
        """ID sent (or the one on record verified). Under 21 is allowed — the desk and the owners are alerted."""
        return bool(self.files)


def slots(stay: Stay, sent_only: bool = False) -> list[Slot]:
    """Every guest on the booking, with what they've sent so far, and the IDs on record from earlier stays.
    sent_only (the desk): leave out files the guest hasn't sent yet."""
    g = stay.guest
    others = {o.position: o for o in stay.other_guests.all()}
    count = max([stay.num_guests or 1, *others.keys()] or [1])
    used = set(stay.photo_links.values_list("photo_id", flat=True))
    by_person: dict[str, list[IdPhoto]] = {}
    for p in g.id_photos.all():
        if p.sent or (not sent_only and p.stay_id == stay.pk):  # another stay's unsent draft is never offered
            by_person.setdefault(p.person, []).append(p)
    out = [Slot(1, g.name, True, g.dob, g.id_type)]
    for n in range(2, count + 1):
        o = others.get(n)
        name = (o.name if o else "").strip()
        dob = o.dob if o else None
        if o and name and dob is None:  # a companion who came before: their date of birth from then
            dob = (StayGuest.objects.filter(stay__guest=g, name__iexact=name, dob__isnull=False)
                   .exclude(pk=o.pk).order_by("-pk").values_list("dob", flat=True).first())
        out.append(Slot(n, name or f"Guest {n}", bool(name), dob, o.id_type if o else Guest.IdType.AADHAAR, other=o))
    for s in out:
        mine = by_person.get(s.person, [])
        s.files = [p for p in mine if p.pk in used]
        for p in s.files:
            p._earlier = p.stay_id != stay.pk
            p.on_record = p._earlier  # (templates can't read _earlier)
            p.guest_may_delete = guest_may_delete(stay, p)
        s.earlier = [p for p in mine if p.pk not in used] if s.named else []
        s.age = age_on(s.dob, stay.check_in)
    return out


def unclaimed_earlier(stay: Stay, all_slots: list[Slot]) -> dict[str, list[IdPhoto]]:
    """IDs on record (earlier stays) of people who aren't one of the named guests yet — offered to "Guest 2…"."""
    taken = {s.person for s in all_slots if s.named}
    used = set(stay.photo_links.values_list("photo_id", flat=True))
    out: dict[str, list[IdPhoto]] = {}
    for p in stay.guest.id_photos.filter(sent=True).exclude(pk__in=used):
        if p.person not in taken:
            out.setdefault(p.person, []).append(p)
    return out
