"""Two-phase inter-region stock transfers through a per-lane transit bucket."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .errors import invalid_state
from .ledger import StockLedger, dc_available_bucket, region_transit_bucket
from .master_data import MasterData
from .records import RecordBook
from .reconciliation import FreezeBook
from .region_policy import ensure_cross_region
from .uom import convert_to_each

STATUS_IN_TRANSIT = "IN_TRANSIT"
STATUS_COMPLETED = "COMPLETED"


def region_transfer_out_movement_id(transfer_id: str) -> str:
    """Return the ledger movement id shipping stock out of its source region."""
    return f"REGION_TRANSFER:{transfer_id}:OUT"


def region_transfer_in_movement_id(transfer_id: str) -> str:
    """Return the ledger movement id landing stock in its destination region."""
    return f"REGION_TRANSFER:{transfer_id}:IN"


@dataclass(frozen=True)
class RegionTransfer:
    """One inter-region stock transfer, from initiation until completion."""

    transfer_id: str
    from_dc_id: str
    to_dc_id: str
    from_region: str
    to_region: str
    sku_id: str
    quantity_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "from_dc_id": self.from_dc_id,
            "to_dc_id": self.to_dc_id,
            "from_region": self.from_region,
            "to_region": self.to_region,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "status": self.status,
        }


class RegionTransferBook(RecordBook):
    """Per-system store of inter-region transfers."""

    def __init__(self) -> None:
        super().__init__("Region transfer")


class RegionTransferService:
    """Initiates, completes and reads two-phase inter-region stock transfers."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        freezes: FreezeBook,
        book: RegionTransferBook,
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
    ) -> RegionTransfer:
        """Validate every rule, then ship the quantity into its region lane."""
        self._book.ensure_absent(transfer_id)
        from_dc = self._registry.require_dc(from_dc_id)
        to_dc = self._registry.require_dc(to_dc_id)
        ensure_cross_region(from_dc, to_dc)
        sku = self._registry.require_sku(sku_id)
        self._ensure_unfrozen(from_dc_id, sku_id)
        self._ensure_unfrozen(to_dc_id, sku_id)
        quantity_each = convert_to_each(sku, quantity, unit).quantity_each
        self._ledger.record_leg(
            movement_id=region_transfer_out_movement_id(transfer_id),
            from_bucket=dc_available_bucket(from_dc_id),
            to_bucket=region_transit_bucket(from_dc_id, to_dc_id),
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=transfer_id,
        )
        return self._book.add(
            transfer_id,
            RegionTransfer(
                transfer_id=transfer_id,
                from_dc_id=from_dc_id,
                to_dc_id=to_dc_id,
                from_region=from_dc.region,
                to_region=to_dc.region,
                sku_id=sku_id,
                quantity_each=quantity_each,
                status=STATUS_IN_TRANSIT,
            ),
        )

    def complete(self, transfer_id: str) -> RegionTransfer:
        """Land an in-transit region transfer at its destination DC."""
        transfer = self._book.require(transfer_id)
        if transfer.status != STATUS_IN_TRANSIT:
            raise invalid_state(
                "Region transfer", transfer_id, transfer.status, (STATUS_IN_TRANSIT,)
            )
        self._ensure_unfrozen(transfer.to_dc_id, transfer.sku_id)
        self._ledger.record_leg(
            movement_id=region_transfer_in_movement_id(transfer_id),
            from_bucket=region_transit_bucket(
                transfer.from_dc_id, transfer.to_dc_id
            ),
            to_bucket=dc_available_bucket(transfer.to_dc_id),
            sku_id=transfer.sku_id,
            quantity_each=transfer.quantity_each,
            cause_id=transfer_id,
        )
        return self._book.save(transfer_id, replace(transfer, status=STATUS_COMPLETED))

    def _ensure_unfrozen(self, dc_id: str, sku_id: str) -> None:
        """Reject a transfer touching a location frozen by reconciliation."""
        self._freezes.ensure_unfrozen(dc_id, sku_id)
