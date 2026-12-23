"""Deterministic, monotonic business clock plus its date/expiry resolution rules."""

from __future__ import annotations

from datetime import date, timedelta

from .errors import clock_backwards, clock_not_set


class BusinessClock:
    """A monotonic business date, unset until the first ``set`` call.

    Dates are validated ``YYYY-MM-DD`` strings, for which lexicographic ordering
    is chronological, so every comparison stays a plain string comparison.
    """

    def __init__(self) -> None:
        self._now: str | None = None

    def now(self) -> str | None:
        """Return the current business date, or ``None`` while the clock is unset."""
        return self._now

    def set(self, now: str) -> str:
        """Set the initial date, or move the clock forward, never backwards."""
        if self._now is not None and now < self._now:
            raise clock_backwards("now", self._now, now)
        self._now = now
        return now

    def advance_target(self, to: str) -> str:
        """Validate that the clock may move to ``to``, returning it unchanged."""
        if self._now is None:
            raise clock_not_set("to")
        if to < self._now:
            raise clock_backwards("to", self._now, to)
        return to

    def advance(self, to: str) -> str:
        """Move an already-set clock to ``to``, never backwards."""
        self._now = self.advance_target(to)
        return to

    def shift(self, days: int) -> str:
        """Return the date ``days`` after the current clock; the clock must be set."""
        if self._now is None:
            raise clock_not_set("ttl_days")
        return (date.fromisoformat(self._now) + timedelta(days=days)).isoformat()


def resolve_as_of_date(clock: BusinessClock, as_of_date: str | None) -> str:
    """Return the explicit date, else the current business clock date."""
    if as_of_date is not None:
        return as_of_date
    now = clock.now()
    if now is None:
        raise clock_not_set("as_of_date")
    return now


def resolve_expiry(clock: BusinessClock, ttl_days: int | None) -> str | None:
    """Return when a reservation made now expires, or ``None`` when it never does."""
    if ttl_days is None:
        return None
    return clock.shift(ttl_days)
