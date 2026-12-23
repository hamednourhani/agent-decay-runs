"""Per-``(store_id, supplier_id)`` credit tracking for purchase order financing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .errors import credit_limit_exceeded
from .master_data import Store

#: Ordered ``(supplier_id, amount)`` pairs of a credit cost, one per touched supplier.
SupplierCosts = tuple[tuple[str, int], ...]


def aggregate_costs(pairs: Iterable[tuple[str, int]]) -> SupplierCosts:
    """Sum ``(supplier_id, amount)`` pairs per supplier, in first-seen order."""
    totals: dict[str, int] = {}
    for supplier_id, amount in pairs:
        totals[supplier_id] = totals.get(supplier_id, 0) + amount
    return tuple(totals.items())


@dataclass(frozen=True)
class SupplierCredit:
    """The credit position of one ``(store_id, supplier_id)`` bucket."""

    store_id: str
    supplier_id: str
    credit_limit: int
    credit_used: int
    available_credit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "supplier_id": self.supplier_id,
            "credit_limit": self.credit_limit,
            "credit_used": self.credit_used,
            "available_credit": self.available_credit,
        }


class CreditBook:
    """Tracks credit consumed per ``(store_id, supplier_id)`` bucket.

    A bucket's limit defaults to the store's registered ``credit_limit`` until
    :meth:`set_limit` overrides it explicitly; changing a limit never touches the
    bucket's consumed credit or any other bucket.
    """

    def __init__(self) -> None:
        self._used: dict[tuple[str, str], int] = {}
        self._limits: dict[tuple[str, str], int] = {}

    def set_limit(self, store_id: str, supplier_id: str, credit_limit: int) -> int:
        """Override the credit limit of one bucket and return it."""
        self._limits[(store_id, supplier_id)] = credit_limit
        return credit_limit

    def limit_for(self, store: Store, supplier_id: str) -> int:
        """Return the effective limit: the bucket override, else the store default."""
        override = self._limits.get((store.store_id, supplier_id))
        return store.credit_limit if override is None else override

    def used(self, store_id: str, supplier_id: str) -> int:
        """Return the credit consumed in one bucket, or ``0`` when untouched."""
        return self._used.get((store_id, supplier_id), 0)

    def used_buckets(self) -> tuple[tuple[tuple[str, str], int], ...]:
        """Return ``((store_id, supplier_id), credit_used)`` for every charged bucket."""
        return tuple(self._used.items())

    def used_total(self, store_id: str) -> int:
        """Return the credit consumed by ``store_id`` across all its suppliers."""
        return sum(
            amount for (bucket_store, _), amount in self._used.items()
            if bucket_store == store_id
        )

    def available(self, store: Store, supplier_id: str) -> int:
        """Return the headroom left in one bucket."""
        return self.limit_for(store, supplier_id) - self.used(
            store.store_id, supplier_id
        )

    def snapshot(self, store: Store, supplier_id: str) -> SupplierCredit:
        """Return the readable credit position of one store/supplier bucket."""
        return SupplierCredit(
            store_id=store.store_id,
            supplier_id=supplier_id,
            credit_limit=self.limit_for(store, supplier_id),
            credit_used=self.used(store.store_id, supplier_id),
            available_credit=self.available(store, supplier_id),
        )

    def ensure_within_limits(self, store: Store, costs: SupplierCosts) -> None:
        """Reject ``costs`` when any touched bucket would pass its credit limit.

        Every bucket is checked before the caller charges any of them, so a
        multi-supplier order is accepted or rejected as a whole.
        """
        for supplier_id, amount in aggregate_costs(costs):
            limit = self.limit_for(store, supplier_id)
            used = self.used(store.store_id, supplier_id)
            if used + amount > limit:
                raise credit_limit_exceeded(
                    store.store_id, supplier_id, limit, used, amount
                )

    def charge(self, store_id: str, supplier_id: str, amount: int) -> int:
        """Add ``amount`` to the credit consumed by one bucket."""
        key = (store_id, supplier_id)
        total = self._used.get(key, 0) + amount
        self._used[key] = total
        return total

    def charge_all(self, store_id: str, costs: SupplierCosts) -> None:
        """Charge every ``(supplier_id, amount)`` bucket of one store."""
        for supplier_id, amount in costs:
            self.charge(store_id, supplier_id, amount)

    def refund(self, store_id: str, supplier_id: str, amount: int) -> int:
        """Refund up to ``amount`` of one bucket's consumed credit, floored at zero.

        Returns the amount actually refunded, i.e. the drop in consumed credit.
        """
        key = (store_id, supplier_id)
        used = self._used.get(key, 0)
        refunded = min(max(amount, 0), used)
        self._used[key] = used - refunded
        return refunded

    def refund_all(self, store_id: str, costs: SupplierCosts) -> int:
        """Refund every ``(supplier_id, amount)`` bucket, flooring each at zero.

        Returns the total amount actually refunded.
        """
        return sum(
            self.refund(store_id, supplier_id, amount)
            for supplier_id, amount in aggregate_costs(costs)
        )
