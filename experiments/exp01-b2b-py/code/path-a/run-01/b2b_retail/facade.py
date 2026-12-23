"""Single entry point: request validation, dispatch and error-envelope translation."""

from __future__ import annotations

from typing import Any, Callable

from .affinity import AffinityBook, AffinityService
from .allocation_policy import AllocationPolicyBook, AllocationPolicyService
from .amendments import PoAmendmentService
from .atp import AtpService
from .audit import AuditService
from .batch import BatchService
from .bins import BinBook, BinLedger, BinService
from .cancellations import CancellationService
from .checkpoint import CheckpointService, CheckpointStore
from .clock import BusinessClock
from .clock_ops import ClockService
from .credit import CreditBook
from .cross_dock import CrossDockService
from .cycle_counts import CycleCountBook, CycleCountService
from .discrepancies import DiscrepancyReceiptBook, DiscrepancyReceiptService
from .errors import DomainError, VALIDATION
from .fair_share import FairShareBook, FairShareService
from .fx import FxBook, FxService
from .idempotency import IdempotencyIndex
from .inventory_summary import InventorySummaryService
from .ledger import StockLedger
from .lifecycle import SkuLifecycleBook, SkuLifecycleService
from .lots import LotBook, LotService
from .master_data import MasterData
from .operations import Handler, build_handlers
from .order_rules import OrderRulesBook, OrderRulesService
from .outbox import Outbox, OutboxService
from .permissions import ActorPolicy, uncovered_ops
from .po_records import PurchaseOrderBook
from .price_lists import PriceListBook, PriceListService
from .purchase_orders import PoService
from .queries import QueryService
from .receipts import StoreReceiptEvent, StoreReceiptService
from .reconciliation import FreezeBook, ReconciliationService
from .records import RecordBook
from .region_transfers import RegionTransferBook, RegionTransferService
from .regions import RegionSummaryService
from .replenishment import (
    ReplenishmentPolicyBook,
    ReplenishmentService,
    SupplierLeadTimeBook,
    SupplierSelector,
    SupplyPosition,
)
from .rma import RmaBook, RmaService
from .substitutions import SubstitutionPlanner
from .supplier_orders import (
    GoodsReceiptBook,
    SupplierPoBook,
    SupplierReceivingService,
)
from .state_digest import StateDigestService
from .system_stats import SystemStatsService
from .transfers import DcTransferBook, DcTransferService
from .validation import optional_iso_date
from .vendor_packs import VendorPackBook, VendorPackService
from .vmi import ConsumptionBook, VmiConfigBook, VmiService
from .wms import DispatchEvent, WmsDispatchService


def ok(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


#: Signature of a function executing one inner request (used by ``submit_batch``).
_Dispatch = Callable[[dict[str, Any]], dict[str, Any]]


def err(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


class SystemFacade:
    """Dispatches requests to registered handlers; never raises.

    One request is one attribution scope: every ledger movement the handler
    appends is stamped with the request's ``op`` (and its optional business date),
    so audit metadata can never disagree with the call that caused it.
    """

    def __init__(
        self,
        handlers: dict[str, Handler],
        policy: ActorPolicy,
        ledger: StockLedger,
    ) -> None:
        self._handlers = dict(handlers)
        self._policy = policy
        self._ledger = ledger

    def handle(self, request: Any) -> dict[str, Any]:
        if not isinstance(request, dict):
            return err(VALIDATION, "Request must be a dict.")
        op = request.get("op")
        if not isinstance(op, str):
            return err(VALIDATION, "'op' must be a string.")
        handler = self._handlers.get(op)
        if handler is None:
            return err(VALIDATION, f"Unknown op: {op}")
        try:
            self._policy.authorize(op, request)
            occurred_at = optional_iso_date(
                request.get("occurred_at"), "occurred_at"
            )
            with self._ledger.attribution(op, occurred_at):
                return ok(handler(request))
        except DomainError as exc:
            return err(exc.code, exc.message)
        except Exception as exc:  # defensive boundary: handle() must never raise
            return err("INTERNAL_ERROR", str(exc))


def _self_dispatch(cell: list[SystemFacade]) -> _Dispatch:
    """Return a dispatch callable that resolves to the assembled facade.

    ``submit_batch`` runs its inner requests back through the public ``handle``
    boundary, and the facade is only complete once every handler (including the
    batch handler) is registered; the cell closes that construction cycle inside
    a single system instance without any module-level state.
    """

    def dispatch(request: dict[str, Any]) -> dict[str, Any]:
        if not cell:
            raise RuntimeError("Batch dispatch used before the system was assembled.")
        return cell[0].handle(request)

    return dispatch


def create_system() -> SystemFacade:
    """Build a fresh, isolated system instance with empty state books."""
    registry = MasterData()
    clock = BusinessClock()
    ledger = StockLedger(clock)
    credit = CreditBook()
    po_book = PurchaseOrderBook()
    freezes = FreezeBook()
    supplier_pos = SupplierPoBook()
    transfer_book = DcTransferBook()
    lot_book = LotBook()
    outbox = Outbox()
    prices = PriceListService(registry, PriceListBook())
    fx = FxService(clock, FxBook())
    packs = VendorPackService(registry, VendorPackBook())
    affinity = AffinityService(registry, AffinityBook())
    rules = OrderRulesService(registry, packs, OrderRulesBook())
    lifecycle = SkuLifecycleService(
        registry, SkuLifecycleBook(), ledger, freezes
    )
    substitutions = SubstitutionPlanner(registry, lifecycle, ledger, freezes, rules)
    po_service = PoService(
        registry,
        ledger,
        credit,
        po_book,
        freezes,
        affinity,
        packs,
        rules,
        clock,
        outbox,
        lifecycle,
        substitutions,
        prices,
        fx,
    )
    receipt_book = GoodsReceiptBook()
    receiving = SupplierReceivingService(
        registry, ledger, supplier_pos, receipt_book, packs, rules, outbox, lifecycle
    )
    cross_dock = CrossDockService(
        registry,
        ledger,
        credit,
        po_book,
        freezes,
        supplier_pos,
        receipt_book,
        packs,
        outbox,
    )
    rma_book = RmaBook()
    lot_service = LotService(
        registry,
        ledger,
        credit,
        po_book,
        freezes,
        lot_book,
        packs,
        rules,
        clock,
        outbox,
        lifecycle,
        rma_book,
        prices,
        fx,
    )
    dispatch = WmsDispatchService(
        ledger, po_book, IdempotencyIndex[DispatchEvent](), outbox, lot_service
    )
    receipts = StoreReceiptService(
        ledger, po_book, IdempotencyIndex[StoreReceiptEvent](), outbox, lot_service
    )
    discrepancies = DiscrepancyReceiptService(
        ledger, po_book, DiscrepancyReceiptBook(), outbox
    )
    rma = RmaService(registry, ledger, freezes, credit, rma_book, outbox)
    reconciliation = ReconciliationService(registry, ledger, freezes)
    transfers = DcTransferService(registry, ledger, freezes, transfer_book)
    region_transfer_book = RegionTransferBook()
    region_transfers = RegionTransferService(
        registry, ledger, freezes, region_transfer_book
    )
    region_summary = RegionSummaryService(registry, ledger, region_transfer_book)
    consumption = ConsumptionBook()
    policies = AllocationPolicyService(registry, AllocationPolicyBook())
    fair_share = FairShareService(
        registry, ledger, freezes, FairShareBook(), rules, clock, consumption
    )
    atp = AtpService(registry, ledger, supplier_pos, transfer_book, po_book, lot_book)
    cancellations = CancellationService(
        ledger, credit, po_book, lot_service, outbox
    )
    amendments = PoAmendmentService(
        registry, packs, ledger, credit, po_book, rules, lot_service, outbox
    )
    clock_service = ClockService(
        clock, ledger, credit, po_book, lot_service, fair_share, outbox
    )
    vmi = VmiService(
        registry,
        ledger,
        credit,
        po_book,
        freezes,
        packs,
        rules,
        clock,
        VmiConfigBook(),
        consumption,
        outbox,
        fx,
    )
    outbox_service = OutboxService(registry, outbox)
    lead_times = SupplierLeadTimeBook()
    replenishment = ReplenishmentService(
        registry=registry,
        policies=ReplenishmentPolicyBook(),
        lead_times=lead_times,
        positions=SupplyPosition(
            ledger, supplier_pos, transfer_book, region_transfer_book, po_book
        ),
        selector=SupplierSelector(packs, rules, prices, lead_times),
        receiving=receiving,
        supplier_pos=supplier_pos,
        lifecycle=lifecycle,
        freezes=freezes,
        clock=clock,
    )
    audit = AuditService(registry, ledger)
    cycle_counts = CycleCountService(
        registry, ledger, credit, CycleCountBook(), po_book, lot_service, outbox
    )
    facade_cell: list[SystemFacade] = []
    batches = BatchService(RecordBook("Batch"), _self_dispatch(facade_cell))
    bins = BinService(registry, ledger, BinBook(), BinLedger(), lot_book)
    ledger.add_withdrawal_listener(bins.on_available_deducted)
    queries = QueryService(po_book, ledger)
    inventory = InventorySummaryService(
        registry, ledger, lot_book, region_transfer_book
    )
    system_stats = SystemStatsService(registry, ledger, po_book, outbox)
    state_digest = StateDigestService(ledger, credit, po_book, outbox)
    collaborators: dict[str, object] = {
        "registry": registry,
        "ledger": ledger,
        "credit": credit,
        "po_service": po_service,
        "receiving": receiving,
        "dispatch": dispatch,
        "receipts": receipts,
        "discrepancies": discrepancies,
        "reconciliation": reconciliation,
        "affinity": affinity,
        "transfers": transfers,
        "region_transfers": region_transfers,
        "region_summary": region_summary,
        "replenishment": replenishment,
        "fair_share_service": fair_share,
        "lot_service": lot_service,
        "lifecycle": lifecycle,
        "atp": atp,
        "rma": rma,
        "packs": packs,
        "rules": rules,
        "cross_dock": cross_dock,
        "cancellations": cancellations,
        "amendments": amendments,
        "clock": clock,
        "clock_service": clock_service,
        "vmi": vmi,
        "outbox_service": outbox_service,
        "cycle_counts": cycle_counts,
        "audit": audit,
        "policies": policies,
        "fx": fx,
        "prices": prices,
        "bins": bins,
        "queries": queries,
        "inventory": inventory,
        "system_stats": system_stats,
        "state_digest": state_digest,
        "batches": batches,
    }
    checkpoints = CheckpointService(
        CheckpointStore(collaborators.values()), ledger, outbox
    )
    handlers = build_handlers(**collaborators, checkpoints=checkpoints)
    _ensure_full_coverage(frozenset(handlers))
    facade = SystemFacade(handlers, ActorPolicy(po_book, supplier_pos), ledger)
    facade_cell.append(facade)
    return facade


def _ensure_full_coverage(registered: frozenset[str]) -> None:
    """Fail fast when an operation is missing from the permission matrix."""
    missing = uncovered_ops(registered)
    if missing:
        raise RuntimeError(
            f"Operations missing from the permission matrix: {sorted(missing)}"
        )
