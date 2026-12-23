"""Currency and FX-rate rules: the single authority for currency conversion.

The system base currency is ``USD``: credit limits, credit usage, purchase order
``total_cost``, refunds and settlement are all booked in it. A store prices its
orders in its own currency and every amount is converted to the base currency with
the effective exchange rate of the moment the order is placed, using parts per
million (``1_000_000`` means ``1.0``) and strict integer floor division.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .clock import BusinessClock
from .errors import fx_rate_not_found

#: The currency every system amount (credit, totals, settlement) is booked in.
BASE_CURRENCY = "USD"

#: Parts-per-million scale of an FX rate: ``1_000_000`` is an even 1:1 rate.
PPM = 1_000_000


def convert_amount(amount: int, rate_ppm: int) -> int:
    """Convert ``amount`` at ``rate_ppm`` parts per million, flooring strictly."""
    return (amount * rate_ppm) // PPM


@dataclass(frozen=True)
class FxRate:
    """One registered exchange rate, ordered by its registration ``sequence``."""

    from_currency: str
    to_currency: str
    rate_ppm: int
    effective_date: str
    sequence: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_currency": self.from_currency,
            "to_currency": self.to_currency,
            "rate_ppm": self.rate_ppm,
            "effective_date": self.effective_date,
        }


class FxBook:
    """Per-system registry of registered FX rates.

    Rates are append-only and ordered by registration, so "the most recently
    registered rate" and the tie-break between two rates sharing an
    ``effective_date`` are both the highest ``sequence``.
    """

    def __init__(self) -> None:
        self._rates: list[FxRate] = []

    def register(
        self,
        from_currency: str,
        to_currency: str,
        rate_ppm: int,
        effective_date: str,
    ) -> FxRate:
        """Register a rate for a currency pair and return the stored record."""
        rate = FxRate(
            from_currency=from_currency,
            to_currency=to_currency,
            rate_ppm=rate_ppm,
            effective_date=effective_date,
            sequence=len(self._rates) + 1,
        )
        self._rates.append(rate)
        return rate

    def rates(self) -> tuple[FxRate, ...]:
        """Return every registered rate in registration order."""
        return tuple(self._rates)

    def rate_ppm_for(
        self, from_currency: str, to_currency: str, as_of: str | None
    ) -> int | None:
        """Return the effective rate for a pair, or ``None`` when none applies.

        A pair converts to itself at ``1_000_000``. With a date, the latest
        registered rate whose ``effective_date`` is not after it wins (ties go to
        the most recently registered); without a date, the most recently
        registered rate of the pair wins.
        """
        if from_currency == to_currency:
            return PPM
        candidates = [
            rate
            for rate in self._rates
            if rate.from_currency == from_currency
            and rate.to_currency == to_currency
            and (as_of is None or rate.effective_date <= as_of)
        ]
        if not candidates:
            return None
        if as_of is None:
            return max(candidates, key=lambda rate: rate.sequence).rate_ppm
        return max(
            candidates, key=lambda rate: (rate.effective_date, rate.sequence)
        ).rate_ppm


class FxService:
    """Registers FX rates and resolves the effective rate of one request.

    The lookup date is the request's ``occurred_at`` when present, else the
    current business clock date, else no date at all.
    """

    def __init__(self, clock: BusinessClock, book: FxBook) -> None:
        self._clock = clock
        self._book = book

    def set_rate(
        self,
        *,
        from_currency: str,
        to_currency: str,
        rate_ppm: int,
        effective_date: str,
    ) -> FxRate:
        """Register one exchange rate and return it."""
        return self._book.register(
            from_currency, to_currency, rate_ppm, effective_date
        )

    def rate_ppm(
        self,
        from_currency: str,
        to_currency: str,
        occurred_at: str | None = None,
    ) -> int:
        """Return the effective rate, rejecting a pair with no applicable rate."""
        as_of = occurred_at if occurred_at is not None else self._clock.now()
        rate = self._book.rate_ppm_for(from_currency, to_currency, as_of)
        if rate is None:
            raise fx_rate_not_found(from_currency, to_currency, as_of)
        return rate
