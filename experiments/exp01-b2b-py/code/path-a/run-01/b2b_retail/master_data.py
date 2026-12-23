"""Immutable master-data records and the in-memory registry that owns them."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable

from .errors import duplicate, not_found
from .fx import BASE_CURRENCY

TIERS: tuple[str, ...] = ("FLAGSHIP", "STANDARD", "OUTLET")
ENTITY_TYPES: tuple[str, ...] = ("supplier", "dc", "store", "sku")


@dataclass(frozen=True)
class Supplier:
    supplier_id: str
    name: str

    def to_dict(self) -> dict[str, Any]:
        return {"supplier_id": self.supplier_id, "name": self.name}


@dataclass(frozen=True)
class DistributionCenter:
    dc_id: str
    name: str
    region: str

    def to_dict(self) -> dict[str, Any]:
        return {"dc_id": self.dc_id, "name": self.name, "region": self.region}


@dataclass(frozen=True)
class Store:
    """A registered store; ``region`` stays ``None`` until ``set_store_region``.

    ``currency`` is the currency the store prices its orders in: the base
    currency until ``set_store_currency`` changes it. Like ``region`` it is
    internal state, never serialized by the public store dict.
    """

    store_id: str
    name: str
    tier: str
    credit_limit: int
    region: str | None = None
    currency: str = BASE_CURRENCY

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "name": self.name,
            "tier": self.tier,
            "credit_limit": self.credit_limit,
        }


@dataclass(frozen=True)
class Sku:
    sku_id: str
    name: str
    supplier_id: str
    units_per_case: int
    cases_per_pallet: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "name": self.name,
            "supplier_id": self.supplier_id,
            "units_per_case": self.units_per_case,
            "cases_per_pallet": self.cases_per_pallet,
        }


def _insert(bucket: dict[str, Any], identifier: str, record: Any, label: str) -> None:
    """Insert ``record`` under ``identifier``, rejecting duplicates."""
    if identifier in bucket:
        raise duplicate(label, identifier)
    bucket[identifier] = record


@dataclass(frozen=True)
class EntityCounts:
    """How many stores, distribution centers and SKUs are registered."""

    stores: int
    dcs: int
    skus: int


class MasterData:
    """Per-system registry of suppliers, distribution centers, stores and SKUs."""

    def __init__(self) -> None:
        self._suppliers: dict[str, Supplier] = {}
        self._dcs: dict[str, DistributionCenter] = {}
        self._stores: dict[str, Store] = {}
        self._skus: dict[str, Sku] = {}
        self._getters: dict[str, tuple[dict[str, Any], str, Callable[[Any], Any]]] = {
            "supplier": (self._suppliers, "Supplier", lambda r: r.to_dict()),
            "dc": (self._dcs, "Distribution center", lambda r: r.to_dict()),
            "store": (self._stores, "Store", lambda r: r.to_dict()),
            "sku": (self._skus, "SKU", lambda r: r.to_dict()),
        }

    def add_supplier(self, supplier: Supplier) -> Supplier:
        _insert(self._suppliers, supplier.supplier_id, supplier, "Supplier")
        return supplier

    def add_dc(self, dc: DistributionCenter) -> DistributionCenter:
        _insert(self._dcs, dc.dc_id, dc, "Distribution center")
        return dc

    def add_store(self, store: Store) -> Store:
        _insert(self._stores, store.store_id, store, "Store")
        return store

    def add_sku(self, sku: Sku) -> Sku:
        _insert(self._skus, sku.sku_id, sku, "SKU")
        return sku

    def has_supplier(self, supplier_id: str) -> bool:
        return supplier_id in self._suppliers

    def has_dc(self, dc_id: str) -> bool:
        return dc_id in self._dcs

    def set_store_region(self, store_id: str, region: str) -> Store:
        """Assign ``region`` to a registered store and return the updated record."""
        updated = replace(self.require_store(store_id), region=region)
        self._stores[store_id] = updated
        return updated

    def set_store_currency(self, store_id: str, currency: str) -> Store:
        """Set the ordering currency of a registered store and return the record."""
        updated = replace(self.require_store(store_id), currency=currency)
        self._stores[store_id] = updated
        return updated

    def counts(self) -> EntityCounts:
        """Return the number of registered stores, distribution centers and SKUs."""
        return EntityCounts(
            stores=len(self._stores), dcs=len(self._dcs), skus=len(self._skus)
        )

    def dcs_in_region(self, region: str) -> tuple[DistributionCenter, ...]:
        """Return every registered DC of ``region`` in registration order."""
        return tuple(dc for dc in self._dcs.values() if dc.region == region)

    def dcs(self) -> tuple[DistributionCenter, ...]:
        """Return every registered distribution center in registration order."""
        return tuple(self._dcs.values())

    def stores(self) -> tuple[Store, ...]:
        """Return every registered store in registration order."""
        return tuple(self._stores.values())

    def skus(self) -> tuple[Sku, ...]:
        """Return every registered SKU in registration order."""
        return tuple(self._skus.values())

    def require_supplier(self, supplier_id: str) -> Supplier:
        supplier = self._suppliers.get(supplier_id)
        if supplier is None:
            raise not_found("Supplier", supplier_id)
        return supplier

    def require_sku(self, sku_id: str) -> Sku:
        sku = self._skus.get(sku_id)
        if sku is None:
            raise not_found("SKU", sku_id)
        return sku

    def require_store(self, store_id: str) -> Store:
        store = self._stores.get(store_id)
        if store is None:
            raise not_found("Store", store_id)
        return store

    def require_dc(self, dc_id: str) -> DistributionCenter:
        dc = self._dcs.get(dc_id)
        if dc is None:
            raise not_found("Distribution center", dc_id)
        return dc

    def get_entity(self, entity_type: str, identifier: str) -> dict[str, Any]:
        """Return a fresh copy of the stored entity dict for ``entity_type``."""
        bucket, label, serializer = self._getters[entity_type]
        record = bucket.get(identifier)
        if record is None:
            raise not_found(label, identifier)
        return serializer(record)
