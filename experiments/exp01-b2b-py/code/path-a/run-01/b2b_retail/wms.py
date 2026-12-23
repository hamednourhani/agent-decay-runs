"""WMS dispatch notifications: idempotent ingestion moving DC stock to transit."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .errors import invalid_state
from .idempotency import IdempotencyIndex
from .ledger import (
    IN_TRANSIT,
    Movement,
    StockLedger,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import LotService
from .outbox import EVENT_PO_DISPATCHED, Outbox, order_draft
from .po_lines import per_sku_totals, total_each
from .po_records import (
    STATUS_DELIVERED,
    STATUS_DISPATCHED,
    STATUS_RECEIPT_PENDING_DISPATCH,
    STATUS_RESERVED,
    STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    require_shipment_match,
)
from .receipts import store_receipt_movements


@dataclass(frozen=True)
class DispatchEvent:
    """One successfully ingested WMS dispatch notification."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str
    dc_id: str
    status: str
    total_dispatched_each: int

    def replay_payload(self) -> tuple[str, ...]:
        """Return the request fields that must match for a replay to be accepted."""
        return (self.po_id, self.shipment_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "idempotency_key": self.idempotency_key,
            "po_id": self.po_id,
            "shipment_id": self.shipment_id,
            "dc_id": self.dc_id,
            "status": self.status,
            "total_dispatched_each": self.total_dispatched_each,
        }


#: Statuses from which a WMS dispatch event can still ship the order's stock.
DISPATCHABLE_STATUSES: tuple[str, ...] = (
    STATUS_RESERVED,
    STATUS_STAGED,
    STATUS_RECEIPT_PENDING_DISPATCH,
)


def dispatch_movement_id(po_id: str, sku_id: str) -> str:
    """Return the deterministic ledger movement id for one dispatched PO line."""
    return f"DISPATCH:{po_id}:{sku_id}"


def dispatch_source_bucket(order: PurchaseOrder) -> str:
    """Return the bucket a dispatch ships from: outbound staging or DC reserve.

    A ``STAGED`` order holds cross-docked stock in ``DC:<dc>:OUTBOUND_STAGING``;
    every other dispatchable order ships reserved stock.
    """
    if order.status == STATUS_STAGED:
        return dc_outbound_staging_bucket(order.dc_id)
    return dc_reserved_bucket(order.dc_id)


def dispatch_transit_movements(order: PurchaseOrder) -> tuple[Movement, ...]:
    """Build the source-bucket -> ``IN_TRANSIT`` leg per SKU ordered."""
    source = dispatch_source_bucket(order)
    return tuple(
        Movement(
            movement_id=dispatch_movement_id(order.po_id, sku_id),
            from_bucket=source,
            to_bucket=IN_TRANSIT,
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=order.po_id,
        )
        for sku_id, quantity_each in per_sku_totals(order.lines)
    )


class WmsDispatchService:
    """Ingests WMS dispatch events, shipping reserved DC stock into transit."""

    def __init__(
        self,
        ledger: StockLedger,
        book: PurchaseOrderBook,
        events: IdempotencyIndex[DispatchEvent],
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
    ) -> DispatchEvent:
        """Replay a known event, otherwise dispatch or deliver a reserved PO.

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
        if order.status in (STATUS_RESERVED, STATUS_STAGED):
            return self._commit(
                order,
                movements=dispatch_transit_movements(order),
                status=STATUS_DISPATCHED,
                event_id=event_id,
                idempotency_key=idempotency_key,
                shipment_id=shipment_id,
            )
        if order.status == STATUS_RECEIPT_PENDING_DISPATCH:
            require_shipment_match(order, shipment_id)
            return self._commit(
                order,
                movements=(
                    dispatch_transit_movements(order) + store_receipt_movements(order)
                ),
                status=STATUS_DELIVERED,
                event_id=event_id,
                idempotency_key=idempotency_key,
                shipment_id=shipment_id,
            )
        raise invalid_state(
            "Purchase order",
            po_id,
            order.status,
            DISPATCHABLE_STATUSES,
        )

    def _commit(
        self,
        order: PurchaseOrder,
        *,
        movements: tuple[Movement, ...],
        status: str,
        event_id: str,
        idempotency_key: str,
        shipment_id: str,
    ) -> DispatchEvent:
        """Record the leg(s) atomically, then persist the new PO status.

        The lot legs mirror the stock legs: an order reserved against FEFO lots
        hands its allotment to transit on dispatch, and a combined
        dispatch-and-receipt also lands it in the receiving store's on-hand.
        """
        self._ledger.record_batch(movements)
        self._lots.ship_allocations(order.po_id)
        if status == STATUS_DELIVERED:
            self._lots.deliver_allocations(order.po_id, order.store_id)
        self._book.save(
            replace(order, status=status, shipment_id=shipment_id)
        )
        self._outbox.append(
            order_draft(
                EVENT_PO_DISPATCHED,
                order,
                quantity_each=total_each(order.lines),
                amount=order.total_cost,
            )
        )
        return self._events.remember(
            DispatchEvent(
                event_id=event_id,
                idempotency_key=idempotency_key,
                po_id=order.po_id,
                shipment_id=shipment_id,
                dc_id=order.dc_id,
                status=status,
                total_dispatched_each=total_each(order.lines),
            )
        )
