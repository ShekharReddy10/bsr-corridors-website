"""The app's look: "glass" (frosted see-through panels, the property's colours glowing behind) or "classic" (the
earlier light design). Chosen per device (a cookie), so anyone can switch back at any time."""

from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme

LOOKS = ("glass", "classic")
DEFAULT = "glass"
COOKIE = "ui"


def current(request) -> str:
    look = request.COOKIES.get(COOKIE, DEFAULT)
    return look if look in LOOKS else DEFAULT


def set_look(request):
    look = request.GET.get("to", DEFAULT)
    nxt = request.GET.get("next") or "/"
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        nxt = "/"
    response = redirect(nxt)
    response.set_cookie(COOKIE, look if look in LOOKS else DEFAULT, max_age=3 * 365 * 24 * 3600, samesite="Lax",
                        secure=request.is_secure())
    return response
