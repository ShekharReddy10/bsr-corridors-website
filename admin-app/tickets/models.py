"""Tickets: jobs to fix or remember at a property (a geyser not heating, the lift's yearly service, a salary advance),
given to the person who sees it through. They live in the main database next to the properties, so one list — and one
"waiting for you" reminder — can cover every property a person works at, while each property's pages show only its own.
"""

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from cluster.models import Item
from core.fields import EncryptedTextField


class Ticket(models.Model):
    class Kind(models.TextChoices):
        ELECTRICAL = "electrical", "Electrical"
        PLUMBING = "plumbing", "Plumbing"
        MAINTENANCE = "maintenance", "Maintenance"
        KITCHEN = "kitchen", "Kitchen"
        WORKERS = "workers", "Workers"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PROGRESS = "progress", "In progress"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    class Urgency(models.IntegerChoices):  # sorts: most urgent first
        URGENT = 1, "Urgent"
        NORMAL = 2, "Normal"
        LOW = 3, "Low"

    class Repeat(models.TextChoices):
        NONE = "", "Doesn’t repeat"
        MONTH = "1", "Every month"
        QUARTER = "3", "Every 3 months"
        HALF = "6", "Every 6 months"
        YEAR = "12", "Every year"

    ICONS = {"electrical": "⚡", "plumbing": "🚰", "maintenance": "🛠", "kitchen": "🍳", "workers": "👷", "other": "📌"}
    ACTIVE = (Status.OPEN, Status.PROGRESS)  # still to be done by the person it's given to

    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="tickets", verbose_name="Property")
    kind = models.CharField("Type", max_length=12, choices=Kind.choices)
    other = models.CharField("What is it about?", max_length=60, blank=True)
    description = models.TextField()
    room_id = models.PositiveIntegerField(null=True, blank=True)  # the property's own room (its own database)
    room_label = models.CharField("Room", max_length=40, blank=True)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                    related_name="tickets_assigned")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                   related_name="tickets_created")
    created_at = models.DateTimeField(default=timezone.now)
    due_at = models.DateTimeField("Resolve by")
    urgency = models.PositiveSmallIntegerField(choices=Urgency.choices, default=Urgency.NORMAL)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    repeat = models.CharField(max_length=2, choices=Repeat.choices, blank=True)
    block_id = models.PositiveIntegerField(null=True, blank=True)  # the room block kept while it's not closed
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tickets"
        ordering = ["urgency", "due_at", "pk"]
        indexes = [models.Index(fields=["assigned_to", "status"])]

    def __str__(self):
        return f"{self.number} {self.title}"

    @property
    def number(self) -> str:
        return f"T-{self.pk}"

    @property
    def title(self) -> str:
        return f"Other · {self.other}" if self.kind == self.Kind.OTHER and self.other else self.get_kind_display()

    @property
    def icon(self) -> str:
        return self.ICONS.get(self.kind, "📌")

    @property
    def active(self) -> bool:
        return self.status in self.ACTIVE

    @property
    def overdue(self) -> bool:
        return self.active and self.due_at < timezone.now()

    @property
    def due_today(self) -> bool:
        return self.active and timezone.localdate(self.due_at) == timezone.localdate()

    def url(self) -> str:
        return f"{self.item.prefix}tickets/{self.pk}/"

    def next_due(self):
        months = int(self.repeat or 0)
        if not months:
            return None
        return add_months(self.due_at, months)


class Note(models.Model):
    """The ticket's conversation: people's notes and files, and what happened ("Ramesh marked it resolved")."""

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="notes")
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    at = models.DateTimeField(default=timezone.now)
    text = models.TextField(blank=True)
    event = models.BooleanField(default=False)  # written by the app, not typed by someone
    file_id = models.CharField(max_length=100, blank=True)  # in the property's Google Drive
    file_name = models.CharField(max_length=150, blank=True)
    file_kind = models.CharField(max_length=10, blank=True)  # image · pdf · video · file

    class Meta:
        db_table = "ticket_notes"
        ordering = ["at", "pk"]


class Notice(models.Model):
    """Something happened that this person should hear about: a ticket they're on (or, for a property's owners, any
    ticket there) changed, or a caretaker updated a room. Shown under the bell, as a message sliding in while the app is
    open, and as a phone / computer notification (push) when they've switched alerts on for that device."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ticket_notices")
    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.CASCADE, related_name="notices")
    item = models.ForeignKey(Item, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    url = models.CharField(max_length=200, blank=True)  # where it opens, when it isn't about a ticket
    text = models.CharField(max_length=200)
    at = models.DateTimeField(default=timezone.now)
    read = models.BooleanField(default=False)

    class Meta:
        db_table = "ticket_notices"
        ordering = ["-at", "-pk"]
        indexes = [models.Index(fields=["user", "read"])]

    @property
    def place(self):
        return self.ticket.item if self.ticket_id else self.item

    def target(self) -> str:
        return self.ticket.url() if self.ticket_id else (self.url or "/")


class PushDevice(models.Model):
    """A phone or computer (browser) where this person switched alerts on: notices reach it even when the app isn't
    open (Web Push)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_devices")
    endpoint = models.TextField(unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    origin = models.CharField(max_length=200, help_text="The site's address, for the push service")
    agent = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_ok_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "push_devices"


class PushKey(models.Model):
    """This app's own push key (made once, by itself; kept encrypted). Browsers only accept pushes signed with it."""

    private_pem = EncryptedTextField()
    public = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "push_key"


def add_months(when, months: int):
    """Same day `months` later (31-01 + 1 month → 28/29-02)."""
    import calendar
    m = when.month - 1 + months
    year, month = when.year + m // 12, m % 12 + 1
    return when.replace(year=year, month=month, day=min(when.day, calendar.monthrange(year, month)[1]))


def remind_every() -> timedelta:
    return timedelta(hours=4)
