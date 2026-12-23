"""Store receipts: idempotent ingestion, delivered or deferred until dispatch."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .errors import invalid_state
from .idempotency import IdempotencyIndex
from .ledger import IN_TRANSIT, Movement, StockLedger, store_on_hand_bucket
from .lots import LotService
from .outbox import EVENT_GOODS_RECEIVED, Outbox, order_draft
from .po_lines import per_sku_totals, total_each
from .po_records import (
    STATUS_DELIVERED,
    STATUS_DISPATCHED,
    STATUS_RECEIPT_PENDING_DISPATCH,
    STATUS_RESERVED,
    PurchaseOrder,
    PurchaseOrderBook,
    require_shipment_match,
)

#: Reported when a receipt arrives before the dispatch it belongs to.
ANOMALY_OUT_OF_ORDER_RECEIPT = "OUT_OF_ORDER_RECEIPT"


@dataclass(frozen=True)
class StoreReceiptEvent:
    """One successfully ingested store receipt, delivered or deferred."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str
    store_id: str
    status: str
    total_received_each: int
    anomaly: str | None = None

    def replay_payload(self) -> tuple[str, ...]:
        """Return the request fields that must match for a replay to be accepted."""
        return (self.po_id, self.shipment_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "idempotency_key": self.idempotency_key,
            "po_id": self.po_id,
            "shipment_id": self.shipment_id,
            "store_id": self.store_id,
            "status": self.status,
            "total_received_each": self.total_received_each,
            "anomaly": self.anomaly,
        }


def receipt_movement_id(po_id: str, sku_id: str) -> str:
    """Return the deterministic ledger movement id for one received PO line."""
    return f"RECEIPT:{po_id}:{sku_id}"


def store_receipt_movements(order: PurchaseOrder) -> tuple[Movement, ...]:
    """Build the ``IN_TRANSIT`` -> ``STORE:<store>:ON_HAND`` leg per SKU ordered."""
    on_hand = store_on_hand_bucket(order.store_id)
    return tuple(
        Movement(
            movement_id=receipt_movement_id(order.po_id, sku_id),
            from_bucket=IN_TRANSIT,
            to_bucket=on_hand,
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=order.po_id,
        )
        for sku_id, quantity_each in per_sku_totals(order.lines)
    )


class StoreReceiptService:
    """Ingests store receipts, converging to the same ledger whatever the order."""

    def __init__(
        self,
        ledger: StockLedger,
        book: PurchaseOrderBook,
        events: IdempotencyIndex[StoreReceiptEvent],
        outbox: Outbox,
        lots: LotService,
    ) -> None:
        self._ledger = ledger
        self._book = book
        self._events = events
        self._outbox = outbox
        self._lots = lots

    def ingest(
        self, event_id: str, idempotency_key: str, po_id: str, shipment_id: str
    ) -> StoreReceiptEvent:
        """Replay a known receipt, otherwise deliver or defer it on PO status.

        An exact replay (same keys, same ``po_id``/``shipment_id``) returns the
        remembered response; a replay reusing a seen key with different keys or
        a different payload is rejected with ``IDEMPOTENCY_CONFLICT`` before any
        state is touched.
        """
        replayed = self._events.resolve(
            event_id, idempotency_key, (po_id, shipment_id)
        )
        if replayed is not None:
            return replayed
        order = self._book.require(po_id)
        if order.status == STATUS_DISPATCHED:
            return self._deliver(order, event_id, idempotency_key, shipment_id)
        if order.status == STATUS_RESERVED:
            return self._defer(order, event_id, idempotency_key, shipment_id)
        raise invalid_state(
            "Purchase order",
            po_id,
            order.status,
            (STATUS_DISPATCHED, STATUS_RESERVED),
        )

    def _deliver(
        self, order: PurchaseOrder, event_id: str, idempotency_key: str, shipment_id: str
    ) -> StoreReceiptEvent:
        """Move the dispatched shipment from transit into store on-hand.

        The lot side follows the same leg: the eaches a dispatch put in transit
        land in the receiving store's per-lot balance.
        """
        require_shipment_match(order, shipment_id)
        self._ledger.record_batch(store_receipt_movements(order))
        self._lots.deliver_allocations(order.po_id, order.store_id)
        self._book.save(replace(order, status=STATUS_DELIVERED))
        self._outbox.append(
            order_draft(
                EVENT_GOODS_RECEIVED,
                order,
                quantity_each=total_each(order.lines),
                amount=order.total_cost,
            )
        )
        return self._remember(
            order,
            event_id=event_id,
            idempotency_key=idempotency_key,
            shipment_id=shipment_id,
            status=STATUS_DELIVERED,
            anomaly=None,
        )

    def _defer(
        self, order: PurchaseOrder, event_id: str, idempotency_key: str, shipment_id: str
    ) -> StoreReceiptEvent:
        """Park the receipt until its dispatch arrives; no ledger movement yet."""
        self._book.save(
            replace(
                order,
                status=STATUS_RECEIPT_PENDING_DISPATCH,
                shipment_id=shipment_id,
            )
        )
        return self._remember(
            order,
            event_id=event_id,
            idempotency_key=idempotency_key,
            shipment_id=shipment_id,
            status=STATUS_RECEIPT_PENDING_DISPATCH,
            anomaly=ANOMALY_OUT_OF_ORDER_RECEIPT,
        )

    def _remember(
        self,
        order: PurchaseOrder,
        *,
        event_id: str,
        idempotency_key: str,
        shipment_id: str,
        status: str,
        anomaly: str | None,
    ) -> StoreReceiptEvent:
        return self._events.remember(
            StoreReceiptEvent(
                event_id=event_id,
                idempotency_key=idempotency_key,
                po_id=order.po_id,
                shipment_id=shipment_id,
                store_id=order.store_id,
                status=status,
                total_received_each=total_each(order.lines),
                anomaly=anomaly,
            )
        )

