"""Vendor-specific pack sizes and the authoritative supplier pack-resolution rule."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import duplicate, supplier_mismatch
from .master_data import MasterData, Sku
from .uom import PackSize, default_pack


@dataclass(frozen=True)
class VendorPack:
    """A supplier-specific case/pallet nesting configuration for one SKU."""

    sku_id: str
    supplier_id: str
    units_per_case: int
    cases_per_pallet: int

    @property
    def pack_size(self) -> PackSize:
        return PackSize(
            units_per_case=self.units_per_case,
            cases_per_pallet=self.cases_per_pallet,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "supplier_id": self.supplier_id,
            "units_per_case": self.units_per_case,
            "cases_per_pallet": self.cases_per_pallet,
        }


class VendorPackBook:
    """Per-system store of vendor packs keyed by ``(sku_id, supplier_id)``."""

    def __init__(self) -> None:
        self._packs: dict[tuple[str, str], VendorPack] = {}

    def find(self, sku_id: str, supplier_id: str) -> VendorPack | None:
        """Return the registered vendor pack for the pair, if any."""
        return self._packs.get((sku_id, supplier_id))

    def supplier_ids_for(self, sku_id: str) -> tuple[str, ...]:
        """Return the suppliers holding a registered vendor pack for ``sku_id``."""
        return tuple(
            supplier_id
            for (pack_sku_id, supplier_id) in self._packs
            if pack_sku_id == sku_id
        )

    def add(self, pack: VendorPack) -> VendorPack:
        """Store ``pack`` under its pair, rejecting an already-registered pair."""
        key = (pack.sku_id, pack.supplier_id)
        if key in self._packs:
            raise duplicate("Vendor pack", _pair_label(pack.sku_id, pack.supplier_id))
        self._packs[key] = pack
        return pack


def _pair_label(sku_id: str, supplier_id: str) -> str:
    return f"{sku_id}/{supplier_id}"


class VendorPackService:
    """Registers vendor packs and resolves the pack configuration to convert with.

    The resolution rule is the single authority for every operation that accepts
    an optional ``supplier_id``: an absent supplier means the SKU's default pack,
    while a provided supplier must own the SKU outright or hold a vendor pack.
    """

    def __init__(self, registry: MasterData, book: VendorPackBook) -> None:
        self._registry = registry
        self._book = book

    def register(
        self,
        *,
        sku_id: str,
        supplier_id: str,
        units_per_case: int,
        cases_per_pallet: int,
    ) -> VendorPack:
        """Store a vendor pack, rejecting unknown entities and existing pairs."""
        sku = self._registry.require_sku(sku_id)
        self._registry.require_supplier(supplier_id)
        if self._known_pack(sku, supplier_id) is not None:
            raise duplicate("Vendor pack", _pair_label(sku_id, supplier_id))
        return self._book.add(
            VendorPack(
                sku_id=sku_id,
                supplier_id=supplier_id,
                units_per_case=units_per_case,
                cases_per_pallet=cases_per_pallet,
            )
        )

    def eligible_suppliers(self, sku: Sku) -> tuple[str, ...]:
        """Return every supplier valid for ``sku``: its primary plus pack holders.

        A supplier is valid for a SKU exactly when :meth:`pack_for` resolves a
        pack for it, so this is the single authority for supplier eligibility.
        """
        return (
            sku.supplier_id,
            *sorted(self._book.supplier_ids_for(sku.sku_id)),
        )

    def pack_for(self, sku: Sku, supplier_id: str | None) -> PackSize:
        """Return the pack configuration valid for ``sku`` and ``supplier_id``."""
        if supplier_id is None:
            return default_pack(sku)
        self._registry.require_supplier(supplier_id)
        pack = self._known_pack(sku, supplier_id)
        if pack is None:
            raise supplier_mismatch(sku.sku_id, supplier_id, sku.supplier_id)
        return pack

    def _known_pack(self, sku: Sku, supplier_id: str) -> PackSize | None:
        """Return the already-existing pack config for the pair, if any."""
        if supplier_id == sku.supplier_id:
            return default_pack(sku)
        vendor_pack = self._book.find(sku.sku_id, supplier_id)
        return None if vendor_pack is None else vendor_pack.pack_size
