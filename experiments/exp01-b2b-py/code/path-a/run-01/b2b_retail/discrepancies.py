"""Store receipts with damaged/short discrepancies, conserving every shipped unit."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .errors import discrepancy_exceeds_shipped, invalid_state, missing_po_line
from .ledger import (
    IN_TRANSIT,
    LOSS_UNSELLABLE,
    Movement,
    StockLedger,
    store_on_hand_bucket,
)
from .fx import convert_amount
from .outbox import EVENT_DISCREPANCY_RECORDED, EventDraft, Outbox
from .po_lines import per_sku_totals, sku_unit_price
from .po_records import (
    STATUS_DELIVERED,
    STATUS_DELIVERED_WITH_DISCREPANCY,
    STATUS_DISPATCHED,
    PurchaseOrder,
    PurchaseOrderBook,
)
from .records import RecordBook


@dataclass(frozen=True)
class StoreDiscrepancyReceipt:
    """One recorded store receipt splitting a shipment into good and lost units."""

    receipt_id: str
    po_id: str
    store_id: str
    sku_id: str
    shipped_each: int
    good_each: int
    damaged_each: int
    short_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "po_id": self.po_id,
            "store_id": self.store_id,
            "sku_id": self.sku_id,
            "shipped_each": self.shipped_each,
            "good_each": self.good_each,
            "damaged_each": self.damaged_each,
            "short_each": self.short_each,
            "status": self.status,
        }


class DiscrepancyReceiptBook(RecordBook):
    """Per-system store of discrepancy receipts."""

    def __init__(self) -> None:
        super().__init__("Store receipt")


def good_movement_id(receipt_id: str) -> str:
    """Return the ledger movement id crediting sellable units to the store."""
    return f"STORE_RECEIPT:{receipt_id}:GOOD"


def loss_movement_id(receipt_id: str) -> str:
    """Return the ledger movement id writing off unsellable units."""
    return f"STORE_RECEIPT:{receipt_id}:LOSS"


def shipped_each_for(order: PurchaseOrder, sku_id: str) -> int:
    """Return the quantity ``order`` shipped for ``sku_id``; reject absent lines."""
    quantity = dict(per_sku_totals(order.lines)).get(sku_id)
    if quantity is None:
        raise missing_po_line(order.po_id, sku_id)
    return quantity


def loss_cost(order: PurchaseOrder, sku_id: str, loss_each: int) -> int:
    """Return the base-currency value of ``loss_each`` lost units of one SKU.

    The loss is priced at the SKU's own line price in the order's currency and
    converted with the order's locked FX rate, so the credit booked into
    settlement stays in the base currency and never moves with later rates.
    """
    price = sku_unit_price(order.lines, sku_id) or 0
    return convert_amount(loss_each * price, order.fx_rate_ppm)


def discrepancy_movements(
    order: PurchaseOrder,
    receipt_id: str,
    sku_id: str,
    good_each: int,
    loss_each: int,
) -> tuple[Movement, ...]:
    """Build the ``IN_TRANSIT`` legs for the good and lost parts of a receipt.

    Both legs are omitted when their quantity is zero, so a clean delivery only
    credits the store while a fully lost delivery only writes off.
    """
    on_hand = store_on_hand_bucket(order.store_id)
    legs: list[Movement] = []
    if good_each > 0:
        legs.append(
            Movement(
                movement_id=good_movement_id(receipt_id),
                from_bucket=IN_TRANSIT,
                to_bucket=on_hand,
                sku_id=sku_id,
                quantity_each=good_each,
                cause_id=order.po_id,
            )
        )
    if loss_each > 0:
        legs.append(
            Movement(
                movement_id=loss_movement_id(receipt_id),
                from_bucket=IN_TRANSIT,
                to_bucket=LOSS_UNSELLABLE,
                sku_id=sku_id,
                quantity_each=loss_each,
                cause_id=order.po_id,
            )
        )
    return tuple(legs)


class DiscrepancyReceiptService:
    """Records store receipts that arrive damaged, short or both."""

    def __init__(
        self,
        ledger: StockLedger,
        book: PurchaseOrderBook,
        receipts: DiscrepancyReceiptBook,
        outbox: Outbox,
    ) -> None:
        self._ledger = ledger
        self._book = book
        self._receipts = receipts
        self._outbox = outbox

    def record(
        self,
        receipt_id: str,
        po_id: str,
        sku_id: str,
        good_each: int,
        damaged_each: int,
    ) -> StoreDiscrepancyReceipt:
        """Validate every rule, then post the good/loss legs and close the PO line."""
        self._receipts.ensure_absent(receipt_id)
        order = self._book.require(po_id)
        if order.status != STATUS_DISPATCHED:
            raise invalid_state(
                "Purchase order", po_id, order.status, (STATUS_DISPATCHED,)
            )
        shipped_each = shipped_each_for(order, sku_id)
        if good_each + damaged_each > shipped_each:
            raise discrepancy_exceeds_shipped(
                po_id, sku_id, shipped_each, good_each, damaged_each
            )
        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each
        self._ledger.record_batch(
            discrepancy_movements(order, receipt_id, sku_id, good_each, loss_each)
        )
        status = (
            STATUS_DELIVERED_WITH_DISCREPANCY if loss_each > 0 else STATUS_DELIVERED
        )
        self._book.save(replace(order, status=status))
        self._outbox.append(
            EventDraft(
                event_type=EVENT_DISCREPANCY_RECORDED,
                entity_id=order.po_id,
                store_id=order.store_id,
                dc_id=order.dc_id,
                sku_id=sku_id,
                quantity_each=loss_each,
                amount=loss_cost(order, sku_id, loss_each),
            )
        )
        return self._receipts.add(
            receipt_id,
            StoreDiscrepancyReceipt(
                receipt_id=receipt_id,
                po_id=po_id,
                store_id=order.store_id,
                sku_id=sku_id,
                shipped_each=shipped_each,
                good_each=good_each,
                damaged_each=damaged_each,
                short_each=short_each,
                status=status,
            ),
        )
