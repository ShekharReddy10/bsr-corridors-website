"""Who may do what inside a cluster item: a role per item, plus three switches (money, full IDs, delete).

Checked once per request by the middleware, from the page's URL name — so every page is covered, including ones added
later (unlisted pages: anyone with access may look; changing anything needs "work").
"""

from .models import Membership

R = Membership.Role

# Capabilities = the Permission table's codes: view · work (bookings, check-in/out, guests, messages) · pay · clean ·
# manage (rooms, WhatsApp texts, backups) · expenses · export · ids · delete · money. A role (Role table, edited on
# Users & access → Roles) is a set of them. "money" is never part of a role: it comes only from the person's Money
# access, which the property's owner gives (cluster/money.py) — for the main admin too. "settings" (Settings & log) is
# the main admin's only.


def all_caps() -> set:
    """Everything the main admin may do at a property (all but money)."""
    from .models import Permission
    return set(Permission.objects.exclude(kind=Permission.Kind.GROUP).values_list("code", flat=True)) - {"money"}


# Side-menu pages: each is a permission (kind "page"); opening the page — or one of its own pages — needs it, in place
# of "view". Changing anything there still needs the usual capability (work, pay, manage…). Pages the menu doesn't
# list, and small helpers other pages use (guest lookup, free rooms…), only need "view".
PAGES = {
    "today": ["dashboard", "confirm_check", "pg_home"],
    "calendar": ["calendar", "room_month"],
    "upcoming": ["upcoming"],
    "stays": ["stay_list", "stay_new", "stay_detail", "stay_edit", "stay_extend", "stay_shift", "stay_add_room",
              "stay_reveal_id", "stay_whatsapp", "payment_delete", "stay_action", "stay_invoice", "stay_pay_link"],
    "guests": ["guest_list", "guest_detail"],
    "rooms": ["rooms", "roomtype_new", "roomtype_edit", "room_new", "room_edit", "room_log", "room_delete",
              "room_blocks"],
    "housekeeping": ["housekeeping", "housekeeping_told", "housekeeping_photo"],
    "tickets": ["ticket_list", "ticket_new", "ticket_detail", "ticket_edit", "ticket_file"],
    "whatsapp": ["whatsapp", "wa_in_house", "wa_template_new", "wa_template_edit", "wa_template_delete",
                 "pg_messages", "pg_message_new", "pg_message_edit"],
    "backups": ["backups"],
    "settings": ["settings"],
    "testing": ["testing"],
    "residents": ["pg_residents", "pg_resident", "pg_tenancy", "pg_move_out", "pg_receipt", "pg_reveal_id"],
    "floors": ["pg_setup", "pg_setup_new", "pg_setup_edit", "pg_floor", "pg_room", "pg_bed", "pg_bed_edit",
               "pg_bed_action"],
    "complaints": ["pg_complaints", "pg_complaint_new", "pg_complaint_action"],
    "vacancies": ["pg_vacancy"],
}
PAGE_OF = {name: page for page, names in PAGES.items() for name in names}
# Where someone lands when they can't open Today: the first page of the menu they can open.
HOTEL_MENU = [("today", "dashboard"), ("calendar", "calendar"), ("upcoming", "upcoming"), ("stays", "stay_list"),
              ("guests", "guest_list"), ("rooms", "rooms"), ("housekeeping", "housekeeping"),
              ("tickets", "ticket_list"), ("whatsapp", "whatsapp"), ("backups", "backups")]
PG_MENU = [("today", "pg_home"), ("residents", "pg_residents"), ("floors", "pg_setup"),
           ("complaints", "pg_complaints"), ("tickets", "ticket_list"), ("vacancies", "pg_vacancy"),
           ("whatsapp", "pg_messages"), ("backups", "backups")]


def first_page(caps: set, hotel: bool) -> str | None:
    return next((name for page, name in (HOTEL_MENU if hotel else PG_MENU) if page in caps), None)


def group_caps(user) -> set:
    """The group pages (Overview, Config, Users & access…) the person may open: the main admin all of them."""
    from .models import Permission
    if not user.is_authenticated:
        return set()
    qs = Permission.objects.filter(kind=Permission.Kind.GROUP)
    if not user.is_superuser:
        qs = qs.filter(users=user)
    return set(qs.values_list("code", flat=True))

_money = ["day_close", "revenue", "revenue_month", "revenue_overall", "revenue_month_share", "revenue_month_report", "revenue_lock",
          "settle", "revenue_password"]
_expenses = ["expense_list", "expense_new", "expense_edit", "expense_receipt", "recurring_new", "recurring_edit"]
_manage = ["room_blocks", "rooms", "roomtype_new", "roomtype_edit", "room_new", "room_edit", "whatsapp", "wa_template_new",
           "wa_template_edit", "backups"]
_deletes = {"payment_delete": "pay", "id_photo_delete": "work", "expense_delete": "expenses",
            "expense_receipt_delete": "expenses", "recurring_delete": "expenses", "settlement_delete": "money",
            "wa_template_delete": "manage", "room_delete": "manage", "maintenance_delete": "work"}

# Caretaker pages (/care/…): a caretaker sees nothing else of the property (the middleware sends them here).
CARE_PAGES = {"care_home", "care_rooms", "care_room", "care_problem", "care_sent", "care_history", "care_lang"}



def is_caretaker(user, membership: Membership | None) -> bool:
    return bool(membership is not None and membership.role == R.CARETAKER and not user.is_superuser)


# url name → (needed to open, needed to send a form)
RULES: dict[str, tuple[set, set]] = {
    **{n: ({"money"}, {"money"}) for n in _money},
    **{n: ({"expenses"}, {"expenses"}) for n in _expenses},
    **{n: ({"view"}, {"manage"}) for n in _manage},
    **{n: ({"view"}, {cap, "delete"}) for n, cap in _deletes.items()},
    "export": ({"export"}, {"export"}),
    "testing": ({"manage"}, {"manage"}),
    "settings": ({"view"}, {"settings"}),
    "stay_reveal_id": ({"ids"}, {"ids"}),
    **{n: ({"clean"}, {"clean"}) for n in CARE_PAGES},
    "housekeeping": ({"view"}, {"view"}),  # the owner's day-by-day view
    "housekeeping_told": ({"work"}, {"work"}),
    "housekeeping_photo": ({"view"}, {"view"}),
    "staff_advances": ({"expenses"}, {"expenses"}),  # money given to staff, taken off their salary
    "property_dues": ({"money"}, {"money"}),  # Transfers & dues: money between our properties
}
_pg_manage = ["pg_setup", "pg_setup_new", "pg_setup_edit", "pg_bed_edit", "pg_bed_action", "pg_room"]
RULES.update({n: ({"view"}, {"manage"}) for n in _pg_manage})
RULES["pg_reveal_id"] = ({"ids"}, {"ids"})
RULES.update({"pg_messages": ({"view"}, {"manage"}), "pg_message_new": ({"manage"}, {"manage"}),
              "pg_message_edit": ({"view"}, {"manage"}), "pg_revenue": ({"money"}, {"money"}),
              "pg_settle": ({"money"}, {"money"}), "pg_settlement_delete": ({"money"}, {"money", "delete"})})
PG_TENANCY_ACTIONS = {"refund": {"pay"}}
PG_RENT_ACTIONS = {"pay": {"pay"}, "pay-delete": {"pay", "delete"}, "link-ok": {"pay"}, "link-no": {"pay"},
                   "message": {"work"}}
STAY_ACTIONS = {"no-cleaning": {"manage"}, "sc-verify": {"work"}, "sc-reopen": {"work"}, "payment": {"pay"}, "pay-not-received": {"pay"}, "refund": {"pay"}, "no-show": {"pay"}, "charge-stayed": {"pay"}, "charge": {"pay"},
                "delete": {"work", "delete"}}


def caps(user, membership: Membership | None) -> set:
    """What the person may do at the item: their role's permissions (Role table), plus each permission given to them
    there on top (a permission's code is the capability the pages check, e.g. money, ids, delete)."""
    perms = membership.perms() if membership is not None else set()
    if user.is_superuser:
        return all_caps() | ({"money"} & perms)  # the main admin: everything but money, unless it's been given to him
    if membership is None:
        return set()
    return (membership.role_perms() - {"money"}) | perms


def needed(request, url_name: str, kwargs: dict) -> set:
    post = request.method not in ("GET", "HEAD", "OPTIONS")
    if url_name == "stay_action" and post:
        return _page(url_name, STAY_ACTIONS.get(kwargs.get("action", ""), {"work"}))
    if url_name == "pg_tenancy_action" and post:
        return _page("pg_tenancy", PG_TENANCY_ACTIONS.get(kwargs.get("action", ""), {"work"}))
    if url_name == "pg_rent_action" and post:
        return _page("pg_tenancy", PG_RENT_ACTIONS.get(kwargs.get("action", ""), {"work"}))
    if url_name == "pg_file" and kwargs.get("what") == "id":
        return {"ids"}
    if url_name == "export" and post and request.POST.get("include_full_ids"):
        return {"export", "ids"}
    get_caps, post_caps = RULES.get(url_name, ({"view"}, {"work"}))
    return _page(url_name, post_caps if post else get_caps)


def _page(url_name: str, need: set) -> set:
    """A side-menu page (or one of its own pages): its page permission instead of "view"."""
    page = PAGE_OF.get(url_name)
    return (set(need) - {"view"}) | {page} if page else set(need)
RULES["pg_complaint_new"] = ({"work"}, {"work"})  # complaints list / actions: anyone may look, "work" to change

# Money: anyone may open these pages; the pages themselves check money access / ownership (cluster/money.py).
RULES.update({n: ({"view"}, {"view"}) for n in ("money_unlock", "money_lock", "money_access", "money_device")})

# Tickets: anyone who works at the property may raise one, add notes and move it on (the maintenance person may have
# a "view only" role); editing is checked on the page (whoever raised it, whoever has it, or a manager).
RULES.update({n: ({"view"}, {"view"}) for n in ("ticket_list", "ticket_new", "ticket_detail", "ticket_edit", "ticket_file")})
