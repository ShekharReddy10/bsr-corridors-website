"""Day close and the cash drawer: what came in today, what went out, and the cash the desk is holding."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal

from django.utils import timezone

from .models import CashEntry, Expense, Payment, Stay

ZERO = Decimal(0)


def cash_now() -> dict:
    """{"amount", "since" (last count), "count", "pays", "spent", "handed"} — None amount until a first count."""
    last = CashEntry.objects.filter(kind=CashEntry.Kind.COUNT).order_by("-at").first()
    if last is None:
        return {"amount": None, "since": None}
    pays = sum(Payment.objects.filter(mode=Stay.PaymentMode.CASH, created_at__gt=last.at)
               .exclude(stay__status__in=[Stay.Status.CANCELLED, Stay.Status.TRANSFERRED])
               .values_list("amount", flat=True), ZERO)
    spent = sum(Expense.objects.filter(payment_mode=Stay.PaymentMode.CASH, created_at__gt=last.at)
                .values_list("amount", flat=True), ZERO)
    handed = sum(CashEntry.objects.filter(kind=CashEntry.Kind.HANDOVER, at__gt=last.at)
                 .values_list("amount", flat=True), ZERO)
    return {"amount": last.amount + pays - spent - handed, "since": last.at, "count": last.amount,
            "pays": pays, "spent": spent, "handed": handed}


@dataclass
class Day:
    day: date
    arrived: list = field(default_factory=list)
    left: list = field(default_factory=list)
    no_shows: list = field(default_factory=list)
    payments: list = field(default_factory=list)
    by_mode: dict = field(default_factory=dict)
    collected: Decimal = ZERO
    refunds: Decimal = ZERO
    expenses: list = field(default_factory=list)
    spent: Decimal = ZERO
    spent_cash: Decimal = ZERO
    handovers: list = field(default_factory=list)
    due_in_house: Decimal = ZERO
    due_left_today: Decimal = ZERO
    in_house: int = 0


def day_close(day: date) -> Day:
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(day, time.min), tz)
    end = timezone.make_aware(datetime.combine(day, time.max), tz)
    d = Day(day=day)
    stays = Stay.objects.select_related("guest", "room")
    d.arrived = list(stays.filter(checked_in_at__range=(start, end)).order_by("room__number"))
    left = list(stays.filter(checked_out_at__range=(start, end)).order_by("room__number"))
    d.no_shows = [s for s in left if s.no_show]
    d.left = [s for s in left if not s.no_show]
    d.payments = list(Payment.objects.filter(date=day).exclude(stay__status__in=[Stay.Status.CANCELLED, Stay.Status.TRANSFERRED])
                      .select_related("stay__guest", "stay__room").order_by("pk"))
    modes, by_mode = dict(Stay.PaymentMode.choices), defaultdict(Decimal)
    for p in d.payments:
        if p.amount < 0:
            d.refunds += -p.amount
        by_mode[modes.get(p.mode, "Not given")] += p.amount
        d.collected += p.amount
    d.by_mode = dict(sorted(by_mode.items(), key=lambda kv: -kv[1]))
    d.expenses = list(Expense.objects.filter(date=day).order_by("pk"))
    d.spent = sum((e.amount for e in d.expenses), ZERO)
    d.spent_cash = sum((e.amount for e in d.expenses if e.payment_mode == Stay.PaymentMode.CASH), ZERO)
    d.handovers = list(CashEntry.objects.filter(kind=CashEntry.Kind.HANDOVER, at__range=(start, end)))
    in_house = list(stays.filter(status=Stay.Status.CHECKED_IN))
    d.in_house = len(in_house)
    d.due_in_house = sum((max(s.balance, ZERO) for s in in_house), ZERO)
    d.due_left_today = sum((max(s.balance, ZERO) for s in d.left), ZERO)
    return d


def summary_text(d: Day, hotel: str, cash: dict) -> str:
    """The day's close as a WhatsApp message to the owner."""
    m = lambda v: f"₹{v:,.0f}"  # noqa: E731
    lines = [f"*{hotel} — day close {d.day:%a %d-%m-%Y}*", "",
             f"Check-ins: {len(d.arrived)} · Check-outs: {len(d.left)}" + (f" · No-shows: {len(d.no_shows)}" if d.no_shows else ""),
             f"In-house tonight: {d.in_house}", "",
             f"Collected: {m(d.collected)}"]
    lines += [f"  {k}: {m(v)}" for k, v in d.by_mode.items()]
    if d.refunds:
        lines.append(f"  (refunds given: {m(d.refunds)})")
    lines += [f"Expenses: {m(d.spent)}" + (f" (cash {m(d.spent_cash)})" if d.spent_cash else "")]
    if d.handovers:
        lines.append("Cash handed over: " + ", ".join(f"{m(h.amount)}{' to ' + h.to if h.to else ''}" for h in d.handovers))
    if cash.get("amount") is not None:
        lines.append(f"Cash with the desk now: {m(cash['amount'])}")
    lines += ["", f"Balance due — in-house: {m(d.due_in_house)} · left today: {m(d.due_left_today)}"]
    return "\n".join(lines)
