"""Canonical state digest: a deterministic summary of the observable system state.

The digest is a pure read assembled from the books that own each figure (the
ledger's materialized balances, the credit book's charged buckets, the purchase
order book's statuses and the ledger/outbox counters), so it can never disagree
with the operations that produced that state. Every map is sorted by its rendered
key, which makes two systems that reached the same state by different event
orders produce byte-identical digests.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .credit import CreditBook
from .ledger import StockLedger
from .outbox import Outbox
from .po_records import PurchaseOrderBook

#: Prefixes of the internal (system-owned) buckets the digest reports.
INTERNAL_BUCKET_PREFIXES: tuple[str, ...] = ("DC:", "IN_TRANSIT", "STORE:")


def is_internal_bucket(bucket: str) -> bool:
    """Return whether ``bucket`` is an internal bucket (not an external account)."""
    return bucket.startswith(INTERNAL_BUCKET_PREFIXES)


def _balance_key(bucket: str, sku_id: str) -> str:
    """Return the digest key of one ``(bucket, sku_id)`` balance."""
    return f"{bucket}|{sku_id}"


def _credit_key(store_id: str, supplier_id: str) -> str:
    """Return the digest key of one ``(store_id, supplier_id)`` credit bucket."""
    return f"{store_id}|{supplier_id}"


@dataclass(frozen=True)
class StateDigest:
    """One point-in-time digest of balances, credit, PO statuses and log counts.

    The three maps are kept as sorted ``(key, value)`` pair tuples so the record
    stays immutable while ``to_dict`` still renders them as ordered dicts.
    """

    balances: tuple[tuple[str, int], ...]
    credit_used: tuple[tuple[str, int], ...]
    po_statuses: tuple[tuple[str, str], ...]
    outbox_count: int
    movement_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "balances": dict(self.balances),
            "credit_used": dict(self.credit_used),
            "po_statuses": dict(self.po_statuses),
            "outbox_count": self.outbox_count,
            "movement_count": self.movement_count,
        }


class StateDigestService:
    """Assembles the canonical digest from the books that own each figure."""

    def __init__(
        self,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        outbox: Outbox,
    ) -> None:
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._outbox = outbox

    def digest(self) -> dict[str, Any]:
        """Return the current canonical state digest of the whole system."""
        return StateDigest(
            balances=self._balances(),
            credit_used=self._credit_used(),
            po_statuses=tuple(
                sorted((order.po_id, order.status) for order in self._orders.orders())
            ),
            outbox_count=self._outbox.event_count(),
            movement_count=self._ledger.movement_count(),
        ).to_dict()

    def _balances(self) -> tuple[tuple[str, int], ...]:
        """Return every non-zero internal bucket balance, sorted by digest key."""
        rows = {
            _balance_key(bucket, sku_id): quantity
            for bucket, sku_id, quantity in self._ledger.nonzero_balances()
            if is_internal_bucket(bucket)
        }
        return tuple(sorted(rows.items()))

    def _credit_used(self) -> tuple[tuple[str, int], ...]:
        """Return every non-zero ``(store, supplier)`` credit charge, sorted by key."""
        rows = {
            _credit_key(store_id, supplier_id): amount
            for (store_id, supplier_id), amount in self._credit.used_buckets()
            if amount != 0
        }
        return tuple(sorted(rows.items()))
