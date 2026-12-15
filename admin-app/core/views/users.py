"""Logins: one per person for the whole cluster (Cluster → Users, admin only), with a role at each cluster item, and
"Change my password" for everyone. Money pages also need the person's own authenticator code."""

from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.shortcuts import get_object_or_404, redirect, render

from cluster.models import Activity, Item, Membership, MoneyAuth, Permission, Role
from cluster.views import group_page


MIN_LENGTH = 10


def admin_only(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_superuser:
            messages.error(request, "Only the main admin can manage logins.")
            return redirect("cluster_home")
        return view(request, *args, **kwargs)
    return wrapper


def _password_problem(password: str, confirm: str) -> str:
    if len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters for the password."
    if password != confirm:
        return "The two passwords don’t match."
    return ""


def _name(u) -> str:
    return u.get_full_name() or u.username


def _role_names() -> dict[str, str]:
    return {"": "No role", **dict(Role.objects.values_list("code", "name"))}


def _role_label(m, names: dict | None = None) -> str:
    return (names or _role_names()).get(m.role, m.role)


@group_page("group_users")
def users(request):
    """Every login, with where each can work; "Add a login" opens the new person's page to give access."""
    User = get_user_model()
    if request.method == "POST" and request.POST.get("action") == "add":
        username = request.POST.get("username", "").strip().lower()
        name = request.POST.get("name", "").strip()[:150]
        problem = _password_problem(request.POST.get("password", ""), request.POST.get("confirm", ""))
        if not username or not username.replace(".", "").replace("_", "").isalnum():
            messages.error(request, "Pick a username with letters and numbers only, e.g. satish.")
        elif User.objects.filter(username=username).exists():
            messages.error(request, f"“{username}” is already taken.")
        elif problem:
            messages.error(request, problem)
        else:
            u = User.objects.create_user(username, password=request.POST["password"], first_name=name)
            Activity.record("access", f"Login created for {name or username} ({username})")
            messages.success(request, f"Login created for {_name(u)}. Now choose where they can work. Share the "
                                      "password with them privately.")
            return redirect("user_detail", pk=u.pk)
        return redirect("users")
    people = list(User.objects.order_by("-is_superuser", "-is_active", "first_name", "username"))
    held: dict = {}
    for m in Membership.objects.select_related("item").order_by("item__sort_order", "item__name"):
        held.setdefault(m.user_id, []).append(m)
    names = _role_names()
    extra: dict = {}
    for m_id, perm in Membership.objects.values_list("pk", "grants__permission__name"):
        if perm:
            extra.setdefault(m_id, []).append(perm)
    for u in people:
        u.places = [(m.item, _role_label(m, names), extra.get(m.pk, [])) for m in held.get(u.pk, [])]
    return render(request, "cluster/users.html", {"users": people, "min_length": MIN_LENGTH,
                                                  "role_count": Role.objects.count()})


def _authenticators(u) -> list[dict]:
    """The person's authenticator at each property where they have money access (or still have one set up)."""
    auths = {a.item_id: a for a in MoneyAuth.objects.filter(user=u)}
    held = {m.item_id: m for m in Membership.objects.filter(user=u)}
    rows = []
    for i in Item.objects.filter(archived=False).order_by("sort_order", "name"):
        a, m = auths.get(i.pk), held.get(i.pk)
        has_money = bool(m and m.money_access)
        if has_money or (a and a.ready):
            rows.append({"item": i, "auth": a, "has_money": has_money})
    return rows


@group_page("group_users")
def user_detail(request, pk):
    """One person: their details, the properties they can open with their role there, the permissions given to
    them (on top of the role — or with no role at all). A picker like Django admin's."""
    from cluster import money
    User = get_user_model()
    u = get_object_or_404(User, pk=pk)
    by = _name(request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        if u.is_superuser and not request.user.is_superuser:
            messages.error(request, "Only the main admin can change the main admin’s login.")
            return redirect("user_detail", pk=u.pk)
        if action == "access" and u == request.user and not request.user.is_superuser:
            messages.error(request, "You can’t change your own access — ask the main admin.")
            return redirect("user_detail", pk=u.pk)
        if action == "reset-auth":  # the main admin only, as on the property's Money access page
            if not request.user.is_superuser:
                messages.error(request, "Only the main admin can reset an authenticator.")
                return redirect("user_detail", pk=u.pk)
            from .money import reset_auth
            a = get_object_or_404(MoneyAuth.objects.select_related("item", "user"), pk=request.POST.get("auth"),
                                  user=u, item__archived=False)
            reset_auth(a, request.user)
            messages.success(request, f"{_name(u)}’s authenticator for {a.item.name} is reset — they set it up again "
                                      "at their next unlock. This is in the property’s log.")
            return redirect("user_detail", pk=u.pk)
        if action == "details":
            name = " ".join(request.POST.get("first_name", "").split())[:150]
            email = request.POST.get("email", "").strip()[:254]
            if not name:
                messages.error(request, "Type their name.")
            else:
                u.first_name, u.last_name, u.email = name, "", email
                u.save(update_fields=["first_name", "last_name", "email"])
                Activity.record("access", f"Details changed for {u.username}: {name}{f' · {email}' if email else ''}")
                messages.success(request, "Details saved.")
        elif action == "access" and not u.is_superuser:
            _save_access(u, request.POST, by=by)
            if request.user.is_superuser:
                _save_group(u, request.POST.getlist("group"))
            messages.success(request, f"Access saved for {_name(u)}.")
        elif action in {"reset", "toggle"} and u != request.user:
            if action == "reset":
                problem = _password_problem(request.POST.get("password", ""), request.POST.get("confirm", ""))
                if problem:
                    messages.error(request, problem)
                else:
                    u.set_password(request.POST["password"])
                    u.save()
                    Activity.record("access", f"Password reset for {_name(u)}")
                    messages.success(request, f"New password set for {_name(u)}.")
            else:
                u.is_active = not u.is_active
                u.save(update_fields=["is_active"])
                state = "switched on" if u.is_active else "switched off"
                Activity.record("access", f"Login {state} for {_name(u)}")
                messages.success(request, f"Login {state} for {_name(u)}.")
        return redirect("user_detail", pk=u.pk)

    items = list(Item.objects.order_by("archived", "sort_order", "name"))
    held = {m.item_id: m for m in Membership.objects.filter(user=u)}
    perms = list(Permission.objects.exclude(kind=Permission.Kind.GROUP))
    controlled = {i.pk for i in items if money.controlled(i)}
    roles = list(Role.objects.prefetch_related("permissions"))
    mine = set(u.group_permissions.values_list("code", flat=True))
    group = [(p, p.code in mine) for p in Permission.objects.filter(kind=Permission.Kind.GROUP)]
    gives = {r.code: [p.name for p in r.permissions.all()] for r in roles}
    rows, groups, fixed = [], [], []
    for i in items:
        m = held.get(i.pk)
        own = m.own_perms() if m else set()
        owner_locked = i.pk in controlled and m is not None and m.role == Membership.Role.OWNER
        rows.append({"item": i, "m": m, "owner_locked": owner_locked, "controlled": i.pk in controlled,
                     "choice": "none" if m is None else (m.role or "only"),
                     "gives": gives.get(m.role, []) if m else []})
        options = []
        for p in perms:
            if p.owner_controlled and i.pk in controlled:
                fixed.append((i, p, p.code in own))  # given by the owner, on its Money access page
                continue
            options.append((f"{i.pk}:{p.code}", p.name, p.code in own))
        groups.append((i, options))
    return render(request, "cluster/user_detail.html", {
        "u": u, "rows": rows, "roles": roles, "groups": groups, "fixed": fixed, "perms": perms, "group": group,
        "authenticators": _authenticators(u),
        "can_edit": request.user.is_superuser or (not u.is_superuser and u != request.user),
        "min_length": MIN_LENGTH})


def _access_text(m) -> str:
    if m is None:
        return "no access"
    names = dict(Permission.objects.values_list("code", "name"))
    extra = [names.get(code, code).lower() for code in sorted(m.own_perms())]
    return _role_label(m) + (f" + {', '.join(extra)}" if extra else "")


def _save_access(user, data, by: str = "") -> None:
    """Per property: role-<id> is "none" (no access), "only" (no role, only the permissions given) or a role; the
    permissions given are the picked "perms" values (<property id>:<code>). Picking a permission at a property with
    no access gives access with no role. Once a property's owner has an authenticator, its owners and owner-given
    permissions (money) are changed only by them (Money access page). The group's log says what changed."""
    from cluster import money
    roles = set(Role.objects.values_list("code", flat=True))
    picked: dict[int, set] = {}
    for value in data.getlist("perms"):
        pk, _, code = value.partition(":")
        if pk.isdigit():
            picked.setdefault(int(pk), set()).add(code)
    perms = list(Permission.objects.exclude(kind=Permission.Kind.GROUP))
    changes = []
    for item in Item.objects.all():
        choice = data.get(f"role-{item.pk}")
        if choice is None:
            continue  # not on the form (e.g. owners of a property its owners control)
        controlled = money.controlled(item)
        existing = Membership.objects.filter(user=user, item=item).first()
        before = _access_text(existing)
        if controlled and ((existing is not None and existing.role == Membership.Role.OWNER)
                           or choice == Membership.Role.OWNER):
            continue  # owners of a property its owners control: only they change them (Money access page)
        wanted = {p.code for p in perms if p.code in picked.get(item.pk, set())
                  and not (p.owner_controlled and controlled)}
        if choice == "none" and wanted:
            choice = "only"  # a permission given: they can open the property for it, with no role
        if choice == "none":
            if existing is not None and existing.money_access and controlled:
                continue  # someone the owner gave money access to: the owner removes them
            Membership.objects.filter(user=user, item=item).delete()
            after = "no access"
        elif choice == "only" or choice in roles:
            role = Membership.Role.NONE if choice == "only" else choice
            m, _ = Membership.objects.update_or_create(user=user, item=item, defaults={"role": role})
            for perm in perms:  # every permission in the table: given or not
                if perm.owner_controlled and controlled:
                    continue  # the owner gives this one now (Money access page)
                m.grant(perm.code, perm.code in wanted, by=by)
            after = _access_text(m)
        else:
            continue
        if after != before:
            changes.append(f"{item.name}: {before} → {after}")
    if changes:
        Activity.record("access", f"Access for {_name(user)} — {'; '.join(changes)}")


def _save_group(user, picked: list[str]) -> None:
    """The group pages (Overview, Config, Users & access…) given to the person — by the main admin only."""
    before = set(user.group_permissions.values_list("code", flat=True))
    wanted = Permission.objects.filter(kind=Permission.Kind.GROUP, code__in=picked)
    after = set(wanted.values_list("code", flat=True))
    if after != before:
        for p in Permission.objects.filter(kind=Permission.Kind.GROUP):
            (p.users.add if p.code in after else p.users.remove)(user)
        names = dict(Permission.objects.filter(kind=Permission.Kind.GROUP).values_list("code", "name"))
        listed = lambda codes: ", ".join(sorted(names[c] for c in codes)) or "none"  # noqa: E731
        Activity.record("access", f"Group pages for {_name(user)}: {listed(before)} → {listed(after)}")


def _new_code(name: str) -> str:
    """A code for a new role, from its name: "Night desk" → night_desk (unique, at most 12 characters)."""
    import re
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:12] or "role"
    code, n = base, 2
    while Role.objects.filter(code=code).exists() or code in {"none", "only"}:
        suffix = str(n)
        code, n = base[:12 - len(suffix)] + suffix, n + 1
    return code


@group_page("group_users")
def roles(request):
    """Roles: each a named set of permissions, given to a person at a property (Users & access → a person)."""
    if request.method == "POST":
        name = " ".join(request.POST.get("name", "").split())[:60]
        if not name:
            messages.error(request, "Give the role a name.")
        elif Role.objects.filter(name__iexact=name).exists():
            messages.error(request, f"There's already a role “{name}”.")
        else:
            r = Role.objects.create(code=_new_code(name), name=name,
                                    description=request.POST.get("description", "").strip()[:200])
            Activity.record("access", f"Role “{name}” created")
            messages.success(request, f"Role “{name}” created. Choose its permissions.")
            return redirect("role_edit", pk=r.pk)
        return redirect("roles")
    rows = list(Role.objects.prefetch_related("permissions"))
    counts: dict = {}
    for code in Membership.objects.values_list("role", flat=True):
        counts[code] = counts.get(code, 0) + 1
    for r in rows:
        r.people = counts.get(r.code, 0)
    return render(request, "cluster/roles.html", {"roles": rows})


@group_page("group_users")
def role_edit(request, pk):
    r = get_object_or_404(Role, pk=pk)
    in_use = Membership.objects.filter(role=r.code).select_related("user", "item").order_by("item__name")
    if request.method == "POST":
        if request.POST.get("action") == "delete":
            if r.built_in:
                messages.error(request, f"“{r.name}” is built in — the app relies on it. Change its permissions instead.")
            elif in_use.exists():
                messages.error(request, f"{in_use.count()} people have this role. Give them another role first.")
            else:
                Activity.record("access", f"Role “{r.name}” deleted")
                r.delete()
                messages.success(request, f"Role “{r.name}” deleted.")
                return redirect("roles")
            return redirect("role_edit", pk=r.pk)
        name = " ".join(request.POST.get("name", "").split())[:60]
        if not name:
            messages.error(request, "Give the role a name.")
            return redirect("role_edit", pk=r.pk)
        if Role.objects.filter(name__iexact=name).exclude(pk=r.pk).exists():
            messages.error(request, f"There's already a role “{name}”.")
            return redirect("role_edit", pk=r.pk)
        listed = lambda codes: ", ".join(sorted(codes)) or "none"  # noqa: E731
        before = (r.name, set(r.permissions.values_list("code", flat=True)))
        r.name, r.description = name, request.POST.get("description", "").strip()[:200]
        r.save()
        r.permissions.set(Permission.objects.filter(owner_controlled=False, code__in=request.POST.getlist("perms"))
                          .exclude(kind=Permission.Kind.GROUP))
        after = (r.name, set(r.permissions.values_list("code", flat=True)))
        if after != before:
            was = f" (was {before[0]})" if before[0] != r.name else ""
            Activity.record("access", f"Role “{r.name}”{was}: permissions {listed(before[1])} → {listed(after[1])}")
        messages.success(request, f"Role “{r.name}” saved — in use now for everyone who has it.")
        return redirect("role_edit", pk=r.pk)
    chosen = set(r.permissions.values_list("code", flat=True))
    return render(request, "cluster/role_edit.html", {
        "r": r, "in_use": in_use,
        "perms": [(p, p.code in chosen) for p in Permission.objects.filter(owner_controlled=False)
                  .exclude(kind=Permission.Kind.GROUP)]})


def my_password(request):
    if request.method == "POST" and request.POST.get("action") == "name":  # the name shown on Today, tickets…
        first = " ".join(request.POST.get("first_name", "").split())[:150]
        if not first:
            messages.error(request, "Type your first name.")
        else:
            request.user.first_name = first
            request.user.save(update_fields=["first_name"])
            Activity.record("access", f"Changed own name to {first}")
            messages.success(request, f"Your name is now {first}.")
        return redirect("my_password")
    if request.method == "POST":
        current = request.POST.get("current", "")
        problem = _password_problem(request.POST.get("password", ""), request.POST.get("confirm", ""))
        if not request.user.check_password(current):
            messages.error(request, "Your current password is wrong.")
        elif problem:
            messages.error(request, problem)
        else:
            request.user.set_password(request.POST["password"])
            request.user.save()
            update_session_auth_hash(request, request.user)  # stay signed in
            Activity.record("access", "Changed own password")
            messages.success(request, "Your password is changed.")
            return redirect("cluster_home")
        return redirect("my_password")
    return render(request, "core/my_password.html", {
        "min_length": MIN_LENGTH, "authenticators": [r for r in _authenticators(request.user) if r["has_money"]]})
