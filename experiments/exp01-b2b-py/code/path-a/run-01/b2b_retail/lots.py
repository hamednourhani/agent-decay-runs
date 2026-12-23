"""Lot-level expiry tracking: receiving, FEFO reservation and expiry quarantine."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable

from .clock import BusinessClock, resolve_expiry
from .credit import CreditBook
from .errors import duplicate, insufficient_stock, invalid_state, not_found
from .fx import BASE_CURRENCY, FxService
from .ledger import (
    EXTERNAL_VENDOR,
    LOSS_EXPIRED,
    Movement,
    StockLedger,
    dc_available_bucket,
    dc_quarantine_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .lifecycle import SkuLifecycleService
from .master_data import MasterData
from .order_costing import cost_lines, price_lines
from .order_rules import OrderRulesService
from .outbox import EVENT_LOT_RECALLED, EVENT_PO_RESERVED, EventDraft, Outbox, order_draft
from .po_lines import PoLine
from .po_records import (
    STATUS_BACKORDERED,
    STATUS_RESERVED,
    PurchaseOrder,
    PurchaseOrderBook,
)
from .price_lists import PriceListService
from .reconciliation import FreezeBook
from .region_policy import ensure_dc_in_scope
from .reservations import refund_order_credit
from .rma import STATUS_IN_QUARANTINE, Rma, RmaBook
from .uom import convert_to_each
from .vendor_packs import VendorPackService

Location = tuple[str, str]

#: A lot that may still be allocated and shipped.
LOT_STATUS_ACTIVE = "ACTIVE"
#: A lot withdrawn from allocation by ``recall_lot``.
LOT_STATUS_RECALLED = "RECALLED"


def lot_receive_movement_id(lot_id: str) -> str:
    """Return the ledger movement id receiving one lot into a DC."""
    return f"LOT:{lot_id}:RECEIVE"


def lot_quarantine_movement_id(lot_id: str) -> str:
    """Return the ledger movement id quarantining one expired lot."""
    return f"LOT:{lot_id}:QUARANTINE"


def fefo_reservation_movement_id(po_id: str, lot_id: str) -> str:
    """Return the ledger movement id reserving one lot for a FEFO purchase order."""
    return f"FEFO:{po_id}:{lot_id}"


def is_expired(expiry_date: str, as_of_date: str) -> bool:
    """Return whether a lot expiring on ``expiry_date`` is expired on ``as_of_date``.

    Both arguments are validated ``YYYY-MM-DD`` dates, for which lexicographic
    ordering is chronological.
    """
    return expiry_date <= as_of_date


def is_eligible(expiry_date: str, as_of_date: str) -> bool:
    """Return whether a lot is still reservable (not expired) on ``as_of_date``."""
    return not is_expired(expiry_date, as_of_date)


def lot_recall_available_movement_id(lot_id: str) -> str:
    """Return the ledger movement id quarantining a recalled lot's DC availability."""
    return f"RECALL:{lot_id}:AVAILABLE"


def lot_recall_reserved_movement_id(lot_id: str, po_id: str) -> str:
    """Return the ledger movement id quarantining a recalled lot's PO reserve."""
    return f"RECALL:{lot_id}:RESERVED:{po_id}"


def lot_recall_store_movement_id(lot_id: str, store_id: str) -> str:
    """Return the ledger movement id quarantining a recalled lot's store on-hand."""
    return f"RECALL:{lot_id}:STORE:{store_id}"


def lot_repick_movement_id(po_id: str, lot_id: str) -> str:
    """Return the ledger movement id re-reserving a PO line from another lot."""
    return f"REPICK:{po_id}:{lot_id}"


def lot_release_movement_id(po_id: str, lot_id: str) -> str:
    """Return the ledger movement id releasing a backordered PO's lot reserve."""
    return f"RECALL_RELEASE:{po_id}:{lot_id}"


@dataclass(frozen=True)
class Lot:
    """One expiry-tracked batch of a single SKU, tracked through its lifecycle.

    The received quantity is conserved across every location it can occupy:
    ``available_each`` (DC stock), ``reserved_each`` (DC reserve), ``in_transit_each``
    (dispatched but not yet receipted), ``store_each`` (per-store on-hand),
    ``quarantined_each`` (withdrawn by a recall) and ``expired_each`` (written off
    after expiry). ``status`` is ``ACTIVE`` until ``recall_lot`` makes it
    ``RECALLED``, after which no further allocation may draw from the lot.
    """

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    available_each: int
    reserved_each: int
    expired_each: int
    status: str = LOT_STATUS_ACTIVE
    in_transit_each: int = 0
    in_transit_flagged_each: int = 0
    quarantined_each: int = 0
    store_each: tuple[tuple[str, int], ...] = ()

    @property
    def is_recalled(self) -> bool:
        """Return whether a recall withdrew this lot from allocation."""
        return self.status == LOT_STATUS_RECALLED

    @property
    def store_on_hand_each(self) -> int:
        """Return the lot's on-hand eaches summed over every store holding it."""
        return sum(quantity for _, quantity in self.store_each)

    def store_quantity(self, store_id: str) -> int:
        """Return how many eaches of this lot ``store_id`` holds."""
        return dict(self.store_each).get(store_id, 0)

    def with_store_delta(self, store_id: str, delta_each: int) -> Lot:
        """Return a copy whose ``store_id`` balance moves by ``delta_each``.

        Store entries are kept in ``(store_id)`` order and dropped at zero, so the
        per-store breakdown of a lot stays deterministic and free of empty rows.
        """
        balances = dict(self.store_each)
        balances[store_id] = balances.get(store_id, 0) + delta_each
        kept = tuple(
            sorted((key, value) for key, value in balances.items() if value > 0)
        )
        return replace(self, store_each=kept)

    def store_breakdown(self) -> tuple[tuple[str, int], ...]:
        """Return the ``(store_id, quantity_each)`` rows of stores holding stock."""
        return tuple(
            sorted((store_id, quantity) for store_id, quantity in self.store_each if quantity > 0)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "expired_each": self.expired_each,
        }


def is_usable(lot: Lot, as_of_date: str | None) -> bool:
    """Return whether ``lot`` may still supply demand.

    A usable lot is ``ACTIVE`` (never recalled), still holds DC availability and
    is not expired as of ``as_of_date`` (no lot is expired while the date is
    unknown, i.e. while the business clock is unset).
    """
    return (
        not lot.is_recalled
        and lot.available_each > 0
        and (as_of_date is None or is_eligible(lot.expiry_date, as_of_date))
    )


@dataclass(frozen=True)
class LotTrace:
    """The current location breakdown of one lot, conserving its received quantity."""

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    status: str
    available_each: int
    reserved_each: int
    in_transit_each: int
    store_on_hand_each: int
    quarantined_each: int
    expired_each: int
    store_breakdown: tuple[tuple[str, int], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expiry_date": self.expiry_date,
            "status": self.status,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "in_transit_each": self.in_transit_each,
            "store_on_hand_each": self.store_on_hand_each,
            "quarantined_each": self.quarantined_each,
            "expired_each": self.expired_each,
            "store_breakdown": [
                {"store_id": store_id, "quantity_each": quantity_each}
                for store_id, quantity_each in self.store_breakdown
            ],
        }


@dataclass(frozen=True)
class RecallOutcome:
    """What one lot recall quarantined, re-picked, backordered and flagged."""

    lot_id: str
    quarantined_available_each: int
    quarantined_reserved_each: int
    quarantined_store_each: int
    in_transit_flagged_each: int
    repicked_pos: tuple[str, ...]
    backordered_pos: tuple[str, ...]
    recall_rmas: tuple[str, ...]

    @property
    def quarantined_each(self) -> int:
        """Return every each this recall moved into quarantine."""
        return (
            self.quarantined_available_each
            + self.quarantined_reserved_each
            + self.quarantined_store_each
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "status": LOT_STATUS_RECALLED,
            "quarantined_available_each": self.quarantined_available_each,
            "quarantined_reserved_each": self.quarantined_reserved_each,
            "quarantined_store_each": self.quarantined_store_each,
            "in_transit_flagged_each": self.in_transit_flagged_each,
            "repicked_pos": list(self.repicked_pos),
            "backordered_pos": list(self.backordered_pos),
            "recall_rmas": list(self.recall_rmas),
        }


def recall_rma_id(lot_id: str, store_id: str) -> str:
    """Return the id of the recall RMA auto-created for one holding store."""
    return f"RCL-{lot_id}-{store_id}"


@dataclass(frozen=True)
class LotAllocation:
    """The eaches drawn from one lot to fulfill a FEFO reservation."""

    lot_id: str
    expiry_date: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "quantity_each": self.quantity_each,
        }


@dataclass(frozen=True)
class _PoRecall:
    """What recalling one lot does to one ``RESERVED`` FEFO purchase order."""

    order: PurchaseOrder
    allocations: tuple[LotAllocation, ...]
    backordered: bool


@dataclass(frozen=True)
class FefoReservation:
    """A purchase order fully reserved against eligible lots of one DC/SKU."""

    po_id: str
    store_id: str
    dc_id: str
    sku_id: str
    total_cost: int
    quantity_each: int
    lot_allocations: tuple[LotAllocation, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "status": STATUS_RESERVED,
            "total_cost": self.total_cost,
            "quantity_each": self.quantity_each,
            "lot_allocations": [item.to_dict() for item in self.lot_allocations],
        }


@dataclass(frozen=True)
class LotQuarantine:
    """The eaches of one expired lot moved into the ``LOSS:EXPIRED`` bucket."""

    lot_id: str
    quarantined_each: int

    def to_dict(self) -> dict[str, Any]:
        return {"lot_id": self.lot_id, "quarantined_each": self.quarantined_each}


@dataclass(frozen=True)
class QuarantineReport:
    """Outcome of quarantining every expired lot at one DC/SKU location."""

    dc_id: str
    sku_id: str
    as_of_date: str
    quarantined_each: int
    lots: tuple[LotQuarantine, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "as_of_date": self.as_of_date,
            "quarantined_each": self.quarantined_each,
            "lots": [item.to_dict() for item in self.lots],
        }


class LotBook:
    """Per-system store of lots, indexed by id, by ``(dc_id, sku_id)`` and by PO."""

    def __init__(self) -> None:
        self._lots: dict[str, Lot] = {}
        self._by_location: dict[Location, list[str]] = {}
        self._allocations_by_po: dict[str, tuple[LotAllocation, ...]] = {}

    def save_allocations(
        self, po_id: str, allocations: tuple[LotAllocation, ...]
    ) -> None:
        """Remember the lot allocations one FEFO reservation of ``po_id`` holds."""
        self._allocations_by_po[po_id] = allocations

    def allocations_for(self, po_id: str) -> tuple[LotAllocation, ...]:
        """Return the lot allocations currently held by ``po_id``, if any."""
        return self._allocations_by_po.get(po_id, ())

    def po_ids_holding(self, lot_id: str) -> tuple[str, ...]:
        """Return the purchase orders whose allocations draw on ``lot_id``."""
        return tuple(
            po_id
            for po_id, allocations in self._allocations_by_po.items()
            if any(allocation.lot_id == lot_id for allocation in allocations)
        )

    def ensure_absent(self, lot_id: str) -> None:
        """Reject a ``lot_id`` that is already on file."""
        if lot_id in self._lots:
            raise duplicate("Lot", lot_id)

    def add(self, lot: Lot) -> Lot:
        """Insert a new ``lot``, rejecting a duplicate ``lot_id``."""
        self.ensure_absent(lot.lot_id)
        return self.save(lot)

    def save(self, lot: Lot) -> Lot:
        """Store ``lot`` under its id, indexing it on first appearance."""
        if lot.lot_id not in self._lots:
            self._by_location.setdefault((lot.dc_id, lot.sku_id), []).append(lot.lot_id)
        self._lots[lot.lot_id] = lot
        return lot

    def require(self, lot_id: str) -> Lot:
        """Return the stored lot for ``lot_id``, rejecting unknown ids."""
        lot = self._lots.get(lot_id)
        if lot is None:
            raise not_found("Lot", lot_id)
        return lot

    def lots_at(self, dc_id: str, sku_id: str) -> tuple[Lot, ...]:
        """Return the lots held at ``(dc_id, sku_id)`` in insertion order."""
        return tuple(
            self._lots[lot_id]
            for lot_id in self._by_location.get((dc_id, sku_id), ())
        )

    def all_lots(self) -> tuple[Lot, ...]:
        """Return every stored lot in insertion order."""
        return tuple(self._lots.values())


class LotService:
    """Receives lots, reserves them FEFO, quarantines expiries and recalls lots."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        po_book: PurchaseOrderBook,
        freezes: FreezeBook,
        lots: LotBook,
        packs: VendorPackService,
        rules: OrderRulesService,
        clock: BusinessClock,
        outbox: Outbox,
        lifecycle: SkuLifecycleService,
        recall_rmas: RmaBook,
        prices: PriceListService,
        fx: FxService,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._credit = credit
        self._po_book = po_book
        self._freezes = freezes
        self._lots = lots
        self._packs = packs
        self._rules = rules
        self._clock = clock
        self._outbox = outbox
        self._lifecycle = lifecycle
        self._recall_rmas = recall_rmas
        self._prices = prices
        self._fx = fx

    def receive(
        self,
        *,
        lot_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
        expiry_date: str,
        supplier_id: str | None = None,
    ) -> Lot:
        """Store a new lot and book its receipt into DC availability.

        An optional ``supplier_id`` selects the vendor pack used to convert
        ``quantity`` into eaches.
        """
        self._lots.ensure_absent(lot_id)
        self._registry.require_dc(dc_id)
        sku = self._registry.require_sku(sku_id)
        self._ensure_unfrozen(dc_id, sku_id)
        pack = self._packs.pack_for(sku, supplier_id)
        quantity_each = convert_to_each(sku, quantity, unit, pack).quantity_each
        lot = Lot(
            lot_id=lot_id,
            dc_id=dc_id,
            sku_id=sku_id,
            expiry_date=expiry_date,
            available_each=quantity_each,
            reserved_each=0,
            expired_each=0,
        )
        self._ledger.record(
            Movement(
                movement_id=lot_receive_movement_id(lot_id),
                from_bucket=EXTERNAL_VENDOR,
                to_bucket=dc_available_bucket(dc_id),
                sku_id=sku_id,
                quantity_each=quantity_each,
                cause_id=lot_id,
            )
        )
        return self._lots.add(lot)

    def reserve_fefo(
        self,
        *,
        po_id: str,
        store_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
        unit_price: int | None,
        as_of_date: str,
        ttl_days: int | None = None,
        allow_cross_region: bool = False,
        occurred_at: str | None = None,
    ) -> FefoReservation:
        """Reserve a PO against the earliest-expiring eligible lots, atomically.

        The requested quantity must honour the SKU's ``order_multiple_each``; the
        individual lots consumed to satisfy it need not be whole multiples. An
        optional ``ttl_days`` gives the resulting reservation an expiry date. A
        store with an assigned region may only name DCs of that region unless
        ``allow_cross_region`` is set. A discontinued SKU takes no new demand.

        An explicit ``unit_price`` wins; otherwise the price list entry of the
        SKU's default supplier in the store's currency prices the order. The cost
        is converted to the base currency at the FX rate effective at
        ``occurred_at`` (else the business clock), which the order then locks.
        """
        self._po_book.ensure_absent(po_id)
        expires_at = resolve_expiry(self._clock, ttl_days)
        store = self._registry.require_store(store_id)
        ensure_dc_in_scope(
            store, self._registry.require_dc(dc_id), allow_cross_region
        )
        sku = self._registry.require_sku(sku_id)
        self._lifecycle.ensure_orderable((sku_id,))
        self._ensure_unfrozen(dc_id, sku_id)
        quantity_each = convert_to_each(sku, quantity, unit).quantity_each
        self._rules.ensure_multiple(sku_id, quantity_each)
        lines = price_lines(
            (
                PoLine(
                    sku_id=sku_id,
                    quantity_each=quantity_each,
                    supplier_id=sku.supplier_id,
                ),
            ),
            unit_price=unit_price,
            currency=store.currency,
            prices=self._prices,
        )
        fx_rate_ppm = self._fx.rate_ppm(
            store.currency, BASE_CURRENCY, occurred_at
        )
        costing = cost_lines(lines, store.currency, fx_rate_ppm)
        self._credit.ensure_within_limits(store, costing.supplier_costs)
        allocations = self._allocate(dc_id, sku_id, quantity_each, as_of_date)
        movements = tuple(
            Movement(
                movement_id=fefo_reservation_movement_id(po_id, allocation.lot_id),
                from_bucket=dc_available_bucket(dc_id),
                to_bucket=dc_reserved_bucket(dc_id),
                sku_id=sku_id,
                quantity_each=allocation.quantity_each,
                cause_id=po_id,
            )
            for allocation in allocations
        )
        self._ledger.ensure_recordable(movements)
        self._commit_reservation(allocations, movements)
        self._lots.save_allocations(po_id, allocations)
        self._credit.charge_all(store_id, costing.supplier_costs)
        order = self._po_book.add(
            PurchaseOrder(
                po_id=po_id,
                store_id=store_id,
                dc_id=dc_id,
                status=STATUS_RESERVED,
                total_cost=costing.base_total_cost,
                lines=lines,
                expires_at=expires_at,
                supplier_costs=costing.supplier_costs,
                currency=costing.currency,
                original_total_cost=costing.original_total_cost,
                fx_rate_ppm=costing.fx_rate_ppm,
            )
        )
        self._outbox.append(
            order_draft(
                EVENT_PO_RESERVED,
                order,
                quantity_each=quantity_each,
                amount=costing.base_total_cost,
            )
        )
        return FefoReservation(
            po_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            total_cost=costing.base_total_cost,
            quantity_each=quantity_each,
            lot_allocations=allocations,
        )

    def is_lot_allocated(self, po_id: str) -> bool:
        """Return whether ``po_id`` holds stock reserved against FEFO lots."""
        return bool(self._lots.allocations_for(po_id))

    def ship_allocations(self, po_id: str) -> int:
        """Move ``po_id``'s allotted lot eaches from DC reserve into transit.

        This is the lot-side leg of a WMS dispatch: every allocated lot hands the
        eaches it reserved to the in-transit bucket of its lifecycle. Returns the
        eaches moved.
        """
        return self._shift_allocations(
            po_id,
            lambda lot, moved: replace(
                lot,
                reserved_each=lot.reserved_each - moved,
                in_transit_each=lot.in_transit_each + moved,
            ),
            lambda lot: lot.reserved_each,
        )

    def deliver_allocations(self, po_id: str, store_id: str) -> int:
        """Move ``po_id``'s in-transit lot eaches into ``store_id``'s on-hand.

        This is the lot-side leg of a store receipt: the eaches a dispatch put in
        transit land in the receiving store's per-lot balance. Returns the eaches
        moved.
        """
        return self._shift_allocations(
            po_id,
            lambda lot, moved: replace(
                lot, in_transit_each=lot.in_transit_each - moved
            ).with_store_delta(store_id, moved),
            lambda lot: lot.in_transit_each,
        )

    def _shift_allocations(
        self,
        po_id: str,
        apply_transition: Callable[[Lot, int], Lot],
        available: Callable[[Lot], int],
    ) -> int:
        """Apply a lot transition over ``po_id``'s allocations, clamped to stock.

        ``available`` reads the source quantity the transition draws from and
        ``apply_transition`` builds the updated lot, so both the dispatch and the
        receipt legs share one clamped, allocation-driven walk.
        """
        moved_total = 0
        for allocation in self._lots.allocations_for(po_id):
            lot = self._lots.require(allocation.lot_id)
            moved = min(allocation.quantity_each, available(lot))
            if moved <= 0:
                continue
            self._lots.save(apply_transition(lot, moved))
            moved_total += moved
        return moved_total

    def eligible_lots(
        self, dc_id: str, sku_id: str, as_of_date: str | None
    ) -> tuple[Lot, ...]:
        """Return the lots a reservation may still draw from, nearest-expiry first.

        A lot is eligible when it is ``ACTIVE`` (never recalled), still holds
        availability and is not expired as of ``as_of_date`` (no lot is expired
        while the business clock is unset).
        """
        return tuple(
            sorted(
                (
                    lot
                    for lot in self._lots.lots_at(dc_id, sku_id)
                    if not lot.is_recalled
                    and lot.available_each > 0
                    and (as_of_date is None or is_eligible(lot.expiry_date, as_of_date))
                ),
                key=lambda lot: (lot.expiry_date, lot.lot_id),
            )
        )

    def release_allocations(self, po_id: str) -> int:
        """Return every lot allocation of ``po_id`` from reserve to availability.

        Returns the total eaches handed back to the consumed lots; the PO keeps no
        allocation afterwards, so a repeated release restores nothing.
        """
        restored = 0
        for allocation in self._lots.allocations_for(po_id):
            lot = self._lots.require(allocation.lot_id)
            handed_back = min(allocation.quantity_each, lot.reserved_each)
            if handed_back <= 0:
                continue
            self._lots.save(
                replace(
                    lot,
                    available_each=lot.available_each + handed_back,
                    reserved_each=lot.reserved_each - handed_back,
                )
            )
            restored += handed_back
        self._lots.save_allocations(po_id, ())
        return restored

    def reduce_availability(self, dc_id: str, sku_id: str, quantity_each: int) -> int:
        """Write off up to ``quantity_each`` of availability from the location's lots.

        Lots are consumed nearest-expiry first, exactly like a FEFO reservation,
        and only lots still holding availability are touched. Returns the eaches
        actually taken (which is less than ``quantity_each`` when the lots no
        longer cover the DC's available balance).
        """
        remaining = quantity_each
        taken = 0
        for lot in sorted(
            (lot for lot in self._lots.lots_at(dc_id, sku_id) if lot.available_each > 0),
            key=lambda lot: (lot.expiry_date, lot.lot_id),
        ):
            if remaining <= 0:
                break
            used = min(remaining, lot.available_each)
            self._lots.save(replace(lot, available_each=lot.available_each - used))
            remaining -= used
            taken += used
        return taken

    def shorten_allocations(self, po_id: str, quantity_each: int) -> int:
        """Release up to ``quantity_each`` of ``po_id``'s lot reserve, latest lot first.

        Allocations are drawn nearest-expiry first, so shortening takes from the
        tail of the allocation list and drops allocations that reach zero. Returns
        the eaches released from the underlying lots.
        """
        allocations = list(self._lots.allocations_for(po_id))
        remaining = quantity_each
        released_total = 0
        for index in range(len(allocations) - 1, -1, -1):
            if remaining <= 0:
                break
            allocation = allocations[index]
            shorted = min(allocation.quantity_each, remaining)
            if shorted <= 0:
                continue
            lot = self._lots.require(allocation.lot_id)
            released = min(shorted, lot.reserved_each)
            self._lots.save(replace(lot, reserved_each=lot.reserved_each - released))
            allocations[index] = replace(
                allocation, quantity_each=allocation.quantity_each - shorted
            )
            remaining -= shorted
            released_total += released
        self._lots.save_allocations(
            po_id, tuple(item for item in allocations if item.quantity_each > 0)
        )
        return released_total

    def quarantine_expired(
        self, dc_id: str, sku_id: str, as_of_date: str
    ) -> QuarantineReport:
        """Write off every expired lot's remaining availability to ``LOSS:EXPIRED``."""
        self._registry.require_dc(dc_id)
        self._registry.require_sku(sku_id)
        expired = sorted(
            (
                lot
                for lot in self._lots.lots_at(dc_id, sku_id)
                if lot.available_each > 0 and is_expired(lot.expiry_date, as_of_date)
            ),
            key=lambda lot: lot.lot_id,
        )
        movements = tuple(
            Movement(
                movement_id=lot_quarantine_movement_id(lot.lot_id),
                from_bucket=dc_available_bucket(dc_id),
                to_bucket=LOSS_EXPIRED,
                sku_id=sku_id,
                quantity_each=lot.available_each,
                cause_id=lot.lot_id,
            )
            for lot in expired
        )
        self._ledger.ensure_recordable(movements)
        quarantined: list[LotQuarantine] = []
        for lot, movement in zip(expired, movements):
            self._ledger.record(movement)
            self._lots.save(
                replace(
                    lot,
                    available_each=0,
                    expired_each=lot.expired_each + lot.available_each,
                )
            )
            quarantined.append(
                LotQuarantine(lot_id=lot.lot_id, quarantined_each=movement.quantity_each)
            )
        return QuarantineReport(
            dc_id=dc_id,
            sku_id=sku_id,
            as_of_date=as_of_date,
            quarantined_each=sum(item.quarantined_each for item in quarantined),
            lots=tuple(quarantined),
        )

    def _allocate(
        self, dc_id: str, sku_id: str, quantity_each: int, as_of_date: str
    ) -> tuple[LotAllocation, ...]:
        """Pick the earliest-expiring eligible lots until ``quantity_each`` is met.

        Only ``ACTIVE`` lots may be drawn from, so a recalled lot is never handed
        out again even if some of its eaches are still on hand.
        """
        eligible = self.eligible_lots(dc_id, sku_id, as_of_date)
        eligible_each = sum(lot.available_each for lot in eligible)
        if eligible_each < quantity_each:
            raise insufficient_stock(
                dc_available_bucket(dc_id), sku_id, eligible_each, quantity_each
            )
        allocations: list[LotAllocation] = []
        remaining = quantity_each
        for lot in eligible:
            if remaining == 0:
                break
            taken = min(remaining, lot.available_each)
            allocations.append(
                LotAllocation(
                    lot_id=lot.lot_id,
                    expiry_date=lot.expiry_date,
                    quantity_each=taken,
                )
            )
            remaining -= taken
        return tuple(allocations)

    def trace(self, lot_id: str) -> LotTrace:
        lot = self._lots.require(lot_id)
        return LotTrace(
            lot_id=lot.lot_id,
            dc_id=lot.dc_id,
            sku_id=lot.sku_id,
            expiry_date=lot.expiry_date,
            status=lot.status,
            available_each=lot.available_each,
            reserved_each=lot.reserved_each,
            in_transit_each=lot.in_transit_each,
            store_on_hand_each=lot.store_on_hand_each,
            quarantined_each=lot.quarantined_each,
            expired_each=lot.expired_each,
            store_breakdown=lot.store_breakdown(),
        )

    def recall(self, *, lot_id: str, reason: str) -> RecallOutcome:
        """Recall one lot: quarantine it, re-pick or backorder its FEFO POs.

        The lot becomes ``RECALLED`` and every one of its locations is drained into
        the DC quarantine bucket: DC availability, the reserve held by undispatched
        FEFO purchase orders (which are re-picked from other eligible lots, or
        released and backordered when nothing else can cover them) and the on-hand
        of every store holding it (each spawning a recall RMA). In-transit eaches
        are flagged but stay in transit until their store receipt. Nothing mutates
        until every ledger leg of the recall is recordable.
        """
        lot = self._lots.require(lot_id)
        if lot.is_recalled:
            raise invalid_state("Lot", lot_id, lot.status, (LOT_STATUS_ACTIVE,))
        work: dict[str, Lot] = {lot_id: replace(lot, status=LOT_STATUS_RECALLED)}
        movements: list[Movement] = []
        plans: list[_PoRecall] = []
        quarantined_available = self._plan_available(lot, work, movements)
        quarantined_reserved = self._plan_reserved(lot, work, movements, plans)
        quarantined_store, rmas = self._plan_stores(lot, work, movements)
        work[lot_id] = replace(
            work[lot_id], in_transit_flagged_each=lot.in_transit_each
        )
        self._ledger.ensure_recordable(movements)
        for movement in movements:
            self._ledger.record(movement)
        for updated in work.values():
            self._lots.save(updated)
        for plan in plans:
            self._apply_po_plan(plan)
        for store_id, held_each in lot.store_breakdown():
            self._record_store_rma(lot, store_id, held_each, reason)
        outcome = RecallOutcome(
            lot_id=lot_id,
            quarantined_available_each=quarantined_available,
            quarantined_reserved_each=quarantined_reserved,
            quarantined_store_each=quarantined_store,
            in_transit_flagged_each=lot.in_transit_each,
            repicked_pos=tuple(
                plan.order.po_id for plan in plans if not plan.backordered
            ),
            backordered_pos=tuple(
                plan.order.po_id for plan in plans if plan.backordered
            ),
            recall_rmas=tuple(rmas),
        )
        self._log_recall(lot, outcome)
        return outcome

    def _plan_available(
        self, lot: Lot, work: dict[str, Lot], movements: list[Movement]
    ) -> int:
        """Plan quarantining the recalled lot's own DC availability."""
        available = lot.available_each
        if available <= 0:
            return 0
        movements.append(
            Movement(
                movement_id=lot_recall_available_movement_id(lot.lot_id),
                from_bucket=dc_available_bucket(lot.dc_id),
                to_bucket=dc_quarantine_bucket(lot.dc_id),
                sku_id=lot.sku_id,
                quantity_each=available,
                cause_id=lot.lot_id,
            )
        )
        work[lot.lot_id] = replace(
            work[lot.lot_id],
            available_each=0,
            quarantined_each=work[lot.lot_id].quarantined_each + available,
        )
        return available

    def _plan_reserved(
        self,
        lot: Lot,
        work: dict[str, Lot],
        movements: list[Movement],
        plans: list[_PoRecall],
    ) -> int:
        """Plan quarantining the lot's PO reserve and re-picking those POs.

        The pool of other eligible lots is shared across the re-picked POs in
        order, so a PO whose re-pick exhausts the pool leaves the ones behind it
        backordered; stock a backordered PO releases rejoins the pool. Returns the
        eaches moved out of DC reserve into quarantine.
        """
        pool = {
            candidate.lot_id: candidate.available_each
            for candidate in self.eligible_lots(
                lot.dc_id, lot.sku_id, self._clock.now()
            )
            if candidate.lot_id != lot.lot_id
        }
        quarantined = 0
        for order, allocations, held_each in self._orders_holding(lot.lot_id):
            movements.append(
                Movement(
                    movement_id=lot_recall_reserved_movement_id(
                        lot.lot_id, order.po_id
                    ),
                    from_bucket=dc_reserved_bucket(lot.dc_id),
                    to_bucket=dc_quarantine_bucket(lot.dc_id),
                    sku_id=lot.sku_id,
                    quantity_each=held_each,
                    cause_id=lot.lot_id,
                )
            )
            work[lot.lot_id] = replace(
                work[lot.lot_id],
                reserved_each=work[lot.lot_id].reserved_each - held_each,
                quarantined_each=work[lot.lot_id].quarantined_each + held_each,
            )
            quarantined += held_each
            others = tuple(item for item in allocations if item.lot_id != lot.lot_id)
            picks = self._take_from_pool(pool, held_each)
            if picks is None:
                plans.append(
                    self._plan_backorder(order, lot, others, work, movements, pool)
                )
                continue
            for pick in picks:
                self._plan_repick(order, lot, pick, work, movements)
            plans.append(_PoRecall(order, others + picks, backordered=False))
        return quarantined

    def _plan_repick(
        self,
        order: PurchaseOrder,
        lot: Lot,
        pick: LotAllocation,
        work: dict[str, Lot],
        movements: list[Movement],
    ) -> None:
        """Plan re-reserving one re-picked chunk of ``order`` from another lot."""
        movements.append(
            Movement(
                movement_id=self._ledger.unique_movement_id(
                    lot_repick_movement_id(order.po_id, pick.lot_id)
                ),
                from_bucket=dc_available_bucket(lot.dc_id),
                to_bucket=dc_reserved_bucket(lot.dc_id),
                sku_id=lot.sku_id,
                quantity_each=pick.quantity_each,
                cause_id=order.po_id,
            )
        )
        source = work.get(pick.lot_id) or self._lots.require(pick.lot_id)
        work[pick.lot_id] = replace(
            source,
            available_each=source.available_each - pick.quantity_each,
            reserved_each=source.reserved_each + pick.quantity_each,
        )

    def _plan_backorder(
        self,
        order: PurchaseOrder,
        lot: Lot,
        others: tuple[LotAllocation, ...],
        work: dict[str, Lot],
        movements: list[Movement],
        pool: dict[str, int],
    ) -> _PoRecall:
        """Plan releasing a PO's remaining lot reserve and backordering it.

        The released eaches return to availability and rejoin the re-pick pool, so
        a later recalled PO can draw on them.
        """
        for allocation in others:
            movements.append(
                Movement(
                    movement_id=self._ledger.unique_movement_id(
                        lot_release_movement_id(order.po_id, allocation.lot_id)
                    ),
                    from_bucket=dc_reserved_bucket(lot.dc_id),
                    to_bucket=dc_available_bucket(lot.dc_id),
                    sku_id=lot.sku_id,
                    quantity_each=allocation.quantity_each,
                    cause_id=order.po_id,
                )
            )
            source = work.get(allocation.lot_id) or self._lots.require(
                allocation.lot_id
            )
            released = replace(
                source,
                available_each=source.available_each + allocation.quantity_each,
                reserved_each=source.reserved_each - allocation.quantity_each,
            )
            work[allocation.lot_id] = released
            if is_usable(released, self._clock.now()):
                pool[allocation.lot_id] = (
                    pool.get(allocation.lot_id, 0) + allocation.quantity_each
                )
        return _PoRecall(order, (), backordered=True)

    def _apply_po_plan(self, plan: _PoRecall) -> None:
        """Persist one planned PO outcome: new allocations, or backorder + refund."""
        self._lots.save_allocations(plan.order.po_id, plan.allocations)
        if not plan.backordered:
            return
        refund_order_credit(self._credit, plan.order)
        self._po_book.save(
            replace(
                plan.order,
                status=STATUS_BACKORDERED,
                total_cost=0,
                original_total_cost=0,
                supplier_costs=(),
            )
        )

    def _orders_holding(
        self, lot_id: str
    ) -> tuple[tuple[PurchaseOrder, tuple[LotAllocation, ...], int], ...]:
        """Return the ``RESERVED`` FEFO orders drawing on ``lot_id``, by PO id.

        Each row pairs the order with its full allocation list and the eaches it
        holds from ``lot_id``.
        """
        holdings: list[tuple[PurchaseOrder, tuple[LotAllocation, ...], int]] = []
        for order in sorted(self._po_book.orders(), key=lambda item: item.po_id):
            if order.status != STATUS_RESERVED:
                continue
            allocations = self._lots.allocations_for(order.po_id)
            held = sum(
                allocation.quantity_each
                for allocation in allocations
                if allocation.lot_id == lot_id
            )
            if held > 0:
                holdings.append((order, allocations, held))
        return tuple(holdings)

    def _take_from_pool(
        self, pool: dict[str, int], need: int
    ) -> tuple[LotAllocation, ...] | None:
        """Draw ``need`` eaches from ``pool`` nearest-expiry first, or ``None``.

        The pool is a mutable ``lot_id -> available_each`` map: a successful draw
        consumes from it, an impossible one leaves it untouched.
        """
        if sum(pool.values()) < need:
            return None
        picks: list[LotAllocation] = []
        remaining = need
        ordered = sorted(
            pool, key=lambda item: (self._lots.require(item).expiry_date, item)
        )
        for lot_id in ordered:
            if remaining <= 0:
                break
            taken = min(remaining, pool[lot_id])
            if taken <= 0:
                continue
            picks.append(
                LotAllocation(
                    lot_id=lot_id,
                    expiry_date=self._lots.require(lot_id).expiry_date,
                    quantity_each=taken,
                )
            )
            pool[lot_id] -= taken
            remaining -= taken
        return tuple(picks)

    def _record_store_rma(
        self, lot: Lot, store_id: str, held_each: int, reason: str
    ) -> str:
        """Store the recall RMA auto-created for one store holding the lot."""
        rma_id = recall_rma_id(lot.lot_id, store_id)
        self._recall_rmas.save(
            rma_id,
            Rma(
                rma_id=rma_id,
                store_id=store_id,
                dc_id=lot.dc_id,
                sku_id=lot.sku_id,
                quantity_each=held_each,
                total_credit=0,
                reason=reason,
                status=STATUS_IN_QUARANTINE,
            ),
        )
        return rma_id

    def _log_recall(self, lot: Lot, outcome: RecallOutcome) -> None:
        """Append the ``LOT_RECALLED`` event of one recalled lot."""
        self._outbox.append(
            EventDraft(
                event_type=EVENT_LOT_RECALLED,
                entity_id=lot.lot_id,
                store_id=None,
                dc_id=lot.dc_id,
                sku_id=lot.sku_id,
                quantity_each=outcome.quarantined_each,
                amount=0,
            )
        )

    def _plan_stores(
        self, lot: Lot, work: dict[str, Lot], movements: list[Movement]
    ) -> tuple[int, list[str]]:
        """Plan quarantining every store's on-hand of the recalled lot."""
        quarantined = 0
        rmas: list[str] = []
        for store_id, held_each in lot.store_breakdown():
            movements.append(
                Movement(
                    movement_id=lot_recall_store_movement_id(lot.lot_id, store_id),
                    from_bucket=store_on_hand_bucket(store_id),
                    to_bucket=dc_quarantine_bucket(lot.dc_id),
                    sku_id=lot.sku_id,
                    quantity_each=held_each,
                    cause_id=lot.lot_id,
                )
            )
            emptied = work[lot.lot_id].with_store_delta(store_id, -held_each)
            work[lot.lot_id] = replace(
                emptied, quarantined_each=emptied.quarantined_each + held_each
            )
            quarantined += held_each
            rmas.append(recall_rma_id(lot.lot_id, store_id))
        return quarantined, rmas

    def _commit_reservation(
        self,
        allocations: tuple[LotAllocation, ...],
        movements: tuple[Movement, ...],
    ) -> None:
        """Apply the ledger legs and shift each consumed lot into reserve."""
        for allocation, movement in zip(allocations, movements):
            self._ledger.record(movement)
            lot = self._lots.require(allocation.lot_id)
            self._lots.save(
                replace(
                    lot,
                    available_each=lot.available_each - allocation.quantity_each,
                    reserved_each=lot.reserved_each + allocation.quantity_each,
                )
            )

    def _ensure_unfrozen(self, dc_id: str, sku_id: str) -> None:
        """Reject touching a location frozen after a reconciliation drift."""
        self._freezes.ensure_unfrozen(dc_id, sku_id)
