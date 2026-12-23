"""Order costing: price an order in its store currency and convert it to base.

This module is the single authority for how an order's lines become the amounts
that credit, refunds and settlement are booked in:

1. every line's cost is ``quantity_each * unit_price`` in the store currency;
2. the order's original-currency total is converted to the base currency with the
   FX rate locked when the order was placed (``(amount * rate_ppm) // 1_000_000``);
3. that converted total is split over the supplier credit buckets proportionally
   to their original-currency cost (largest residue first), so the buckets always
   add up to the converted total exactly and refunds leave no residue.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .credit import SupplierCosts
from .fx import PPM, convert_amount
from .po_lines import PoLine, original_supplier_costs
from .price_lists import PriceListService


@dataclass(frozen=True)
class OrderCosting:
    """What one order costs in its store currency and in the base currency."""

    currency: str
    fx_rate_ppm: int
    original_total_cost: int
    base_total_cost: int
    supplier_costs: SupplierCosts


def price_lines(
    lines: tuple[PoLine, ...],
    *,
    unit_price: int | None,
    currency: str,
    prices: PriceListService,
) -> tuple[PoLine, ...]:
    """Return ``lines`` priced in ``currency``.

    An explicitly supplied ``unit_price`` prices every line; otherwise each line
    is priced from the price list of its ``(sku, supplier, currency)`` triple and
    a missing entry rejects the whole order.
    """
    return tuple(
        replace(
            line,
            unit_price=(
                unit_price
                if unit_price is not None
                else prices.require_price(line.sku_id, line.supplier_id, currency)
            ),
        )
        for line in lines
    )


def cost_from_buckets(
    original_costs: SupplierCosts, currency: str, fx_rate_ppm: int
) -> OrderCosting:
    """Cost an order from its ``(supplier_id, original-currency cost)`` buckets."""
    original_total = sum(amount for _, amount in original_costs)
    base_total = convert_amount(original_total, fx_rate_ppm)
    return OrderCosting(
        currency=currency,
        fx_rate_ppm=fx_rate_ppm,
        original_total_cost=original_total,
        base_total_cost=base_total,
        supplier_costs=_base_buckets(original_costs, base_total, fx_rate_ppm),
    )


def cost_lines(
    lines: tuple[PoLine, ...], currency: str, fx_rate_ppm: int
) -> OrderCosting:
    """Cost priced ``lines`` in ``currency`` and convert them to the base currency."""
    return cost_from_buckets(original_supplier_costs(lines), currency, fx_rate_ppm)


def zero_costing(currency: str, fx_rate_ppm: int) -> OrderCosting:
    """Return the costing of an order that is priced but charges nothing."""
    return OrderCosting(
        currency=currency,
        fx_rate_ppm=fx_rate_ppm,
        original_total_cost=0,
        base_total_cost=0,
        supplier_costs=(),
    )


def bucket_decreases(old_costs: SupplierCosts, new_costs: SupplierCosts) -> SupplierCosts:
    """Return the per-supplier drop from one charge to a reduced one."""
    remaining = dict(new_costs)
    return tuple(
        (supplier_id, amount - remaining.get(supplier_id, 0))
        for supplier_id, amount in old_costs
        if amount - remaining.get(supplier_id, 0) > 0
    )


def _base_buckets(
    original_costs: SupplierCosts, base_total: int, fx_rate_ppm: int
) -> SupplierCosts:
    """Split ``base_total`` over the buckets proportionally to their originals.

    Each bucket first takes its own floored conversion; the few units of residue
    (always fewer than the number of buckets) go one each to the buckets with the
    largest fractional remainders, ties broken by first-seen order. Bucket charges
    therefore add up to the converted total of the order exactly.
    """
    floors = [
        (supplier_id, convert_amount(amount, fx_rate_ppm))
        for supplier_id, amount in original_costs
    ]
    residue = base_total - sum(amount for _, amount in floors)
    if residue <= 0 or not floors:
        return tuple(floors)
    by_residue = sorted(
        range(len(floors)),
        key=lambda index: (
            -((original_costs[index][1] * fx_rate_ppm) % PPM),
            index,
        ),
    )
    buckets = [[supplier_id, amount] for supplier_id, amount in floors]
    for step in range(residue):
        buckets[by_residue[step % len(by_residue)]][1] += 1
    return tuple((supplier_id, amount) for supplier_id, amount in buckets)
