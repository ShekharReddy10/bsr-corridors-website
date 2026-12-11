from django.core.paginator import Paginator
from django.db.models import Count, Max, Q, Sum
from django.shortcuts import get_object_or_404, render

from ..models import Guest, Stay, StayGuest
from ..services import phone_regex


def guest_list(request):
    """Find a guest by phone (or name) to add a new booking under the same number."""
    q = request.GET.get("q", "").strip()
    guests = Guest.objects.annotate(stay_count=Count("stays"), last_stay=Max("stays__check_in"))
    companions = []
    if q:
        digits = "".join(c for c in q if c.isdigit())
        cond = Q(name__icontains=q)
        if len(digits) >= 3:
            cond |= Q(phone_key__contains=digits[-10:])
        guests = guests.filter(cond)
        # Guest 2, 3, … of a stay (not saved as guests of their own): found by their phone or name too
        found = Q(name__icontains=q)
        if len(digits) >= 3:
            found |= Q(phone__regex=phone_regex(digits[-10:]))
        companions = (StayGuest.objects.filter(found).exclude(name="", phone="")
                      .select_related("stay__guest", "stay__room").order_by("-stay__check_in")[:25])
    page = Paginator(guests.order_by("-last_stay", "name"), 25).get_page(request.GET.get("page"))
    template = "partials/guest_rows.html" if request.headers.get("HX-Request") else "core/guest_list.html"
    return render(request, template, {"page": page, "q": q, "companions": companions})


def guest_detail(request, pk):
    guest = get_object_or_404(Guest, pk=pk)
    stays = guest.stays.select_related("room", "room__room_type").order_by("-check_in")
    live = stays.live()
    totals = live.aggregate(total=Sum("total_amount"), paid=Sum("amount_paid"))
    total, paid = totals["total"] or 0, totals["paid"] or 0
    return render(request, "core/guest_detail.html", {
        "guest": guest, "stays": stays, "total": total, "paid": paid, "balance": total - paid,
        "nights": sum(s.nights for s in live),
        "id_photos": guest.id_photos.filter(sent=True).prefetch_related("stays"),
        "wa_invoice": _invoice_template() if guest.phone else None,
    })


def _invoice_template():
    from .stays import _invoice_message
    return _invoice_message()
