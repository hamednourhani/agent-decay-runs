"""Automated DC replenishment: policies, supplier lead times and replenishment runs.

``ReplenishmentService`` is the single authority for the replenishment loop: the
net inventory position of a ``(dc_id, sku_id)`` location (``SupplyPosition``), the
deterministic supplier ranking and order rounding (``SupplierSelector``) and the
idempotent creation of one supplier PO per replenished SKU.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .clock import BusinessClock
from .errors import invalid_value
from .fx import BASE_CURRENCY
from .ledger import StockLedger, dc_available_bucket, dc_outbound_staging_bucket
from .lifecycle import SkuLifecycleService
from .master_data import MasterData, Sku
from .order_rules import OrderRulesService
from .po_records import STATUS_BACKORDERED, PurchaseOrderBook
from .price_lists import PriceListService
from .reconciliation import FreezeBook
from .region_transfers import STATUS_IN_TRANSIT as REGION_TRANSFER_IN_TRANSIT
from .region_transfers import RegionTransferBook
from .supplier_orders import OPEN_STATUSES, SupplierPoBook, SupplierReceivingService
from .transfers import STATUS_IN_TRANSIT as DC_TRANSFER_IN_TRANSIT
from .transfers import DcTransferBook
from .vendor_packs import VendorPackService

#: Ranking value of a supplier without a contracted lead time.
UNRANKED_LEAD_TIME = 999999

#: Ranking value of a supplier without a USD price-list entry.
UNRANKED_PRICE = 999999999


def replenishment_spo_id(dc_id: str, sku_id: str, as_of_date: str) -> str:
    """Return the deterministic supplier-PO id of one replenishment run line."""
    return f"REPL-{dc_id}-{sku_id}-{as_of_date}"


@dataclass(frozen=True)
class ReplenishmentPolicy:
    """The replenishment parameters configured for one ``(dc_id, sku_id)`` pair."""

    dc_id: str
    sku_id: str
    min_each: int
    max_each: int
    safety_stock_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "min_each": self.min_each,
            "max_each": self.max_each,
            "safety_stock_each": self.safety_stock_each,
        }


@dataclass(frozen=True)
class SupplierLeadTime:
    """The contracted lead time, in days, of one ``(supplier_id, sku_id)`` pair."""

    supplier_id: str
    sku_id: str
    lead_time_days: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "supplier_id": self.supplier_id,
            "sku_id": self.sku_id,
            "lead_time_days": self.lead_time_days,
        }


@dataclass(frozen=True)
class CreatedSpo:
    """One supplier PO created by a replenishment run."""

    spo_id: str
    sku_id: str
    supplier_id: str
    ordered_each: int
    position_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "spo_id": self.spo_id,
            "sku_id": self.sku_id,
            "supplier_id": self.supplier_id,
            "ordered_each": self.ordered_each,
            "position_each": self.position_each,
        }


@dataclass(frozen=True)
class ReplenishmentRun:
    """The outcome of one ``run_replenishment`` call."""

    dc_id: str
    as_of_date: str
    created_spos: tuple[CreatedSpo, ...]
    skipped_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "as_of_date": self.as_of_date,
            "created_spos": [spo.to_dict() for spo in self.created_spos],
            "skipped_count": self.skipped_count,
        }


class ReplenishmentPolicyBook:
    """Per-system store of replenishment policies keyed by ``(dc_id, sku_id)``."""

    def __init__(self) -> None:
        self._policies: dict[tuple[str, str], ReplenishmentPolicy] = {}

    def save(self, policy: ReplenishmentPolicy) -> ReplenishmentPolicy:
        """Store ``policy``, replacing any previous policy for the same pair."""
        self._policies[(policy.dc_id, policy.sku_id)] = policy
        return policy

    def for_dc(self, dc_id: str) -> tuple[ReplenishmentPolicy, ...]:
        """Return the DC's policies in ascending ``sku_id`` order."""
        return tuple(
            sorted(
                (
                    policy
                    for policy in self._policies.values()
                    if policy.dc_id == dc_id
                ),
                key=lambda policy: policy.sku_id,
            )
        )


class SupplierLeadTimeBook:
    """Per-system store of lead times keyed by ``(supplier_id, sku_id)``."""

    def __init__(self) -> None:
        self._lead_times: dict[tuple[str, str], int] = {}

    def save(self, lead_time: SupplierLeadTime) -> SupplierLeadTime:
        """Store ``lead_time``, replacing any previous value for the same pair."""
        self._lead_times[(lead_time.supplier_id, lead_time.sku_id)] = (
            lead_time.lead_time_days
        )
        return lead_time

    def find(self, supplier_id: str, sku_id: str) -> int | None:
        """Return the contracted lead time of the pair, or ``None`` when unset."""
        return self._lead_times.get((supplier_id, sku_id))


@dataclass(frozen=True)
class SupplierChoice:
    """The winning supplier of a replenishment line plus its rounding inputs."""

    supplier_id: str
    units_per_case: int
    moq_each: int


class SupplyPosition:
    """Computes the net replenishment position of one ``(dc_id, sku_id)`` location."""

    def __init__(
        self,
        ledger: StockLedger,
        supplier_pos: SupplierPoBook,
        transfers: DcTransferBook,
        region_transfers: RegionTransferBook,
        po_book: PurchaseOrderBook,
    ) -> None:
        self._ledger = ledger
        self._supplier_pos = supplier_pos
        self._transfers = transfers
        self._region_transfers = region_transfers
        self._po_book = po_book

    def position_each(self, dc_id: str, sku_id: str) -> int:
        """Return available plus inbound supply minus backordered eaches."""
        return (
            self._ledger.balance(dc_available_bucket(dc_id), sku_id)
            + self._open_spo_each(dc_id, sku_id)
            + self._inbound_transfer_each(dc_id, sku_id)
            + self._ledger.balance(dc_outbound_staging_bucket(dc_id), sku_id)
            - self._backordered_each(dc_id, sku_id)
        )

    def _open_spo_each(self, dc_id: str, sku_id: str) -> int:
        """Return the still-outstanding eaches of open supplier POs at the location."""
        return sum(
            order.outstanding_each
            for order in self._supplier_pos.values()
            if order.dc_id == dc_id
            and order.sku_id == sku_id
            and order.status in OPEN_STATUSES
        )

    def _inbound_transfer_each(self, dc_id: str, sku_id: str) -> int:
        """Return the eaches of every in-transit transfer landing at ``dc_id``."""
        dc_legs = sum(
            transfer.quantity_each
            for transfer in self._transfers.values()
            if transfer.to_dc_id == dc_id
            and transfer.sku_id == sku_id
            and transfer.status == DC_TRANSFER_IN_TRANSIT
        )
        region_legs = sum(
            transfer.quantity_each
            for transfer in self._region_transfers.values()
            if transfer.to_dc_id == dc_id
            and transfer.sku_id == sku_id
            and transfer.status == REGION_TRANSFER_IN_TRANSIT
        )
        return dc_legs + region_legs

    def _backordered_each(self, dc_id: str, sku_id: str) -> int:
        """Return the backordered eaches of ``sku_id`` across backordered POs."""
        return sum(
            line.quantity_each
            for order in self._po_book.orders()
            if order.dc_id == dc_id and order.status == STATUS_BACKORDERED
            for line in order.lines
            if line.sku_id == sku_id
        )


class SupplierSelector:
    """Ranks a SKU's eligible suppliers and resolves the order rounding inputs."""

    def __init__(
        self,
        packs: VendorPackService,
        rules: OrderRulesService,
        prices: PriceListService,
        lead_times: SupplierLeadTimeBook,
    ) -> None:
        self._packs = packs
        self._rules = rules
        self._prices = prices
        self._lead_times = lead_times

    def select(self, sku: Sku) -> SupplierChoice:
        """Return the top-ranked eligible supplier of ``sku`` and its pack/MOQ."""
        supplier_id = min(
            self._packs.eligible_suppliers(sku),
            key=lambda candidate: self._rank_key(sku.sku_id, candidate),
        )
        return SupplierChoice(
            supplier_id=supplier_id,
            units_per_case=self._packs.pack_for(sku, supplier_id).units_per_case,
            moq_each=self._rules.moq_for(sku.sku_id, supplier_id),
        )

    def _rank_key(self, sku_id: str, supplier_id: str) -> tuple[int, int, str]:
        """Return the deterministic ranking key: lead time, USD price, supplier id."""
        lead_time_days = self._lead_times.find(supplier_id, sku_id)
        usd_price = self._prices.find_price(sku_id, supplier_id, BASE_CURRENCY)
        return (
            UNRANKED_LEAD_TIME if lead_time_days is None else lead_time_days,
            UNRANKED_PRICE if usd_price is None else usd_price,
            supplier_id,
        )


def order_each_for(needed: int, choice: SupplierChoice) -> int:
    """Round ``needed`` up to whole supplier cases and at least the supplier MOQ."""
    units_per_case = choice.units_per_case
    cases = (needed + units_per_case - 1) // units_per_case
    return max(choice.moq_each, cases * units_per_case)


class ReplenishmentService:
    """Configures replenishment policies and runs the deterministic DC plan."""

    def __init__(
        self,
        registry: MasterData,
        policies: ReplenishmentPolicyBook,
        lead_times: SupplierLeadTimeBook,
        positions: SupplyPosition,
        selector: SupplierSelector,
        receiving: SupplierReceivingService,
        supplier_pos: SupplierPoBook,
        lifecycle: SkuLifecycleService,
        freezes: FreezeBook,
        clock: BusinessClock,
    ) -> None:
        self._registry = registry
        self._policies = policies
        self._lead_times = lead_times
        self._positions = positions
        self._selector = selector
        self._receiving = receiving
        self._supplier_pos = supplier_pos
        self._lifecycle = lifecycle
        self._freezes = freezes
        self._clock = clock

    def set_policy(
        self,
        *,
        dc_id: str,
        sku_id: str,
        min_each: int,
        max_each: int,
        safety_stock_each: int,
    ) -> ReplenishmentPolicy:
        """Store (or replace) the replenishment policy of one DC/SKU pair."""
        self._registry.require_dc(dc_id)
        self._registry.require_sku(sku_id)
        if min_each > max_each:
            raise invalid_value("max_each", "must be >= 'min_each'.")
        return self._policies.save(
            ReplenishmentPolicy(
                dc_id=dc_id,
                sku_id=sku_id,
                min_each=min_each,
                max_each=max_each,
                safety_stock_each=safety_stock_each,
            )
        )

    def set_lead_time(
        self, *, supplier_id: str, sku_id: str, lead_time_days: int
    ) -> SupplierLeadTime:
        """Store (or replace) the contracted lead time of one supplier/SKU pair."""
        self._registry.require_supplier(supplier_id)
        self._registry.require_sku(sku_id)
        return self._lead_times.save(
            SupplierLeadTime(
                supplier_id=supplier_id,
                sku_id=sku_id,
                lead_time_days=lead_time_days,
            )
        )

    def run(self, *, dc_id: str, as_of_date: str | None) -> ReplenishmentRun:
        """Replenish every configured policy of ``dc_id``, in ascending SKU order."""
        self._registry.require_dc(dc_id)
        resolved_date = self._resolved_date(as_of_date)
        created: list[CreatedSpo] = []
        skipped = 0
        for policy in self._policies.for_dc(dc_id):
            if self._is_inactive(dc_id, policy.sku_id):
                continue
            spo_id = replenishment_spo_id(dc_id, policy.sku_id, resolved_date)
            if self._supplier_pos.has(spo_id):
                skipped += 1
                continue
            position = self._positions.position_each(dc_id, policy.sku_id)
            if position >= policy.min_each + policy.safety_stock_each:
                continue
            created.append(self._create_spo(dc_id, policy, spo_id, position))
        return ReplenishmentRun(
            dc_id=dc_id,
            as_of_date=resolved_date,
            created_spos=tuple(created),
            skipped_count=skipped,
        )

    def _create_spo(
        self,
        dc_id: str,
        policy: ReplenishmentPolicy,
        spo_id: str,
        position_each: int,
    ) -> CreatedSpo:
        """Round the shortfall up for the top supplier and store its supplier PO."""
        choice = self._selector.select(self._registry.require_sku(policy.sku_id))
        ordered_each = order_each_for(
            (policy.max_each + policy.safety_stock_each) - position_each, choice
        )
        self._receiving.create_replenishment_po(
            spo_id, choice.supplier_id, dc_id, policy.sku_id, ordered_each
        )
        return CreatedSpo(
            spo_id=spo_id,
            sku_id=policy.sku_id,
            supplier_id=choice.supplier_id,
            ordered_each=ordered_each,
            position_each=position_each,
        )

    def _is_inactive(self, dc_id: str, sku_id: str) -> bool:
        """Return whether ``sku_id`` is discontinued or frozen at ``dc_id``."""
        return self._lifecycle.is_discontinued(sku_id) or self._freezes.is_frozen(
            dc_id, sku_id
        )

    def _resolved_date(self, as_of_date: str | None) -> str:
        """Return the explicit date, else the business clock (never missing)."""
        if as_of_date is not None:
            return as_of_date
        now = self._clock.now()
        if now is None:
            raise invalid_value(
                "as_of_date", "must be provided while the business clock is unset."
            )
        return now
