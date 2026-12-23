"""Purchase order lines: the aggregated line record plus request parsing."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .credit import aggregate_costs
from .errors import invalid_type, invalid_value
from .master_data import MasterData
from .uom import UNITS, convert_to_each
from .validation import (
    optional_nonempty_str,
    require_choice,
    require_int,
    require_nonempty_str,
)
from .vendor_packs import VendorPackService


@dataclass(frozen=True)
class PoLine:
    """One aggregated purchase order line, expressed in eaches.

    ``supplier_id`` is the vendor financing the line: the request's explicit
    ``supplier_id`` when given, else the SKU's registered default supplier.
    ``unit_price`` is the per-each price of the line in the order's store
    currency (``0`` for a line that has not been priced yet). Both are internal
    state, never serialized: the supplier is the bucket key of the line's store
    credit and the price the input of the order's original-currency cost.
    """

    sku_id: str
    quantity_each: int
    supplier_id: str
    unit_price: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"sku_id": self.sku_id, "quantity_each": self.quantity_each}


def total_each(lines: tuple[PoLine, ...]) -> int:
    """Return the sum of every line's quantity in eaches."""
    return sum(line.quantity_each for line in lines)


def line_cost(line: PoLine) -> int:
    """Return the cost of one line in the order's currency."""
    return line.quantity_each * line.unit_price


def per_sku_totals(lines: tuple[PoLine, ...]) -> tuple[tuple[str, int], ...]:
    """Sum line quantities per SKU, in first-seen order.

    Ledger legs are keyed by SKU alone, so lines of the same SKU sourced from
    different suppliers still move (and release) one aggregated quantity.
    """
    totals: dict[str, int] = {}
    for line in lines:
        totals[line.sku_id] = totals.get(line.sku_id, 0) + line.quantity_each
    return tuple(totals.items())


def sku_unit_price(lines: tuple[PoLine, ...], sku_id: str) -> int | None:
    """Return the unit price of the first line of ``sku_id``, else ``None``."""
    for line in lines:
        if line.sku_id == sku_id:
            return line.unit_price
    return None


def original_supplier_costs(
    lines: tuple[PoLine, ...]
) -> tuple[tuple[str, int], ...]:
    """Return the ``(supplier_id, cost)`` buckets ``lines`` charge in the order currency."""
    return aggregate_costs((line.supplier_id, line_cost(line)) for line in lines)


def reshape_lines(
    stored: tuple[PoLine, ...], requested: dict[str, int]
) -> tuple[tuple[PoLine, ...], tuple[PoLine, ...]]:
    """Split ``stored`` lines into the surviving ones and the decreases.

    Quantities are addressed per SKU while stored lines are per
    ``(sku_id, supplier_id)``: a SKU's remaining quantity is kept on its earliest
    supplier lines first, so the decrease (and therefore the credit refund of each
    supplier bucket) is attributed to the tail lines. SKUs absent from
    ``requested`` are decreased to zero.
    """
    remaining = dict(requested)
    new_lines: list[PoLine] = []
    decreases: list[PoLine] = []
    for line in stored:
        kept = min(line.quantity_each, remaining.get(line.sku_id, 0))
        remaining[line.sku_id] = remaining.get(line.sku_id, 0) - kept
        if kept > 0:
            new_lines.append(replace(line, quantity_each=kept))
        if kept < line.quantity_each:
            decreases.append(replace(line, quantity_each=line.quantity_each - kept))
    return tuple(new_lines), tuple(decreases)


def parse_lines(
    registry: MasterData, packs: VendorPackService, raw_lines: Any
) -> tuple[PoLine, ...]:
    """Validate ``raw_lines`` and aggregate repeats per SKU/supplier pair.

    Each line may name an optional ``supplier_id`` whose vendor pack converts
    that line's quantity and whose credit bucket the line charges; an absent
    supplier means the SKU's registered default supplier. Lines are aggregated in
    first-seen order and every line is validated before anything is returned.
    """
    if not isinstance(raw_lines, list):
        raise invalid_type("lines", "a list")
    if not raw_lines:
        raise invalid_value("lines", "must be a non-empty list.")
    totals: dict[tuple[str, str], int] = {}
    for index, raw_line in enumerate(raw_lines):
        if not isinstance(raw_line, dict):
            raise invalid_type(f"lines[{index}]", "a dict")
        sku_id = require_nonempty_str(raw_line.get("sku_id"), f"lines[{index}].sku_id")
        quantity = require_int(raw_line.get("quantity"), f"lines[{index}].quantity", minimum=1)
        unit = require_choice(raw_line.get("unit"), f"lines[{index}].unit", UNITS)
        supplier_id = optional_nonempty_str(
            raw_line.get("supplier_id"), f"lines[{index}].supplier_id"
        )
        sku = registry.require_sku(sku_id)
        pack = packs.pack_for(sku, supplier_id)
        conversion = convert_to_each(sku, quantity, unit, pack)
        key = (sku_id, supplier_id or sku.supplier_id)
        totals[key] = totals.get(key, 0) + conversion.quantity_each
    return tuple(
        PoLine(sku_id=sku_id, quantity_each=qty, supplier_id=supplier_id)
        for (sku_id, supplier_id), qty in totals.items()
    )
