"""Per-SKU order multiples and per-``(sku, supplier)`` minimum order quantities.

This module is the single authority for both order rules: ``order_multiple_each``
(store-facing rounding of order quantities) and ``moq_each`` (supplier-facing
minimum order quantity), plus every check that enforces them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import (
    case_multiple_violation,
    invalid_value,
    moq_violation,
    order_multiple_violation,
)
from .master_data import MasterData
from .vendor_packs import VendorPackService

#: Order multiple of a SKU that never configured one (no rounding).
DEFAULT_MULTIPLE = 1

#: Minimum order quantity of a ``(sku_id, supplier_id)`` pair without an MOQ.
DEFAULT_MOQ = 1


@dataclass(frozen=True)
class SkuOrderRules:
    """The immutable order rules configured for one SKU."""

    sku_id: str
    order_multiple_each: int = DEFAULT_MULTIPLE
    supplier_moqs: tuple[tuple[str, int], ...] = ()

    def moq_for(self, supplier_id: str) -> int:
        """Return the MOQ configured for ``supplier_id``, else :data:`DEFAULT_MOQ`."""
        for configured_supplier_id, moq_each in self.supplier_moqs:
            if configured_supplier_id == supplier_id:
                return moq_each
        return DEFAULT_MOQ

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "order_multiple_each": self.order_multiple_each,
            "supplier_moqs": dict(self.supplier_moqs),
        }


class OrderRulesBook:
    """Per-system store of order rules keyed by SKU id."""

    def __init__(self) -> None:
        self._rules: dict[str, SkuOrderRules] = {}

    def get(self, sku_id: str) -> SkuOrderRules:
        """Return the rules of ``sku_id``, defaulting to an unconfigured set."""
        rules = self._rules.get(sku_id)
        if rules is None:
            return SkuOrderRules(sku_id=sku_id)
        return rules

    def save(self, rules: SkuOrderRules) -> SkuOrderRules:
        """Store ``rules`` under its SKU id, replacing any previous set."""
        self._rules[rules.sku_id] = rules
        return rules


class OrderRulesService:
    """Configures SKU order rules and enforces them across every order path.

    ``VendorPackService.pack_for`` remains the single authority for whether a
    supplier is valid for a SKU (default supplier or registered vendor pack).
    """

    def __init__(
        self, registry: MasterData, packs: VendorPackService, book: OrderRulesBook
    ) -> None:
        self._registry = registry
        self._packs = packs
        self._book = book

    def set_rules(
        self,
        *,
        sku_id: str,
        order_multiple_each: int | None = None,
        supplier_id: str | None = None,
        moq_each: int | None = None,
    ) -> SkuOrderRules:
        """Update the order multiple and/or one supplier MOQ of ``sku_id``."""
        sku = self._registry.require_sku(sku_id)
        self._ensure_rule_provided(order_multiple_each, supplier_id, moq_each)
        if supplier_id is not None:
            self._packs.pack_for(sku, supplier_id)
        current = self._book.get(sku_id)
        moqs = dict(current.supplier_moqs)
        if supplier_id is not None and moq_each is not None:
            moqs[supplier_id] = moq_each
        return self._book.save(
            SkuOrderRules(
                sku_id=sku_id,
                order_multiple_each=(
                    current.order_multiple_each
                    if order_multiple_each is None
                    else order_multiple_each
                ),
                supplier_moqs=tuple(moqs.items()),
            )
        )

    def rules_for(self, sku_id: str) -> SkuOrderRules:
        """Return the current rules of ``sku_id`` (never ``None``)."""
        return self._book.get(sku_id)

    def multiple_for(self, sku_id: str) -> int:
        """Return the order multiple every store order of ``sku_id`` must honour."""
        return self._book.get(sku_id).order_multiple_each

    def moq_for(self, sku_id: str, supplier_id: str) -> int:
        """Return the MOQ of the ``(sku_id, supplier_id)`` pair."""
        return self._book.get(sku_id).moq_for(supplier_id)

    def ensure_multiple(self, sku_id: str, quantity_each: int) -> None:
        """Reject an order quantity that is not a whole ``order_multiple_each``."""
        multiple = self.multiple_for(sku_id)
        if quantity_each % multiple:
            raise order_multiple_violation(sku_id, multiple, quantity_each)

    def ensure_supplier_order(
        self, *, sku_id: str, supplier_id: str, ordered_each: int, units_per_case: int
    ) -> None:
        """Reject a supplier order below its MOQ or outside whole supplier cases."""
        moq_each = self.moq_for(sku_id, supplier_id)
        if ordered_each < moq_each:
            raise moq_violation(sku_id, supplier_id, moq_each, ordered_each)
        if ordered_each % units_per_case:
            raise case_multiple_violation(sku_id, supplier_id, units_per_case, ordered_each)

    @staticmethod
    def _ensure_rule_provided(
        order_multiple_each: int | None, supplier_id: str | None, moq_each: int | None
    ) -> None:
        """Reject a request that carries no rule, or half of the MOQ pair."""
        if order_multiple_each is None and supplier_id is None and moq_each is None:
            raise invalid_value(
                "request",
                "must provide 'order_multiple_each' and/or 'supplier_id' with 'moq_each'.",
            )
        if (supplier_id is None) != (moq_each is None):
            raise invalid_value(
                "supplier_id", "and 'moq_each' must be provided together."
            )
