"""Read-only cross-echelon available-to-promise (ATP) synthesis."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import LotBook, is_expired, is_usable
from .master_data import MasterData
from .po_records import STATUS_BACKORDERED, PurchaseOrderBook
from .supplier_orders import OPEN_STATUSES, SupplierPoBook
from .transfers import STATUS_IN_TRANSIT, DcTransferBook


@dataclass(frozen=True)
class LotAvailability:
    """The remaining availability of one non-expired lot at a DC/SKU."""

    lot_id: str
    expiry_date: str
    available_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
        }


@dataclass(frozen=True)
class AtpSnapshot:
    """One synthesized availability picture for a ``(dc_id, sku_id)`` location."""

    dc_id: str
    sku_id: str
    available_each: int
    reserved_each: int
    inbound_po_each: int
    in_transit_in_each: int
    backordered_each: int
    net_atp_each: int
    lots: tuple[LotAvailability, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "inbound_po_each": self.inbound_po_each,
            "in_transit_in_each": self.in_transit_in_each,
            "backordered_each": self.backordered_each,
            "net_atp_each": self.net_atp_each,
            "lots": [lot.to_dict() for lot in self.lots],
        }


@dataclass(frozen=True)
class CrossDockAtpSnapshot:
    """Cross-dock availability of one ``(dc_id, sku_id)`` location on a date.

    ``staged_each`` and ``inbound_dock_each`` are cross-dock-private buckets and
    stay out of ``net_atp_each``, which reuses the plain ATP formula unchanged.
    """

    dc_id: str
    sku_id: str
    as_of_date: str
    available_each: int
    staged_each: int
    inbound_dock_each: int
    net_atp_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "as_of_date": self.as_of_date,
            "available_each": self.available_each,
            "staged_each": self.staged_each,
            "inbound_dock_each": self.inbound_dock_each,
            "net_atp_each": self.net_atp_each,
        }


def net_atp_each(
    available_each: int,
    inbound_po_each: int,
    in_transit_in_each: int,
    backordered_each: int,
) -> int:
    """The single ATP formula: available plus inbound supply minus backorders."""
    return available_each + inbound_po_each + in_transit_in_each - backordered_each


class AtpService:
    """Synthesizes ATP figures from the ledger, PO books, transfers and lots."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        supplier_pos: SupplierPoBook,
        transfers: DcTransferBook,
        po_book: PurchaseOrderBook,
        lots: LotBook,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._supplier_pos = supplier_pos
        self._transfers = transfers
        self._po_book = po_book
        self._lots = lots

    def query(
        self, *, dc_id: str, sku_id: str, as_of_date: str | None
    ) -> AtpSnapshot:
        """Return the availability snapshot for a registered ``(dc_id, sku_id)``."""
        self._registry.require_dc(dc_id)
        self._registry.require_sku(sku_id)
        available_each = self._available_each(dc_id, sku_id, as_of_date)
        inbound_po_each = self._inbound_po_each(dc_id, sku_id)
        in_transit_in_each = self._in_transit_in_each(dc_id, sku_id)
        backordered_each = self._backordered_each(dc_id, sku_id)
        return AtpSnapshot(
            dc_id=dc_id,
            sku_id=sku_id,
            available_each=available_each,
            reserved_each=self._ledger.balance(dc_reserved_bucket(dc_id), sku_id),
            inbound_po_each=inbound_po_each,
            in_transit_in_each=in_transit_in_each,
            backordered_each=backordered_each,
            net_atp_each=net_atp_each(
                available_each, inbound_po_each, in_transit_in_each, backordered_each
            ),
            lots=self._available_lots(dc_id, sku_id, as_of_date),
        )

    def cross_dock_query(
        self, *, dc_id: str, sku_id: str, as_of_date: str
    ) -> CrossDockAtpSnapshot:
        """Return the cross-dock availability picture of one ``(dc_id, sku_id)``.

        ``staged_each`` and ``inbound_dock_each`` are reported alongside the plain
        ATP figures but never folded into ``net_atp_each``.
        """
        self._registry.require_dc(dc_id)
        self._registry.require_sku(sku_id)
        available_each = self._available_each(dc_id, sku_id, as_of_date)
        return CrossDockAtpSnapshot(
            dc_id=dc_id,
            sku_id=sku_id,
            as_of_date=as_of_date,
            available_each=available_each,
            staged_each=self._ledger.balance(
                dc_outbound_staging_bucket(dc_id), sku_id
            ),
            inbound_dock_each=self._ledger.balance(
                dc_inbound_dock_bucket(dc_id), sku_id
            ),
            net_atp_each=net_atp_each(
                available_each,
                self._inbound_po_each(dc_id, sku_id),
                self._in_transit_in_each(dc_id, sku_id),
                self._backordered_each(dc_id, sku_id),
            ),
        )

    def _available_each(self, dc_id: str, sku_id: str, as_of_date: str | None) -> int:
        """Return the AVAILABLE balance net of any expired lot on ``as_of_date``."""
        materialized = self._ledger.balance(dc_available_bucket(dc_id), sku_id)
        if as_of_date is None:
            return materialized
        return materialized - self._expired_lot_each(dc_id, sku_id, as_of_date)

    def _expired_lot_each(self, dc_id: str, sku_id: str, as_of_date: str) -> int:
        """Return the still-available eaches held in lots expired on ``as_of_date``."""
        return sum(
            lot.available_each
            for lot in self._lots.lots_at(dc_id, sku_id)
            if is_expired(lot.expiry_date, as_of_date)
        )

    def _available_lots(
        self, dc_id: str, sku_id: str, as_of_date: str | None
    ) -> tuple[LotAvailability, ...]:
        """Return the usable, still-stocked lots ordered by expiry then lot id.

        A recalled lot is never usable, so it never shows up as available here.
        """
        usable = sorted(
            (
                lot
                for lot in self._lots.lots_at(dc_id, sku_id)
                if is_usable(lot, as_of_date)
            ),
            key=lambda lot: (lot.expiry_date, lot.lot_id),
        )
        return tuple(
            LotAvailability(
                lot_id=lot.lot_id,
                expiry_date=lot.expiry_date,
                available_each=lot.available_each,
            )
            for lot in usable
        )

    def _inbound_po_each(self, dc_id: str, sku_id: str) -> int:
        """Return the still-outstanding eaches of open supplier POs for the location."""
        return sum(
            order.outstanding_each
            for order in self._supplier_pos.values()
            if order.dc_id == dc_id
            and order.sku_id == sku_id
            and order.status in OPEN_STATUSES
        )

    def _in_transit_in_each(self, dc_id: str, sku_id: str) -> int:
        """Return the eaches of inter-DC transfers currently inbound to ``dc_id``."""
        return sum(
            transfer.quantity_each
            for transfer in self._transfers.values()
            if transfer.to_dc_id == dc_id
            and transfer.sku_id == sku_id
            and transfer.status == STATUS_IN_TRANSIT
        )

    def _backordered_each(self, dc_id: str, sku_id: str) -> int:
        """Return the backordered eaches across every backordered PO at ``dc_id``."""
        return sum(
            line.quantity_each
            for order in self._po_book.orders()
            if order.dc_id == dc_id and order.status == STATUS_BACKORDERED
            for line in order.lines
            if line.sku_id == sku_id
        )
