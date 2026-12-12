"""Money between our properties (cluster.models.Due): who owes whom, from one property's side.

A positive balance means `item` owes `other`; negative means `other` owes `item`. A payment is an entry the other way
round, so it brings the balance down; when nothing is left between the two, their open entries are closed (settled)."""

from decimal import Decimal

from django.db.models import Q, Sum
from django.utils import timezone

from .models import Due, Item


def transfer_targets(item: Item) -> list[Item]:
    """Where a guest can be transferred: our other properties of the same type (a hotel → only hotels)."""
    return list(Item.objects.filter(kind=item.kind, archived=False).exclude(pk=item.pk).order_by("sort_order", "name"))


def others(item: Item) -> list[Item]:
    """Every other property (money can be owed between a hotel and a PG too, e.g. a shared expense)."""
    return list(Item.objects.filter(archived=False).exclude(pk=item.pk).order_by("sort_order", "name"))


def between(item: Item, other: Item):
    return Due.objects.filter(Q(debtor=item, creditor=other) | Q(debtor=other, creditor=item))


def balance(item: Item, other: Item) -> Decimal:
    open_ = between(item, other).filter(settled_at__isnull=True)
    owe = open_.filter(debtor=item).aggregate(s=Sum("amount"))["s"] or Decimal(0)
    owed = open_.filter(debtor=other).aggregate(s=Sum("amount"))["s"] or Decimal(0)
    return owe - owed


def summary(item: Item) -> list[dict]:
    """Each property this one has open entries with: {"other", "balance", "count"} — biggest amounts first."""
    open_ = Due.objects.filter(Q(debtor=item) | Q(creditor=item), settled_at__isnull=True).select_related("debtor", "creditor")
    rows: dict[int, dict] = {}
    for d in open_:
        other = d.creditor if d.debtor_id == item.pk else d.debtor
        row = rows.setdefault(other.pk, {"other": other, "balance": Decimal(0), "count": 0})
        row["balance"] += d.amount if d.debtor_id == item.pk else -d.amount
        row["count"] += 1
    return sorted(rows.values(), key=lambda r: -abs(r["balance"]))


def add(*, debtor: Item, creditor: Item, amount: Decimal, kind: str, reason: str, at: Item, by: str, day=None,
        stay_item: Item | None = None, stay_id: int | None = None) -> Due:
    if debtor.pk == creditor.pk:
        raise ValueError("Choose another property.")
    if amount <= 0:
        raise ValueError("Enter an amount above ₹0.")
    return Due.objects.create(debtor=debtor, creditor=creditor, amount=amount, kind=kind, reason=reason[:200],
                              day=day or timezone.localdate(), added_at=at, by=by[:60], stay_item=stay_item,
                              stay_id=stay_id)


def close_if_square(item: Item, other: Item, by: str) -> int:
    """Nothing left between the two: their open entries are settled. Returns how many were closed."""
    if balance(item, other) != 0:
        return 0
    return between(item, other).filter(settled_at__isnull=True).update(settled_at=timezone.now(), settled_by=by[:60])
