"""Deterministic order splitting: allocation into immediate and backorder demand."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from typing import Callable

from .credit import CreditBook
from .ledger import StockLedger
from .order_costing import cost_lines, zero_costing
from .outbox import Outbox
from .po_lines import PoLine, total_each
from .po_records import STATUS_SPLIT, PurchaseOrder, PurchaseOrderBook
from .reservations import save_reserved_order, save_unreserved_order

AvailabilityLookup = Callable[[str], int]
DcAvailabilityLookup = Callable[[str, str], int]
FrozenLookup = Callable[[str, str], bool]
MultipleLookup = Callable[[str], int]


def _unit_multiple(sku_id: str) -> int:
    """Return the ``1`` order multiple used when a SKU configures none."""
    return 1


@dataclass(frozen=True)
class Allocation:
    """The immediately reservable and the backordered part of one request."""

    immediate: tuple[PoLine, ...]
    backordered: tuple[PoLine, ...]

    @property
    def immediate_each(self) -> int:
        return total_each(self.immediate)

    @property
    def is_full(self) -> bool:
        """True when every requested each can be reserved immediately."""
        return not self.backordered

    @property
    def is_zero(self) -> bool:
        """True when nothing can be reserved immediately."""
        return not self.immediate


def allocate_lines(
    lines: tuple[PoLine, ...],
    available_each: AvailabilityLookup,
    multiple_for: MultipleLookup = _unit_multiple,
) -> Allocation:
    """Split ``lines`` per SKU (first-seen order) into immediate and backorder parts.

    The reservable part of each SKU is floored to a whole ``multiple_for`` order
    multiple and the remainder becomes backorder demand. Each part keeps the
    line's supplier and unit price, so both children are priced as ordered.
    """
    immediate: list[PoLine] = []
    backordered: list[PoLine] = []
    for line in lines:
        multiple = multiple_for(line.sku_id)
        cap = min(max(0, available_each(line.sku_id)), line.quantity_each)
        take = (cap // multiple) * multiple
        if take > 0:
            immediate.append(
                replace(line, quantity_each=take)
            )
        if take < line.quantity_each:
            backordered.append(
                replace(line, quantity_each=line.quantity_each - take)
            )
    return Allocation(immediate=tuple(immediate), backordered=tuple(backordered))


def select_best_dc(
    priority: tuple[str, ...],
    lines: tuple[PoLine, ...],
    available_at: DcAvailabilityLookup,
    is_frozen: FrozenLookup,
    multiple_for: MultipleLookup = _unit_multiple,
) -> tuple[str, Allocation] | None:
    """Return the non-frozen DC fulfilling the most eaches, ties by priority order."""
    best: tuple[str, Allocation] | None = None
    for dc_id in priority:
        if any(is_frozen(dc_id, line.sku_id) for line in lines):
            continue
        allocation = allocate_lines(lines, partial(available_at, dc_id), multiple_for)
        if best is None or allocation.immediate_each > best[1].immediate_each:
            best = (dc_id, allocation)
    return best


@dataclass(frozen=True)
class SplitRequest:
    """The validated fields a split submission needs to persist its orders.

    ``expires_at`` is the reservation TTL date carried by the reserved part; a
    backordered remainder holds no stock and therefore never expires. ``currency``
    and ``fx_rate_ppm`` are the store currency and the FX rate locked by the
    submission, which price both children in the base currency.
    """

    po_id: str
    store_id: str
    dc_id: str
    lines: tuple[PoLine, ...]
    currency: str
    fx_rate_ppm: int
    expires_at: str | None = None


def split_child_ids(po_id: str) -> tuple[str, str]:
    """Return the ``(immediate, backorder)`` child PO ids of a split root."""
    return f"{po_id}-A", f"{po_id}-B"


def apply_allocation(
    ledger: StockLedger,
    credit: CreditBook,
    book: PurchaseOrderBook,
    outbox: Outbox,
    request: SplitRequest,
    allocation: Allocation,
) -> PurchaseOrder:
    """Persist the orders plus their ledger and credit effects for ``allocation``."""
    if allocation.is_full:
        return save_reserved_order(
            ledger,
            credit,
            book,
            outbox,
            po_id=request.po_id,
            store_id=request.store_id,
            dc_id=request.dc_id,
            lines=request.lines,
            costing=cost_lines(
                request.lines, request.currency, request.fx_rate_ppm
            ),
            expires_at=request.expires_at,
        )
    if allocation.is_zero:
        return save_unreserved_order(
            book,
            po_id=request.po_id,
            store_id=request.store_id,
            dc_id=request.dc_id,
            lines=request.lines,
            costing=zero_costing(request.currency, request.fx_rate_ppm),
        )
    return _apply_partial(ledger, credit, book, outbox, request, allocation)


def _apply_partial(
    ledger: StockLedger,
    credit: CreditBook,
    book: PurchaseOrderBook,
    outbox: Outbox,
    request: SplitRequest,
    allocation: Allocation,
) -> PurchaseOrder:
    """Create the immediate child, the backorder child and the SPLIT root."""
    immediate_id, backorder_id = split_child_ids(request.po_id)
    book.ensure_absent(immediate_id)
    book.ensure_absent(backorder_id)
    immediate_order = save_reserved_order(
        ledger,
        credit,
        book,
        outbox,
        po_id=immediate_id,
        store_id=request.store_id,
        dc_id=request.dc_id,
        lines=allocation.immediate,
        costing=cost_lines(
            allocation.immediate, request.currency, request.fx_rate_ppm
        ),
        expires_at=request.expires_at,
    )
    save_unreserved_order(
        book,
        po_id=backorder_id,
        store_id=request.store_id,
        dc_id=request.dc_id,
        lines=allocation.backordered,
        costing=cost_lines(
            allocation.backordered, request.currency, request.fx_rate_ppm
        ),
    )
    return book.add(
        PurchaseOrder(
            po_id=request.po_id,
            store_id=request.store_id,
            dc_id=request.dc_id,
            status=STATUS_SPLIT,
            total_cost=immediate_order.total_cost,
            lines=request.lines,
            children=(immediate_id, backorder_id),
            currency=immediate_order.currency,
            original_total_cost=immediate_order.original_total_cost,
            fx_rate_ppm=immediate_order.fx_rate_ppm,
        )
    )
