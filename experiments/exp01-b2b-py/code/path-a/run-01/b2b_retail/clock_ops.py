"""Business-clock operations plus the deterministic reservation-expiry sweep."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .clock import BusinessClock
from .credit import CreditBook
from .fair_share import FairShareAllocation, FairShareService
from .ledger import StockLedger
from .lots import LotService
from .outbox import EVENT_PO_EXPIRED, Outbox, order_draft
from .po_lines import total_each
from .po_records import (
    STATUS_EXPIRED,
    STATUS_RESERVED,
    PurchaseOrder,
    PurchaseOrderBook,
    refresh_root_status,
)
from .reservations import release_lines, release_source_bucket, refund_order_credit

#: Movement-id label of the legs returning expired reservations to DC availability.
EXPIRE_MOVEMENT_LABEL = "EXPIRE"


@dataclass(frozen=True)
class AdvanceOutcome:
    """What moving the business clock forward expired and handed back."""

    now: str
    expired_ids: tuple[str, ...]
    released_each: int
    refunded_credit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "now": self.now,
            "expired_ids": list(self.expired_ids),
            "released_each": self.released_each,
            "refunded_credit": self.refunded_credit,
        }


class ClockService:
    """Reads/moves the business clock and expires lapsed reservations in order.

    Reservations (``RESERVED`` POs and ``ACTIVE`` fair-share allocations) lapse
    when their ``expires_at`` date is reached, i.e. ``expires_at <= to``. Every
    lapse is applied with full release semantics in ``(expires_at, id)`` order.
    """

    def __init__(
        self,
        clock: BusinessClock,
        ledger: StockLedger,
        credit: CreditBook,
        book: PurchaseOrderBook,
        lots: LotService,
        fair_share: FairShareService,
        outbox: Outbox,
    ) -> None:
        self._clock = clock
        self._ledger = ledger
        self._credit = credit
        self._book = book
        self._lots = lots
        self._fair_share = fair_share
        self._outbox = outbox

    def now(self) -> str | None:
        """Return the current business date, or ``None`` while the clock is unset."""
        return self._clock.now()

    def set_clock(self, now: str) -> str:
        """Set the initial business date or move the clock forward; expire nothing."""
        return self._clock.set(now)

    def advance(self, to: str) -> AdvanceOutcome:
        """Move the clock to ``to`` and expire every reservation that lapsed by then."""
        self._clock.advance_target(to)
        orders = {
            order.po_id: order
            for order in self._book.orders()
            if order.status == STATUS_RESERVED
            and order.expires_at is not None
            and order.expires_at <= to
        }
        allocations = {
            allocation.allocation_id: allocation
            for allocation in self._fair_share.due_allocations(to)
        }
        schedule = sorted(
            [(order.expires_at, order.po_id) for order in orders.values()]
            + [(alloc.expires_at, alloc.allocation_id) for alloc in allocations.values()],
            key=lambda entry: (entry[0], entry[1]),
        )
        expired_ids: list[str] = []
        released_each = 0
        refunded_credit = 0
        for _, entity_id in schedule:
            order = orders.get(entity_id)
            if order is not None:
                released, refunded = self._expire_order(order)
            else:
                released, refunded = self._expire_allocation(
                    allocations[entity_id]
                )
            expired_ids.append(entity_id)
            released_each += released
            refunded_credit += refunded
        return AdvanceOutcome(
            now=self._clock.advance(to),
            expired_ids=tuple(expired_ids),
            released_each=released_each,
            refunded_credit=refunded_credit,
        )

    def _expire_order(self, order: PurchaseOrder) -> tuple[int, int]:
        """Release one lapsed PO's stock, lots and credit, and mark it EXPIRED."""
        source = release_source_bucket(order)
        released_each = 0
        if source is not None:
            self._ledger.record_batch(
                release_lines(
                    self._ledger,
                    label=EXPIRE_MOVEMENT_LABEL,
                    po_id=order.po_id,
                    dc_id=order.dc_id,
                    source_bucket=source,
                    lines=order.lines,
                )
            )
            released_each = total_each(order.lines)
            self._lots.release_allocations(order.po_id)
        refunded = refund_order_credit(self._credit, order)
        self._book.save(replace(order, status=STATUS_EXPIRED))
        refresh_root_status(self._book, order.po_id)
        self._outbox.append(
            order_draft(
                EVENT_PO_EXPIRED,
                order,
                quantity_each=released_each,
                amount=refunded,
            )
        )
        return released_each, refunded

    def _expire_allocation(
        self, allocation: FairShareAllocation
    ) -> tuple[int, int]:
        """Release one lapsed fair-share allocation's reserved grants."""
        return self._fair_share.expire(allocation), 0
