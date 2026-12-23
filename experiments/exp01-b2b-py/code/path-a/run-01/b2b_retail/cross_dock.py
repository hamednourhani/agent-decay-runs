"""Direct dock-to-staging cross-docking of inbound supplier deliveries.

Cross-docked eaches never touch ``DC:<dc_id>:AVAILABLE``: the goods-received note
lands in ``DC:<dc_id>:INBOUND_DOCK`` and the very same quantity is staged straight
into ``DC:<dc_id>:OUTBOUND_STAGING`` to fulfil a ``BACKORDERED`` store PO.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .credit import CreditBook
from .errors import (
    cross_dock_exceeds_target_line,
    invalid_state,
    invalid_value,
    missing_po_line,
    over_receipt,
)
from .ledger import (
    EXTERNAL_VENDOR,
    Movement,
    StockLedger,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
)
from .master_data import MasterData
from .order_costing import OrderCosting, cost_lines, zero_costing
from .outbox import EVENT_PO_STAGED, EventDraft, Outbox
from .po_lines import PoLine, sku_unit_price
from .po_records import (
    STATUS_BACKORDERED,
    STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
)
from .reconciliation import FreezeBook
from .supplier_orders import (
    RECEIVABLE_STATUSES,
    GoodsReceiptBook,
    SupplierPo,
    SupplierPoBook,
    receipt_status,
)
from .uom import convert_to_each
from .vendor_packs import VendorPackService

#: Suffix marking the staged child POs spawned by a partial cross-dock.
STAGED_CHILD_MARKER = "-CD-"


def cross_dock_movement_id(grn_id: str, leg: str) -> str:
    """Return the ledger movement id of one cross-dock leg of a GRN."""
    return f"CROSS_DOCK:{grn_id}:{leg}"


def cross_dock_movements(
    dc_id: str, sku_id: str, grn_id: str, quantity_each: int
) -> tuple[Movement, ...]:
    """Build the dock-receipt leg and the staging leg of one cross-dock GRN."""
    dock = dc_inbound_dock_bucket(dc_id)
    return (
        Movement(
            movement_id=cross_dock_movement_id(grn_id, "DOCK"),
            from_bucket=EXTERNAL_VENDOR,
            to_bucket=dock,
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=grn_id,
        ),
        Movement(
            movement_id=cross_dock_movement_id(grn_id, "STAGE"),
            from_bucket=dock,
            to_bucket=dc_outbound_staging_bucket(dc_id),
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=grn_id,
        ),
    )


@dataclass(frozen=True)
class CrossDockReceipt:
    """One booked cross-dock GRN and the staging outcome for its target PO."""

    grn_id: str
    spo_id: str
    dc_id: str
    sku_id: str
    target_po_id: str
    staged_po_id: str
    staged_each: int
    remaining_backorder_each: int
    spo_status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "grn_id": self.grn_id,
            "spo_id": self.spo_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "target_po_id": self.target_po_id,
            "staged_po_id": self.staged_po_id,
            "staged_each": self.staged_each,
            "remaining_backorder_each": self.remaining_backorder_each,
            "spo_status": self.spo_status,
        }


@dataclass(frozen=True)
class _StagePlan:
    """The purchase order effect of one cross-dock, before anything is stored."""

    staged_po_id: str
    remaining_each: int
    child: PurchaseOrder | None
    updated_target: PurchaseOrder


class CrossDockService:
    """Books cross-dock GRNs, staging them for backordered store purchase orders.

    GRN ids share the ``GoodsReceiptBook`` with dock receiving, so a GRN already
    booked by ``receive_supplier_goods`` also blocks a cross-dock (and vice versa).
    """

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        po_book: PurchaseOrderBook,
        freezes: FreezeBook,
        supplier_pos: SupplierPoBook,
        receipts: GoodsReceiptBook,
        packs: VendorPackService,
        outbox: Outbox,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._credit = credit
        self._po_book = po_book
        self._freezes = freezes
        self._supplier_pos = supplier_pos
        self._receipts = receipts
        self._packs = packs
        self._outbox = outbox

    def receive(
        self,
        *,
        grn_id: str,
        spo_id: str,
        quantity: int,
        unit: str,
        target_po_id: str,
    ) -> CrossDockReceipt:
        """Validate every rule, then stage an inbound delivery for ``target_po_id``.

        Nothing is mutated until every rule has passed: the cross-dock either
        books both ledger legs, the credit charge, the supplier-PO receipt and the
        staging of the target purchase order together, or not at all.
        """
        self._receipts.ensure_absent(grn_id)
        spo = self._supplier_pos.require(spo_id)
        if spo.status not in RECEIVABLE_STATUSES:
            raise invalid_state(
                "Supplier purchase order", spo_id, spo.status, RECEIVABLE_STATUSES
            )
        target = self._po_book.require(target_po_id)
        if target.status != STATUS_BACKORDERED:
            raise invalid_state(
                "Purchase order", target_po_id, target.status, (STATUS_BACKORDERED,)
            )
        line_index, line = self._target_line(target, spo)
        self._freezes.ensure_unfrozen(spo.dc_id, spo.sku_id)
        quantity_each = self._to_each(spo, quantity, unit)
        total_received = spo.received_each + quantity_each
        if total_received > spo.ordered_each:
            raise over_receipt(
                spo_id, spo.ordered_each, spo.received_each, quantity_each
            )
        if quantity_each > line.quantity_each:
            raise cross_dock_exceeds_target_line(
                target_po_id, spo.sku_id, line.quantity_each, quantity_each
            )
        store = self._registry.require_store(target.store_id)
        staging = self._stage_costing(
            target, line, spo.supplier_id, quantity_each
        )
        cost = staging.base_total_cost
        costs = staging.supplier_costs
        self._credit.ensure_within_limits(store, costs)
        plan = self._plan_stage(
            target, spo, line_index, line, quantity_each, staging
        )
        self._ledger.record_batch(
            cross_dock_movements(spo.dc_id, spo.sku_id, grn_id, quantity_each)
        )
        spo_status = receipt_status(total_received, spo.ordered_each)
        self._supplier_pos.save(
            spo_id,
            replace(spo, received_each=total_received, status=spo_status),
        )
        self._credit.charge_all(target.store_id, costs)
        self._apply_stage(plan)
        staged_po_id, remaining = plan.staged_po_id, plan.remaining_each
        self._outbox.append(
            EventDraft(
                event_type=EVENT_PO_STAGED,
                entity_id=staged_po_id,
                store_id=target.store_id,
                dc_id=spo.dc_id,
                sku_id=spo.sku_id,
                quantity_each=quantity_each,
                amount=cost,
            )
        )
        receipt = CrossDockReceipt(
            grn_id=grn_id,
            spo_id=spo_id,
            dc_id=spo.dc_id,
            sku_id=spo.sku_id,
            target_po_id=target_po_id,
            staged_po_id=staged_po_id,
            staged_each=quantity_each,
            remaining_backorder_each=remaining,
            spo_status=spo_status,
        )
        self._receipts.add(grn_id, receipt)
        return receipt

    def _to_each(self, spo: SupplierPo, quantity: int, unit: str) -> int:
        """Convert the requested quantity using the supplier PO's pack."""
        sku = self._registry.require_sku(spo.sku_id)
        pack = self._packs.pack_for(sku, spo.supplier_id)
        return convert_to_each(sku, quantity, unit, pack).quantity_each

    def _target_line(
        self, target: PurchaseOrder, spo: SupplierPo
    ) -> tuple[int, PoLine]:
        """Return the single target line matching the supplier PO's location."""
        if target.dc_id != spo.dc_id:
            raise invalid_value(
                "target_po_id",
                f"must reference DC '{spo.dc_id}', not '{target.dc_id}'.",
            )
        matches = [
            (index, line)
            for index, line in enumerate(target.lines)
            if line.sku_id == spo.sku_id
        ]
        if not matches:
            raise missing_po_line(target.po_id, spo.sku_id)
        if len(matches) > 1:
            raise invalid_value(
                "target_po_id",
                f"must have exactly one line for SKU '{spo.sku_id}'.",
            )
        return matches[0]

    def _stage_costing(
        self,
        target: PurchaseOrder,
        line: PoLine,
        supplier_id: str,
        quantity_each: int,
    ) -> OrderCosting:
        """Cost the staged eaches in the target order's currency at its locked rate."""
        return cost_lines(
            (
                PoLine(
                    sku_id=line.sku_id,
                    quantity_each=quantity_each,
                    supplier_id=supplier_id,
                    unit_price=line.unit_price,
                ),
            ),
            target.currency,
            target.fx_rate_ppm,
        )

    def _plan_stage(
        self,
        target: PurchaseOrder,
        spo: SupplierPo,
        line_index: int,
        line: PoLine,
        quantity_each: int,
        staging: OrderCosting,
    ) -> _StagePlan:
        """Resolve what staging the cross-docked eaches does to the target PO.

        A full cross-dock turns the target PO itself into the staged order; a
        partial one spawns a staged child while the target stays backordered for
        the rest of that line. ``staging`` carries the base-currency credit buckets
        the cross-dock charged, remembered by whichever order becomes the staged
        one so that a later cancellation refunds exactly them. Nothing is stored
        here, so every failure surfaces before the caller mutates any state.
        """
        if quantity_each == line.quantity_each:
            return _StagePlan(
                staged_po_id=target.po_id,
                remaining_each=0,
                child=None,
                updated_target=replace(
                    target,
                    status=STATUS_STAGED,
                    supplier_costs=staging.supplier_costs,
                ),
            )
        child_id = self._next_staged_child_id(target.po_id)
        remaining = line.quantity_each - quantity_each
        lines = tuple(
            replace(existing, quantity_each=remaining)
            if index == line_index
            else existing
            for index, existing in enumerate(target.lines)
        )
        rest = (
            cost_lines(lines, target.currency, target.fx_rate_ppm)
            if remaining > 0
            else zero_costing(target.currency, target.fx_rate_ppm)
        )
        return _StagePlan(
            staged_po_id=child_id,
            remaining_each=remaining,
            child=self._staged_child(target, spo, child_id, quantity_each, staging),
            updated_target=replace(
                target,
                lines=lines,
                total_cost=rest.base_total_cost,
                original_total_cost=rest.original_total_cost,
            ),
        )

    def _apply_stage(self, plan: _StagePlan) -> None:
        """Persist a validated staging plan: optional staged child plus the target."""
        if plan.child is not None:
            self._po_book.add(plan.child)
        self._po_book.save(plan.updated_target)

    def _staged_child(
        self,
        target: PurchaseOrder,
        spo: SupplierPo,
        child_id: str,
        quantity_each: int,
        staging: OrderCosting,
    ) -> PurchaseOrder:
        """Build the staged child PO holding one partial cross-dock."""
        return PurchaseOrder(
            po_id=child_id,
            store_id=target.store_id,
            dc_id=spo.dc_id,
            status=STATUS_STAGED,
            total_cost=staging.base_total_cost,
            lines=(
                PoLine(
                    sku_id=spo.sku_id,
                    quantity_each=quantity_each,
                    supplier_id=spo.supplier_id,
                    unit_price=self._line_price(target, spo.sku_id),
                ),
            ),
            currency=target.currency,
            original_total_cost=staging.original_total_cost,
            fx_rate_ppm=target.fx_rate_ppm,
            supplier_costs=staging.supplier_costs,
        )

    @staticmethod
    def _line_price(target: PurchaseOrder, sku_id: str) -> int:
        """Return the target's unit price for ``sku_id`` (``0`` when absent)."""
        price = sku_unit_price(target.lines, sku_id)
        return 0 if price is None else price

    def _next_staged_child_id(self, target_po_id: str) -> str:
        """Return the next free ``<target>-CD-<n>`` staged child id."""
        prefix = f"{target_po_id}{STAGED_CHILD_MARKER}"
        used = [
            int(other.po_id[len(prefix) :])
            for other in self._po_book.orders()
            if other.po_id.startswith(prefix)
            and other.po_id[len(prefix) :].isdigit()
        ]
        return f"{prefix}{max(used, default=0) + 1}"
