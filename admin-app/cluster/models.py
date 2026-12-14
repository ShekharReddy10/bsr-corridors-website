"""The cluster (BSR Group of Hotels): its items (hotels, PGs, co-livings), who may open which, and each item's look.

These tables live in the main database next to BSR Corridors' tables (they only ADD tables; nothing of BSR Corridors
is moved). Each item's own data (rooms, guests, stays, …) lives in its own schema — or, for BSR Corridors, exactly
where it has always been. See router.py.
"""

from django.conf import settings
from django.db import models

from core.fields import EncryptedTextField

# Tested colour sets: (label, accent, accent-dark, sidebar). Readable white text on the sidebar and on accent buttons.
THEMES = {
    "classic": ("Classic gold", "#b88a44", "#9a7034", "#1a2328"),
    "teal": ("Teal", "#0f8a83", "#0b6b66", "#0f2a2b"),
    "indigo": ("Indigo", "#4f5bd5", "#3c46b0", "#1b1d3a"),
    "rose": ("Rose", "#c2416b", "#a03256", "#2d1520"),
    "forest": ("Forest", "#2f8a4a", "#236b39", "#13261a"),
    "plum": ("Plum", "#8a4bb0", "#6f3a90", "#22152d"),
    "ocean": ("Ocean", "#2c6db5", "#225792", "#122236"),
    "terracotta": ("Terracotta", "#c0602f", "#9d4d24", "#2b1a12"),
}


class Item(models.Model):
    class Kind(models.TextChoices):
        HOTEL = "hotel", "Hotel"
        PG = "pg", "PG"
        COLIVING = "coliving", "Co-living"

    class For(models.TextChoices):
        ANY = "", "—"
        MEN = "men", "Men"
        WOMEN = "women", "Women"
        COED = "coed", "Co-ed"

    code = models.SlugField("Short code", max_length=12, unique=True,
                            help_text="2–12 letters or numbers, e.g. bsrc. Used in addresses and file names.")
    name = models.CharField(max_length=120)
    kind = models.CharField("Type", max_length=10, choices=Kind.choices, default=Kind.HOTEL)
    # BSR Corridors: its data stays where it always was (the main database, at the site root). Exactly one.
    is_default = models.BooleanField(default=False, editable=False)
    schema = models.CharField(max_length=63, blank=True, editable=False,
                              help_text="Postgres schema holding this property's tables (empty for BSR Corridors).")
    db_url = EncryptedTextField("Own database (optional)", blank=True,
                                help_text="Empty: a separate section of the main database.")
    address = models.TextField(blank=True)
    map_link = models.URLField(blank=True)
    email = models.EmailField(blank=True)
    phones = models.CharField(max_length=120, blank=True)
    for_whom = models.CharField("For", max_length=6, choices=For.choices, blank=True)
    theme = models.CharField(max_length=20, choices=[(k, v[0]) for k, v in THEMES.items()], default="classic")
    managed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    whatsapp_phone = models.CharField("WhatsApp number", max_length=20, blank=True,
                                      help_text="Guests confirm payments to this number")
    check_in_time = models.CharField(max_length=40, blank=True)
    check_out_time = models.CharField(max_length=40, blank=True)
    notes = models.TextField(blank=True)
    # Photos, stored in the item's own Google Drive (file IDs).
    cover_id = models.CharField(max_length=100, blank=True, editable=False)
    logo_id = models.CharField(max_length=100, blank=True, editable=False)
    # Business details (all optional — S5).
    legal_name = models.CharField("Legal / business name", max_length=150, blank=True)
    gstin = models.CharField("GSTIN", max_length=15, blank=True)
    pan = models.CharField("PAN", max_length=10, blank=True)
    udyam = models.CharField("Udyam number", max_length=25, blank=True)
    invoice_footer = models.CharField("Invoice footer", max_length=200, blank=True)
    # Payments to this item (never to another item's account).
    upi_id = models.CharField("UPI ID", max_length=80, blank=True)
    upi_name = models.CharField("UPI name", max_length=80, blank=True, help_text="Payee name shown in the UPI app")
    short_link_base = models.URLField("Short link website", blank=True,
                                      help_text="Website that forwards /s/… links here; empty: this app's address")
    # Its own Google Drive (Connect Google Drive button).
    drive_token = EncryptedTextField(blank=True, editable=False)
    drive_email = models.EmailField("Google account", blank=True, editable=False)
    drive_folder = models.CharField("Drive folder", max_length=120, blank=True,
                                    help_text="Created in that Google Drive; empty: the property's name")
    # PG / co-living move-out (decision D10).
    refund_days = models.PositiveSmallIntegerField("Deposit refunded within (days)", default=7)
    deductions = models.TextField("Standard deductions", blank=True,
                                  help_text="One per line, e.g. “Cleaning: 500”")
    sort_order = models.PositiveIntegerField(default=0)
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "cluster_items"
        ordering = ["sort_order", "name"]
        constraints = [models.UniqueConstraint(fields=["is_default"], condition=models.Q(is_default=True),
                                               name="cluster_one_default_item")]

    def __str__(self):
        return self.name

    @property
    def prefix(self) -> str:
        """Where its pages live: BSR Corridors at the root (unchanged), the others under /p/<code>/."""
        return "/" if self.is_default else f"/p/{self.code}/"

    @property
    def cover_url(self) -> str:
        from .branding import photo_url
        return photo_url(self, "cover")

    @property
    def logo_url(self) -> str:
        from .branding import photo_url
        return photo_url(self, "logo")

    @property
    def colors(self) -> tuple[str, str, str]:
        return THEMES.get(self.theme, THEMES["classic"])[1:]

    @property
    def alias(self) -> str:
        return "default" if self.is_default else f"item_{self.code}"


class Membership(models.Model):
    """Who may open which cluster item, with which role (a row of the Role table: a named set of permissions), plus
    permissions given on top. The main admin (superuser) may open everything."""

    class Role(models.TextChoices):  # the built-in roles' codes (the code relies on owner, manager, caretaker)
        NONE = "", "No role — only the permissions given"
        OWNER = "owner", "Owner / partner"
        MANAGER = "manager", "Manager"
        DESK = "desk", "Front desk / Host"
        ACCOUNTANT = "accountant", "Accountant"
        VIEWER = "viewer", "View only"
        CARETAKER = "caretaker", "Caretaker (cleaning & room problems only)"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="memberships")
    # A Role's code ("" = no role: only the permissions given). Roles are edited on Users & access → Roles.
    role = models.CharField(max_length=12, default=Role.DESK, blank=True)

    class Meta:
        db_table = "cluster_memberships"
        constraints = [models.UniqueConstraint(fields=["user", "item"], name="cluster_one_membership")]

    def __str__(self):
        return f"{self.user} @ {self.item}: {self.get_role_display()}"

    def get_role_display(self) -> str:
        if not self.role:
            return "No role"
        return Role.objects.filter(code=self.role).values_list("name", flat=True).first() or self.role

    def role_perms(self) -> set[str]:
        """What the role gives (its permissions in the Role table)."""
        if not self.role:
            return set()
        return set(Permission.objects.filter(roles__code=self.role).values_list("code", flat=True))

    # Permissions given on top of the role: rows in the Grant table, one per permission given at this property.

    def own_perms(self) -> set[str]:
        return set(self.grants.values_list("permission__code", flat=True)) if self.pk else set()

    def perms(self) -> set[str]:
        """The permissions given on top of the role (not the role's own)."""
        if not hasattr(self, "_perm_cache"):
            self._perm_cache = self.own_perms()
        return self._perm_cache

    def has(self, code: str) -> bool:
        return code in self.perms()

    def grant(self, code: str, on: bool = True, by: str = "") -> bool:
        """Give (or take away) a permission; True if it changed."""
        perm = Permission.objects.get(code=code)
        if on:
            _, changed = Grant.objects.get_or_create(membership=self, permission=perm, defaults={"granted_by": by[:60]})
        else:
            changed = bool(Grant.objects.filter(membership=self, permission=perm).delete()[0])
        self.__dict__.pop("_perm_cache", None)
        return changed

    @property
    def money_access(self) -> bool:
        return self.has("money")

    def refresh_from_db(self, *args, **kwargs):
        self.__dict__.pop("_perm_cache", None)
        return super().refresh_from_db(*args, **kwargs)


class Permission(models.Model):
    """Something a person may do at a property on top of their role (see money, see full ID numbers, delete, …).
    New ones are added as rows; the main admin gives them to people in Users & access."""

    class Kind(models.TextChoices):
        ACTION = "action", "What they may do"
        PAGE = "page", "A page of the property (its side-menu item)"
        GROUP = "group", "A page of the group (not of one property) — given to the person, not per property"

    code = models.SlugField(max_length=30, unique=True, help_text="What the app checks, e.g. money")
    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=6, choices=Kind.choices, default=Kind.ACTION)
    # Group pages (kind "group"): who has them (the main admin always does).
    users = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="group_permissions",
                                   db_table="cluster_user_permissions")
    description = models.CharField(max_length=200, blank=True)
    owner_controlled = models.BooleanField(default=False, help_text="Once the property's owner has an authenticator, "
                                           "only its owners give this (on its Money access page)")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "cluster_permissions"
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class Grant(models.Model):
    """This person has this permission at this property."""

    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="grants")
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE, related_name="grants")
    granted_by = models.CharField(max_length=60, blank=True)
    granted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "cluster_grants"
        constraints = [models.UniqueConstraint(fields=["membership", "permission"], name="cluster_grant_once")]

    def __str__(self):
        return f"{self.membership}: {self.permission}"


class Role(models.Model):
    """A role: a named set of permissions (like a Django group), given to a person at a property. Edited by the main
    admin on Users & access → Roles; new ones can be added. Built-in ones (owner, manager, …) can't be deleted —
    the code relies on their codes. Owner-given permissions (money) are never part of a role."""

    code = models.SlugField(max_length=12, unique=True, help_text="Stored on each person's access, e.g. desk")
    name = models.CharField(max_length=60, unique=True)
    description = models.CharField(max_length=200, blank=True)
    permissions = models.ManyToManyField(Permission, blank=True, related_name="roles", db_table="cluster_role_permissions")
    built_in = models.BooleanField(default=False, editable=False)
    sort_order = models.PositiveSmallIntegerField(default=50)

    class Meta:
        db_table = "cluster_roles"
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class Config(models.Model):
    """A value of a live setting, changed by the main admin on the Config page (no release needed). Which settings
    there are, their type and their default are in the code: cluster/live_config.py. No row: the default is used."""

    key = models.CharField(max_length=60, unique=True)
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=60, blank=True)

    class Meta:
        db_table = "cluster_config"
        ordering = ["key"]

    def __str__(self):
        return self.key


class Activity(models.Model):
    """The group's own log (§11): properties added or changed, logins, access and permissions. Each property's
    day-to-day log (stays, rent, rooms…) stays in that property (Settings & log)."""

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    by = models.CharField("Done by", max_length=60, blank=True)
    action = models.CharField(max_length=30)
    item = models.ForeignKey(Item, null=True, blank=True, on_delete=models.SET_NULL, related_name="activity")
    summary = models.TextField()

    class Meta:
        db_table = "cluster_activity"
        ordering = ["-at", "-pk"]

    def __str__(self):
        return f"{self.at:%d-%m-%Y %H:%M} {self.action}: {self.summary}"

    ACTIONS = {
        "property": "Properties", "access": "Logins & access", "drive": "Google Drive", "database": "Database",
        "money_password": "Money password", "archive": "Archive", "config": "Config",
    }

    def get_action_label(self) -> str:
        return self.ACTIONS.get(self.action, self.action)

    @classmethod
    def record(cls, action: str, summary: str, item: "Item | None" = None) -> "Activity":
        from core.middleware import current_user_name
        return cls.objects.create(action=action, summary=summary, item=item, by=current_user_name())


class Partner(models.Model):
    """Who shares a property's profit, set while configuring the property. Shares are percentages adding up to 100;
    left empty for everyone, the profit is shared equally."""

    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="partners")
    name = models.CharField(max_length=60)
    phone = models.CharField(max_length=20, blank=True)
    share = models.DecimalField("Share %", max_digits=5, decimal_places=2, null=True, blank=True,
                                help_text="Empty for everyone: equal shares")
    pay_to = models.CharField("Pay their share to", max_length=120, blank=True,
                              help_text="UPI ID or bank account, for your reference")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "cluster_partners"
        ordering = ["sort_order", "pk"]
        constraints = [models.UniqueConstraint(fields=["item", "name"], name="cluster_partner_once")]

    def __str__(self):
        return f"{self.name} ({self.item})"


class ArchiveStore(models.Model):
    """The archive database (one for the whole group): where old records are moved when the main one fills up."""

    db_url = EncryptedTextField("Archive database link")
    connected_at = models.DateTimeField(auto_now=True)
    connected_by = models.CharField(max_length=60, blank=True)

    class Meta:
        db_table = "cluster_archive_store"

    def __str__(self):
        return "Archive database"


class MoneyAuth(models.Model):
    """A person's authenticator (Google Authenticator, Microsoft Authenticator…) for one property's money. Seeing any
    amount there needs the property's money password and a code from this — the main admin included."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="money_auths")
    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="money_auths")
    secret = EncryptedTextField(blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_step = models.BigIntegerField(default=0)  # a code can't be used twice
    reset_by = models.CharField(max_length=60, blank=True)
    reset_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "cluster_money_auth"
        constraints = [models.UniqueConstraint(fields=["user", "item"], name="cluster_money_auth_once")]

    def __str__(self):
        return f"{self.user} @ {self.item}"

    @property
    def ready(self) -> bool:
        return bool(self.secret and self.confirmed_at)


class Due(models.Model):
    """Money one property owes another (decided with the user, 2026-12-12): a guest transferred to another of our
    properties after paying here (this one owes the other what the guest paid), an expense one paid for the other, or
    anything else. Both properties see it on their "Transfers & dues" page; a payment between them is an entry the other
    way round; once nothing is left between the two, Settle closes their open entries."""

    class Kind(models.TextChoices):
        TRANSFER = "transfer", "Guest transfer"
        EXPENSE = "expense", "Expense paid for them"
        PAYMENT = "payment", "Payment made"
        OTHER = "other", "Other"

    debtor = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="dues_owed", verbose_name="Owes")
    creditor = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="dues_owed_to", verbose_name="To")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    day = models.DateField()
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OTHER)
    reason = models.CharField(max_length=200, blank=True)
    # A guest transfer: the stay it came from (in that property's own data)
    stay_item = models.ForeignKey(Item, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    stay_id = models.PositiveIntegerField(null=True, blank=True)
    added_at = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="+", help_text="Recorded at this property")
    by = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    settled_at = models.DateTimeField(null=True, blank=True)
    settled_by = models.CharField(max_length=60, blank=True)

    class Meta:
        db_table = "cluster_dues"
        ordering = ["-day", "-pk"]

    def __str__(self):
        return f"{self.debtor} owes {self.creditor} ₹{self.amount:,.0f}"

    def stay_url(self) -> str:
        return f"{self.stay_item.prefix}stays/{self.stay_id}/" if self.stay_item_id and self.stay_id else ""
