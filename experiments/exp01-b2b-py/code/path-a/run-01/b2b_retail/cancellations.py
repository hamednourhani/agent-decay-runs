"""Pre-dispatch purchase order cancellation with stock, lot and credit release."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .credit import CreditBook
from .errors import invalid_state
from .ledger import Movement, StockLedger
from .lots import LotService
from .outbox import EVENT_PO_CANCELLED, Outbox, order_draft
from .po_lines import total_each
from .po_records import (
    STATUS_BACKORDERED,
    STATUS_CANCELLED,
    STATUS_PARTIALLY_CANCELLED,
    STATUS_RESERVED,
    STATUS_SPLIT,
    STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    refresh_root_status,
)
from .reservations import release_lines, release_source_bucket, refund_order_credit

#: Statuses from which a purchase order may still be cancelled pre-dispatch.
CANCELLABLE_STATUSES: tuple[str, ...] = (
    STATUS_RESERVED,
    STATUS_STAGED,
    STATUS_BACKORDERED,
    STATUS_SPLIT,
    STATUS_PARTIALLY_CANCELLED,
)

#: Movement-id label of the legs returning cancelled stock to DC availability.
CANCEL_MOVEMENT_LABEL = "CANCEL"


@dataclass(frozen=True)
class Cancellation:
    """The outcome of one (possibly cascading) cancellation."""

    po_id: str
    released_each: int
    refunded_credit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "status": STATUS_CANCELLED,
            "released_each": self.released_each,
            "refunded_credit": self.refunded_credit,
        }


@dataclass(frozen=True)
class _ReleasePlan:
    """What cancelling one leaf order moves, restores and refunds."""

    order: PurchaseOrder
    movements: tuple[Movement, ...]
    released_each: int
    holds_stock: bool


class CancellationService:
    """Cancels pre-dispatch purchase orders, restoring stock, lots and credit.

    Cancelling a ``SPLIT``/``PARTIALLY_CANCELLED`` root cascades over every
    non-cancelled child; cancelling a single child re-derives its root's status.
    Every rule is checked and every ledger leg validated before anything mutates,
    so a rejected cancellation leaves no trace.
    """

    def __init__(
        self,
        ledger: StockLedger,
        credit: CreditBook,
        book: PurchaseOrderBook,
        lots: LotService,
        outbox: Outbox,
    ) -> None:
        self._ledger = ledger
        self._credit = credit
        self._book = book
        self._lots = lots
        self._outbox = outbox

    def cancel(self, po_id: str, reason: str) -> Cancellation:
        """Release a cancellable order (and its children) and mark it CANCELLED."""
        order = self._book.require(po_id)
        targets = self._targets(order)
        for candidate in (order, *targets):
            self._ensure_cancellable(candidate)
        plans = tuple(self._plan(target) for target in targets)
        self._ledger.record_batch(
            movement for plan in plans for movement in plan.movements
        )
        for plan in plans:
            self._lots.release_allocations(plan.order.po_id)
        refunds = self._refunds(plans)
        for plan, refunded in zip(plans, refunds):
            self._book.save(
                replace(plan.order, status=STATUS_CANCELLED, cancel_reason=reason)
            )
            self._log_cancelled(plan, refunded)
        self._close_root(order, reason)
        return Cancellation(
            po_id=order.po_id,
            released_each=sum(plan.released_each for plan in plans),
            refunded_credit=sum(refunds),
        )

    def _targets(self, order: PurchaseOrder) -> tuple[PurchaseOrder, ...]:
        """Return the leaf orders one cancellation of ``order`` releases."""
        if not order.children:
            return (order,)
        return tuple(
            child
            for child in (self._book.require(child_id) for child_id in order.children)
            if child.status != STATUS_CANCELLED
        )

    def _ensure_cancellable(self, order: PurchaseOrder) -> None:
        """Reject a status that may no longer be cancelled (incl. duplicates)."""
        if order.status not in CANCELLABLE_STATUSES:
            raise invalid_state(
                "Purchase order", order.po_id, order.status, CANCELLABLE_STATUSES
            )

    def _plan(self, order: PurchaseOrder) -> _ReleasePlan:
        """Build the release legs and the credit refund of one cancellable order."""
        source = release_source_bucket(order)
        if source is None:
            return _ReleasePlan(
                order=order, movements=(), released_each=0, holds_stock=False
            )
        return _ReleasePlan(
            order=order,
            movements=release_lines(
                self._ledger,
                label=CANCEL_MOVEMENT_LABEL,
                po_id=order.po_id,
                dc_id=order.dc_id,
                source_bucket=source,
                lines=order.lines,
            ),
            released_each=total_each(order.lines),
            holds_stock=True,
        )

    def _refunds(self, plans: tuple[_ReleasePlan, ...]) -> tuple[int, ...]:
        """Refund the credit buckets each stock-holding order originally charged.

        Returns one refunded amount per plan, aligned with ``plans``; a
        backordered order holds no stock and therefore refunds nothing.
        """
        return tuple(
            refund_order_credit(self._credit, plan.order) if plan.holds_stock else 0
            for plan in plans
        )

    def _log_cancelled(self, plan: _ReleasePlan, refunded_credit: int) -> None:
        """Append the ``PO_CANCELLED`` event of one leaf order actually cancelled."""
        self._outbox.append(
            order_draft(
                EVENT_PO_CANCELLED,
                plan.order,
                quantity_each=plan.released_each,
                amount=refunded_credit,
            )
        )

    def _close_root(self, order: PurchaseOrder, reason: str) -> None:
        """Mark a cancelled root CANCELLED, else re-derive its parent root's status."""
        if order.children:
            self._book.save(
                replace(order, status=STATUS_CANCELLED, cancel_reason=reason)
            )
            return
        refresh_root_status(self._book, order.po_id)
