"""Substitution planning for ``submit_po`` with ``allow_substitution``.

The planner is the single authority for how a store order is filled when
substitutes are allowed: originals first (rounded down to their order multiple),
then the SKU's substitutes in configured priority order. It never mutates state;
it returns the reserved lines, the supplier credit costs and the fills, so the
caller can reject atomically before anything is recorded.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import lcm
from typing import Any

from .credit import SupplierCosts, aggregate_costs
from .errors import insufficient_stock
from .ledger import StockLedger, dc_available_bucket
from .lifecycle import SkuLifecycleService
from .master_data import MasterData
from .order_rules import OrderRulesService
from .po_lines import PoLine, per_sku_totals, sku_unit_price
from .po_records import PurchaseOrder
from .reconciliation import FreezeBook


@dataclass(frozen=True)
class SubstitutionFill:
    """One substitute filling ``original_equiv_each`` eaches of an original SKU."""

    original_sku_id: str
    substitute_sku_id: str
    original_equiv_each: int
    substitute_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_sku_id": self.original_sku_id,
            "substitute_sku_id": self.substitute_sku_id,
            "original_equiv_each": self.original_equiv_each,
            "substitute_each": self.substitute_each,
        }


@dataclass(frozen=True)
class SubstitutionPlan:
    """What one substituted order reserves, costs and how it was filled.

    ``lines`` name the SKUs actually reserved (originals first, then
    substitutes), priced in the order currency; every substitute fill keeps the
    original line's unit price, so ``costs`` price original-equivalent eaches
    against the *substitute's* supplier and the order's total is generally not
    ``total_each(lines) * unit_price``.
    """

    lines: tuple[PoLine, ...]
    costs: SupplierCosts
    fills: tuple[SubstitutionFill, ...]


@dataclass(frozen=True)
class SubstitutedOrder:
    """A stored ``RESERVED`` order plus the substitutions that filled it."""

    order: PurchaseOrder
    fills: tuple[SubstitutionFill, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.order.to_dict(),
            "substitutions": [fill.to_dict() for fill in self.fills],
        }


def substitute_take(
    remaining_equiv: int, available_each: int, ratio: int, multiple: int
) -> tuple[int, int]:
    """Return ``(original_equiv_each, substitute_each)`` one substitute fills.

    ``substitute_each`` must be a whole substitute ``order_multiple`` *and* an
    exact multiple of ``ratio`` (so each unit maps back to whole original
    eaches), and may exceed neither the remaining need nor the stock on hand.
    """
    step = lcm(ratio, multiple)
    usable = min(remaining_equiv * ratio, max(0, available_each))
    substitute_each = (usable // step) * step
    return substitute_each // ratio, substitute_each


class _DcAvailability:
    """Working copy of one DC's available balances, consumed as fills are planned."""

    def __init__(self, ledger: StockLedger, dc_id: str) -> None:
        self._ledger = ledger
        self._bucket = dc_available_bucket(dc_id)
        self._taken: dict[str, int] = {}

    def get(self, sku_id: str) -> int:
        """Return what is left of ``sku_id``'s availability after earlier takes."""
        return self._ledger.balance(self._bucket, sku_id) - self._taken.get(sku_id, 0)

    def take(self, sku_id: str, quantity_each: int) -> None:
        """Reserve ``quantity_each`` of ``sku_id`` against the working balance."""
        self._taken[sku_id] = self._taken.get(sku_id, 0) + quantity_each


class _PlanAccumulator:
    """Collects the reserved lines, supplier costs and fills of one order."""

    def __init__(self) -> None:
        self._reserved: dict[tuple[str, str], tuple[int, int]] = {}
        self._costs: list[tuple[str, int]] = []
        self._fills: list[SubstitutionFill] = []

    def reserve(
        self,
        sku_id: str,
        supplier_id: str,
        quantity_each: int,
        cost: int,
        unit_price: int,
    ) -> None:
        """Record ``quantity_each`` reserved of one SKU at its unit price."""
        key = (sku_id, supplier_id)
        held_each, _ = self._reserved.get(key, (0, unit_price))
        self._reserved[key] = (held_each + quantity_each, unit_price)
        self._costs.append((supplier_id, cost))

    def add_fill(self, fill: SubstitutionFill) -> None:
        """Record one substitution that filled part of an original line."""
        self._fills.append(fill)

    def build(self) -> SubstitutionPlan:
        """Return the immutable plan of everything recorded so far."""
        return SubstitutionPlan(
            lines=tuple(
                PoLine(
                    sku_id=sku_id,
                    quantity_each=held_each,
                    supplier_id=supplier_id,
                    unit_price=unit_price,
                )
                for (sku_id, supplier_id), (held_each, unit_price) in (
                    self._reserved.items()
                )
            ),
            costs=aggregate_costs(self._costs),
            fills=tuple(self._fills),
        )


class SubstitutionPlanner:
    """Fills an order from originals first, then substitutes in priority order."""

    def __init__(
        self,
        registry: MasterData,
        lifecycle: SkuLifecycleService,
        ledger: StockLedger,
        freezes: FreezeBook,
        rules: OrderRulesService,
    ) -> None:
        self._registry = registry
        self._lifecycle = lifecycle
        self._ledger = ledger
        self._freezes = freezes
        self._rules = rules

    def plan(
        self, dc_id: str, lines: tuple[PoLine, ...]
    ) -> SubstitutionPlan:
        """Return the plan filling the priced ``lines`` at ``dc_id``, or raise."""
        availability = _DcAvailability(self._ledger, dc_id)
        accumulator = _PlanAccumulator()
        for sku_id, requested_each in per_sku_totals(lines):
            unit_price = sku_unit_price(lines, sku_id)
            direct_each = self._direct_each(
                dc_id, sku_id, requested_each, availability
            )
            availability.take(sku_id, direct_each)
            self._reserve_direct(lines, sku_id, direct_each, accumulator)
            remaining_equiv = self._reserve_substitutes(
                dc_id,
                sku_id,
                requested_each - direct_each,
                availability,
                unit_price,
                accumulator,
            )
            if remaining_equiv > 0:
                raise insufficient_stock(
                    dc_available_bucket(dc_id),
                    sku_id,
                    requested_each - remaining_equiv,
                    requested_each,
                )
        return accumulator.build()

    def _direct_each(
        self,
        dc_id: str,
        sku_id: str,
        requested_each: int,
        availability: _DcAvailability,
    ) -> int:
        """Return the original eaches on hand, floored to the order multiple."""
        if self._lifecycle.is_discontinued(sku_id) or self._freezes.is_frozen(
            dc_id, sku_id
        ):
            return 0
        multiple = self._rules.multiple_for(sku_id)
        on_hand = max(0, availability.get(sku_id))
        return min(requested_each, on_hand) // multiple * multiple

    def _reserve_direct(
        self,
        lines: tuple[PoLine, ...],
        sku_id: str,
        direct_each: int,
        accumulator: _PlanAccumulator,
    ) -> None:
        """Attribute ``direct_each`` to the SKU's supplier lines in first-seen order."""
        remaining = direct_each
        for line in lines:
            if line.sku_id != sku_id or remaining <= 0:
                continue
            kept = min(line.quantity_each, remaining)
            remaining -= kept
            accumulator.reserve(
                sku_id,
                line.supplier_id,
                kept,
                kept * line.unit_price,
                line.unit_price,
            )

    def _reserve_substitutes(
        self,
        dc_id: str,
        sku_id: str,
        remaining_equiv: int,
        availability: _DcAvailability,
        unit_price: int,
        accumulator: _PlanAccumulator,
    ) -> int:
        """Cover the shortage with substitutes and return what is still unfilled."""
        for rule in self._lifecycle.substitutions_for(sku_id):
            if remaining_equiv <= 0:
                break
            if self._substitute_skipped(dc_id, rule.sku_id):
                continue
            equiv_each, substitute_each = substitute_take(
                remaining_equiv,
                availability.get(rule.sku_id),
                rule.ratio,
                self._rules.multiple_for(rule.sku_id),
            )
            if substitute_each <= 0:
                continue
            availability.take(rule.sku_id, substitute_each)
            accumulator.reserve(
                rule.sku_id,
                self._registry.require_sku(rule.sku_id).supplier_id,
                substitute_each,
                equiv_each * unit_price,
                unit_price,
            )
            accumulator.add_fill(
                SubstitutionFill(
                    original_sku_id=sku_id,
                    substitute_sku_id=rule.sku_id,
                    original_equiv_each=equiv_each,
                    substitute_each=substitute_each,
                )
            )
            remaining_equiv -= equiv_each
        return remaining_equiv

    def _substitute_skipped(self, dc_id: str, substitute_sku_id: str) -> bool:
        """Return whether a substitute is discontinued or frozen at ``dc_id``."""
        return self._lifecycle.is_discontinued(
            substitute_sku_id
        ) or self._freezes.is_frozen(dc_id, substitute_sku_id)
