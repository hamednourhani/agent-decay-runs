"""Vendor-managed inventory: per-location configs, store consumption and replenishment.

``VmiService`` is the single authority for the VMI policy: a supplier replenishes a
store's SKU at the configured DC, but never more than its cover days' share of the
store's trailing 7-day consumption.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .clock import BusinessClock, resolve_as_of_date
from .credit import CreditBook
from .errors import location_frozen, vmi_cap_exceeded, vmi_config_not_found
from .fx import BASE_CURRENCY, FxService
from .ledger import StockLedger
from .master_data import MasterData
from .order_costing import cost_lines
from .order_rules import OrderRulesService
from .outbox import Outbox
from .po_lines import PoLine
from .po_records import STATUS_RESERVED, PurchaseOrderBook
from .reconciliation import FreezeBook
from .reservations import save_reserved_order
from .uom import convert_to_each
from .vendor_packs import VendorPackService

#: Length of the trailing consumption window a replenishment is measured against.
TRAILING_WINDOW_DAYS = 7

#: Lookback in days of the first day counted in the trailing window (inclusive).
_WINDOW_OFFSET_DAYS = TRAILING_WINDOW_DAYS - 1


@dataclass(frozen=True)
class VmiConfig:
    """One supplier's replenishment agreement for a store/SKU pair at a DC."""

    supplier_id: str
    store_id: str
    sku_id: str
    dc_id: str
    cover_days: int
    unit_price: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "supplier_id": self.supplier_id,
            "store_id": self.store_id,
            "sku_id": self.sku_id,
            "dc_id": self.dc_id,
            "cover_days": self.cover_days,
            "unit_price": self.unit_price,
        }


@dataclass(frozen=True)
class ConsumptionReport:
    """The accumulated consumption of one store/SKU pair on one business day."""

    store_id: str
    sku_id: str
    day: str
    total_consumed_day_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "sku_id": self.sku_id,
            "day": self.day,
            "total_consumed_day_each": self.total_consumed_day_each,
        }


@dataclass(frozen=True)
class VmiReplenishment:
    """The reserved purchase order a VMI replenishment created."""

    po_id: str
    supplier_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    total_cost: int
    max_replenish_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "supplier_id": self.supplier_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "total_cost": self.total_cost,
            "max_replenish_each": self.max_replenish_each,
            "status": STATUS_RESERVED,
        }


class VmiConfigBook:
    """Per-system store of VMI configs keyed by ``(supplier_id, store_id, sku_id)``."""

    def __init__(self) -> None:
        self._configs: dict[tuple[str, str, str], VmiConfig] = {}

    def save(self, config: VmiConfig) -> VmiConfig:
        """Store ``config``, replacing any previous config for the same key."""
        key = (config.supplier_id, config.store_id, config.sku_id)
        self._configs[key] = config
        return config

    def require(self, supplier_id: str, store_id: str, sku_id: str) -> VmiConfig:
        """Return the config for the key, rejecting keys that were never set."""
        config = self._configs.get((supplier_id, store_id, sku_id))
        if config is None:
            raise vmi_config_not_found(supplier_id, store_id, sku_id)
        return config


class ConsumptionBook:
    """Per-system daily store consumption keyed by ``(store_id, sku_id, day)``."""

    def __init__(self) -> None:
        self._daily: dict[tuple[str, str], dict[str, int]] = {}

    def add(self, store_id: str, sku_id: str, day: str, consumed_each: int) -> int:
        """Add ``consumed_each`` to the day's total and return that total."""
        days = self._daily.setdefault((store_id, sku_id), {})
        total = days.get(day, 0) + consumed_each
        days[day] = total
        return total

    def trailing_each(self, store_id: str, sku_id: str, as_of_date: str) -> int:
        """Sum the pair's consumption over ``[as_of_date - 6 days, as_of_date]``."""
        days = self._daily.get((store_id, sku_id))
        if not days:
            return 0
        window_start = _window_start(as_of_date)
        return sum(
            quantity
            for day, quantity in days.items()
            if window_start <= day <= as_of_date
        )


def _window_start(as_of_date: str) -> str:
    """Return the first day of the trailing window ending on ``as_of_date``."""
    start = date.fromisoformat(as_of_date) - timedelta(days=_WINDOW_OFFSET_DAYS)
    return start.isoformat()


class VmiService:
    """Configures VMI agreements and replenishes stores under the consumption cap."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        book: PurchaseOrderBook,
        freezes: FreezeBook,
        packs: VendorPackService,
        rules: OrderRulesService,
        clock: BusinessClock,
        configs: VmiConfigBook,
        consumption: ConsumptionBook,
        outbox: Outbox,
        fx: FxService,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._credit = credit
        self._book = book
        self._freezes = freezes
        self._packs = packs
        self._rules = rules
        self._clock = clock
        self._configs = configs
        self._consumption = consumption
        self._outbox = outbox
        self._fx = fx

    def set_config(
        self,
        *,
        supplier_id: str,
        store_id: str,
        sku_id: str,
        dc_id: str,
        cover_days: int,
        unit_price: int,
    ) -> VmiConfig:
        """Store (or replace) the VMI config of one supplier/store/SKU triple."""
        sku = self._registry.require_sku(sku_id)
        self._packs.pack_for(sku, supplier_id)
        self._registry.require_store(store_id)
        self._registry.require_dc(dc_id)
        return self._configs.save(
            VmiConfig(
                supplier_id=supplier_id,
                store_id=store_id,
                sku_id=sku_id,
                dc_id=dc_id,
                cover_days=cover_days,
                unit_price=unit_price,
            )
        )

    def report_consumption(
        self, *, store_id: str, sku_id: str, consumed_each: int, day: str
    ) -> ConsumptionReport:
        """Accumulate one day's store consumption for ``(store_id, sku_id)``."""
        self._registry.require_store(store_id)
        self._registry.require_sku(sku_id)
        total = self._consumption.add(store_id, sku_id, day, consumed_each)
        return ConsumptionReport(
            store_id=store_id,
            sku_id=sku_id,
            day=day,
            total_consumed_day_each=total,
        )

    def replenish(
        self,
        *,
        po_id: str,
        supplier_id: str,
        store_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
        as_of_date: str | None = None,
    ) -> VmiReplenishment:
        """Reserve a supplier-initiated replenishment capped by store consumption.

        ``as_of_date`` defaults to the business clock. Every rule - cap, order
        multiple, freeze, DC availability and store credit - is checked before the
        reservation is recorded, so a rejection mutates nothing.
        """
        resolved_date = resolve_as_of_date(self._clock, as_of_date)
        config = self._configs.require(supplier_id, store_id, sku_id)
        self._book.ensure_absent(po_id)
        store = self._registry.require_store(store_id)
        sku = self._registry.require_sku(sku_id)
        pack = self._packs.pack_for(sku, supplier_id)
        quantity_each = convert_to_each(sku, quantity, unit, pack).quantity_each
        max_replenish_each = self.max_replenish_each(
            config,
            self._consumption.trailing_each(store_id, sku_id, resolved_date),
        )
        if quantity_each > max_replenish_each:
            raise vmi_cap_exceeded(quantity_each, max_replenish_each)
        self._rules.ensure_multiple(sku_id, quantity_each)
        if self._freezes.is_frozen(config.dc_id, sku_id):
            raise location_frozen(config.dc_id, sku_id)
        lines = (
            PoLine(
                sku_id=sku_id,
                quantity_each=quantity_each,
                supplier_id=supplier_id,
                unit_price=config.unit_price,
            ),
        )
        fx_rate_ppm = self._fx.rate_ppm(store.currency, BASE_CURRENCY)
        costing = cost_lines(lines, store.currency, fx_rate_ppm)
        self._credit.ensure_within_limits(store, costing.supplier_costs)
        save_reserved_order(
            self._ledger,
            self._credit,
            self._book,
            self._outbox,
            po_id=po_id,
            store_id=store_id,
            dc_id=config.dc_id,
            lines=lines,
            costing=costing,
        )
        return VmiReplenishment(
            po_id=po_id,
            supplier_id=supplier_id,
            store_id=store_id,
            dc_id=config.dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            total_cost=costing.base_total_cost,
            max_replenish_each=max_replenish_each,
        )

    @staticmethod
    def max_replenish_each(config: VmiConfig, trailing_7d_each: int) -> int:
        """Return the capped replenishment quantity implied by trailing consumption."""
        return (trailing_7d_each * config.cover_days) // TRAILING_WINDOW_DAYS
