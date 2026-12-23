"""Single authoritative validation helpers (strict integral + string rules)."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Iterable

from .errors import invalid_type, invalid_value

_ISO_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def require_nonempty_str(value: Any, field: str) -> str:
    """Return the whitespace-trimmed string, rejecting non-strings and blanks."""
    if not isinstance(value, str):
        raise invalid_type(field, "a string")
    trimmed = value.strip()
    if not trimmed:
        raise invalid_value(field, "must be a non-empty string.")
    return trimmed


def optional_nonempty_str(value: Any, field: str) -> str | None:
    """Return ``None`` for a missing/``None`` value, else the non-empty string."""
    if value is None:
        return None
    return require_nonempty_str(value, field)


def require_int(
    value: Any, field: str, *, minimum: int | None = None, nonzero: bool = False
) -> int:
    """Return ``value`` only when it is a strict Python ``int`` meeting the bounds."""
    if type(value) is not int:
        raise invalid_type(field, "an integer")
    if minimum is not None and value < minimum:
        raise invalid_value(field, f"must be >= {minimum}.")
    if nonzero and value == 0:
        raise invalid_value(field, "must be non-zero.")
    return value


def optional_int(
    value: Any, field: str, *, minimum: int | None = None
) -> int | None:
    """Return ``None`` for a missing/``None`` value, else the strict int."""
    if value is None:
        return None
    return require_int(value, field, minimum=minimum)


def require_currency(value: Any, field: str) -> str:
    """Return the canonical (stripped, upper-case) currency code of ``value``.

    Currency codes are non-empty strings; a missing, blank or non-string value is
    rejected as a ``VALIDATION`` error.
    """
    if not isinstance(value, str):
        raise invalid_type(field, "a currency code string")
    code = value.strip().upper()
    if not code:
        raise invalid_value(field, "must be a non-empty currency code.")
    return code


def require_bool(value: Any, field: str) -> bool:
    """Return ``value`` only when it is a strict Python ``bool``."""
    if type(value) is not bool:
        raise invalid_type(field, "a boolean")
    return value


def require_choice(value: Any, field: str, choices: Iterable[str]) -> str:
    """Return ``value`` only when it is a string contained in ``choices``."""
    allowed = tuple(choices)
    if not isinstance(value, str):
        raise invalid_type(field, "a string")
    if value not in allowed:
        raise invalid_value(field, f"must be one of {list(allowed)}.")
    return value


def require_iso_date(value: Any, field: str) -> str:
    """Return ``value`` only when it is a strict ``YYYY-MM-DD`` calendar date."""
    if not isinstance(value, str):
        raise invalid_type(field, "an ISO date string (YYYY-MM-DD)")
    if _ISO_DATE_PATTERN.fullmatch(value) is None:
        raise invalid_value(field, "must be an ISO date in YYYY-MM-DD format.")
    try:
        date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        raise invalid_value(
            field, "must be a real calendar date in YYYY-MM-DD format."
        ) from None
    return value


def optional_iso_date(value: Any, field: str) -> str | None:
    """Return ``None`` for a missing/``None`` value, else the strict ISO date."""
    if value is None:
        return None
    return require_iso_date(value, field)
