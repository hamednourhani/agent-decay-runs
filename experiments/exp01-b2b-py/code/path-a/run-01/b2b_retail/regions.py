"""Read-only region-wide aggregation of DC stock and in-transit region transfers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import MasterData
from .region_transfers import STATUS_IN_TRANSIT, RegionTransferBook


@dataclass(frozen=True)
class RegionSummary:
    """One SKU's stock picture across every DC of a region."""

    region: str
    sku_id: str
    dc_available_each: int
    dc_reserved_each: int
    in_transit_outbound_each: int
    in_transit_inbound_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "region": self.region,
            "sku_id": self.sku_id,
            "dc_available_each": self.dc_available_each,
            "dc_reserved_each": self.dc_reserved_each,
            "in_transit_outbound_each": self.in_transit_outbound_each,
            "in_transit_inbound_each": self.in_transit_inbound_each,
        }


class RegionSummaryService:
    """Aggregates DC balances and in-transit region transfers for one region."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        transfers: RegionTransferBook,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._transfers = transfers

    def summarize(self, region: str, sku_id: str) -> RegionSummary:
        """Return the region's DC availability, reserve and transit totals."""
        self._registry.require_sku(sku_id)
        dc_ids = {dc.dc_id for dc in self._registry.dcs_in_region(region)}
        outbound_each, inbound_each = self._in_transit_each(dc_ids, sku_id)
        return RegionSummary(
            region=region,
            sku_id=sku_id,
            dc_available_each=sum(
                self._ledger.balance(dc_available_bucket(dc_id), sku_id)
                for dc_id in dc_ids
            ),
            dc_reserved_each=sum(
                self._ledger.balance(dc_reserved_bucket(dc_id), sku_id)
                for dc_id in dc_ids
            ),
            in_transit_outbound_each=outbound_each,
            in_transit_inbound_each=inbound_each,
        )

    def _in_transit_each(
        self, dc_ids: set[str], sku_id: str
    ) -> tuple[int, int]:
        """Return ``(outbound, inbound)`` eaches of transfers still in transit."""
        outbound = 0
        inbound = 0
        for transfer in self._transfers.values():
            if transfer.status != STATUS_IN_TRANSIT or transfer.sku_id != sku_id:
                continue
            if transfer.from_dc_id in dc_ids:
                outbound += transfer.quantity_each
            if transfer.to_dc_id in dc_ids:
                inbound += transfer.quantity_each
        return outbound, inbound
