"""Read-only audit queries: movement metadata, as-of balances and lineage chains."""

from __future__ import annotations

from typing import Any

from .ledger import StockLedger
from .master_data import MasterData


class AuditService:
    """Answers point-in-time balance and movement-lineage questions.

    Every answer is derived from the append-only ledger log alone: the as-of
    balance replays business-dated movements, and a lineage chain groups movements
    by the cause entity that produced them.
    """

    def __init__(self, registry: MasterData, ledger: StockLedger) -> None:
        self._registry = registry
        self._ledger = ledger

    def movement_meta(self, movement_id: str) -> dict[str, Any]:
        """Return the recorded movement plus its business date and cause reference."""
        return self._ledger.movement_meta(movement_id)

    def balance_as_of(
        self, *, bucket: str, sku_id: str, as_of_date: str
    ) -> dict[str, Any]:
        """Return ``(bucket, sku_id)``'s balance as it stood on ``as_of_date``."""
        self._registry.require_sku(sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quantity_each": self._ledger.balance_as_of(bucket, sku_id, as_of_date),
        }

    def trace(self, movement_id: str) -> dict[str, Any]:
        """Return every movement sharing the traced movement's cause entity."""
        entity_id, chain = self._ledger.cause_chain(movement_id)
        return {
            "movement_id": movement_id,
            "entity_id": entity_id,
            "chain": [movement.chain_dict() for movement in chain],
        }
