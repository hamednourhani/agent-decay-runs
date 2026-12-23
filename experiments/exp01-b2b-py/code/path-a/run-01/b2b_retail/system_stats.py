"""Read-only system counters: how many entities and log entries exist right now.

Every figure is an ``O(1)`` lookup on the book that owns the data, so the whole
snapshot stays constant-time however large the ledger or the outbox grows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .ledger import StockLedger
from .master_data import MasterData
from .outbox import Outbox
from .po_records import PurchaseOrderBook


@dataclass(frozen=True)
class SystemStats:
    """One point-in-time snapshot of the system's entity and log counts."""

    stores_count: int
    dcs_count: int
    skus_count: int
    pos_count: int
    movements_count: int
    outbox_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "stores_count": self.stores_count,
            "dcs_count": self.dcs_count,
            "skus_count": self.skus_count,
            "pos_count": self.pos_count,
            "movements_count": self.movements_count,
            "outbox_count": self.outbox_count,
        }


class SystemStatsService:
    """Assembles the counters from the books that own them (each count is ``O(1)``)."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        outbox: Outbox,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._orders = orders
        self._outbox = outbox

    def stats(self) -> SystemStats:
        """Return the current entity and log counts of the whole system."""
        entities = self._registry.counts()
        return SystemStats(
            stores_count=entities.stores,
            dcs_count=entities.dcs,
            skus_count=entities.skus,
            pos_count=self._orders.count(),
            movements_count=self._ledger.movement_count(),
            outbox_count=self._outbox.event_count(),
        )
