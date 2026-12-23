"""Append-only, gap-free event outbox plus the read-side settlement summary.

``Outbox`` is the single authority for the event log: every state- or
money-changing transition appends exactly one :class:`OutboxEvent` with the next
sequence number, so ``seq`` is strictly ``1, 2, 3, ...`` with no gaps. The log is
append-only (events are never edited or removed) and carries a monotonic
acknowledgement pointer. ``OutboxService`` is the read side: paged reads, acks and
the per-store settlement derived from the logged events.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import invalid_value
from .master_data import MasterData
from .po_lines import per_sku_totals
from .po_records import PurchaseOrder

EVENT_PO_RESERVED = "PO_RESERVED"
EVENT_PO_STAGED = "PO_STAGED"
EVENT_PO_CANCELLED = "PO_CANCELLED"
EVENT_PO_AMENDED = "PO_AMENDED"
EVENT_PO_EXPIRED = "PO_EXPIRED"
EVENT_PO_DISPATCHED = "PO_DISPATCHED"
EVENT_GOODS_RECEIVED = "GOODS_RECEIVED"
EVENT_DISCREPANCY_RECORDED = "DISCREPANCY_RECORDED"
EVENT_RMA_CREATED = "RMA_CREATED"
EVENT_RMA_DISPOSED = "RMA_DISPOSED"
EVENT_SPO_RECEIVED = "SPO_RECEIVED"
EVENT_CYCLE_COUNT_ADJUSTED = "CYCLE_COUNT_ADJUSTED"
EVENT_LOT_RECALLED = "LOT_RECALLED"

#: First sequence number the outbox hands out.
FIRST_SEQ = 1

#: ``get_outbox`` defaults when the request omits the paging fields.
DEFAULT_AFTER_SEQ = 0
DEFAULT_LIMIT = 100


@dataclass(frozen=True)
class EventDraft:
    """One event's payload before the outbox assigns its sequence number."""

    event_type: str
    entity_id: str
    store_id: str | None = None
    dc_id: str | None = None
    sku_id: str | None = None
    quantity_each: int = 0
    amount: int = 0


@dataclass(frozen=True)
class OutboxEvent:
    """One appended outbox event, sequenced and immutable."""

    seq: int
    event_type: str
    entity_id: str
    store_id: str | None
    dc_id: str | None
    sku_id: str | None
    quantity_each: int
    amount: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_type": self.event_type,
            "entity_id": self.entity_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "amount": self.amount,
        }


@dataclass(frozen=True)
class SettlementSummary:
    """The settlement position of one store, derived from its outbox events."""

    store_id: str
    dispatched_cost: int
    rma_credits: int
    discrepancy_credits: int
    net_payable: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "dispatched_cost": self.dispatched_cost,
            "rma_credits": self.rma_credits,
            "discrepancy_credits": self.discrepancy_credits,
            "net_payable": self.net_payable,
        }


def sole_sku_id(order: PurchaseOrder) -> str | None:
    """Return the order's only SKU id, or ``None`` when it carries several."""
    sku_ids = [sku_id for sku_id, _ in per_sku_totals(order.lines)]
    if len(sku_ids) == 1:
        return sku_ids[0]
    return None


def order_draft(
    event_type: str, order: PurchaseOrder, *, quantity_each: int, amount: int
) -> EventDraft:
    """Build the draft of a purchase-order event from the order's context."""
    return EventDraft(
        event_type=event_type,
        entity_id=order.po_id,
        store_id=order.store_id,
        dc_id=order.dc_id,
        sku_id=sole_sku_id(order),
        quantity_each=quantity_each,
        amount=amount,
    )


class Outbox:
    """Per-system append-only event log with a monotonic acknowledgement pointer."""

    def __init__(self) -> None:
        self._events: list[OutboxEvent] = []
        self._acked_seq = 0

    def append(self, draft: EventDraft) -> OutboxEvent:
        """Append ``draft`` as the next sequenced event and return it."""
        event = OutboxEvent(
            seq=len(self._events) + FIRST_SEQ,
            event_type=draft.event_type,
            entity_id=draft.entity_id,
            store_id=draft.store_id,
            dc_id=draft.dc_id,
            sku_id=draft.sku_id,
            quantity_each=draft.quantity_each,
            amount=draft.amount,
        )
        self._events.append(event)
        return event

    def events(self) -> tuple[OutboxEvent, ...]:
        """Return every appended event in ascending ``seq`` order."""
        return tuple(self._events)

    def last_seq(self) -> int:
        """Return the sequence number of the most recent event (0 when empty)."""
        return self.event_count()

    def event_count(self) -> int:
        """Return how many events have been appended to the log."""
        return len(self._events)

    def acked_seq(self) -> int:
        """Return the highest sequence number acknowledged so far."""
        return self._acked_seq

    def events_after(self, after_seq: int, limit: int) -> tuple[OutboxEvent, ...]:
        """Return events with ``seq > after_seq`` in ascending order, capped at ``limit``.

        Sequence numbers are gap-free and start at ``FIRST_SEQ``, so ``seq`` is the
        event's 1-based index and the page is a plain slice.
        """
        start = max(after_seq - FIRST_SEQ + 1, 0)
        return tuple(self._events[start : start + limit])

    def ack(self, seq: int) -> int:
        """Advance the acknowledgement pointer to ``seq``, never backwards."""
        if seq < self._acked_seq:
            raise invalid_value(
                "seq", f"must be >= the acknowledged seq {self._acked_seq}."
            )
        if seq > self.last_seq():
            raise invalid_value("seq", f"must be <= the last seq {self.last_seq()}.")
        self._acked_seq = seq
        return self._acked_seq


class OutboxService:
    """Read side of the outbox: paged reads, acks and per-store settlement."""

    def __init__(self, registry: MasterData, outbox: Outbox) -> None:
        self._registry = registry
        self._outbox = outbox

    def read(self, after_seq: int | None, limit: int | None) -> dict[str, Any]:
        """Return the event page after ``after_seq`` with the ack watermark."""
        events = self._outbox.events_after(
            DEFAULT_AFTER_SEQ if after_seq is None else after_seq,
            DEFAULT_LIMIT if limit is None else limit,
        )
        return {
            "events": [event.to_dict() for event in events],
            "last_seq": self._outbox.last_seq(),
            "acked_seq": self._outbox.acked_seq(),
        }

    def ack(self, seq: int) -> dict[str, Any]:
        """Acknowledge every event up to ``seq`` and return the new watermark."""
        return {"acked_seq": self._outbox.ack(seq)}

    def settlement(self, store_id: str) -> dict[str, Any]:
        """Derive ``store_id``'s settlement summary from its logged events."""
        store = self._registry.require_store(store_id)
        totals = self._store_totals(store.store_id)
        dispatched = totals[EVENT_PO_DISPATCHED]
        rma_credits = totals[EVENT_RMA_DISPOSED]
        discrepancy_credits = totals[EVENT_DISCREPANCY_RECORDED]
        return SettlementSummary(
            store_id=store.store_id,
            dispatched_cost=dispatched,
            rma_credits=rma_credits,
            discrepancy_credits=discrepancy_credits,
            net_payable=dispatched - rma_credits - discrepancy_credits,
        ).to_dict()

    def _store_totals(self, store_id: str) -> dict[str, int]:
        """Sum one store's settlement-relevant event amounts per event type."""
        totals = {
            EVENT_PO_DISPATCHED: 0,
            EVENT_RMA_DISPOSED: 0,
            EVENT_DISCREPANCY_RECORDED: 0,
        }
        for event in self._outbox.events():
            if event.store_id == store_id and event.event_type in totals:
                totals[event.event_type] += event.amount
        return totals
