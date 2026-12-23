"""Input validation helpers enforcing the strict integral / string rules."""

import datetime
import re

from .errors import ApiError, INVALID_REQUEST, VALIDATION_ERROR

_ISO_DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def require_key(request, field):
    """Return the raw value for ``field``, or reject when it is absent."""
    if field not in request:
        raise ApiError(INVALID_REQUEST, "missing required field '%s'" % field)
    return request[field]


def require_nonempty_str(request, field):
    """Return a stripped non-empty ``str`` value for ``field``."""
    value = require_key(request, field)
    if type(value) is not str:
        raise ApiError(VALIDATION_ERROR, "'%s' must be a string" % field)
    stripped = value.strip()
    if not stripped:
        raise ApiError(VALIDATION_ERROR, "'%s' must be a non-empty string" % field)
    return stripped


def require_choice(request, field, choices):
    """Return ``value`` when it is a string contained in ``choices``."""
    value = require_key(request, field)
    if type(value) is not str:
        raise ApiError(VALIDATION_ERROR, "'%s' must be a string" % field)
    if value not in choices:
        raise ApiError(
            VALIDATION_ERROR,
            "'%s' must be one of %s" % (field, ", ".join(sorted(choices))),
        )
    return value


def optional_bool(request, field, default=False):
    """Return a *strict* Python ``bool`` for ``field``, or ``default``.

    The field is optional: when absent the default is returned. When present
    only a real ``bool`` is accepted (``int``/``str``/``None`` are rejected).
    """
    if field not in request:
        return default
    value = request[field]
    if type(value) is not bool:
        raise ApiError(VALIDATION_ERROR, "'%s' must be a boolean" % field)
    return value


def require_iso_date(request, field):
    """Return a strict ``"YYYY-MM-DD"`` ISO calendar date string."""
    value = require_key(request, field)
    if type(value) is not str:
        raise ApiError(VALIDATION_ERROR, "'%s' must be a string" % field)
    if not _ISO_DATE_RE.match(value):
        raise ApiError(
            VALIDATION_ERROR,
            "'%s' must be an ISO date in 'YYYY-MM-DD' format" % field,
        )
    year = int(value[0:4])
    month = int(value[5:7])
    day = int(value[8:10])
    try:
        datetime.date(year, month, day)
    except ValueError:
        raise ApiError(
            VALIDATION_ERROR, "'%s' is not a valid calendar date" % field
        )
    return value


def require_int(request, field, minimum=None, maximum=None):
    """Return a value that is a *strict* Python ``int`` (bool/float rejected)."""
    value = require_key(request, field)
    if type(value) is not int:
        raise ApiError(VALIDATION_ERROR, "'%s' must be an integer" % field)
    if minimum is not None and value < minimum:
        raise ApiError(
            VALIDATION_ERROR, "'%s' must be >= %d" % (field, minimum)
        )
    if maximum is not None and value > maximum:
        raise ApiError(
            VALIDATION_ERROR, "'%s' must be <= %d" % (field, maximum)
        )
    return value
