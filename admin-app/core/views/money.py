"""Seeing a property's money: unlock (the person's own authenticator code), lock, and the Money access
page where the property's owner decides who may see it. The rules are in cluster/money.py."""

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from cluster import money
from cluster.current import local, using
from cluster.models import Activity, Membership, MoneyAuth

from ..models import AuditLog
from .auth import _client_ip

R = Membership.Role


def _name(user) -> str:
    return user.get_full_name() or user.username


def _next(request) -> str:
    nxt = request.POST.get("next") or request.GET.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return nxt
    return local("/pg/revenue/" if request.item.kind != "hotel" else "/revenue/")


def _code_problem(request, auth, hint: str = "") -> str:
    """Check the typed code; what's wrong with it, or "". Wrong tries are counted together for every page that asks."""
    fail_key = f"money-fail:{_client_ip(request)}:{auth.item.code}:{auth.user_id}"
    problem = ""
    if cache.get(fail_key, 0) >= settings.LOGIN_MAX_ATTEMPTS:
        problem = f"Too many wrong tries. Try again in {settings.LOGIN_LOCKOUT_SECONDS // 60} minutes."
    elif not money.check_code(auth, request.POST.get("code", "")):
        problem = f"That code isn’t right — type the current one from your authenticator app.{hint}"
    if problem:
        cache.set(fail_key, cache.get(fail_key, 0) + 1, settings.LOGIN_LOCKOUT_SECONDS)
    else:
        cache.delete(fail_key)
    return problem


def _key_text(auth) -> str:
    return " ".join(auth.secret[i:i + 4] for i in range(0, len(auth.secret), 4))


def unlock(request):
    """Ask for the person's 6-digit authenticator code (setting the authenticator up the first time). No separate
    money password: the login plus their own phone's code is enough (decided with the user, 2026-11-29)."""
    item, user = request.item, request.user
    if not money.has_access(user, item):
        owners = [m.user.get_full_name() or m.user.get_username()
                  for m in money.controllers(item).select_related("user")]
        return render(request, "core/money_unlock.html", {"no_access": True, "may_manage": money.may_manage(user, item),
                                                          "owners": owners})
    if money.unlocked(request):
        return redirect(_next(request))
    auth = money.auth_for(user, item, create=True)
    setting_up = not auth.ready
    if setting_up and not auth.secret:
        auth.secret = money.new_secret()
        auth.save(update_fields=["secret"])
    if request.method == "POST":
        problem = _code_problem(request, auth)
        if problem:
            messages.error(request, problem)
            return redirect(request.get_full_path())
        if setting_up:
            auth.confirmed_at, auth.reset_by, auth.reset_at = timezone.now(), "", None
            auth.save(update_fields=["confirmed_at", "reset_by", "reset_at"])
            AuditLog.record("money_access", f"{_name(user)} set up their authenticator for the money pages")
        money.unlock(request, item)
        AuditLog.record("money_unlock", f"Amounts opened by {_name(user)} (for {money.UNLOCK_SECONDS // 3600} hours)")
        return redirect(_next(request))
    uri = money.setup_uri(auth) if setting_up else ""
    return render(request, "core/money_unlock.html", {
        "setting_up": setting_up,
        "qr": money.qr_svg(uri) if uri else "", "secret": _key_text(auth) if setting_up else "",
        "reset": auth if auth.reset_at else None, "next": _next(request),
        "hours": money.UNLOCK_SECONDS // 3600,
    })


@never_cache
def device(request):
    """Put the person's own authenticator on another phone or tablet: their QR code again, only after a current code
    from a device that already has it (decided with the user, 2026-12-15). Only ever their own — nobody can show
    someone else's. The QR code is in the answer to the code itself: reloading or coming back asks again."""
    item, user = request.item, request.user
    auth = money.auth_for(user, item)
    if not money.has_access(user, item) or auth is None or not auth.ready:
        return redirect("money_unlock")  # no access, or not set up yet: that page says what to do
    shown = False
    if request.method == "POST":
        problem = _code_problem(request, auth, " Each code works once: if you just used it, wait for the next one.")
        if problem:
            messages.error(request, problem)
            return redirect("money_device")
        shown = True
        AuditLog.record("money_access", f"{_name(user)} showed their authenticator’s QR code again, to add a device")
    return render(request, "core/money_device.html", {
        "shown": shown, "qr": money.qr_svg(money.setup_uri(auth)) if shown else "",
        "secret": _key_text(auth) if shown else ""})


def reset_auth(auth, by) -> None:
    """The main admin resets someone's authenticator at a property; it's in the property's log and the group's."""
    money.reset(auth, _name(by))
    with using(auth.item):  # the property's own log, also when done from Users & access
        AuditLog.record("money_access", f"Authenticator of {_name(auth.user)} reset by the main admin ({_name(by)})")
    Activity.record("access", f"{auth.item.name}: authenticator of {_name(auth.user)} reset", auth.item)


@require_POST
def lock(request):
    money.lock(request, request.item)
    messages.info(request, "Amounts hidden again.")
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect(local("/"))


def access(request):
    """Who may see this property's money (and who its owners are). Changed by an owner with their authenticator
    code; before the property has such an owner, by the main admin (to name the first one)."""
    item, user = request.item, request.user
    manage = money.may_manage(user, item)
    if not (manage or user.is_superuser or money.has_access(user, item)):
        messages.error(request, "Only the property’s owners can see who has money access.")
        return redirect(local("/"))
    controlled = money.controlled(item)
    members = list(Membership.objects.filter(item=item).select_related("user").order_by("user__username"))
    auths = {a.user_id: a for a in MoneyAuth.objects.filter(item=item)}
    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "reset-auth":  # the main admin only (decided with the user): logged, and the person is told
            if not user.is_superuser:
                messages.error(request, "Only the main admin can reset an authenticator.")
                return redirect("money_access")
            a = get_object_or_404(MoneyAuth, pk=request.POST.get("auth"), item=item)
            reset_auth(a, user)
            messages.success(request, f"{_name(a.user)}’s authenticator is reset — they set it up again at their next "
                                      "unlock. This is in the property’s log.")
            return redirect("money_access")
        if not manage:
            messages.error(request, "Only an owner of this property (with their authenticator) can change this.")
            return redirect("money_access")
        if controlled:
            mine = money.auth_for(user, item)
            if mine is None or not money.check_code(mine, request.POST.get("code", "")):
                messages.error(request, "Confirm with the current code from your authenticator app.")
                return redirect("money_access")
        changes = []
        if action == "add-me" and user.is_superuser and not controlled:
            m, _ = Membership.objects.update_or_create(user=user, item=item, defaults={"role": R.OWNER})
            m.grant("money", by=_name(user))
            changes.append(f"{_name(user)}: owner with money access")
        else:
            plan = []
            for m in members:
                owner = request.POST.get(f"owner-{m.pk}") == "1"
                has_money = request.POST.get(f"money-{m.pk}") == "1" or owner  # owners always see the money
                role = R.OWNER if owner else (R.MANAGER if m.role == R.OWNER else m.role)
                if (role, has_money) != (m.role, m.money_access):
                    changes.append(f"{_name(m.user)}: {'owner' if owner else m.get_role_display().lower()}"
                                   f"{', money access' if has_money else ', no money access'}")
                plan.append((m, role, has_money))
            ready = {a.user_id for a in auths.values() if a.ready}
            if controlled and not any(role == R.OWNER and has_money and m.user_id in ready for m, role, has_money in plan):
                messages.error(request, "Keep at least one owner with money access and an authenticator.")
                return redirect("money_access")
            for m, role, has_money in plan:
                if m.role != role:
                    m.role = role
                    m.save(update_fields=["role"])
                m.grant("money", has_money, by=_name(user))
        if changes:
            AuditLog.record("money_access", f"Money access changed by {_name(user)}: {'; '.join(changes)}")
            Activity.record("access", f"{item.name}: money access — {'; '.join(changes)}", item)
            messages.success(request, "Money access saved.")
        else:
            messages.info(request, "Nothing changed.")
        return redirect("money_access")
    rows = [{"m": m, "auth": auths.get(m.user_id)} for m in members]
    return render(request, "core/money_access.html", {
        "rows": rows, "manage": manage, "controlled": controlled, "is_admin": user.is_superuser,
        "admin_member": any(m.user_id == user.pk for m in members),
    })
