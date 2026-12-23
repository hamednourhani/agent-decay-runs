"""Purchase order stock/credit commits: reservation legs and their release legs."""

from __future__ import annotations

from .credit import CreditBook
from .errors import DomainError, duplicate, insufficient_stock
from .outbox import EVENT_PO_RESERVED, Outbox, order_draft
from .ledger import (
    Movement,
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .order_costing import OrderCosting
from .po_lines import PoLine, per_sku_totals, total_each
from .po_records import (
    STATUS_BACKORDERED,
    STATUS_RESERVED,
    STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    reservation_movement_id,
)


def availability_error(
    ledger: StockLedger, dc_id: str, lines: tuple[PoLine, ...]
) -> DomainError | None:
    """Return the first DC availability shortfall for ``lines``, if any."""
    bucket = dc_available_bucket(dc_id)
    for sku_id, quantity_each in per_sku_totals(lines):
        available = ledger.balance(bucket, sku_id)
        if available < quantity_each:
            return insufficient_stock(bucket, sku_id, available, quantity_each)
    return None


def ensure_movements_absent(
    ledger: StockLedger, po_id: str, lines: tuple[PoLine, ...]
) -> None:
    """Reject a ``po_id`` whose reservation movement ids already exist."""
    for sku_id, _ in per_sku_totals(lines):
        movement_id = reservation_movement_id(po_id, sku_id)
        if ledger.has_movement(movement_id):
            raise duplicate("Movement", movement_id)


def ensure_reservable(
    ledger: StockLedger, po_id: str, dc_id: str, lines: tuple[PoLine, ...]
) -> None:
    """Reject the reservation when a line lacks stock or reuses a movement id."""
    error = availability_error(ledger, dc_id, lines)
    if error is not None:
        raise error
    ensure_movements_absent(ledger, po_id, lines)


def reserve_lines(
    ledger: StockLedger, po_id: str, dc_id: str, lines: tuple[PoLine, ...]
) -> None:
    """Move each SKU's aggregated quantity from DC availability into DC reserve."""
    available = dc_available_bucket(dc_id)
    reserved = dc_reserved_bucket(dc_id)
    for sku_id, quantity_each in per_sku_totals(lines):
        ledger.record(
            Movement(
                movement_id=reservation_movement_id(po_id, sku_id),
                from_bucket=available,
                to_bucket=reserved,
                sku_id=sku_id,
                quantity_each=quantity_each,
                cause_id=po_id,
            )
        )


def release_source_bucket(order: PurchaseOrder) -> str | None:
    """Return the DC bucket holding ``order``'s stock, or ``None`` when it holds none.

    ``RESERVED`` orders hold their lines in DC reserve, ``STAGED`` ones in outbound
    staging, and a ``BACKORDERED`` order holds no stock at all and releases nothing.
    """
    if order.status == STATUS_RESERVED:
        return dc_reserved_bucket(order.dc_id)
    if order.status == STATUS_STAGED:
        return dc_outbound_staging_bucket(order.dc_id)
    return None


def release_movement_id(
    ledger: StockLedger, label: str, po_id: str, sku_id: str
) -> str:
    """Return the first unused ``<label>:<po_id>:<sku_id>[:<n>]`` movement id.

    Cancelling a PO releases each of its SKUs once, while an amended PO may release
    the same SKU several times, so repeated releases take a numeric suffix.
    """
    return ledger.unique_movement_id(f"{label}:{po_id}:{sku_id}")


def release_lines(
    ledger: StockLedger,
    *,
    label: str,
    po_id: str,
    dc_id: str,
    source_bucket: str,
    lines: tuple[PoLine, ...],
) -> tuple[Movement, ...]:
    """Build one leg per SKU returning released stock to ``DC:<dc_id>:AVAILABLE``."""
    target = dc_available_bucket(dc_id)
    return tuple(
        Movement(
            movement_id=release_movement_id(ledger, label, po_id, sku_id),
            from_bucket=source_bucket,
            to_bucket=target,
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=po_id,
        )
        for sku_id, quantity_each in per_sku_totals(lines)
    )


def refund_order_credit(credit: CreditBook, order: PurchaseOrder) -> int:
    """Refund exactly the ``(store_id, supplier_id)`` buckets ``order`` charged.

    Returns the total amount actually refunded (each bucket floored at zero).
    """
    return credit.refund_all(order.store_id, order.supplier_costs)


def save_reserved_order(
    ledger: StockLedger,
    credit: CreditBook,
    book: PurchaseOrderBook,
    outbox: Outbox,
    *,
    po_id: str,
    store_id: str,
    dc_id: str,
    lines: tuple[PoLine, ...],
    costing: OrderCosting,
    expires_at: str | None = None,
) -> PurchaseOrder:
    """Validate, reserve, charge per supplier bucket and store a RESERVED order.

    This is the single point where a purchase order becomes ``RESERVED``, so it is
    also where the outbox records the ``PO_RESERVED`` event (after every mutation
    succeeded, so a rejection logs nothing). ``costing`` carries the amounts
    booked in the base currency: the credit buckets charged and the order's
    ``total_cost``. The order keeps the costing's store currency, original-currency
    total and locked FX rate, which is what makes later refunds FX-locked.
    """
    ensure_reservable(ledger, po_id, dc_id, lines)
    reserve_lines(ledger, po_id, dc_id, lines)
    credit.charge_all(store_id, costing.supplier_costs)
    order = book.add(
        PurchaseOrder(
            po_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            status=STATUS_RESERVED,
            total_cost=costing.base_total_cost,
            lines=lines,
            expires_at=expires_at,
            supplier_costs=costing.supplier_costs,
            currency=costing.currency,
            original_total_cost=costing.original_total_cost,
            fx_rate_ppm=costing.fx_rate_ppm,
        )
    )
    outbox.append(
        order_draft(
            EVENT_PO_RESERVED,
            order,
            quantity_each=total_each(lines),
            amount=costing.base_total_cost,
        )
    )
    return order


def save_unreserved_order(
    book: PurchaseOrderBook,
    *,
    po_id: str,
    store_id: str,
    dc_id: str,
    lines: tuple[PoLine, ...],
    costing: OrderCosting,
) -> PurchaseOrder:
    """Store a BACKORDERED order: priced only, with no ledger or credit effect."""
    return book.add(
        PurchaseOrder(
            po_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            status=STATUS_BACKORDERED,
            total_cost=costing.base_total_cost,
            lines=lines,
            currency=costing.currency,
            original_total_cost=costing.original_total_cost,
            fx_rate_ppm=costing.fx_rate_ppm,
        )
    )
