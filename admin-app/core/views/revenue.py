"""Revenue pages: only for people with money access at the property, once they have opened the amounts with their
own authenticator code (cluster/money.py). There is no separate money password any more (2026-11-29)."""

from datetime import date
from functools import wraps
from urllib.parse import quote

from django.contrib import messages
from django.db.models import Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from cluster import current as cluster_current
from cluster.current import local, name as hotel_name

from .. import gdrive, revenue
from ..forms import SettlementForm
from ..models import AuditLog, Expense, Settlement
from ..services import partner_shares, share_text, today


def _unlocked(request) -> bool:
    """Money access for this property, opened with the person's authenticator code."""
    from cluster import money
    return money.unlocked(request)


def _unlock_url(request) -> str:
    return local("/money/unlock/") + f"?next={quote(request.get_full_path())}"


def revenue_unlocked(view):
    """Other money pages (expenses) need the revenue password too; ask for it, then come back."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not _unlocked(request):
            return redirect(_unlock_url(request))
        return view(request, *args, **kwargs)
    return wrapper


def revenue_page(request, year=None, month_no=None):
    if not _unlocked(request):
        return redirect(_unlock_url(request))
    item = cluster_current.get()
    if item is not None and item.kind != "hotel":
        return redirect("pg_revenue")  # a PG / co-living's money page (rent instead of stays)

    this_month = today().replace(day=1)
    month = this_month
    if year:
        try:
            month = date(year, month_no, 1)
        except ValueError:
            raise Http404
        if month > this_month:
            return redirect("revenue")
    r = revenue.build(month=month)
    months = r.months()
    b = r.ledger[month]
    left = max(b.left, revenue.ZERO)
    shares = partner_shares()
    rooms = revenue.rooms_for_month(r, month)
    rooms_due = sum((x["due_total"] for x in rooms), revenue.ZERO)
    return render(request, "core/revenue.html", {
        "r": r,
        "month": month,
        "mb": b,
        "is_current": month == this_month,
        "past_months": months[1:],
        "rooms": rooms,
        "collected": revenue.collected(month, revenue._add_months(month, 1)),
        "report_link": gdrive.report_link(month),
        "rooms_due": rooms_due,
        "expected": b.received + rooms_due,
        "rent_due": revenue.rent_not_added(r.t),
        "settle": {"amount": round(left), "note": share_text(shares),
                   "split": [(s, s.of(round(left))) for s in shares]},
        "month_links": _month_links(r, month),
        "monthly": revenue.monthly_chart(r),
        "weekly": revenue.weekly_chart(r),
        "types": revenue.bar_rows(r.by_type),
        "sources": revenue.bar_rows(r.by_source),
    })


@revenue_unlocked
def revenue_overall(request):
    """All months together: everything paid, spent, settled and still to come."""
    r = revenue.build("all")
    labels = dict(Expense.Category.choices)
    by_category = [{"label": labels.get(row["category"], row["category"]), "total": row["total"]}
                   for row in Expense.objects.values("category").annotate(total=Sum("amount")).order_by("-total")]
    return render(request, "core/revenue_overall.html", {
        "r": r,
        "by_category": by_category,
        "collected": revenue.collected(),
        "month_links": _month_links(r, None),
    })


def _month_links(r, month) -> list:
    """Tabs at the top of the revenue pages: Overall, then each month (newest first)."""
    return [("Overall", reverse("revenue_overall"), month is None)] + [
        (f"{m:%b %Y}", _month_url(m), m == month) for m, _ in r.months()]


def _month_url(month) -> str:
    return reverse("revenue_month", args=[month.year, month.month])


@require_POST
def revenue_lock(request):
    from cluster import money
    money.lock(request, request.item)
    return redirect("dashboard")


@require_POST
def settle(request):
    """Share out (part of) one month's profit."""
    if not _unlocked(request):
        return redirect("revenue")
    form = SettlementForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter the amount settled (₹0 or more) for a month that has started.")
        return redirect("revenue")
    month = form.cleaned_data["month"]
    b = revenue.build().ledger[month]
    s = Settlement.objects.create(month=month, received_total=b.received, expenses_total=b.expenses,
                                  amount=form.cleaned_data["amount"], notes=form.cleaned_data["notes"])
    AuditLog.record("settlement", f"Settled ₹{s.amount:,.0f} for {month:%B %Y} (received ₹{b.received:,.0f} − "
                                  f"expenses ₹{b.expenses:,.0f}){': ' + s.notes if s.notes else ''}")
    messages.success(request, f"Settled ₹{s.amount:,.0f} for {month:%B %Y}. Left for that month: "
                              f"₹{b.left - s.amount:,.0f}.")
    return redirect(_month_url(month))


@require_POST
def settlement_delete(request, pk):
    if not _unlocked(request):
        return redirect("revenue")
    s = get_object_or_404(Settlement, pk=pk)
    AuditLog.record("settlement", f"Deleted settlement for {s.month:%B %Y} (made {s.at:%d-%m-%Y}): ₹{s.amount:,.0f}")
    s.delete()
    messages.success(request, "Settlement deleted.")
    return redirect(_month_url(s.month))


def _summary_text(month, r, b, collected: dict, link: str) -> str:
    def inr(v):
        return f"₹{v:,.0f}"
    lines = [f"{hotel_name()} — {month:%B %Y}", "",
             f"Received: {inr(b.received)}", f"Expenses: {inr(b.expenses)}", f"Profit: {inr(b.profit)}",
             f"Settled: {inr(b.settled)} · Left: {inr(b.left)}"]
    if collected["total"]:
        modes = ", ".join(f"{name} {inr(v)}" for name, v in collected["by_mode"])
        lines.append(f"Collected (payment dates): {inr(collected['total'])} — {modes}")
    occupancy = f" · Occupancy {r.occupancy}%" if r.occupancy is not None else ""
    lines.append(f"Room-nights sold: {r.in_period.nights}{occupancy}")
    if link:
        lines += ["", f"Full report: {link}"]
    return "\n".join(lines)


@revenue_unlocked
def month_share(request, year, month_no):
    """Open WhatsApp with this month's summary typed in — you pick the chat (e.g. your partner)."""
    from .whatsapp import MOBILE, AppRedirect

    try:
        month = date(year, month_no, 1)
    except ValueError:
        raise Http404
    r = revenue.build(month=month)
    text = _summary_text(month, r, r.ledger[month], revenue.collected(month, revenue._add_months(month, 1)),
                         gdrive.report_link(month))
    AuditLog.record("whatsapp", f"Shared the {month:%B %Y} summary on WhatsApp")
    mobile = bool(MOBILE.search(request.headers.get("User-Agent", "")))
    return AppRedirect(("whatsapp://send?text=" if mobile else "https://web.whatsapp.com/send?text=") + quote(text))


@revenue_unlocked
@require_POST
def month_report(request, year, month_no):
    """Save (or refresh) this month's report in Google Drive."""
    try:
        month = date(year, month_no, 1)
    except ValueError:
        raise Http404
    try:
        gdrive.save_monthly_report(month)
        AuditLog.record("export", f"Saved the {month:%B %Y} report to Google Drive")
        messages.success(request, f"{month:%B %Y} report saved to Google Drive.")
    except gdrive.DriveNotConfigured as exc:
        messages.error(request, str(exc))
    except Exception:
        messages.error(request, "Couldn’t save the report to Google Drive. Please try again.")
    return redirect(_month_url(month))
