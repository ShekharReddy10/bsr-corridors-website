"""Transfers & dues: guests transferred between our properties, and the money the properties owe each other."""

import logging
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils.dateparse import parse_date

from cluster import current, dues
from cluster.models import Due, Item

from ..middleware import user_name
from ..models import AuditLog, Stay

log = logging.getLogger(__name__)


def _amount(value) -> Decimal | None:
    try:
        n = Decimal(str(value or "").replace(",", "").replace("₹", "").strip())
    except InvalidOperation:
        return None
    return n.quantize(Decimal("0.01")) if n > 0 else None


def _tell(other: Item, here: Item, actor, what: str) -> None:
    """The other property's owners and managers hear about it (no amounts: they see those once unlocked)."""
    from tickets.services import tell_owners_and_managers
    tell_owners_and_managers(other, actor, f"💸 {here.name}: {what} — see Transfers & dues", f"{other.prefix}dues/")


def _transfers(item: Item) -> tuple[list, list]:
    """Guests sent from here to our other hotels, and guests sent here from them (latest first)."""
    sent = list(Stay.objects.exclude(transfer_item="").select_related("guest", "room").order_by("-check_in")[:30])
    names = {i.code: i for i in Item.objects.all()}
    for s in sent:
        s.to_item = names.get(s.transfer_item)
    came = []
    for other in dues.transfer_targets(item):
        try:
            with current.using(other):
                for s in (Stay.objects.filter(transfer_item=item.code).select_related("guest", "room")
                          .order_by("-check_in")[:30]):
                    s.from_item = other
                    came.append(s)
        except Exception:
            log.exception("Couldn't read transfers from %s", other.code)
    came.sort(key=lambda s: s.check_in, reverse=True)
    return sent, came[:30]


def dues_page(request):
    item = request.item
    who = user_name(request.user)
    if request.method == "POST":
        action = request.POST.get("action", "")
        other = Item.objects.filter(code=request.POST.get("other", ""), archived=False).exclude(pk=item.pk).first()
        if action == "delete":
            d = Due.objects.filter(pk=request.POST.get("pk") or 0, added_at=item, settled_at__isnull=True).first()
            if d is None:
                messages.error(request, "Only an open entry recorded here can be deleted.")
            elif "delete" not in request.caps:
                messages.error(request, "Deleting needs the Delete permission.")
            else:
                other = d.creditor if d.debtor_id == item.pk else d.debtor
                AuditLog.record("dues", f"Deleted: {d.debtor} owes {d.creditor} ₹{d.amount:,.0f} ({d.reason or d.get_kind_display()})")
                d.delete()
                _tell(other, item, request.user, "an entry between your properties was deleted")
                messages.success(request, "Entry deleted.")
            return redirect("property_dues")
        if other is None:
            messages.error(request, "Choose the other property.")
            return redirect("property_dues")
        if action == "add":
            amount = _amount(request.POST.get("amount"))
            kind = request.POST.get("kind", Due.Kind.OTHER)
            if kind not in (Due.Kind.EXPENSE, Due.Kind.OTHER, Due.Kind.TRANSFER):
                kind = Due.Kind.OTHER
            reason = request.POST.get("reason", "").strip()
            we_owe = request.POST.get("direction") == "we_owe"
            if amount is None:
                messages.error(request, "Enter an amount above ₹0.")
            elif not reason:
                messages.error(request, "Write what it is for.")
            else:
                d = dues.add(debtor=item if we_owe else other, creditor=other if we_owe else item, amount=amount,
                             kind=kind, reason=reason, at=item, by=who, day=parse_date(request.POST.get("day") or ""))
                AuditLog.record("dues", f"{d.debtor} owes {d.creditor} ₹{amount:,.0f} — {reason}")
                _tell(other, item, request.user, f"{'we owe you' if we_owe else 'you owe us'} for “{reason[:60]}”")
                messages.success(request, f"Saved: {d.debtor} owes {d.creditor} ₹{amount:,.0f}.")
        elif action in ("pay", "settle"):
            owe = dues.balance(item, other)
            if action == "settle":
                amount, we_paid = abs(owe), owe > 0
            else:
                amount, we_paid = _amount(request.POST.get("amount")), request.POST.get("direction") == "we_paid"
            if not amount:
                messages.error(request, "Nothing to settle." if action == "settle" else "Enter an amount above ₹0.")
            else:
                payer, payee = (item, other) if we_paid else (other, item)
                dues.add(debtor=payee, creditor=payer, amount=amount, kind=Due.Kind.PAYMENT,
                         reason=request.POST.get("reason", "").strip() or f"Paid by {payer.name}", at=item, by=who)
                closed = dues.close_if_square(item, other, who)
                AuditLog.record("dues", f"{payer} paid {payee} ₹{amount:,.0f}{' — all settled' if closed else ''}")
                _tell(other, item, request.user, "all settled between your properties" if closed
                      else f"payment recorded ({'we paid you' if we_paid else 'you paid us'})")
                messages.success(request, f"All settled with {other.name}." if closed
                                 else f"Payment of ₹{amount:,.0f} recorded.")
        return redirect("property_dues")

    sent, came = _transfers(item) if item.kind == Item.Kind.HOTEL else ([], [])
    mine = Due.objects.filter(Q(debtor=item) | Q(creditor=item)).select_related("debtor", "creditor", "stay_item", "added_at")
    rows = dues.summary(item)
    return render(request, "core/dues.html", {
        "rows": rows,
        "we_owe": sum((r["balance"] for r in rows if r["balance"] > 0), Decimal(0)),
        "owed_to_us": sum((-r["balance"] for r in rows if r["balance"] < 0), Decimal(0)),
        "open": [d for d in mine if d.settled_at is None],
        "settled": [d for d in mine if d.settled_at is not None][:30],
        "others": dues.others(item), "sent": sent, "came": came,
        "kinds": [(Due.Kind.EXPENSE, Due.Kind.EXPENSE.label), (Due.Kind.OTHER, Due.Kind.OTHER.label),
                  (Due.Kind.TRANSFER, Due.Kind.TRANSFER.label)],
        "can_delete": "delete" in request.caps,
    })
