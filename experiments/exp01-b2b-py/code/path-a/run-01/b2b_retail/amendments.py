"""Decrease-only amendment of reserved purchase orders."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .credit import CreditBook
from .errors import invalid_state, invalid_value, lot_allocated, missing_po_line
from .ledger import StockLedger
from .lots import LotService
from .master_data import MasterData
from .order_costing import bucket_decreases, cost_lines
from .order_rules import OrderRulesService
from .outbox import EVENT_PO_AMENDED, Outbox, order_draft
from .po_lines import (
    PoLine,
    parse_lines,
    per_sku_totals,
    reshape_lines,
    total_each,
)
from .po_records import STATUS_RESERVED, PurchaseOrder, PurchaseOrderBook
from .reservations import release_lines, release_source_bucket
from .vendor_packs import VendorPackService

#: Movement-id label of the legs returning amended-off stock to DC availability.
AMEND_MOVEMENT_LABEL = "AMEND"


@dataclass(frozen=True)
class AmendmentOutcome:
    """The amended order's released stock, credit refund and new shape."""

    po_id: str
    total_cost: int
    released_each: int
    refunded_credit: int
    lines: tuple[PoLine, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "status": STATUS_RESERVED,
            "released_each": self.released_each,
            "refunded_credit": self.refunded_credit,
            "total_cost": self.total_cost,
            "lines": [
                {"sku_id": sku_id, "quantity_each": quantity_each}
                for sku_id, quantity_each in per_sku_totals(self.lines)
            ],
        }


class PoAmendmentService:
    """Shrinks a reserved, non-FEFO leaf PO, releasing the difference.

    The requested lines are validated and compared with the stored ones before
    anything mutates: an amendment may only reduce quantities, must keep every
    remaining SKU on its order multiple and must keep at least one SKU alive.
    """

    def __init__(
        self,
        registry: MasterData,
        packs: VendorPackService,
        ledger: StockLedger,
        credit: CreditBook,
        book: PurchaseOrderBook,
        rules: OrderRulesService,
        lots: LotService,
        outbox: Outbox,
    ) -> None:
        self._registry = registry
        self._packs = packs
        self._ledger = ledger
        self._credit = credit
        self._book = book
        self._rules = rules
        self._lots = lots
        self._outbox = outbox

    def amend(self, po_id: str, raw_lines: Any) -> AmendmentOutcome:
        """Amend ``po_id`` down to ``raw_lines``, releasing stock and credit."""
        order = self._book.require(po_id)
        source = self._amendable_source(order)
        requested = self._requested_quantities(
            order, parse_lines(self._registry, self._packs, raw_lines)
        )
        new_lines, decreases = reshape_lines(order.lines, requested)
        self._ensure_reduction(order, new_lines)
        costing = cost_lines(new_lines, order.currency, order.fx_rate_ppm)
        refunds = bucket_decreases(order.supplier_costs, costing.supplier_costs)
        self._ledger.record_batch(
            release_lines(
                self._ledger,
                label=AMEND_MOVEMENT_LABEL,
                po_id=order.po_id,
                dc_id=order.dc_id,
                source_bucket=source,
                lines=decreases,
            )
        )
        released_each = total_each(decreases)
        refunded_credit = self._credit.refund_all(order.store_id, refunds)
        amended = self._book.save(
            replace(
                order,
                lines=new_lines,
                total_cost=costing.base_total_cost,
                original_total_cost=costing.original_total_cost,
                supplier_costs=costing.supplier_costs,
            )
        )
        self._outbox.append(
            order_draft(
                EVENT_PO_AMENDED,
                amended,
                quantity_each=released_each,
                amount=refunded_credit,
            )
        )
        return AmendmentOutcome(
            po_id=order.po_id,
            total_cost=costing.base_total_cost,
            released_each=released_each,
            refunded_credit=refunded_credit,
            lines=new_lines,
        )

    def _amendable_source(self, order: PurchaseOrder) -> str:
        """Return the release source bucket, rejecting any non-amendable order.

        Only a ``RESERVED``, non-FEFO leaf order may be amended: split roots,
        lot-allocated reservations and every other status are rejected.
        """
        source = release_source_bucket(order)
        if source is None or order.children or order.status != STATUS_RESERVED:
            raise invalid_state(
                "Purchase order", order.po_id, order.status, (STATUS_RESERVED,)
            )
        if self._lots.is_lot_allocated(order.po_id):
            raise lot_allocated(order.po_id)
        return source

    def _requested_quantities(
        self, order: PurchaseOrder, amended: tuple[PoLine, ...]
    ) -> dict[str, int]:
        """Map every stored SKU to its amended quantity, defaulting absentees to zero."""
        stored = dict(per_sku_totals(order.lines))
        requested = {sku_id: 0 for sku_id in stored}
        for line in amended:
            if line.sku_id not in stored:
                raise missing_po_line(order.po_id, line.sku_id)
            if line.quantity_each > stored[line.sku_id]:
                raise invalid_value(
                    "lines",
                    f"may only decrease SKU '{line.sku_id}': {line.quantity_each} "
                    f"requested, {stored[line.sku_id]} ordered.",
                )
            requested[line.sku_id] = line.quantity_each
        return requested

    def _ensure_reduction(
        self, order: PurchaseOrder, new_lines: tuple[PoLine, ...]
    ) -> None:
        """Reject an amendment that empties the order or reduces nothing."""
        if not new_lines:
            raise invalid_value(
                "lines", "must leave at least one SKU with quantity_each > 0."
            )
        for sku_id, quantity_each in per_sku_totals(new_lines):
            self._rules.ensure_multiple(sku_id, quantity_each)
        if total_each(new_lines) == total_each(order.lines):
            raise invalid_value("lines", "must reduce at least one SKU quantity.")
