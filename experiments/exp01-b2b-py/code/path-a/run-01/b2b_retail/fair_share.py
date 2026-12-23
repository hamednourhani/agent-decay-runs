"""Deterministic weighted fair-share rationing of scarce DC stock."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .clock import BusinessClock, resolve_as_of_date
from .errors import invalid_state, invalid_type, invalid_value
from .ledger import Movement, StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import DistributionCenter, MasterData, Sku
from .order_rules import OrderRulesService
from .reconciliation import FreezeBook
from .records import RecordBook
from .region_policy import ensure_dc_in_scope
from .uom import UNITS, convert_to_each
from .validation import require_choice, require_int, require_nonempty_str
from .vmi import ConsumptionBook

#: Relative share weight of each store tier (the single source of the policy).
TIER_WEIGHTS: dict[str, int] = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}

#: Rationing policies: store tier weight, or trailing-7-day consumption weight.
POLICY_TIER_WEIGHTED = "TIER_WEIGHTED"
POLICY_PROPORTIONAL_TO_CONSUMPTION = "PROPORTIONAL_TO_CONSUMPTION"

#: Every rationing policy ``allocate_fair_share`` accepts.
FAIR_SHARE_POLICIES: tuple[str, ...] = (
    POLICY_TIER_WEIGHTED,
    POLICY_PROPORTIONAL_TO_CONSUMPTION,
)

#: Lifecycle of a fair-share allocation: reserved stock, handed back, or expired.
ALLOCATION_ACTIVE = "ACTIVE"
ALLOCATION_RELEASED = "RELEASED"
ALLOCATION_EXPIRED = "EXPIRED"

#: Movement-id prefixes of the legs handing reserved shares back to availability.
RELEASE_MOVEMENT_LABEL = "ALLOC_RELEASE"
EXPIRE_MOVEMENT_LABEL = "ALLOC_EXPIRE"


def tier_weight(tier: str) -> int:
    """Return the fair-share weight of ``tier``."""
    weight = TIER_WEIGHTS.get(tier)
    if weight is None:
        raise invalid_value("tier", f"must be one of {list(TIER_WEIGHTS)}.")
    return weight


def allocation_movement_id(allocation_id: str, store_id: str) -> str:
    """Return the ledger movement id reserving one store's fair share."""
    return f"ALLOC:{allocation_id}:{store_id}"


def allocation_return_movement_id(
    label: str, allocation_id: str, store_id: str
) -> str:
    """Return the ledger movement id returning one store's share to availability."""
    return f"{label}:{allocation_id}:{store_id}"


@dataclass(frozen=True)
class StoreRequest:
    """One validated store demand, expressed in eaches."""

    store_id: str
    tier: str
    requested_each: int


@dataclass(frozen=True)
class StoreAllocation:
    """One store's granted share of the scarce pool."""

    store_id: str
    tier: str
    requested_each: int
    allocated_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "tier": self.tier,
            "requested_each": self.requested_each,
            "allocated_each": self.allocated_each,
        }


@dataclass(frozen=True)
class FairShareAllocation:
    """A persisted fair-share rationing run over one DC/SKU location.

    ``status`` is internal lifecycle state: an allocation starts ``ACTIVE`` with
    its grants held in DC reserve and becomes ``RELEASED`` once handed back or
    ``EXPIRED`` when its ``expires_at`` business date has passed (``None`` while
    the allocation never expires).
    """

    allocation_id: str
    dc_id: str
    sku_id: str
    allocations: tuple[StoreAllocation, ...]
    status: str = ALLOCATION_ACTIVE
    expires_at: str | None = None

    @property
    def total_allocated_each(self) -> int:
        """Total eaches granted across every store."""
        return sum(item.allocated_each for item in self.allocations)

    def to_dict(self) -> dict[str, Any]:
        return {
            "allocation_id": self.allocation_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "total_allocated_each": self.total_allocated_each,
            "allocations": [item.to_dict() for item in self.allocations],
        }


@dataclass(frozen=True)
class AllocationRelease:
    """The outcome of releasing a fair-share allocation's reserved stock."""

    allocation_id: str
    dc_id: str
    sku_id: str
    released_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "allocation_id": self.allocation_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "released_each": self.released_each,
            "status": ALLOCATION_RELEASED,
        }


def fair_share(
    requests: tuple[StoreRequest, ...],
    available_each: int,
    multiple: int = 1,
    weights: tuple[int, ...] | None = None,
) -> tuple[StoreAllocation, ...]:
    """Ration ``available_each`` across ``requests`` by weight, in input order.

    ``weights`` is the per-request rationing weight and defaults to each store's
    tier weight; any positive weighting (e.g. trailing consumption) may be passed.
    Rationing runs on whole ``multiple`` units: the pool and every request's need
    are floored to a multiple, and each grant is scaled back into eaches so any
    leftover smaller than one multiple is never handed out.
    """
    pool_units = max(available_each, 0) // multiple
    need_units = [request.requested_each // multiple for request in requests]
    if sum(need_units) <= pool_units:
        granted_units = need_units
    else:
        granted_units = _ration(
            requests, pool_units, need_units, _weights(requests, weights)
        )
    return tuple(
        StoreAllocation(
            store_id=request.store_id,
            tier=request.tier,
            requested_each=request.requested_each,
            allocated_each=units * multiple,
        )
        for request, units in zip(requests, granted_units)
    )


def _weights(
    requests: tuple[StoreRequest, ...], weights: tuple[int, ...] | None
) -> list[int]:
    """Return the per-request weights, defaulting to each store's tier weight."""
    if weights is None:
        return [tier_weight(request.tier) for request in requests]
    return list(weights)


def _ration(
    requests: tuple[StoreRequest, ...],
    pool: int,
    need: list[int],
    weights: list[int],
) -> list[int]:
    """Iteratively grant weighted unit floors, then hand out leftover single units."""
    granted = [0] * len(requests)
    remaining_need = list(need)
    remaining = pool
    while remaining > 0:
        shares = _weighted_shares(weights, remaining_need, remaining)
        if not shares:
            break
        for index, share in shares.items():
            granted[index] += share
            remaining_need[index] -= share
            remaining -= share
    while remaining > 0:
        index = _next_priority_index(requests, weights, remaining_need)
        if index is None:
            break
        granted[index] += 1
        remaining_need[index] -= 1
        remaining -= 1
    return granted


def _weighted_shares(
    weights: list[int], need: list[int], pool: int
) -> dict[int, int]:
    """Return the whole ``Each`` each unsatisfied store gets from ``pool``."""
    active = [index for index, remainder in enumerate(need) if remainder > 0]
    if not active:
        return {}
    active_weight = sum(weights[index] for index in active)
    shares: dict[int, int] = {}
    for index in active:
        share = min((pool * weights[index]) // active_weight, need[index])
        if share > 0:
            shares[index] = share
    return shares


def _next_priority_index(
    requests: tuple[StoreRequest, ...], weights: list[int], need: list[int]
) -> int | None:
    """Return the top unsatisfied store by ``(-weight, store_id)``."""
    unsatisfied = [index for index, remainder in enumerate(need) if remainder > 0]
    if not unsatisfied:
        return None
    return min(unsatisfied, key=lambda index: (-weights[index], requests[index].store_id))


def parse_requests(
    registry: MasterData, sku: Sku, raw_requests: Any
) -> tuple[StoreRequest, ...]:
    """Validate the request rows, converting every quantity into eaches."""
    if not isinstance(raw_requests, list):
        raise invalid_type("requests", "a list")
    if not raw_requests:
        raise invalid_value("requests", "must be a non-empty list.")
    requests: list[StoreRequest] = []
    seen: set[str] = set()
    for index, raw_request in enumerate(raw_requests):
        if not isinstance(raw_request, dict):
            raise invalid_type(f"requests[{index}]", "a dict")
        store_id = require_nonempty_str(
            raw_request.get("store_id"), f"requests[{index}].store_id"
        )
        store = registry.require_store(store_id)
        if store_id in seen:
            raise invalid_value("requests", f"must not repeat store '{store_id}'.")
        seen.add(store_id)
        quantity = require_int(
            raw_request.get("quantity"), f"requests[{index}].quantity", minimum=1
        )
        unit = require_choice(raw_request.get("unit"), f"requests[{index}].unit", UNITS)
        requests.append(
            StoreRequest(
                store_id=store_id,
                tier=store.tier,
                requested_each=convert_to_each(sku, quantity, unit).quantity_each,
            )
        )
    return tuple(requests)


class FairShareBook(RecordBook):
    """Per-system store of fair-share allocation runs."""

    def __init__(self) -> None:
        super().__init__("Fair-share allocation")


class FairShareService:
    """Validates rationing requests and moves the granted shares into reserve."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        freezes: FreezeBook,
        book: FairShareBook,
        rules: OrderRulesService,
        clock: BusinessClock,
        consumption: ConsumptionBook,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._freezes = freezes
        self._book = book
        self._rules = rules
        self._clock = clock
        self._consumption = consumption

    def allocate(
        self,
        allocation_id: str,
        dc_id: str,
        sku_id: str,
        raw_requests: Any,
        expires_at: str | None = None,
        allow_cross_region: bool = False,
        policy: str = POLICY_TIER_WEIGHTED,
        as_of_date: str | None = None,
    ) -> FairShareAllocation:
        """Validate every rule, ration the available stock and reserve the grants.

        Every request must ask for a whole ``order_multiple_each`` of the SKU and
        the rationing itself runs in those whole multiples. An optional
        ``expires_at`` business date makes the reserved grants expire on it. A
        requesting store with an assigned region outside the target DC's region
        rejects the whole run unless ``allow_cross_region`` is set. ``policy``
        selects the rationing weights: store tiers (``TIER_WEIGHTED``) or each
        store's trailing-7-day consumption up to ``as_of_date`` (the business clock
        when omitted).
        """
        self._book.ensure_absent(allocation_id)
        dc = self._registry.require_dc(dc_id)
        sku = self._registry.require_sku(sku_id)
        self._ensure_unfrozen(dc_id, sku_id)
        requests = parse_requests(self._registry, sku, raw_requests)
        self._ensure_regional_scope(dc, requests, allow_cross_region)
        multiple = self._rules.multiple_for(sku_id)
        for request in requests:
            self._rules.ensure_multiple(sku_id, request.requested_each)
        allocation = FairShareAllocation(
            allocation_id=allocation_id,
            dc_id=dc_id,
            sku_id=sku_id,
            allocations=fair_share(
                requests,
                self._ledger.balance(dc_available_bucket(dc_id), sku_id),
                multiple,
                self._weights_for(requests, sku_id, policy, as_of_date),
            ),
            expires_at=expires_at,
        )
        self._reserve(allocation)
        return self._book.add(allocation_id, allocation)

    def release(self, allocation_id: str) -> AllocationRelease:
        """Hand an active allocation's reserved grants back to DC availability.

        Unknown or already released allocations are rejected before any movement.
        """
        allocation = self._require_active(allocation_id)
        self._return_stock(allocation, RELEASE_MOVEMENT_LABEL)
        self._book.save(
            allocation_id, replace(allocation, status=ALLOCATION_RELEASED)
        )
        return AllocationRelease(
            allocation_id=allocation_id,
            dc_id=allocation.dc_id,
            sku_id=allocation.sku_id,
            released_each=allocation.total_allocated_each,
        )

    def due_allocations(self, to: str) -> tuple[FairShareAllocation, ...]:
        """Return every active allocation whose ``expires_at`` is on or before ``to``."""
        return tuple(
            allocation
            for allocation in self._book.values()
            if allocation.status == ALLOCATION_ACTIVE
            and allocation.expires_at is not None
            and allocation.expires_at <= to
        )

    def expire(self, allocation: FairShareAllocation) -> int:
        """Expire one due allocation, returning its granted eaches to availability.

        Returns the number of reserved eaches released back to the DC.
        """
        self._return_stock(allocation, EXPIRE_MOVEMENT_LABEL)
        self._book.save(
            allocation.allocation_id,
            replace(allocation, status=ALLOCATION_EXPIRED),
        )
        return allocation.total_allocated_each

    def _weights_for(
        self,
        requests: tuple[StoreRequest, ...],
        sku_id: str,
        policy: str,
        as_of_date: str | None,
    ) -> tuple[int, ...] | None:
        """Return each store's rationing weight, or ``None`` for the tier default."""
        if policy == POLICY_TIER_WEIGHTED:
            return None
        resolved = resolve_as_of_date(self._clock, as_of_date)
        return tuple(
            max(1, self._consumption.trailing_each(request.store_id, sku_id, resolved))
            for request in requests
        )

    def _ensure_regional_scope(
        self,
        dc: DistributionCenter,
        requests: tuple[StoreRequest, ...],
        allow_cross_region: bool,
    ) -> None:
        """Reject the run when any requesting store sits outside ``dc``'s region."""
        for request in requests:
            ensure_dc_in_scope(
                self._registry.require_store(request.store_id),
                dc,
                allow_cross_region,
            )

    def _require_active(self, allocation_id: str) -> FairShareAllocation:
        """Return the allocation, rejecting any that is no longer ``ACTIVE``."""
        allocation = self._book.require(allocation_id)
        if allocation.status != ALLOCATION_ACTIVE:
            raise invalid_state(
                "Fair-share allocation",
                allocation_id,
                allocation.status,
                (ALLOCATION_ACTIVE,),
            )
        return allocation

    def _return_stock(self, allocation: FairShareAllocation, label: str) -> None:
        """Move every granted share from DC reserve back into DC availability."""
        self._ledger.record_batch(
            Movement(
                movement_id=allocation_return_movement_id(
                    label, allocation.allocation_id, item.store_id
                ),
                from_bucket=dc_reserved_bucket(allocation.dc_id),
                to_bucket=dc_available_bucket(allocation.dc_id),
                sku_id=allocation.sku_id,
                quantity_each=item.allocated_each,
                cause_id=allocation.allocation_id,
            )
            for item in allocation.allocations
            if item.allocated_each > 0
        )

    def _ensure_unfrozen(self, dc_id: str, sku_id: str) -> None:
        """Reject rationing a location frozen after a reconciliation drift."""
        self._freezes.ensure_unfrozen(dc_id, sku_id)

    def _reserve(self, allocation: FairShareAllocation) -> None:
        """Move each granted share from DC availability into DC reserve."""
        available = dc_available_bucket(allocation.dc_id)
        reserved = dc_reserved_bucket(allocation.dc_id)
        for item in allocation.allocations:
            if item.allocated_each <= 0:
                continue
            self._ledger.record(
                Movement(
                    movement_id=allocation_movement_id(
                        allocation.allocation_id, item.store_id
                    ),
                    from_bucket=available,
                    to_bucket=reserved,
                    sku_id=allocation.sku_id,
                    quantity_each=item.allocated_each,
                    cause_id=allocation.allocation_id,
                )
            )
