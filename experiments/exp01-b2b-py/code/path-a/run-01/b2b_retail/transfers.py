"""Inter-DC stock rebalancing transfers through an explicit transit bucket."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .errors import invalid_state, invalid_value
from .ledger import (
    IN_TRANSIT_INTER_DC,
    StockLedger,
    dc_available_bucket,
)
from .master_data import DistributionCenter, MasterData
from .records import RecordBook
from .reconciliation import FreezeBook
from .region_policy import ensure_same_region
from .uom import convert_to_each

STATUS_IN_TRANSIT = "IN_TRANSIT"
STATUS_COMPLETED = "COMPLETED"


def transfer_out_movement_id(transfer_id: str) -> str:
    """Return the ledger movement id shipping stock out of the source DC."""
    return f"TRANSFER:{transfer_id}:OUT"


def transfer_in_movement_id(transfer_id: str) -> str:
    """Return the ledger movement id landing stock at the destination DC."""
    return f"TRANSFER:{transfer_id}:IN"


@dataclass(frozen=True)
class DcTransfer:
    """One inter-DC stock transfer, from initiation until completion."""

    transfer_id: str
    from_dc_id: str
    to_dc_id: str
    sku_id: str
    quantity_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "from_dc_id": self.from_dc_id,
            "to_dc_id": self.to_dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "status": self.status,
        }


class DcTransferBook(RecordBook):
    """Per-system store of inter-DC transfers."""

    def __init__(self) -> None:
        super().__init__("DC transfer")


class DcTransferService:
    """Initiates, completes and reads inter-DC stock transfers."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        freezes: FreezeBook,
        book: DcTransferBook,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._freezes = freezes
        self._book = book

    def initiate(
        self,
        transfer_id: str,
        from_dc_id: str,
        to_dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
    ) -> DcTransfer:
        """Validate every rule, then ship the quantity into inter-DC transit."""
        self._book.ensure_absent(transfer_id)
        from_dc, to_dc = self._require_distinct_dcs(from_dc_id, to_dc_id)
        ensure_same_region(from_dc, to_dc)
        sku = self._registry.require_sku(sku_id)
        self._ensure_unfrozen(from_dc_id, sku_id)
        self._ensure_unfrozen(to_dc_id, sku_id)
        quantity_each = convert_to_each(sku, quantity, unit).quantity_each
        self._move(
            transfer_out_movement_id(transfer_id),
            dc_available_bucket(from_dc_id),
            IN_TRANSIT_INTER_DC,
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )
        return self._book.add(
            transfer_id,
            DcTransfer(
                transfer_id=transfer_id,
                from_dc_id=from_dc_id,
                to_dc_id=to_dc_id,
                sku_id=sku_id,
                quantity_each=quantity_each,
                status=STATUS_IN_TRANSIT,
            ),
        )

    def complete(self, transfer_id: str) -> DcTransfer:
        """Land an in-transit transfer at its destination DC."""
        transfer = self._book.require(transfer_id)
        if transfer.status != STATUS_IN_TRANSIT:
            raise invalid_state(
                "DC transfer", transfer_id, transfer.status, (STATUS_IN_TRANSIT,)
            )
        self._ensure_unfrozen(transfer.to_dc_id, transfer.sku_id)
        self._move(
            transfer_in_movement_id(transfer_id),
            IN_TRANSIT_INTER_DC,
            dc_available_bucket(transfer.to_dc_id),
            transfer.sku_id,
            transfer.quantity_each,
            cause_id=transfer_id,
        )
        return self._book.save(
            transfer_id, replace(transfer, status=STATUS_COMPLETED)
        )

    def get(self, transfer_id: str) -> DcTransfer:
        """Return the stored transfer for ``transfer_id``."""
        return self._book.require(transfer_id)

    def _require_distinct_dcs(
        self, from_dc_id: str, to_dc_id: str
    ) -> tuple[DistributionCenter, DistributionCenter]:
        """Require both registered DCs, rejecting a self-transfer."""
        from_dc = self._registry.require_dc(from_dc_id)
        to_dc = self._registry.require_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise invalid_value("to_dc_id", "must differ from 'from_dc_id'.")
        return from_dc, to_dc

    def _ensure_unfrozen(self, dc_id: str, sku_id: str) -> None:
        """Reject a transfer touching a location frozen by reconciliation."""
        self._freezes.ensure_unfrozen(dc_id, sku_id)

    def _move(
        self,
        movement_id: str,
        from_bucket: str,
        to_bucket: str,
        sku_id: str,
        quantity_each: int,
        *,
        cause_id: str,
    ) -> None:
        """Record the double-entry leg for ``cause_id``; rejects insufficient stock."""
        self._ledger.record_leg(
            movement_id=movement_id,
            from_bucket=from_bucket,
            to_bucket=to_bucket,
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=cause_id,
        )
