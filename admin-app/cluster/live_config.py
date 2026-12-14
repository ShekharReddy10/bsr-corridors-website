"""Live settings (like django-constance): defined here in the code with a type and a default, changed by the main admin
on Properties → Config without a release. The code reads the current value with get("KEY").

To add a setting: add a Setting to CONFIG below (key, type, default, help — and a check if the value has a shape the
type alone doesn't say). It shows up on the Config page at once with its default; nothing else to do.

Types: str, bool, int, float, list, dict (list and dict are edited as JSON).
"""

import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

TYPES = {"str": str, "bool": bool, "int": int, "float": float, "list": list, "dict": dict}


@dataclass(frozen=True)
class Setting:
    type: str  # one of TYPES
    default: Any
    help: str = ""
    check: Callable[[Any], str] | None = None  # returns a problem to show, or "" when the value is fine


# ---- Checks for values with a shape --------------------------------------------------------------------------------

def _check_booked_via(value) -> str:
    if "default" not in value:
        return "Keep a “default” list — properties not named here use it."
    from .models import Item
    codes = set(Item.objects.values_list("code", flat=True))
    for key, names in value.items():
        if key != "default" and key not in codes:
            return f"“{key}” isn't a property's short code. Short codes: {', '.join(sorted(codes))}."
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.strip() for n in names):
            return f"“{key}” needs a list of names, e.g. [\"Airbnb\", \"Agoda\"]."
        if any(len(source_code(n)) == 0 for n in names):
            return f"Every name under “{key}” needs a letter or number."
    return ""


# ---- The settings ------------------------------------------------------------------------------------------------

CONFIG: dict[str, Setting] = {
    "BOOKED_VIA": Setting(
        "dict",
        {"default": ["Airbnb", "Agoda", "Booking.com", "Other"], "bsrrs": ["Airbnb", "Agoda"]},
        "“Booked via” choices on the booking form, per property: its short code → the list. Properties not named "
        "here use “default”. Walk-in and Direct are always offered too.",
        _check_booked_via,
    ),
}


# ---- Reading and saving ------------------------------------------------------------------------------------------

_TTL = 0 if sys.argv[1:2] == ["test"] else 5  # seconds: other app workers see a change within this
_cache: dict = {"at": -1e9, "values": {}}


def _stored() -> dict:
    now = time.monotonic()
    if now - _cache["at"] >= _TTL:
        from .models import Config
        _cache["values"] = dict(Config.objects.values_list("key", "value"))
        _cache["at"] = now
    return _cache["values"]


def forget() -> None:
    _cache["at"] = -1e9


def get(key: str) -> Any:
    """The setting's current value: what the admin saved, or the default in the code."""
    setting = CONFIG[key]
    value = _stored().get(key, setting.default)
    return value if problem(key, value, check=False) == "" else setting.default  # a bad stored value: the default


def is_changed(key: str) -> bool:
    return key in _stored()


def problem(key: str, value, check: bool = True) -> str:
    """What's wrong with this value for the setting ("" when nothing)."""
    setting = CONFIG[key]
    want = TYPES[setting.type]
    if want is float and isinstance(value, int) and not isinstance(value, bool):
        value = float(value)
    if not isinstance(value, want) or (want is int and isinstance(value, bool)):
        return f"Expected {setting.type}."
    return (setting.check(value) if check and setting.check else "") or ""


def parse(key: str, raw: str | None):
    """A value from the Config page's form → (value, problem)."""
    import json
    kind = CONFIG[key].type
    raw = (raw or "").strip() if kind != "str" else (raw or "")
    try:
        if kind == "bool":
            value = raw in {"1", "on", "true"}
        elif kind == "int":
            value = int(raw)
        elif kind == "float":
            value = float(raw)
        elif kind == "str":
            value = raw
        else:
            value = json.loads(raw)
    except ValueError as e:
        return None, (f"Not valid JSON: {e}" if kind in {"list", "dict"} else f"Expected {kind}.")
    return value, problem(key, value)


def save(key: str, value, by: str = "") -> None:
    from .models import Config
    Config.objects.update_or_create(key=key, defaults={"value": value, "updated_by": by[:60]})
    forget()


def reset(key: str) -> None:
    from .models import Config
    Config.objects.filter(key=key).delete()
    forget()


# ---- Booked via --------------------------------------------------------------------------------------------------

ALWAYS_SOURCES = [("walk_in", "Walk-in"), ("direct", "Direct (call / WhatsApp)")]  # booked with us (invoiced)
OLD_LABELS = {"airbnb": "Airbnb", "booking_com": "Booking.com", "makemytrip": "MakeMyTrip", "other": "Other"}
_ALIASES = {"others": "other"}


def source_code(name: str) -> str:
    """What's stored on the stay for a name in the list: "Booking.com" → booking_com, "Agoda" → agoda."""
    code = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")[:20]
    return _ALIASES.get(code, code)


def booked_via(code: str | None = None) -> list[str]:
    """The "Booked via" names for a property (its short code; default: the property being worked in)."""
    if code is None:
        from . import current
        item = current.get()
        code = item.code if item is not None else "default"
    value = get("BOOKED_VIA")
    return list(value.get(code) or value.get("default") or [])


def source_choices(code: str | None = None, keep: str = "") -> list[tuple[str, str]]:
    """Choices for the booking form: Walk-in, Direct, then the property's list. `keep`: the stay's own value, still
    offered when it has since been taken off the list."""
    choices = list(ALWAYS_SOURCES)
    seen = {c for c, _ in choices}
    for name in booked_via(code):
        c = source_code(name)
        if c and c not in seen:
            choices.append((c, name.strip()))
            seen.add(c)
    if keep and keep not in seen:
        choices.append((keep, source_label(keep)))
    return choices


def source_label(code: str) -> str:
    """How a stored "Booked via" value reads: the name in the settings (any property's), else the old built-in one."""
    if not code:
        return ""
    labels = {**OLD_LABELS, **dict(ALWAYS_SOURCES)}
    for names in get("BOOKED_VIA").values():
        for name in names if isinstance(names, list) else []:
            labels.setdefault(source_code(name), name.strip())
    return labels.get(code) or code.replace("_", " ").title()
