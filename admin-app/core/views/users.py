"""Logins: one per person for the whole cluster (Cluster → Users, admin only), with a role at each cluster item, and
"Change my password" for everyone. Money pages also need the person's own authenticator code."""

from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.shortcuts import get_object_or_404, redirect, render

from cluster.models import Activity, Item, Membership, Permission, Team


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


def _role_label(m) -> str:
    return "No role" if m.role == Membership.Role.NONE else m.get_role_display()


@admin_only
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
    people = list(User.objects.order_by("-is_superuser", "-is_active", "first_name", "username")
                  .prefetch_related("teams"))
    held: dict = {}
    for m in Membership.objects.select_related("item").order_by("item__sort_order", "item__name"):
        held.setdefault(m.user_id, []).append(m)
    for u in people:
        u.places = [(m.item, _role_label(m)) for m in held.get(u.pk, [])]
    return render(request, "cluster/users.html", {"users": people, "min_length": MIN_LENGTH,
                                                  "team_count": Team.objects.count()})


@admin_only
def user_detail(request, pk):
    """One person: their details, the properties they can open with their role there, the permissions given to
    them (on top of the role — or with no role at all) and their teams. Pickers like Django admin's."""
    from cluster import access, money
    User = get_user_model()
    u = get_object_or_404(User, pk=pk)
    by = _name(request.user)
    if request.method == "POST":
        action = request.POST.get("action")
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
            _save_teams(u, request.POST.getlist("teams"))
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
    perms = list(Permission.objects.all())
    controlled = {i.pk for i in items if money.controlled(i)}
    teams = list(Team.objects.prefetch_related("permissions"))
    mine = set(u.teams.values_list("pk", flat=True))
    team_codes = {p.code for t in teams if t.pk in mine for p in t.permissions.all() if not p.owner_controlled}
    names = {p.code: p.name for p in perms}
    rows, groups, fixed = [], [], []
    for i in items:
        m = held.get(i.pk)
        own = m.own_perms() if m else set()
        owner_locked = i.pk in controlled and m is not None and m.role == Membership.Role.OWNER
        role_caps = access.ROLE_CAPS.get(m.role, set()) if m else set()
        rows.append({"item": i, "m": m, "owner_locked": owner_locked, "controlled": i.pk in controlled,
                     "choice": "none" if m is None else (m.role or "only"),
                     "team": sorted(names.get(c, c) for c in team_codes - own - role_caps) if m else []})
        options = []
        for p in perms:
            if p.owner_controlled and i.pk in controlled:
                fixed.append((i, p, p.code in own))  # given by the owner, on its Money access page
                continue
            options.append((f"{i.pk}:{p.code}", p.name, p.code in own))
        groups.append((i, options))
    roles = [(v, label) for v, label in Membership.Role.choices if v]
    return render(request, "cluster/user_detail.html", {
        "u": u, "rows": rows, "roles": roles, "groups": groups, "fixed": fixed, "perms": perms,
        "teams": teams, "mine": mine, "min_length": MIN_LENGTH, "role_caps": _role_caps_text(perms)})


def _role_caps_text(perms) -> list[tuple[str, str]]:
    """What each role gives, in the permissions' own names (for the help under the table)."""
    from cluster import access
    names = {p.code: p.name for p in perms}
    out = []
    for value, label in Membership.Role.choices:
        if value:
            caps = [names[c] for c in names if c in access.ROLE_CAPS.get(value, set())]
            out.append((label, ", ".join(caps)))
    return out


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
    roles = {v for v, _ in Membership.Role.choices if v}
    picked: dict[int, set] = {}
    for value in data.getlist("perms"):
        pk, _, code = value.partition(":")
        if pk.isdigit():
            picked.setdefault(int(pk), set()).add(code)
    perms = list(Permission.objects.all())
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


def _save_teams(user, picked: list[str]) -> None:
    before = set(user.teams.all())
    after = set(Team.objects.filter(pk__in=[p for p in picked if p.isdigit()]))
    if before != after:
        user.teams.set(after)
        names = lambda ts: ", ".join(sorted(t.name for t in ts)) or "none"  # noqa: E731
        Activity.record("access", f"Teams for {_name(user)}: {names(before)} → {names(after)}")


@admin_only
def teams(request):
    """Teams: a named set of permissions; members get them at every property they can open."""
    if request.method == "POST":
        name = " ".join(request.POST.get("name", "").split())[:60]
        if not name:
            messages.error(request, "Give the team a name.")
        elif Team.objects.filter(name__iexact=name).exists():
            messages.error(request, f"There's already a team “{name}”.")
        else:
            t = Team.objects.create(name=name, description=request.POST.get("description", "").strip()[:200])
            Activity.record("access", f"Team “{name}” created")
            messages.success(request, f"Team “{name}” created. Choose its permissions and members.")
            return redirect("team_edit", pk=t.pk)
        return redirect("teams")
    return render(request, "cluster/teams.html", {
        "teams": Team.objects.prefetch_related("permissions", "members")})


@admin_only
def team_edit(request, pk):
    t = get_object_or_404(Team, pk=pk)
    User = get_user_model()
    if request.method == "POST":
        if request.POST.get("action") == "delete":
            Activity.record("access", f"Team “{t.name}” deleted (members: "
                                      f"{', '.join(_name(u) for u in t.members.all()) or 'none'})")
            t.delete()
            messages.success(request, f"Team “{t.name}” deleted.")
            return redirect("teams")
        name = " ".join(request.POST.get("name", "").split())[:60]
        if not name:
            messages.error(request, "Give the team a name.")
            return redirect("team_edit", pk=t.pk)
        if Team.objects.filter(name__iexact=name).exclude(pk=t.pk).exists():
            messages.error(request, f"There's already a team “{name}”.")
            return redirect("team_edit", pk=t.pk)
        before = (t.name, set(t.permissions.values_list("code", flat=True)), set(t.members.values_list("pk", flat=True)))
        t.name, t.description = name, request.POST.get("description", "").strip()[:200]
        t.save()
        t.permissions.set(Permission.objects.filter(owner_controlled=False, code__in=request.POST.getlist("perms")))
        ids = [p for p in request.POST.getlist("members") if p.isdigit()]
        t.members.set(User.objects.filter(pk__in=ids, is_superuser=False))
        after = (t.name, set(t.permissions.values_list("code", flat=True)), set(t.members.values_list("pk", flat=True)))
        if after != before:
            who = ", ".join(_name(u) for u in t.members.all()) or "none"
            Activity.record("access", f"Team “{t.name}”: permissions {', '.join(sorted(after[1])) or 'none'}; "
                                      f"members {who}")
        messages.success(request, f"Team “{t.name}” saved.")
        return redirect("team_edit", pk=t.pk)
    chosen_perms = set(t.permissions.values_list("code", flat=True))
    chosen_users = set(t.members.values_list("pk", flat=True))
    return render(request, "cluster/team_edit.html", {
        "t": t, "perms": [(p, p.code in chosen_perms) for p in Permission.objects.filter(owner_controlled=False)],
        "people": [(u, u.pk in chosen_users) for u in User.objects.filter(is_superuser=False)
                   .order_by("-is_active", "first_name", "username")]})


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
    return render(request, "core/my_password.html", {"min_length": MIN_LENGTH})
