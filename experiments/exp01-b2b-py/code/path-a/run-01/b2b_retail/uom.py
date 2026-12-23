"""Strict integral Unit-of-Measure conversion rules."""

from __future__ import annotations

from dataclasses import dataclass

from .errors import invalid_value
from .master_data import Sku

EACH = "EACH"
CASE = "CASE"
PALLET = "PALLET"
UNITS: tuple[str, ...] = (EACH, CASE, PALLET)


@dataclass(frozen=True)
class PackSize:
    """Case and pallet nesting factors used for one SKU/supplier conversion."""

    units_per_case: int
    cases_per_pallet: int


@dataclass(frozen=True)
class Conversion:
    """Result of converting a quantity of ``unit`` into individual eaches."""

    sku_id: str
    quantity_each: int
    unit: str

    def to_dict(self) -> dict[str, object]:
        return {
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "unit": self.unit,
        }


def default_pack(sku: Sku) -> PackSize:
    """Return the SKU's default (single-supplier) pack configuration."""
    return PackSize(
        units_per_case=sku.units_per_case, cases_per_pallet=sku.cases_per_pallet
    )


def _each_per_unit(unit: str, pack: PackSize) -> int:
    if unit == EACH:
        return 1
    if unit == CASE:
        return pack.units_per_case
    if unit == PALLET:
        return pack.cases_per_pallet * pack.units_per_case
    raise invalid_value("unit", f"must be one of {list(UNITS)}.")


def convert_to_each(
    sku: Sku, quantity: int, unit: str, pack: PackSize | None = None
) -> Conversion:
    """Convert ``quantity`` of ``unit`` for ``sku`` into a quantity in eaches.

    Callers validate the request unit against :data:`UNITS`; the conversion
    factor lookup is the single source of truth for the arithmetic. ``pack``
    carries a resolved vendor-specific nesting factor and defaults to the SKU's
    own registered pack.
    """
    resolved = default_pack(sku) if pack is None else pack
    return Conversion(
        sku_id=sku.sku_id,
        quantity_each=quantity * _each_per_unit(unit, resolved),
        unit=EACH,
    )
