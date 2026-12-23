"""Physical cycle counts: reconciliation of counted stock against DC balances.

A cycle count compares a physical count with the materialized available plus
reserved stock of one ``(dc_id, sku_id)`` location. A gain is booked in from the
external adjustment bucket, a loss is written off to it (nearest-expiry lots first)
and — when the loss exceeds what the location still has available — the newest
active ``RESERVED`` purchase orders are short-picked, refunding their credit.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .credit import CreditBook
from .ledger import (
    EXTERNAL_ADJUSTMENT,
    Movement,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .lots import LotService
from .master_data import MasterData
from .order_costing import bucket_decreases, cost_lines
from .outbox import EVENT_CYCLE_COUNT_ADJUSTED, EventDraft, Outbox
from .po_lines import per_sku_totals, reshape_lines
from .po_records import (
    STATUS_SHORT_PICKED,
    PurchaseOrder,
    PurchaseOrderBook,
)
from .records import RecordBook

#: Movement-id leg labels of the three cycle-count ledger moves.
GAIN_LEG = "GAIN"
LOSS_AVAILABLE_LEG = "LOSS_AVAILABLE"
LOSS_RESERVED_LEG = "LOSS_RESERVED"


def cycle_count_movement_id(count_id: str, leg: str) -> str:
    """Return the ledger movement id of one cycle-count adjustment leg."""
    return f"CYCLE_COUNT:{count_id}:{leg}"


@dataclass(frozen=True)
class CycleCount:
    """One submitted cycle count, kept to enforce unique ``count_id`` values."""

    count_id: str
    dc_id: str
    sku_id: str
    counted_each: int


@dataclass(frozen=True)
class ShortPickedPo:
    """One reserved purchase order shortened by a cycle-count loss."""

    po_id: str
    shorted_each: int
    refunded_credit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "shorted_each": self.shorted_each,
            "refunded_credit": self.refunded_credit,
        }


@dataclass(frozen=True)
class CycleCountOutcome:
    """The reconciliation of one physical count against the DC's book stock."""

    count_id: str
    dc_id: str
    sku_id: str
    expected_each: int
    counted_each: int
    variance_each: int
    short_picked_pos: tuple[ShortPickedPo, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "count_id": self.count_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expected_each": self.expected_each,
            "counted_each": self.counted_each,
            "variance_each": self.variance_each,
            "short_picked_pos": [item.to_dict() for item in self.short_picked_pos],
        }


class CycleCountBook(RecordBook):
    """Per-system store of submitted cycle counts."""

    def __init__(self) -> None:
        super().__init__("Cycle count")


class CycleCountService:
    """Reconciles physical counts against stock, lots and active reservations.

    The count is judged against the materialized balances, so a drifted
    projection can still be counted and corrected; the location's freeze state is
    therefore irrelevant here. A zero variance moves nothing and logs nothing,
    and a loss validates both of its ledger legs before any lot, order or credit
    mutation, so a rejection leaves no trace.
    """

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        counts: CycleCountBook,
        po_book: PurchaseOrderBook,
        lots: LotService,
        outbox: Outbox,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._credit = credit
        self._counts = counts
        self._po_book = po_book
        self._lots = lots
        self._outbox = outbox

    def submit(
        self, *, count_id: str, dc_id: str, sku_id: str, counted_each: int
    ) -> CycleCountOutcome:
        """Reconcile ``counted_each`` against the location's materialized stock."""
        self._counts.ensure_absent(count_id)
        self._registry.require_dc(dc_id)
        self._registry.require_sku(sku_id)
        expected_each = self._expected_each(dc_id, sku_id)
        variance_each = counted_each - expected_each
        short_picked_pos: tuple[ShortPickedPo, ...] = ()
        if variance_each > 0:
            self._apply_gain(count_id, dc_id, sku_id, variance_each)
        elif variance_each < 0:
            short_picked_pos = self._apply_loss(
                count_id, dc_id, sku_id, -variance_each
            )
        if variance_each != 0:
            self._log_adjusted(count_id, dc_id, sku_id, variance_each)
        self._counts.add(
            count_id,
            CycleCount(
                count_id=count_id,
                dc_id=dc_id,
                sku_id=sku_id,
                counted_each=counted_each,
            ),
        )
        return CycleCountOutcome(
            count_id=count_id,
            dc_id=dc_id,
            sku_id=sku_id,
            expected_each=expected_each,
            counted_each=counted_each,
            variance_each=variance_each,
            short_picked_pos=short_picked_pos,
        )

    def _expected_each(self, dc_id: str, sku_id: str) -> int:
        """Return the book stock of a location: unlocked available plus reserved."""
        available = max(0, self._ledger.balance(dc_available_bucket(dc_id), sku_id))
        reserved = max(0, self._ledger.balance(dc_reserved_bucket(dc_id), sku_id))
        return available + reserved

    def _apply_gain(self, count_id: str, dc_id: str, sku_id: str, gain: int) -> None:
        """Book found stock in from the external adjustment bucket."""
        self._ledger.record(
            Movement(
                movement_id=cycle_count_movement_id(count_id, GAIN_LEG),
                from_bucket=EXTERNAL_ADJUSTMENT,
                to_bucket=dc_available_bucket(dc_id),
                sku_id=sku_id,
                quantity_each=gain,
                cause_id=count_id,
            )
        )

    def _apply_loss(
        self, count_id: str, dc_id: str, sku_id: str, loss: int
    ) -> tuple[ShortPickedPo, ...]:
        """Write ``loss`` off availability first, then off reserved stock.

        Returns the reservations shortened by the part of the loss that available
        stock could not absorb.
        """
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available = max(0, self._ledger.balance(available_bucket, sku_id))
        take_available = min(available, loss)
        reserved = max(0, self._ledger.balance(reserved_bucket, sku_id))
        take_reserved = min(loss - take_available, reserved)
        self._ledger.record_batch(
            self._loss_movements(
                count_id=count_id,
                sku_id=sku_id,
                available_bucket=available_bucket,
                reserved_bucket=reserved_bucket,
                take_available=take_available,
                take_reserved=take_reserved,
            )
        )
        self._lots.reduce_availability(dc_id, sku_id, take_available)
        return self._short_reservations(dc_id, sku_id, take_reserved)

    @staticmethod
    def _loss_movements(
        *,
        count_id: str,
        sku_id: str,
        available_bucket: str,
        reserved_bucket: str,
        take_available: int,
        take_reserved: int,
    ) -> tuple[Movement, ...]:
        """Build the loss write-off legs that the balances actually cover."""
        legs: list[Movement] = []
        if take_available > 0:
            legs.append(
                Movement(
                    movement_id=cycle_count_movement_id(
                        count_id, LOSS_AVAILABLE_LEG
                    ),
                    from_bucket=available_bucket,
                    to_bucket=EXTERNAL_ADJUSTMENT,
                    sku_id=sku_id,
                    quantity_each=take_available,
                    cause_id=count_id,
                )
            )
        if take_reserved > 0:
            legs.append(
                Movement(
                    movement_id=cycle_count_movement_id(count_id, LOSS_RESERVED_LEG),
                    from_bucket=reserved_bucket,
                    to_bucket=EXTERNAL_ADJUSTMENT,
                    sku_id=sku_id,
                    quantity_each=take_reserved,
                    cause_id=count_id,
                )
            )
        return tuple(legs)

    def _short_reservations(
        self, dc_id: str, sku_id: str, budget: int
    ) -> tuple[ShortPickedPo, ...]:
        """Short-pick the newest active reservations until ``budget`` is absorbed."""
        remaining = budget
        short_picked: list[ShortPickedPo] = []
        for order in self._po_book.reserved_at(dc_id, sku_id):
            if remaining <= 0:
                break
            shorted = min(CycleCountService._sku_each(order, sku_id), remaining)
            if shorted <= 0:
                continue
            short_picked.append(self._short_order(order, sku_id, shorted))
            remaining -= shorted
        return tuple(short_picked)

    @staticmethod
    def _sku_each(order: PurchaseOrder, sku_id: str) -> int:
        """Return how many eaches of ``sku_id`` ``order`` still reserves."""
        return dict(per_sku_totals(order.lines)).get(sku_id, 0)

    def _short_order(
        self, order: PurchaseOrder, sku_id: str, shorted: int
    ) -> ShortPickedPo:
        """Shrink ``order``'s ``sku_id`` by ``shorted``, refunding its credit.

        The refund is FX-locked: the reduced cost is recomputed from the order's
        own currency and locked rate, and only the difference is refunded.
        """
        requested = dict(per_sku_totals(order.lines))
        requested[sku_id] = requested.get(sku_id, 0) - shorted
        new_lines, _ = reshape_lines(order.lines, requested)
        costing = cost_lines(new_lines, order.currency, order.fx_rate_ppm)
        refunded_credit = self._credit.refund_all(
            order.store_id,
            bucket_decreases(order.supplier_costs, costing.supplier_costs),
        )
        self._lots.shorten_allocations(order.po_id, shorted)
        self._po_book.save(
            replace(
                order,
                status=STATUS_SHORT_PICKED,
                lines=new_lines,
                total_cost=costing.base_total_cost,
                original_total_cost=costing.original_total_cost,
                supplier_costs=costing.supplier_costs,
            )
        )
        return ShortPickedPo(
            po_id=order.po_id, shorted_each=shorted, refunded_credit=refunded_credit
        )

    def _log_adjusted(
        self, count_id: str, dc_id: str, sku_id: str, variance_each: int
    ) -> None:
        """Append the ``CYCLE_COUNT_ADJUSTED`` event of a non-zero variance count."""
        self._outbox.append(
            EventDraft(
                event_type=EVENT_CYCLE_COUNT_ADJUSTED,
                entity_id=count_id,
                store_id=None,
                dc_id=dc_id,
                sku_id=sku_id,
                quantity_each=abs(variance_each),
                amount=0,
            )
        )
