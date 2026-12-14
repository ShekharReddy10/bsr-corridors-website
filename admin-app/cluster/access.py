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
    """Everything the main admin may do (all but money)."""
    from .models import Permission
    return (set(Permission.objects.values_list("code", flat=True)) - {"money"}) | {"settings"}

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
        return STAY_ACTIONS.get(kwargs.get("action", ""), {"work"})
    if url_name == "pg_tenancy_action" and post:
        return PG_TENANCY_ACTIONS.get(kwargs.get("action", ""), {"work"})
    if url_name == "pg_rent_action" and post:
        return PG_RENT_ACTIONS.get(kwargs.get("action", ""), {"work"})
    if url_name == "pg_file" and kwargs.get("what") == "id":
        return {"ids"}
    if url_name == "export" and post and request.POST.get("include_full_ids"):
        return {"export", "ids"}
    get_caps, post_caps = RULES.get(url_name, ({"view"}, {"work"}))
    return post_caps if post else get_caps
RULES["pg_complaint_new"] = ({"work"}, {"work"})  # complaints list / actions: anyone may look, "work" to change

# Money: anyone may open these pages; the pages themselves check money access / ownership (cluster/money.py).
RULES.update({n: ({"view"}, {"view"}) for n in ("money_unlock", "money_lock", "money_access")})

# Tickets: anyone who works at the property may raise one, add notes and move it on (the maintenance person may have
# a "view only" role); editing is checked on the page (whoever raised it, whoever has it, or a manager).
RULES.update({n: ({"view"}, {"view"}) for n in ("ticket_list", "ticket_new", "ticket_detail", "ticket_edit", "ticket_file")})
