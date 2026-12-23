"""Per-system price lists: the single authority for unit prices per currency.

A price is keyed by ``(sku_id, supplier_id, currency)`` and a registration
overwrites the previous value, so one SKU may be priced differently per supplier
and per currency.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import price_list_not_found
from .master_data import MasterData


@dataclass(frozen=True)
class PriceListEntry:
    """The unit price of one SKU from one supplier in one currency."""

    sku_id: str
    supplier_id: str
    currency: str
    unit_price: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "supplier_id": self.supplier_id,
            "currency": self.currency,
            "unit_price": self.unit_price,
        }


class PriceListBook:
    """Store of price-list entries keyed by ``(sku_id, supplier_id, currency)``."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str, str], PriceListEntry] = {}

    def save(self, entry: PriceListEntry) -> PriceListEntry:
        """Store ``entry``, replacing any previous price for its key."""
        self._entries[(entry.sku_id, entry.supplier_id, entry.currency)] = entry
        return entry

    def get(
        self, sku_id: str, supplier_id: str, currency: str
    ) -> PriceListEntry | None:
        """Return the stored entry for a key, or ``None`` when unregistered."""
        return self._entries.get((sku_id, supplier_id, currency))


class PriceListService:
    """Registers price-list entries and resolves the price an order line needs."""

    def __init__(self, registry: MasterData, book: PriceListBook) -> None:
        self._registry = registry
        self._book = book

    def register(
        self,
        *,
        sku_id: str,
        supplier_id: str,
        currency: str,
        unit_price: int,
    ) -> PriceListEntry:
        """Register the unit price of one ``(sku, supplier, currency)`` triple."""
        self._registry.require_sku(sku_id)
        self._registry.require_supplier(supplier_id)
        return self._book.save(
            PriceListEntry(
                sku_id=sku_id,
                supplier_id=supplier_id,
                currency=currency,
                unit_price=unit_price,
            )
        )

    def find_price(self, sku_id: str, supplier_id: str, currency: str) -> int | None:
        """Return the registered unit price, or ``None`` when unregistered."""
        entry = self._book.get(sku_id, supplier_id, currency)
        return None if entry is None else entry.unit_price

    def require_price(self, sku_id: str, supplier_id: str, currency: str) -> int:
        """Return the registered unit price, rejecting an unregistered triple."""
        unit_price = self.find_price(sku_id, supplier_id, currency)
        if unit_price is None:
            raise price_list_not_found(sku_id, supplier_id, currency)
        return unit_price
