"""Read-only inventory summary grouped by DC, region, SKU or lot.

Every group is derived from the ledger balances (DC and store buckets), the active
inter-region transfers and the lot book: nothing is stored, so the summary can never
disagree with the operations that produced the stock. Groups holding no stock at all
are omitted, mirroring ``get_dc_bins_summary``, so the report lists only what exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from .ledger import (
    IN_TRANSIT,
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_quarantine_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .lots import Lot, LotBook
from .master_data import MasterData
from .region_transfers import STATUS_IN_TRANSIT, RegionTransferBook

GROUP_DC = "dc"
GROUP_REGION = "region"
GROUP_SKU = "sku"
GROUP_LOT = "lot"

#: Grouping dimensions accepted by ``inventory_summary``.
GROUP_BY_CHOICES: tuple[str, ...] = (GROUP_DC, GROUP_REGION, GROUP_SKU, GROUP_LOT)


def _has_stock(*quantities: int) -> bool:
    """Return whether any reported quantity of a group row is non-zero."""
    return any(quantity != 0 for quantity in quantities)


@dataclass(frozen=True)
class DcStockGroup:
    """One DC's available, reserved, staged and quarantined eaches."""

    dc_id: str
    available_each: int
    reserved_each: int
    staged_each: int
    quarantine_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "staged_each": self.staged_each,
            "quarantine_each": self.quarantine_each,
        }


@dataclass(frozen=True)
class RegionStockGroup:
    """One region's DC stock plus the region transfers still in transit."""

    region: str
    available_each: int
    reserved_each: int
    in_transit_inbound_each: int
    in_transit_outbound_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "region": self.region,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "in_transit_inbound_each": self.in_transit_inbound_each,
            "in_transit_outbound_each": self.in_transit_outbound_each,
        }


@dataclass(frozen=True)
class SkuStockGroup:
    """One SKU's DC stock, in-transit stock and store on-hand."""

    sku_id: str
    dc_available_each: int
    dc_reserved_each: int
    in_transit_each: int
    store_on_hand_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "dc_available_each": self.dc_available_each,
            "dc_reserved_each": self.dc_reserved_each,
            "in_transit_each": self.in_transit_each,
            "store_on_hand_each": self.store_on_hand_each,
        }


@dataclass(frozen=True)
class LotStockGroup:
    """One lot's location breakdown across the DC and store echelons."""

    lot_id: str
    dc_id: str
    sku_id: str
    status: str
    available_each: int
    reserved_each: int
    in_transit_each: int
    quarantined_each: int
    expired_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "status": self.status,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "in_transit_each": self.in_transit_each,
            "quarantined_each": self.quarantined_each,
            "expired_each": self.expired_each,
        }


class InventorySummaryService:
    """Aggregates the ledger and lots into deterministic, sorted summary groups."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        lots: LotBook,
        transfers: RegionTransferBook,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._lots = lots
        self._transfers = transfers

    def summarize(self, *, group_by: str, sku_id: str | None) -> dict[str, Any]:
        """Return the summary rows of ``group_by``, optionally narrowed to one SKU."""
        scope = self._sku_scope(sku_id)
        groups = self._groups(group_by, scope)
        return {
            "group_by": group_by,
            "groups": [group.to_dict() for group in groups],
        }

    def _sku_scope(self, sku_id: str | None) -> tuple[str, ...]:
        """Return the SKU ids the summary covers; an unknown filter SKU is an error."""
        if sku_id is not None:
            return (self._registry.require_sku(sku_id).sku_id,)
        return tuple(sku.sku_id for sku in self._registry.skus())

    def _groups(self, group_by: str, scope: tuple[str, ...]) -> tuple[Any, ...]:
        """Dispatch to the builder of ``group_by``."""
        if group_by == GROUP_DC:
            return self._dc_groups(scope)
        if group_by == GROUP_REGION:
            return self._region_groups(scope)
        if group_by == GROUP_SKU:
            return self._sku_groups(scope)
        return self._lot_groups(scope)

    def _total(self, bucket: str, scope: Sequence[str]) -> int:
        """Sum ``bucket`` over every SKU of ``scope``."""
        return sum(self._ledger.balance(bucket, sku_id) for sku_id in scope)

    def _dc_groups(self, scope: tuple[str, ...]) -> list[DcStockGroup]:
        """One row per DC holding stock, ascending by ``dc_id``."""
        groups: list[DcStockGroup] = []
        for dc_id in sorted(dc.dc_id for dc in self._registry.dcs()):
            group = DcStockGroup(
                dc_id=dc_id,
                available_each=self._total(dc_available_bucket(dc_id), scope),
                reserved_each=self._total(dc_reserved_bucket(dc_id), scope),
                staged_each=self._total(
                    dc_outbound_staging_bucket(dc_id), scope
                ),
                quarantine_each=self._total(
                    dc_quarantine_bucket(dc_id), scope
                ),
            )
            if _has_stock(
                group.available_each,
                group.reserved_each,
                group.staged_each,
                group.quarantine_each,
            ):
                groups.append(group)
        return groups

    def _region_groups(self, scope: tuple[str, ...]) -> list[RegionStockGroup]:
        """One row per DC region holding stock or in-transit transfers, ascending."""
        dcs_by_region: dict[str, list[str]] = {}
        for dc in self._registry.dcs():
            dcs_by_region.setdefault(dc.region, []).append(dc.dc_id)
        groups: list[RegionStockGroup] = []
        for region in sorted(dcs_by_region):
            dc_ids = dcs_by_region[region]
            inbound, outbound = self._region_transit_each(dc_ids, scope)
            group = RegionStockGroup(
                region=region,
                available_each=sum(
                    self._total(dc_available_bucket(dc_id), scope)
                    for dc_id in dc_ids
                ),
                reserved_each=sum(
                    self._total(dc_reserved_bucket(dc_id), scope)
                    for dc_id in dc_ids
                ),
                in_transit_inbound_each=inbound,
                in_transit_outbound_each=outbound,
            )
            if _has_stock(
                group.available_each,
                group.reserved_each,
                group.in_transit_inbound_each,
                group.in_transit_outbound_each,
            ):
                groups.append(group)
        return groups

    def _region_transit_each(
        self, dc_ids: Sequence[str], scope: tuple[str, ...]
    ) -> tuple[int, int]:
        """Return ``(inbound, outbound)`` eaches of active region transfers."""
        inbound = 0
        outbound = 0
        for transfer in self._transfers.values():
            if transfer.status != STATUS_IN_TRANSIT or transfer.sku_id not in scope:
                continue
            if transfer.to_dc_id in dc_ids:
                inbound += transfer.quantity_each
            if transfer.from_dc_id in dc_ids:
                outbound += transfer.quantity_each
        return inbound, outbound

    def _sku_groups(self, scope: tuple[str, ...]) -> list[SkuStockGroup]:
        """One row per SKU holding stock anywhere, ascending by ``sku_id``."""
        dc_ids = tuple(dc.dc_id for dc in self._registry.dcs())
        store_ids = tuple(store.store_id for store in self._registry.stores())
        groups: list[SkuStockGroup] = []
        for sku_id in sorted(scope):
            group = SkuStockGroup(
                sku_id=sku_id,
                dc_available_each=sum(
                    self._ledger.balance(dc_available_bucket(dc_id), sku_id)
                    for dc_id in dc_ids
                ),
                dc_reserved_each=sum(
                    self._ledger.balance(dc_reserved_bucket(dc_id), sku_id)
                    for dc_id in dc_ids
                ),
                in_transit_each=self._ledger.balance(IN_TRANSIT, sku_id),
                store_on_hand_each=sum(
                    self._ledger.balance(store_on_hand_bucket(store_id), sku_id)
                    for store_id in store_ids
                ),
            )
            if _has_stock(
                group.dc_available_each,
                group.dc_reserved_each,
                group.in_transit_each,
                group.store_on_hand_each,
            ):
                groups.append(group)
        return groups

    def _lot_groups(self, scope: tuple[str, ...]) -> list[LotStockGroup]:
        """One row per lot still holding stock, ascending by ``lot_id``."""
        groups: list[LotStockGroup] = []
        for lot in sorted(self._lots.all_lots(), key=lambda item: item.lot_id):
            if lot.sku_id not in scope:
                continue
            group = _lot_group(lot)
            if _has_stock(
                group.available_each,
                group.reserved_each,
                group.in_transit_each,
                group.quarantined_each,
                group.expired_each,
            ):
                groups.append(group)
        return groups


def _lot_group(lot: Lot) -> LotStockGroup:
    """Build the summary row of one lot from its tracked balances."""
    return LotStockGroup(
        lot_id=lot.lot_id,
        dc_id=lot.dc_id,
        sku_id=lot.sku_id,
        status=lot.status,
        available_each=lot.available_each,
        reserved_each=lot.reserved_each,
        in_transit_each=lot.in_transit_each,
        quarantined_each=lot.quarantined_each,
        expired_each=lot.expired_each,
    )
