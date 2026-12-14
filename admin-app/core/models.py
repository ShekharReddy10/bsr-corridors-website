from decimal import Decimal

from django.db import models
from django.db.models import Q
from django.utils import timezone

from .fields import EncryptedTextField, mask


class RoomType(models.Model):
    name = models.CharField(max_length=60, unique=True, help_text="e.g. Luxury AC Room")
    is_ac = models.BooleanField("Air-conditioned", default=True)
    bed_type = models.CharField(max_length=60, default="King-size bed")
    max_guests = models.PositiveSmallIntegerField("Guests included in the rate", default=2)
    rate = models.DecimalField("Rate per night (₹)", max_digits=10, decimal_places=2, default=0,
                               help_text="Fills in the total on new bookings (nights × rate); it can still be changed")
    weekend_rate = models.DecimalField("Fri & Sat night rate (₹)", max_digits=10, decimal_places=2, default=0,
                                       help_text="Leave 0 to use the normal rate")
    extra_guest_rate = models.DecimalField("Each extra guest, per night (₹)", max_digits=10, decimal_places=2, default=0,
                                           help_text="For guests beyond the number included")
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "room_types"
        ordering = ["name"]

    def __str__(self):
        return self.name


class Room(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        MAINTENANCE = "maintenance", "Under maintenance"

    number = models.CharField("Room number", max_length=20, unique=True)
    floor = models.CharField(max_length=20, blank=True)
    room_type = models.ForeignKey(RoomType, on_delete=models.PROTECT, related_name="rooms")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    sort_order = models.PositiveIntegerField(default=0, help_text="Lower numbers show first in the calendar.")
    is_active = models.BooleanField(default=True, help_text="Inactive rooms are hidden but keep their history.")
    notes = models.TextField(blank=True)
    ical_url = models.URLField("Booking site calendar link (iCal)", max_length=500, blank=True,
                               help_text="From Airbnb / Booking.com / MMT: their nights are blocked here automatically")
    needs_cleaning = models.BooleanField("Needs cleaning", default=False,
                                         help_text="Set at check-out; housekeeping taps Cleaned")

    class Meta:
        db_table = "rooms"
        ordering = ["sort_order", "floor", "number"]

    def __str__(self):
        return f"Room {self.number}"


class Guest(models.Model):
    class IdType(models.TextChoices):
        AADHAAR = "aadhaar", "Aadhaar"
        DRIVING_LICENCE = "dl", "Driving licence"
        PASSPORT = "passport", "Passport"
        VOTER_ID = "voter", "Voter ID"
        PAN = "pan", "PAN card"
        OTHER = "other", "Other"

    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True, help_text="With country code, e.g. +91 98765 43210")
    # Last 10 digits of the phone — one guest per number, used for fast lookups. Empty for bookings without a phone.
    phone_key = models.CharField(max_length=15, unique=True, null=True, editable=False)
    address = models.TextField(blank=True, help_text="As shown on the ID proof")
    nationality = models.CharField(max_length=60, default="Indian")
    id_type = models.CharField("ID proof", max_length=20, choices=IdType.choices, default=IdType.AADHAAR)
    id_number = EncryptedTextField("ID number", blank=True)
    # Foreign nationals (Form C)
    passport_number = EncryptedTextField(blank=True)
    visa_number = models.CharField(max_length=40, blank=True)
    visa_type = models.CharField(max_length=40, blank=True)
    arrival_in_india = models.DateField("Arrival in India", null=True, blank=True)
    dob = models.DateField("Date of birth", null=True, blank=True, help_text="As on the ID (self check-in)")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "guests"
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.phone})" if self.phone else self.name

    @staticmethod
    def key_for(phone: str) -> str:
        return "".join(c for c in phone if c.isdigit())[-10:]

    def save(self, *args, **kwargs):
        self.phone_key = self.key_for(self.phone) or None
        super().save(*args, **kwargs)

    @property
    def has_contact_details(self) -> bool:
        return bool(self.phone.strip() and self.address.strip())

    @property
    def is_foreign(self) -> bool:
        return self.nationality.strip().lower() not in {"indian", "india", ""}

    @property
    def id_masked(self) -> str:
        return mask(self.id_number)

    @property
    def phone_digits(self) -> str:
        return "".join(c for c in self.phone if c.isdigit())


class StayQuerySet(models.QuerySet):
    def live(self):
        """Everything except cancelled stays and guests transferred to another hotel (their room is free)."""
        return self.exclude(status__in=Stay.VOID_STATUSES)

    def occupying(self):
        """Stays that hold their room: live ones, except guests who left on their arrival day (room released)."""
        return self.live().filter(room_released_at__isnull=True)

    def overlapping(self, start, end=None):
        """Stays occupying at least one night in [start, end). end=None means "from start onwards".
        Open-ended (monthly) stays with no check-out occupy every night from check-in."""
        qs = self.filter(Q(check_out__gt=start) | Q(check_out__isnull=True))
        return qs.filter(check_in__lt=end) if end else qs


class Stay(models.Model):
    class Status(models.TextChoices):
        UPCOMING = "upcoming", "Upcoming"
        CHECKED_IN = "checked_in", "Checked in"
        CHECKED_OUT = "checked_out", "Checked out"
        CANCELLED = "cancelled", "Cancelled"
        TRANSFERRED = "transferred", "Transferred out"

    class Kind(models.TextChoices):
        DAILY = "daily", "Daily"
        MONTHLY = "monthly", "Monthly (open-ended)"

    class Source(models.TextChoices):  # the built-in values; the choices offered are per property (Config → BOOKED_VIA)
        WALK_IN = "walk_in", "Walk-in"
        DIRECT = "direct", "Direct (call / WhatsApp)"
        AIRBNB = "airbnb", "Airbnb"
        BOOKING_COM = "booking_com", "Booking.com"
        MAKEMYTRIP = "makemytrip", "MakeMyTrip"
        OTHER = "other", "Other"

    class PaymentMode(models.TextChoices):
        CASH = "cash", "Cash"
        UPI = "upi", "UPI"
        CARD = "card", "Card"
        BANK = "bank", "Bank transfer"
        OTHER = "other", "Other"

    guest = models.ForeignKey(Guest, on_delete=models.PROTECT, related_name="stays")
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="stays")
    kind = models.CharField("Stay type", max_length=10, choices=Kind.choices, default=Kind.DAILY)
    check_in = models.DateField()
    check_out = models.DateField(null=True, blank=True, help_text="Leave empty for monthly guests until they leave")
    num_guests = models.PositiveSmallIntegerField("Number of guests", default=1)
    # Booked via: the choices are per property, set on Properties → Config (BOOKED_VIA) — cluster/live_config.py
    source = models.CharField("Booked via", max_length=20, default=Source.WALK_IN, db_index=True)
    source_ref = models.CharField("Booking reference", max_length=60, blank=True,
                                  help_text="e.g. Airbnb / Booking.com confirmation code")
    # A platform booking (Airbnb, …) extended directly with us: the nights from direct_from (the platform booking's
    # check-out) are ours, for direct_amount, and payments recorded from direct_since on were paid to us. Only these
    # go on the guest's invoice. Walk-in / Direct bookings don't use these — the whole stay is ours.
    direct_from = models.DateField("Direct with us from", null=True, blank=True,
                                   help_text="Airbnb etc. extended directly with us: the first night paid to us "
                                             "(the platform booking's check-out date)")
    direct_amount = models.DecimalField("Amount for the direct nights (₹)", max_digits=10, decimal_places=2, default=0)
    direct_since = models.DateTimeField(null=True, blank=True, editable=False)
    # Agreed price for the whole stay (not per night). Extensions add their amount to it.
    total_amount = models.DecimalField("Total amount (₹)", max_digits=10, decimal_places=2, default=0)
    amount_paid = models.DecimalField("Advance / amount paid (₹)", max_digits=10, decimal_places=2, default=0)
    monthly_rent = models.DecimalField("Monthly rent (₹)", max_digits=10, decimal_places=2, default=0)
    deposit_amount = models.DecimalField("Advance / security deposit (₹)", max_digits=10, decimal_places=2, default=0,
                                         help_text="Refundable; not counted as rent paid")
    payment_mode = models.CharField(max_length=20, choices=PaymentMode.choices, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UPCOMING, db_index=True)
    # Guest sent to another hotel (e.g. booked non-AC, wanted AC and none was free).
    transferred_to = models.CharField("Transferred to (hotel)", max_length=120, blank=True)
    transfer_reason = models.CharField("Reason for transfer", max_length=200, blank=True)
    # Transferred to another of our properties: its code (empty for a hotel outside the group)
    transfer_item = models.CharField(max_length=12, blank=True, editable=False)
    form_c_filed = models.BooleanField("Form C filed", default=False)
    bill_company = models.CharField("Bill to company", max_length=120, blank=True,
                                    help_text="Corporate guest: the company name printed on the invoice")
    bill_gstin = models.CharField("Company GSTIN", max_length=20, blank=True)
    bill_address = models.CharField("Company address", max_length=250, blank=True)
    no_show = models.BooleanField("No-show", default=False, help_text="Never arrived: the amount kept is charged as one night")
    # Which of us is looking after this guest (just a label; the list of names is in AppSetting "hosts").
    host = models.CharField(max_length=40, blank=True)
    notes = models.TextField(blank=True)
    # Split stays (guest moved rooms during an extension) point at the first stay of the chain.
    linked_to = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="continuations")
    checked_in_at = models.DateTimeField(null=True, blank=True)
    checked_out_at = models.DateTimeField(null=True, blank=True)
    # The guest asked to leave later than the usual check-out time (WhatsApp page → Check-out time): until when.
    late_check_out = models.TimeField("Late check-out until", null=True, blank=True)
    # The guest doesn't want their room cleaned (do not disturb) until further notice: set by an owner / manager; the
    # caretaker's list leaves the room out of daily cleaning. Ends with the stay (the room is cleaned after check-out).
    no_cleaning = models.BooleanField("No cleaning until further notice", default=False)
    no_cleaning_since = models.DateTimeField(null=True, blank=True)
    no_cleaning_by = models.CharField(max_length=60, blank=True)
    # Bedsheets, covers and duvet: changed on this day (the caretaker ticks it when cleaning). Every 3 nights from the
    # check-in, then 3 nights from the last change — see linen_due().
    linen_at = models.DateField("Linen last changed", null=True, blank=True)
    # Self check-in: the guest sent their ID proofs from the link (when; who the hotel told)
    self_checkin_at = models.DateTimeField(null=True, blank=True, editable=False)
    # The desk checked the IDs ("Verified"): the guest's link is closed — nothing can be changed there any more.
    self_checkin_verified_at = models.DateTimeField(null=True, blank=True, editable=False)
    self_checkin_verified_by = models.CharField(max_length=60, blank=True, editable=False)
    # Left on the day they arrived: their night is still theirs (charged, invoiced), but the room is free again from
    # this moment, so another guest can have it the same night.
    room_released_at = models.DateTimeField("Room free again from", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Stays that don't hold their room.
    VOID_STATUSES = (Status.CANCELLED, Status.TRANSFERRED)

    objects = StayQuerySet.as_manager()

    class Meta:
        db_table = "stays"
        ordering = ["-check_in"]
        indexes = [models.Index(fields=["room", "check_in", "check_out"])]
        constraints = [
            models.CheckConstraint(condition=Q(check_out__isnull=True) | Q(check_out__gt=models.F("check_in")),
                                   name="stay_checkout_after_checkin"),
        ]
        # Postgres also has an exclusion constraint (migration 0002) that makes overlapping stays in the
        # same room impossible, even if two saves happen at the same moment.

    def __str__(self):
        return f"{self.guest.name} · {self.room} · {self.dates_label}"

    @property
    def is_open_ended(self) -> bool:
        return self.check_out is None

    @property
    def dates_label(self) -> str:
        return f"{self.check_in:%d-%m-%Y} → " + (f"{self.check_out:%d-%m-%Y}" if self.check_out else "open (monthly)")

    @property
    def nights(self) -> int:
        """Booked nights; for open-ended stays, nights so far."""
        end = self.check_out or max(timezone.localdate(), self.check_in)
        return (end - self.check_in).days

    @property
    def total(self) -> Decimal:
        return self.total_amount or Decimal(0)

    @property
    def balance(self) -> Decimal:
        return self.total - (self.amount_paid or Decimal(0))

    DIRECT_SOURCES = ("walk_in", "direct")

    def get_source_display(self) -> str:
        from cluster.live_config import source_label
        return source_label(self.source)

    @property
    def is_direct_booking(self) -> bool:
        """Walk-in / Direct: the whole stay is ours (and invoiced). Other sources only for nights extended with us."""
        return self.source in self.DIRECT_SOURCES

    @property
    def paid_to_us(self) -> bool:
        """Walk-in / Direct, or an online booking extended directly with us: the guest pays us, so a payment
        recorded here opens the "Payment received" WhatsApp message. Online bookings: the payment is only recorded."""
        return self.is_direct_booking or bool(self.direct_from)

    @property
    def is_void(self) -> bool:
        return self.status in self.VOID_STATUSES

    @property
    def is_active(self) -> bool:
        return self.status in {self.Status.UPCOMING, self.Status.CHECKED_IN}

    @property
    def root(self) -> "Stay":
        return self.linked_to or self

    def chain(self) -> list["Stay"]:
        """This stay plus any linked continuations (room moves), in date order."""
        root = self.root
        return sorted([root, *root.continuations.all()], key=lambda s: s.check_in)

    @property
    def form_c_due(self) -> bool:
        return self.guest.is_foreign and not self.form_c_filed and self.status == self.Status.CHECKED_IN


class Payment(models.Model):
    """One payment by a guest (or a correction, which can be negative). Stay.amount_paid is kept equal to the sum:
    services.save_stay records any change to it as a payment, so every way of entering money leaves a dated entry."""

    stay = models.ForeignKey(Stay, on_delete=models.CASCADE, related_name="payments")
    date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField("Amount (₹)", max_digits=10, decimal_places=2)
    mode = models.CharField(max_length=20, choices=Stay.PaymentMode.choices, blank=True)
    collected_by = models.CharField("Collected by", max_length=40, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "payments"
        ordering = ["date", "pk"]

    def __str__(self):
        return f"{self.date:%d-%m-%Y} · ₹{self.amount:,.0f}"


class PaymentRequest(models.Model):
    """A UPI payment link sent to a guest (no gateway: the money goes straight to the hotel's UPI ID).

    open → the guest pays and ticks "I've paid" (claimed: the link closes) → staff check the UPI app and record the
    payment (paid), or mark it not received (open again). A newer link for the stay replaces older open ones."""

    class Status(models.TextChoices):
        OPEN = "open", "Waiting for payment"
        CLAIMED = "claimed", "Guest says paid — to verify"
        PAID = "paid", "Paid"
        REPLACED = "replaced", "Replaced by a newer link"

    stay = models.ForeignKey(Stay, on_delete=models.CASCADE, related_name="payment_requests")
    amount = models.DecimalField("Amount (₹)", max_digits=10, decimal_places=2)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    reference = models.CharField("UPI reference (UTR)", max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.CharField(max_length=60, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "payment_requests"
        ordering = ["-created_at"]

    def __str__(self):
        return f"₹{self.amount:,.0f} · {self.get_status_display()}"


class ShortLink(models.Model):
    """A short address for a link sent to guests: /s/<code> → the real page (payment link, invoice, …)."""

    code = models.CharField(max_length=12, unique=True)
    path = models.CharField(max_length=500, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "short_links"

    def __str__(self):
        return f"/s/{self.code} → {self.path}"


class StayGuest(models.Model):
    """Guest 2, 3, … on a stay (the main guest is Stay.guest). All fields optional."""

    stay = models.ForeignKey(Stay, on_delete=models.CASCADE, related_name="other_guests")
    position = models.PositiveSmallIntegerField(default=2, help_text="2 = second guest, 3 = third, …")
    name = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=20, blank=True, help_text="With country code, e.g. +91 98765 43210")
    id_type = models.CharField("ID proof", max_length=20, choices=Guest.IdType.choices, default=Guest.IdType.AADHAAR)
    id_number = EncryptedTextField("ID number", blank=True)
    dob = models.DateField("Date of birth", null=True, blank=True, help_text="As on the ID (self check-in)")

    class Meta:
        db_table = "stay_guests"
        ordering = ["position"]

    def __str__(self):
        return f"Guest {self.position} of stay {self.stay_id}"

    @property
    def id_masked(self) -> str:
        return mask(self.id_number)

    @property
    def phone_digits(self) -> str:
        return "".join(c for c in self.phone if c.isdigit())


class IdPhoto(models.Model):
    """A photo of an ID, kept once in Google Drive (only the file ID is stored here). Photos belong to the guest who
    books — companions' IDs (guest 2, 3, …) under their own names — and are ticked for each stay they were shown for
    (StayIdPhoto), so a returning guest's photos are reused, not uploaded again."""

    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name="id_photos")
    stay = models.ForeignKey(Stay, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                             help_text="The booking it was added on (used in the file name)")
    person = models.CharField(max_length=120, help_text="Whose ID this is (the main guest, guest 2, …)")
    file_id = models.CharField("Google Drive file", max_length=100)
    name = models.CharField("File name in Drive", max_length=200)
    kind = models.CharField(max_length=6, default="image", editable=False)  # image · pdf · video · file
    # Fingerprint of the uploaded file: the same photo sent again for this guest is reused, not stored twice.
    sha256 = models.CharField(max_length=64, blank=True, db_index=True, editable=False)
    # False: a guest's self check-in upload not sent yet — only on the guest's page; the desk sees it (and it goes to
    # Drive) once the guest taps "Send to the hotel".
    sent = models.BooleanField(default=True, editable=False)
    # checked: what the guest's phone could check (core/idcheck.py): verified (Aadhaar QR signed by UIDAI) · qr · read · id ·
    # unchecked (blank: uploaded at the desk).
    checked = models.CharField(max_length=10, blank=True, editable=False)
    check_note = models.CharField(max_length=200, blank=True, editable=False)
    dob_read = models.DateField(null=True, blank=True, editable=False)
    stays = models.ManyToManyField(Stay, through="StayIdPhoto", related_name="id_photos")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "id_photos"
        ordering = ["created_at", "pk"]

    def __str__(self):
        return self.name


class PendingFile(models.Model):
    """An ID file checked and saved, waiting for the background upload to Google Drive (core/drivequeue.py). It can be
    viewed and deleted meanwhile; once in Drive this row goes and the photo keeps only its Drive file ID."""

    photo = models.OneToOneField(IdPhoto, on_delete=models.CASCADE, related_name="pending")
    data = models.BinaryField()
    mime = models.CharField(max_length=100)
    tries = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "pending_files"
        ordering = ["pk"]


class PendingUpload(models.Model):
    """Any other file — an expense receipt, a cleaning photo, a ticket's file, a PG resident's ID or agreement — checked
    and saved here, waiting for the background upload to Google Drive (core/drivequeue.py), so nobody waits for Drive.
    Until it's in Drive, the record it belongs to holds "pending:<this pk>" (target: app.Model.field); the file can be
    viewed and deleted meanwhile."""

    data = models.BinaryField()
    mime = models.CharField(max_length=100)
    name = models.CharField(max_length=200)
    folder = models.CharField(max_length=20)  # receipts · cleaning · tickets · pg
    target = models.CharField(max_length=80)
    tries = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "pending_uploads"
        ordering = ["pk"]

    @property
    def placeholder(self) -> str:
        return f"pending:{self.pk}"


class StayIdPhoto(models.Model):
    """This ID photo was used for this stay. Locked once the stay is checked out."""

    stay = models.ForeignKey(Stay, on_delete=models.CASCADE, related_name="photo_links")
    photo = models.ForeignKey(IdPhoto, on_delete=models.CASCADE, related_name="links")
    added_by = models.CharField(max_length=150, blank=True, editable=False)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stay_id_photos"
        ordering = ["added_at", "pk"]
        constraints = [models.UniqueConstraint(fields=["stay", "photo"], name="one_link_per_stay_photo")]

    def __str__(self):
        return f"{self.photo} → stay {self.stay_id}"


class Expense(models.Model):
    class Category(models.TextChoices):
        SALARY = "salary", "Staff salary / wages"
        ELECTRICITY = "electricity", "Electricity"
        WATER = "water", "Water"
        GAS = "gas", "Gas / fuel"
        INTERNET = "internet", "Internet / phone / TV"
        LAUNDRY = "laundry", "Laundry"
        SUPPLIES = "supplies", "Housekeeping & guest supplies"
        REPAIRS = "repairs", "Repairs & maintenance"
        FURNITURE = "furniture", "Furniture & equipment"
        FOOD = "food", "Food & kitchen"
        COMMISSION = "commission", "OTA / agent commission"
        RENT = "rent", "Building rent / lease"
        TAX = "tax", "Taxes, licences & fees"
        MARKETING = "marketing", "Marketing"
        REFUND = "refund", "Refund to guest"
        OTHER = "other", "Other"

    date = models.DateField(default=timezone.localdate, db_index=True)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.OTHER, db_index=True)
    reason = models.CharField("Reason / description", max_length=200, help_text="e.g. AC repair in room 103")
    amount = models.DecimalField("Amount (₹)", max_digits=10, decimal_places=2)
    payment_mode = models.CharField(max_length=20, choices=Stay.PaymentMode.choices, default=Stay.PaymentMode.CASH)
    paid_to = models.CharField("Paid to", max_length=120, blank=True, help_text="Person, shop or company")
    reference = models.CharField("Bill / reference no.", max_length=60, blank=True,
                                 help_text="Invoice number, UPI transaction ID, …")
    room = models.ForeignKey(Room, null=True, blank=True, on_delete=models.SET_NULL, related_name="expenses",
                             help_text="Only if the expense is for one room")
    notes = models.TextField(blank=True)
    recurring = models.ForeignKey("RecurringExpense", null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="expenses", editable=False)
    receipt_id = models.CharField("Receipt photo (Google Drive file)", max_length=100, blank=True, editable=False)
    receipt_kind = models.CharField(max_length=6, default="image", editable=False)  # image · pdf · video · file
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "expenses"
        ordering = ["-date", "-pk"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="expense_amount_positive")]

    def __str__(self):
        return f"{self.date:%d-%m-%Y} · {self.get_category_display()} · ₹{self.amount:,.0f}"


class MaintenanceLog(models.Model):
    """Room upkeep: services (e.g. AC service, with the next one due), repairs, and problems reported until fixed."""

    class Kind(models.TextChoices):
        SERVICE = "service", "Service / check"
        REPAIR = "repair", "Repair"
        PROBLEM = "problem", "Problem reported"

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="maintenance")
    date = models.DateField(default=timezone.localdate, db_index=True)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.SERVICE)
    what = models.CharField("What", max_length=200, help_text="e.g. AC service, geyser not heating, tap leaking")
    cost = models.DecimalField("Cost (₹)", max_digits=10, decimal_places=2, null=True, blank=True)
    next_due = models.DateField("Next service due", null=True, blank=True, help_text="A reminder shows on the Today page")
    done = models.BooleanField("Fixed / reminder done", default=False)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "maintenance_log"
        ordering = ["-date", "-pk"]

    def __str__(self):
        return f"{self.room} · {self.date:%d-%m-%Y} · {self.what}"


class RecurringExpense(models.Model):
    """A fixed monthly cost (building rent, salary, internet …): added to Expenses automatically each month on its day."""

    category = models.CharField(max_length=20, choices=Expense.Category.choices, default=Expense.Category.OTHER)
    reason = models.CharField("Reason / description", max_length=200, help_text="e.g. Building rent")
    amount = models.DecimalField("Amount (₹)", max_digits=10, decimal_places=2)
    day = models.PositiveSmallIntegerField("Day of the month", default=1, help_text="1–28: the expense is added on this day")
    payment_mode = models.CharField(max_length=20, choices=Stay.PaymentMode.choices, default=Stay.PaymentMode.BANK)
    paid_to = models.CharField("Paid to", max_length=120, blank=True)
    room = models.ForeignKey(Room, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    is_active = models.BooleanField("Active", default=True, help_text="Untick to stop adding it")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "recurring_expenses"
        ordering = ["day", "reason"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="recurring_amount_positive"),
            models.CheckConstraint(condition=Q(day__gte=1, day__lte=28), name="recurring_day_1_28"),
        ]

    def __str__(self):
        return f"{self.reason} · ₹{self.amount:,.0f} on day {self.day}"


class Settlement(models.Model):
    """Profit shared out for one month. A month can be settled in more than one go (e.g. part now, rest later);
    the revenue page adds them up and shows what is still left to settle for that month."""

    month = models.DateField(db_index=True, help_text="First day of the month this settlement is for")
    at = models.DateTimeField(default=timezone.now, db_index=True)
    # That month's received money and expenses when it was settled (for the record).
    received_total = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    expenses_total = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    amount = models.DecimalField("Amount settled (₹)", max_digits=12, decimal_places=2)
    notes = models.TextField(blank=True)

    class Meta:
        db_table = "settlements"
        ordering = ["-month", "-at", "-pk"]

    def __str__(self):
        return f"{self.month:%B %Y} · ₹{self.amount:,.0f}"


class MessageTemplate(models.Model):
    """A ready-made WhatsApp message. {placeholders} are filled in from the stay and the hotel info."""

    name = models.CharField(max_length=60, help_text="Button label, e.g. Check-out details")
    body = models.TextField(help_text="Use {guest}, {room}, {check_out}, {wifi_password} … — see the list on the page")
    on_check_in = models.BooleanField("Send when checking in", default=False,
                                      help_text="Opens automatically when you tap Check in (only one message can)")
    on_check_out = models.BooleanField("Send when checking out", default=False,
                                       help_text="Opens automatically when you tap Check out (only one message can)")
    class Shortcut(models.TextChoices):
        ARRIVING = "arriving", "Arriving today (next to Check in) — green “room ready” button"
        DEPARTING = "departing", "Departing today (next to Check out)"
        TOMORROW = "tomorrow", "Departing tomorrow"
        BALANCE = "balance", "Balance due"
        CHECKED_OUT = "checked_out", "Checked out today"

    shortcut = models.CharField("One-tap button on the Today page", max_length=20, choices=Shortcut.choices,
                                blank=True, help_text="Shows this message as a button next to each guest in that list "
                                                      "(one message per list)")
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "message_templates"
        ordering = ["sort_order", "pk"]

    def __str__(self):
        return self.name


class AuditLog(models.Model):
    at = models.DateTimeField(default=timezone.now, db_index=True)
    action = models.CharField(max_length=40)
    summary = models.TextField()
    stay = models.ForeignKey(Stay, null=True, blank=True, on_delete=models.SET_NULL, related_name="logs")
    by = models.CharField("Done by", max_length=60, blank=True, help_text="Who was signed in")

    class Meta:
        db_table = "audit_log"
        ordering = ["-at"]

    def __str__(self):
        return f"{self.at:%d-%m-%Y %H:%M} {self.action}: {self.summary}"

    @classmethod
    def record(cls, action: str, summary: str, stay: Stay | None = None) -> "AuditLog":
        from .middleware import current_user_name

        return cls.objects.create(action=action, summary=summary, stay=stay, by=current_user_name())


class BackupRun(models.Model):
    class Kind(models.TextChoices):
        BACKUP = "backup", "Nightly backup"
        EXPORT = "export", "Export to Drive"

    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.BACKUP)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    ok = models.BooleanField(default=False)
    message = models.TextField(blank=True)
    link = models.URLField(blank=True)

    class Meta:
        db_table = "backup_runs"
        ordering = ["-started_at"]


class AppSetting(models.Model):
    """Small key/value store (e.g. Google Drive folder IDs created by the app)."""

    key = models.CharField(max_length=80, unique=True)
    value = models.TextField(blank=True)

    class Meta:
        db_table = "app_settings"

    @classmethod
    def get(cls, key: str, default: str = "") -> str:
        return cls.objects.filter(key=key).values_list("value", flat=True).first() or default

    @classmethod
    def put(cls, key: str, value: str) -> None:
        cls.objects.update_or_create(key=key, defaults={"value": value})


class CashEntry(models.Model):
    """The desk's cash drawer: a count of the cash in it (sets where it stands), or cash handed over (to the owner,
    the bank). Cash with the desk now = last count + cash payments since − cash expenses since − handed over since."""

    class Kind(models.TextChoices):
        COUNT = "count", "Counted"
        HANDOVER = "handover", "Handed over"

    at = models.DateTimeField(default=timezone.now, db_index=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    amount = models.DecimalField("Amount (₹)", max_digits=12, decimal_places=2)
    to = models.CharField("Handed to", max_length=60, blank=True)
    by = models.CharField("Done by", max_length=60, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        db_table = "cash_entries"
        ordering = ["-at"]


class RoomBlock(models.Model):
    """A room kept out of use for some nights (repairs, painting, owner's use): no booking can take those nights."""

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="blocks")
    start = models.DateField("From")
    end = models.DateField("Until (free again on)")
    reason = models.CharField(max_length=120, blank=True, help_text="e.g. painting, AC repair, owner's family")
    source = models.CharField(max_length=20, blank=True, help_text="'ical' when it came from a booking site's calendar")
    by = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "room_blocks"
        ordering = ["start"]

    def __str__(self):
        return f"{self.room} blocked {self.start:%d-%m} → {self.end:%d-%m-%Y}"


class Cleaning(models.Model):
    """Housekeeping, one room at one time: cleaned, the guest said no (and why), or to be cleaned later. Written by the
    caretaker (or anyone at the desk) — the day-by-day history for both the caretaker and the owner."""

    class Kind(models.TextChoices):
        CLEANED = "cleaned", "Cleaned"
        DECLINED = "declined", "Guest said no"
        LATER = "later", "Clean later"

    class Reason(models.TextChoices):
        NONE = "", "—"
        DND = "dnd", "Do not disturb"
        NO = "no", "Guest said no"
        LATER = "later", "Asked to come later"
        LOCKED = "locked", "Room locked"
        NO_ANSWER = "noanswer", "No answer / didn't open the door"

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="cleanings")
    stay = models.ForeignKey(Stay, null=True, blank=True, on_delete=models.SET_NULL, related_name="cleanings",
                             help_text="The guest staying in the room then (daily cleaning); empty after a check-out")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    reason = models.CharField(max_length=10, choices=Reason.choices, blank=True)
    at = models.DateTimeField("Time", default=timezone.now)
    day = models.DateField(db_index=True)
    by_id = models.PositiveIntegerField(null=True, blank=True)  # the login (main database)
    by = models.CharField("Done by", max_length=60, blank=True)
    photo_id = models.CharField(max_length=100, blank=True)  # in the property's Google Drive
    note = models.CharField(max_length=200, blank=True)
    linen = models.BooleanField("Changed bedsheets, covers & duvet", default=False)
    guest_told_at = models.DateTimeField(null=True, blank=True)
    guest_told_by = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "room_cleanings"
        ordering = ["-at", "-pk"]

    def __str__(self):
        return f"{self.room} {self.get_kind_display()} {self.at:%d-%m-%Y %H:%M}"

    def save(self, *args, **kwargs):
        self.day = timezone.localdate(self.at)
        super().save(*args, **kwargs)


class StaffAdvance(models.Model):
    """Money given to a staff member (a caretaker) for their own needs, taken off their salary. Open until the owner
    settles at salary time; settled entries stay as history."""

    person = models.CharField("Given to", max_length=60)
    person_id = models.PositiveIntegerField(null=True, blank=True)  # the login (main database), when a caretaker
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    day = models.DateField("Date", default=timezone.localdate)
    reason = models.CharField(max_length=200, blank=True)
    by = models.CharField("Noted by", max_length=60, blank=True)
    settled_at = models.DateTimeField(null=True, blank=True)
    settled_by = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "staff_advances"
        ordering = ["-day", "-pk"]

    def __str__(self):
        return f"{self.person} ₹{self.amount} {self.day:%d-%m-%Y}"


class StaffSalary(models.Model):
    """A staff member's monthly salary, to show what's left to pay after the money given to them (StaffAdvance)."""

    key = models.CharField(max_length=60, unique=True)  # the name, lower case
    person = models.CharField(max_length=60)
    person_id = models.PositiveIntegerField(null=True, blank=True)
    monthly = models.DecimalField("Monthly salary", max_digits=10, decimal_places=2)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "staff_salaries"

    def __str__(self):
        return f"{self.person} ₹{self.monthly}/month"
