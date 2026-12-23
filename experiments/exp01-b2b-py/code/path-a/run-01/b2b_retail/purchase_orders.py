"""Purchase order submission rules: DC selection, freeze/credit checks, splitting."""

from __future__ import annotations

from functools import partial
from typing import Any

from .affinity import AffinityService
from .clock import BusinessClock, resolve_expiry
from .credit import CreditBook
from .errors import DomainError, location_frozen, no_eligible_dc
from .fx import BASE_CURRENCY, FxService
from .ledger import StockLedger, dc_available_bucket
from .lifecycle import SkuLifecycleService
from .master_data import MasterData, Store
from .order_costing import cost_from_buckets, cost_lines, price_lines
from .order_rules import OrderRulesService
from .outbox import Outbox
from .po_lines import PoLine, parse_lines, per_sku_totals
from .po_records import PurchaseOrder, PurchaseOrderBook
from .price_lists import PriceListService
from .reconciliation import FreezeBook
from .region_policy import dc_in_scope, ensure_dc_in_scope
from .reservations import availability_error, save_reserved_order
from .splitting import SplitRequest, allocate_lines, apply_allocation, select_best_dc
from .substitutions import SubstitutedOrder, SubstitutionPlanner
from .vendor_packs import VendorPackService


class PoService:
    """Submits and reads purchase orders against the ledger and credit book."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        book: PurchaseOrderBook,
        freezes: FreezeBook,
        affinities: AffinityService,
        packs: VendorPackService,
        rules: OrderRulesService,
        clock: BusinessClock,
        outbox: Outbox,
        lifecycle: SkuLifecycleService,
        substitutions: SubstitutionPlanner,
        prices: PriceListService,
        fx: FxService,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._credit = credit
        self._book = book
        self._freezes = freezes
        self._affinities = affinities
        self._packs = packs
        self._rules = rules
        self._clock = clock
        self._outbox = outbox
        self._lifecycle = lifecycle
        self._substitutions = substitutions
        self._prices = prices
        self._fx = fx

    def submit(
        self,
        po_id: str,
        store_id: str,
        dc_id: str | None,
        unit_price: int | None,
        raw_lines: Any,
        allow_split: bool = False,
        ttl_days: int | None = None,
        allow_cross_region: bool = False,
        allow_substitution: bool = False,
        occurred_at: str | None = None,
    ) -> PurchaseOrder | SubstitutedOrder:
        """Run every rule, then apply reservation, credit and storage atomically.

        When ``dc_id`` is ``None`` a DC from the store's affinity list is chosen
        (first fully reservable one, or - with ``allow_split`` - the non-frozen
        one fulfilling the most eaches). Without ``allow_split`` the order is
        all-or-nothing; with it, demand splits into immediate and backordered parts.
        Optional per-line ``supplier_id`` values select the vendor pack used to
        convert that line's quantity into eaches. Every aggregated SKU quantity
        must honour that SKU's configured ``order_multiple_each``. An optional
        ``ttl_days`` gives the reserved part an expiry date (the ``-A`` child of a
        split, never the backordered remainder). A store with an assigned region
        only routes to, and may only name, DCs of that region unless
        ``allow_cross_region`` is set. With ``allow_substitution`` (explicit
        ``dc_id``, no split) originals are reserved first and the remainder is
        filled from the SKU's substitutes, which is the only way a discontinued
        SKU can still be ordered.

        Lines are priced in the store's currency: an explicit ``unit_price`` wins,
        otherwise each line takes the price list entry of its ``(sku, supplier,
        currency)`` triple and a missing entry rejects the whole order. The order's
        original-currency total is then converted to the base currency at the FX
        rate effective at ``occurred_at`` (else the business clock), and that rate
        is locked onto the order for its refunds.
        """
        store = self._registry.require_store(store_id)
        if dc_id is not None:
            ensure_dc_in_scope(
                store, self._registry.require_dc(dc_id), allow_cross_region
            )
        self._book.ensure_absent(po_id)
        lines = parse_lines(self._registry, self._packs, raw_lines)
        substituting_dc = dc_id if allow_substitution and not allow_split else None
        if substituting_dc is None:
            self._ensure_orderable(lines)
        self._ensure_order_multiples(lines)
        priced = price_lines(
            lines,
            unit_price=unit_price,
            currency=store.currency,
            prices=self._prices,
        )
        fx_rate_ppm = self._fx.rate_ppm(
            store.currency, BASE_CURRENCY, occurred_at
        )
        expires_at = resolve_expiry(self._clock, ttl_days)
        if substituting_dc is not None:
            return self._submit_substituted(
                store, po_id, substituting_dc, priced, fx_rate_ppm, expires_at
            )
        if allow_split:
            return self._submit_split(
                store,
                po_id,
                dc_id,
                priced,
                fx_rate_ppm,
                expires_at,
                allow_cross_region,
            )
        return self._submit_atomic(
            store,
            po_id,
            dc_id,
            priced,
            fx_rate_ppm,
            expires_at,
            allow_cross_region,
        )

    def get(self, po_id: str) -> PurchaseOrder:
        """Return the stored purchase order for ``po_id``."""
        return self._book.require(po_id)

    def _submit_substituted(
        self,
        store: Store,
        po_id: str,
        dc_id: str,
        lines: tuple[PoLine, ...],
        fx_rate_ppm: int,
        expires_at: str | None,
    ) -> SubstitutedOrder:
        """Reserve the originals first, cover the shortage with substitutes."""
        plan = self._substitutions.plan(dc_id, lines)
        costing = cost_from_buckets(
            plan.costs, store.currency, fx_rate_ppm
        )
        self._credit.ensure_within_limits(store, costing.supplier_costs)
        order = save_reserved_order(
            self._ledger,
            self._credit,
            self._book,
            self._outbox,
            po_id=po_id,
            store_id=store.store_id,
            dc_id=dc_id,
            lines=plan.lines,
            costing=costing,
            expires_at=expires_at,
        )
        return SubstitutedOrder(order=order, fills=plan.fills)

    def _submit_atomic(
        self,
        store: Store,
        po_id: str,
        dc_id: str | None,
        lines: tuple[PoLine, ...],
        fx_rate_ppm: int,
        expires_at: str | None,
        allow_cross_region: bool,
    ) -> PurchaseOrder:
        """Reserve the whole order or reject it without side effects."""
        if dc_id is None:
            dc_id = self._choose_dc(store, lines, allow_cross_region)
        self._raise_frozen(dc_id, lines)
        costing = cost_lines(lines, store.currency, fx_rate_ppm)
        self._credit.ensure_within_limits(store, costing.supplier_costs)
        return save_reserved_order(
            self._ledger,
            self._credit,
            self._book,
            self._outbox,
            po_id=po_id,
            store_id=store.store_id,
            dc_id=dc_id,
            lines=lines,
            costing=costing,
            expires_at=expires_at,
        )

    def _submit_split(
        self,
        store: Store,
        po_id: str,
        dc_id: str | None,
        lines: tuple[PoLine, ...],
        fx_rate_ppm: int,
        expires_at: str | None,
        allow_cross_region: bool,
    ) -> PurchaseOrder:
        """Allocate the order per SKU, then persist immediate and backordered parts."""
        if dc_id is None:
            dc_id = self._choose_split_dc(store, lines, allow_cross_region)
        self._raise_frozen(dc_id, lines)
        costing = cost_lines(lines, store.currency, fx_rate_ppm)
        self._credit.ensure_within_limits(store, costing.supplier_costs)
        request = SplitRequest(
            po_id=po_id,
            store_id=store.store_id,
            dc_id=dc_id,
            lines=lines,
            currency=store.currency,
            fx_rate_ppm=fx_rate_ppm,
            expires_at=expires_at,
        )
        allocation = allocate_lines(
            lines,
            partial(self._available_at, dc_id),
            multiple_for=self._rules.multiple_for,
        )
        return apply_allocation(
            self._ledger, self._credit, self._book, self._outbox, request, allocation
        )

    def _choose_dc(
        self, store: Store, lines: tuple[PoLine, ...], allow_cross_region: bool
    ) -> str:
        """Return the first eligibility-satisfying in-region DC of the affinity list."""
        priority = self._in_scope_priority(store, allow_cross_region)
        for candidate in priority:
            if self._frozen_error(candidate, lines) is None and availability_error(
                self._ledger, candidate, lines
            ) is None:
                return candidate
        raise no_eligible_dc(store.store_id, priority)

    def _choose_split_dc(
        self, store: Store, lines: tuple[PoLine, ...], allow_cross_region: bool
    ) -> str:
        """Return the non-frozen in-region DC fulfilling the most eaches."""
        priority = self._in_scope_priority(store, allow_cross_region)
        chosen = select_best_dc(
            priority,
            lines,
            self._available_at,
            self._freezes.is_frozen,
            multiple_for=self._rules.multiple_for,
        )
        if chosen is None:
            raise no_eligible_dc(store.store_id, priority)
        return chosen[0]

    def _in_scope_priority(
        self, store: Store, allow_cross_region: bool
    ) -> tuple[str, ...]:
        """Return the store's affinity list limited to regionally in-scope DCs."""
        return tuple(
            dc_id
            for dc_id in self._affinities.priority_for(store.store_id)
            if dc_in_scope(
                store, self._registry.require_dc(dc_id), allow_cross_region
            )
        )

    def _ensure_order_multiples(self, lines: tuple[PoLine, ...]) -> None:
        """Reject an order whose aggregated per-SKU quantity breaks an order multiple."""
        for line in lines:
            self._rules.ensure_multiple(line.sku_id, line.quantity_each)

    def _ensure_orderable(self, lines: tuple[PoLine, ...]) -> None:
        """Reject new demand on any discontinued SKU of the order."""
        self._lifecycle.ensure_orderable(
            sku_id for sku_id, _ in per_sku_totals(lines)
        )

    def _available_at(self, dc_id: str, sku_id: str) -> int:
        """Return the immediately reservable eaches of ``sku_id`` at ``dc_id``."""
        return self._ledger.balance(dc_available_bucket(dc_id), sku_id)

    def _raise_frozen(self, dc_id: str, lines: tuple[PoLine, ...]) -> None:
        """Reject any line whose DC/SKU location is frozen by reconciliation."""
        error = self._frozen_error(dc_id, lines)
        if error is not None:
            raise error

    def _frozen_error(
        self, dc_id: str, lines: tuple[PoLine, ...]
    ) -> DomainError | None:
        """Return the freeze violation for ``dc_id``'s lines, if any."""
        for line in lines:
            if self._freezes.is_frozen(dc_id, line.sku_id):
                return location_frozen(dc_id, line.sku_id)
        return None
