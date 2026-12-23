"""Upstream supplier purchase orders (EDI 855) and DC goods-received notes."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .errors import invalid_state, over_receipt
from .ledger import EXTERNAL_VENDOR, Movement, StockLedger, dc_available_bucket
from .lifecycle import SkuLifecycleService
from .master_data import MasterData
from .order_rules import OrderRulesService
from .outbox import EVENT_SPO_RECEIVED, EventDraft, Outbox
from .records import RecordBook
from .uom import convert_to_each
from .vendor_packs import VendorPackService

STATUS_CREATED = "CREATED"
STATUS_ACKNOWLEDGED = "ACKNOWLEDGED"
STATUS_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
STATUS_RECEIVED = "RECEIVED"

#: Statuses from which a goods-received note may be booked against a supplier PO.
RECEIVABLE_STATUSES: tuple[str, ...] = (STATUS_ACKNOWLEDGED, STATUS_PARTIALLY_RECEIVED)

#: Statuses of supplier POs that still expect inbound stock at the DC dock.
OPEN_STATUSES: tuple[str, ...] = (
    STATUS_CREATED,
    STATUS_ACKNOWLEDGED,
    STATUS_PARTIALLY_RECEIVED,
)


@dataclass(frozen=True)
class SupplierPo:
    """A purchase order placed on an upstream supplier for one DC-bound SKU."""

    spo_id: str
    supplier_id: str
    dc_id: str
    sku_id: str
    ordered_each: int
    received_each: int
    status: str

    @property
    def outstanding_each(self) -> int:
        """The eaches still owed by the supplier before the PO is fully received."""
        return self.ordered_each - self.received_each

    def to_dict(self) -> dict[str, Any]:
        return {
            "spo_id": self.spo_id,
            "supplier_id": self.supplier_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "ordered_each": self.ordered_each,
            "received_each": self.received_each,
            "status": self.status,
        }


@dataclass(frozen=True)
class GoodsReceipt:
    """One booked goods-received note against a supplier purchase order."""

    grn_id: str
    spo_id: str
    dc_id: str
    sku_id: str
    received_each: int
    total_received_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "grn_id": self.grn_id,
            "spo_id": self.spo_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "received_each": self.received_each,
            "total_received_each": self.total_received_each,
            "status": self.status,
        }


class SupplierPoBook(RecordBook):
    """Per-system store of supplier purchase orders."""

    def __init__(self) -> None:
        super().__init__("Supplier purchase order")


class GoodsReceiptBook(RecordBook):
    """Per-system store of goods-received notes."""

    def __init__(self) -> None:
        super().__init__("Goods-received note")


def receipt_movement_id(grn_id: str) -> str:
    """Return the deterministic ledger movement id for one goods-received note."""
    return f"GRN:{grn_id}"


def receipt_status(total_received_each: int, ordered_each: int) -> str:
    """Return the PO status implied by a fully or partially received quantity."""
    return STATUS_RECEIVED if total_received_each == ordered_each else STATUS_PARTIALLY_RECEIVED


class SupplierReceivingService:
    """Creates, acknowledges and receives supplier purchase orders at the DC dock."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        po_book: SupplierPoBook,
        receipt_book: GoodsReceiptBook,
        packs: VendorPackService,
        rules: OrderRulesService,
        outbox: Outbox,
        lifecycle: SkuLifecycleService,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._po_book = po_book
        self._receipt_book = receipt_book
        self._packs = packs
        self._rules = rules
        self._outbox = outbox
        self._lifecycle = lifecycle

    def create_po(
        self,
        spo_id: str,
        supplier_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
    ) -> SupplierPo:
        """Validate every rule, then store the new supplier PO as ``CREATED``.

        The converted ``ordered_each`` must satisfy the ``(sku_id, supplier_id)``
        MOQ (when configured) and be a whole number of that supplier's cases. A
        discontinued SKU takes no new demand.
        """
        self._registry.require_supplier(supplier_id)
        self._registry.require_dc(dc_id)
        sku = self._registry.require_sku(sku_id)
        self._lifecycle.ensure_orderable((sku_id,))
        pack = self._packs.pack_for(sku, supplier_id)
        self._po_book.ensure_absent(spo_id)
        ordered_each = convert_to_each(sku, quantity, unit, pack).quantity_each
        self._rules.ensure_supplier_order(
            sku_id=sku_id,
            supplier_id=supplier_id,
            ordered_each=ordered_each,
            units_per_case=pack.units_per_case,
        )
        order = SupplierPo(
            spo_id=spo_id,
            supplier_id=supplier_id,
            dc_id=dc_id,
            sku_id=sku_id,
            ordered_each=ordered_each,
            received_each=0,
            status=STATUS_CREATED,
        )
        return self._po_book.add(spo_id, order)

    def create_replenishment_po(
        self, spo_id: str, supplier_id: str, dc_id: str, sku_id: str, ordered_each: int
    ) -> SupplierPo:
        """Store an already-rounded replenishment supplier PO as ``CREATED``.

        Automated replenishment computes ``ordered_each`` itself (whole supplier
        cases, at least the MOQ), so the quantity is stored as given; the record
        shape stays owned by this module.
        """
        self._registry.require_supplier(supplier_id)
        self._registry.require_dc(dc_id)
        self._registry.require_sku(sku_id)
        return self._po_book.add(
            spo_id,
            SupplierPo(
                spo_id=spo_id,
                supplier_id=supplier_id,
                dc_id=dc_id,
                sku_id=sku_id,
                ordered_each=ordered_each,
                received_each=0,
                status=STATUS_CREATED,
            ),
        )

    def acknowledge(self, spo_id: str) -> SupplierPo:
        """Move a ``CREATED`` supplier PO to ``ACKNOWLEDGED``."""
        order = self._po_book.require(spo_id)
        self._require_status(order, (STATUS_CREATED,))
        return self._po_book.save(
            spo_id, replace(order, status=STATUS_ACKNOWLEDGED)
        )

    def receive(
        self, grn_id: str, spo_id: str, quantity: int, unit: str
    ) -> GoodsReceipt:
        """Book a goods-received note, crediting DC availability from the vendor."""
        self._receipt_book.ensure_absent(grn_id)
        order = self._po_book.require(spo_id)
        self._require_status(order, RECEIVABLE_STATUSES)
        sku = self._registry.require_sku(order.sku_id)
        pack = self._packs.pack_for(sku, order.supplier_id)
        quantity_each = convert_to_each(sku, quantity, unit, pack).quantity_each
        total_received = order.received_each + quantity_each
        if total_received > order.ordered_each:
            raise over_receipt(spo_id, order.ordered_each, order.received_each, quantity_each)
        self._credit_dock(order, grn_id, quantity_each)
        status = receipt_status(total_received, order.ordered_each)
        self._po_book.save(
            spo_id, replace(order, received_each=total_received, status=status)
        )
        self._outbox.append(
            EventDraft(
                event_type=EVENT_SPO_RECEIVED,
                entity_id=spo_id,
                dc_id=order.dc_id,
                sku_id=order.sku_id,
                quantity_each=quantity_each,
                amount=0,
            )
        )
        return self._receipt_book.add(
            grn_id,
            GoodsReceipt(
                grn_id=grn_id,
                spo_id=spo_id,
                dc_id=order.dc_id,
                sku_id=order.sku_id,
                received_each=quantity_each,
                total_received_each=total_received,
                status=status,
            ),
        )

    def _credit_dock(self, order: SupplierPo, grn_id: str, quantity_each: int) -> None:
        """Move received stock from the vendor into DC availability."""
        self._ledger.record(
            Movement(
                movement_id=receipt_movement_id(grn_id),
                from_bucket=EXTERNAL_VENDOR,
                to_bucket=dc_available_bucket(order.dc_id),
                sku_id=order.sku_id,
                quantity_each=quantity_each,
                cause_id=grn_id,
            )
        )

    def _require_status(self, order: SupplierPo, allowed: tuple[str, ...]) -> None:
        if order.status not in allowed:
            raise invalid_state("Supplier purchase order", order.spo_id, order.status, allowed)
