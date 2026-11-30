from datetime import timedelta
from urllib.parse import quote

from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.dateparse import parse_date

from cluster.current import local, name as hotel_name

from .. import cash
from ..models import CashEntry
from ..services import today
from .revenue import _unlock_url, _unlocked
from .stays import _money_in


def day_close(request):
    """One screen for the end of the day: check-ins / outs, money in by mode, expenses, cash with the desk — and
    the whole thing as one WhatsApp message to the owner."""
    if not _unlocked(request):
        return redirect(_unlock_url(request))
    by = request.user.get_full_name() or request.user.get_username()
    if request.method == "POST":
        amount = _money_in(request.POST.get("amount"), None)
        kind = request.POST.get("kind")
        if amount is None or kind not in CashEntry.Kind.values:
            messages.error(request, "Enter the amount.")
        else:
            CashEntry.objects.create(kind=kind, amount=amount, to=request.POST.get("to", "").strip()[:60], by=by,
                                     note=request.POST.get("note", "").strip()[:200])
            messages.success(request, f"Cash {'counted' if kind == 'count' else 'handed over'}: ₹{amount:,.0f}.")
        return redirect(local("/day/") + (f"?d={request.POST.get('d')}" if request.POST.get("d") else ""))
    t = today()
    day = parse_date(request.GET.get("d") or "") or t
    day = min(day, t)
    d = cash.day_close(day)
    now = cash.cash_now()
    text = cash.summary_text(d, hotel_name(), now if day == t else {})
    return render(request, "core/day_close.html", {
        "d": d, "today": t, "prev": day - timedelta(days=1), "next": day + timedelta(days=1) if day < t else None,
        "cash": now, "entries": CashEntry.objects.all()[:10], "text": text,
        "wa_url": "https://wa.me/?text=" + quote(text),
    })
