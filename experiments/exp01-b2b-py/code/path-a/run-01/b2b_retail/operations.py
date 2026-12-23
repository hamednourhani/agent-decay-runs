"""Operation handlers: request field extraction plus master-data/UOM rules."""

from __future__ import annotations

from typing import Any, Callable

from .affinity import AffinityService
from .allocation_policy import (
    ALLOCATION_POLICIES,
    POLICY_FEFO_STRICT,
    POLICY_SPLIT_ALLOWED,
    AllocationPolicyService,
)
from .amendments import PoAmendmentService
from .atp import AtpService
from .audit import AuditService
from .batch import SUBMIT_BATCH, BatchService
from .bins import BinService
from .cancellations import CancellationService
from .checkpoint import CheckpointService
from .clock import BusinessClock, resolve_as_of_date, resolve_expiry
from .clock_ops import ClockService
from .credit import CreditBook
from .cross_dock import CrossDockService
from .cycle_counts import CycleCountService
from .discrepancies import DiscrepancyReceiptService
from .errors import invalid_type, invalid_value
from .fair_share import (
    FAIR_SHARE_POLICIES,
    POLICY_TIER_WEIGHTED,
    FairShareService,
)
from .fx import FxService
from .inventory_summary import GROUP_BY_CHOICES, InventorySummaryService
from .ledger import (
    EXTERNAL_VENDOR,
    OUTBOUND_CONSUMED,
    Movement,
    StockLedger,
    dc_available_bucket,
)
from .lifecycle import SkuLifecycleService
from .lots import LotService
from .master_data import (
    ENTITY_TYPES,
    TIERS,
    DistributionCenter,
    MasterData,
    Sku,
    Store,
    Supplier,
)
from .order_rules import OrderRulesService
from .outbox import OutboxService
from .price_lists import PriceListService
from .purchase_orders import PoService
from .queries import QueryService, parse_limit, parse_sort_by
from .receipts import StoreReceiptService
from .reconciliation import ReconciliationService
from .region_transfers import RegionTransferService
from .regions import RegionSummaryService
from .replenishment import ReplenishmentService
from .rma import DISPOSITIONS, RmaService
from .state_digest import StateDigestService
from .supplier_orders import SupplierReceivingService
from .system_stats import SystemStatsService
from .transfers import DcTransferService
from .wms import WmsDispatchService
from .uom import UNITS as UNIT_CHOICES, convert_to_each
from .validation import (
    optional_int,
    optional_iso_date,
    optional_nonempty_str,
    require_bool,
    require_choice,
    require_currency,
    require_int,
    require_iso_date,
    require_nonempty_str,
)
from .vendor_packs import VendorPackService
from .vmi import VmiService

Handler = Callable[[dict[str, Any]], dict[str, Any]]


def register_supplier(registry: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    supplier = Supplier(
        supplier_id=require_nonempty_str(request.get("supplier_id"), "supplier_id"),
        name=require_nonempty_str(request.get("name"), "name"),
    )
    return registry.add_supplier(supplier).to_dict()


def register_dc(registry: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    dc = DistributionCenter(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        name=require_nonempty_str(request.get("name"), "name"),
        region=require_nonempty_str(request.get("region"), "region"),
    )
    return registry.add_dc(dc).to_dict()


def register_store(registry: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    store = Store(
        store_id=require_nonempty_str(request.get("store_id"), "store_id"),
        name=require_nonempty_str(request.get("name"), "name"),
        tier=require_choice(request.get("tier"), "tier", TIERS),
        credit_limit=require_int(request.get("credit_limit"), "credit_limit", minimum=0),
    )
    return registry.add_store(store).to_dict()


def register_sku(registry: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    supplier_id = registry.require_supplier(
        require_nonempty_str(request.get("supplier_id"), "supplier_id")
    ).supplier_id
    sku = Sku(
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        name=require_nonempty_str(request.get("name"), "name"),
        supplier_id=supplier_id,
        units_per_case=require_int(request.get("units_per_case"), "units_per_case", minimum=1),
        cases_per_pallet=require_int(
            request.get("cases_per_pallet"), "cases_per_pallet", minimum=1
        ),
    )
    return registry.add_sku(sku).to_dict()


def register_vendor_pack(
    packs: VendorPackService, request: dict[str, Any]
) -> dict[str, Any]:
    return packs.register(
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        supplier_id=require_nonempty_str(request.get("supplier_id"), "supplier_id"),
        units_per_case=require_int(
            request.get("units_per_case"), "units_per_case", minimum=1
        ),
        cases_per_pallet=require_int(
            request.get("cases_per_pallet"), "cases_per_pallet", minimum=1
        ),
    ).to_dict()


def convert_uom(
    registry: MasterData, packs: VendorPackService, request: dict[str, Any]
) -> dict[str, Any]:
    sku_id = require_nonempty_str(request.get("sku_id"), "sku_id")
    quantity = require_int(request.get("quantity"), "quantity", minimum=1)
    unit = require_choice(request.get("unit"), "unit", UNIT_CHOICES)
    supplier_id = optional_nonempty_str(request.get("supplier_id"), "supplier_id")
    sku = registry.require_sku(sku_id)
    pack = packs.pack_for(sku, supplier_id)
    return convert_to_each(sku, quantity, unit, pack).to_dict()


def get_entity(registry: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    entity_type = require_choice(request.get("entity_type"), "entity_type", ENTITY_TYPES)
    identifier = require_nonempty_str(request.get("id"), "id")
    return registry.get_entity(entity_type, identifier)


def set_supplier_credit(
    registry: MasterData, credit: CreditBook, request: dict[str, Any]
) -> dict[str, Any]:
    store = registry.require_store(
        require_nonempty_str(request.get("store_id"), "store_id")
    )
    supplier = registry.require_supplier(
        require_nonempty_str(request.get("supplier_id"), "supplier_id")
    )
    limit = credit.set_limit(
        store.store_id,
        supplier.supplier_id,
        require_int(request.get("credit_limit"), "credit_limit", minimum=0),
    )
    return {
        "store_id": store.store_id,
        "supplier_id": supplier.supplier_id,
        "credit_limit": limit,
    }


def get_supplier_credit(
    registry: MasterData, credit: CreditBook, request: dict[str, Any]
) -> dict[str, Any]:
    store = registry.require_store(
        require_nonempty_str(request.get("store_id"), "store_id")
    )
    supplier = registry.require_supplier(
        require_nonempty_str(request.get("supplier_id"), "supplier_id")
    )
    return credit.snapshot(store, supplier.supplier_id).to_dict()


def _parse_movement(
    registry: MasterData, request: dict[str, Any]
) -> tuple[str, str, str, int]:
    """Validate the shared field set of ``stock_in``/``stock_out`` requests.

    Returns ``(movement_id, dc_id, sku_id, quantity_each)``.
    """
    movement_id = require_nonempty_str(request.get("movement_id"), "movement_id")
    dc_id = require_nonempty_str(request.get("dc_id"), "dc_id")
    registry.require_dc(dc_id)
    sku_id = require_nonempty_str(request.get("sku_id"), "sku_id")
    quantity = require_int(request.get("quantity"), "quantity", minimum=1)
    unit = require_choice(request.get("unit"), "unit", UNIT_CHOICES)
    conversion = convert_to_each(registry.require_sku(sku_id), quantity, unit)
    return movement_id, dc_id, sku_id, conversion.quantity_each


def stock_in(
    registry: MasterData, ledger: StockLedger, request: dict[str, Any]
) -> dict[str, Any]:
    movement_id, dc_id, sku_id, quantity_each = _parse_movement(registry, request)
    return ledger.record(
        Movement(
            movement_id=movement_id,
            from_bucket=EXTERNAL_VENDOR,
            to_bucket=dc_available_bucket(dc_id),
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=movement_id,
        )
    ).to_dict()


def stock_out(
    registry: MasterData, ledger: StockLedger, request: dict[str, Any]
) -> dict[str, Any]:
    movement_id, dc_id, sku_id, quantity_each = _parse_movement(registry, request)
    return ledger.record(
        Movement(
            movement_id=movement_id,
            from_bucket=dc_available_bucket(dc_id),
            to_bucket=OUTBOUND_CONSUMED,
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=movement_id,
        )
    ).to_dict()


def get_balance(
    registry: MasterData, ledger: StockLedger, request: dict[str, Any]
) -> dict[str, Any]:
    bucket = require_nonempty_str(request.get("bucket"), "bucket")
    sku_id = require_nonempty_str(request.get("sku_id"), "sku_id")
    registry.require_sku(sku_id)
    return {
        "bucket": bucket,
        "sku_id": sku_id,
        "quantity_each": ledger.balance(bucket, sku_id),
    }


def export_ledger(ledger: StockLedger, request: dict[str, Any]) -> dict[str, Any]:
    return {"movements": ledger.movements()}


def get_movement_meta(audit: AuditService, request: dict[str, Any]) -> dict[str, Any]:
    return audit.movement_meta(
        require_nonempty_str(request.get("movement_id"), "movement_id")
    )


def get_balance_as_of(audit: AuditService, request: dict[str, Any]) -> dict[str, Any]:
    return audit.balance_as_of(
        bucket=require_nonempty_str(request.get("bucket"), "bucket"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        as_of_date=require_iso_date(request.get("as_of_date"), "as_of_date"),
    )


def trace_movement(audit: AuditService, request: dict[str, Any]) -> dict[str, Any]:
    return audit.trace(
        require_nonempty_str(request.get("movement_id"), "movement_id")
    )


def query_pos(queries: QueryService, request: dict[str, Any]) -> dict[str, Any]:
    """Page the purchase orders matching the optional filters."""
    return queries.pos(
        store_id=optional_nonempty_str(request.get("store_id"), "store_id"),
        dc_id=optional_nonempty_str(request.get("dc_id"), "dc_id"),
        status=optional_nonempty_str(request.get("status"), "status"),
        sort_by=parse_sort_by(request.get("sort_by")),
        limit=parse_limit(request.get("limit")),
        cursor=optional_nonempty_str(request.get("cursor"), "cursor"),
    )


def query_movements(queries: QueryService, request: dict[str, Any]) -> dict[str, Any]:
    """Page the ledger movements matching the optional filters.

    The operation-name filter is read from ``cause_op`` because ``op`` is the
    request envelope's own dispatch key.
    """
    return queries.movements(
        sku_id=optional_nonempty_str(request.get("sku_id"), "sku_id"),
        bucket=optional_nonempty_str(request.get("bucket"), "bucket"),
        cause_op=optional_nonempty_str(request.get("cause_op"), "cause_op"),
        from_date=optional_iso_date(request.get("from_date"), "from_date"),
        to_date=optional_iso_date(request.get("to_date"), "to_date"),
        limit=parse_limit(request.get("limit")),
        cursor=optional_nonempty_str(request.get("cursor"), "cursor"),
    )


def export_ledger_paged(
    queries: QueryService, request: dict[str, Any]
) -> dict[str, Any]:
    """Return one page of the ledger in ascending 1-based sequence order."""
    return queries.ledger_page(
        limit=require_int(request.get("limit"), "limit", minimum=1),
        cursor=optional_nonempty_str(request.get("cursor"), "cursor"),
    )


def get_system_stats(
    stats: SystemStatsService, request: dict[str, Any]
) -> dict[str, Any]:
    """Return the current entity and log counts of the system."""
    return stats.stats().to_dict()


def get_state_digest(
    state_digest: StateDigestService, request: dict[str, Any]
) -> dict[str, Any]:
    """Return the canonical digest of balances, credit, PO statuses and log counts."""
    return state_digest.digest()


def inventory_summary(
    inventory: InventorySummaryService, request: dict[str, Any]
) -> dict[str, Any]:
    """Aggregate stock balances into the requested grouping dimension."""
    return inventory.summarize(
        group_by=require_choice(request.get("group_by"), "group_by", GROUP_BY_CHOICES),
        sku_id=optional_nonempty_str(request.get("sku_id"), "sku_id"),
    )


def submit_po(service: PoService, request: dict[str, Any]) -> dict[str, Any]:
    raw_dc_id = request.get("dc_id")
    dc_id = None if raw_dc_id is None else require_nonempty_str(raw_dc_id, "dc_id")
    return service.submit(
        po_id=require_nonempty_str(request.get("po_id"), "po_id"),
        store_id=require_nonempty_str(request.get("store_id"), "store_id"),
        dc_id=dc_id,
        unit_price=optional_int(request.get("unit_price"), "unit_price", minimum=0),
        raw_lines=request.get("lines"),
        allow_split=require_bool(request.get("allow_split", False), "allow_split"),
        ttl_days=optional_int(request.get("ttl_days"), "ttl_days", minimum=1),
        allow_cross_region=require_bool(
            request.get("allow_cross_region", False), "allow_cross_region"
        ),
        allow_substitution=require_bool(
            request.get("allow_substitution", False), "allow_substitution"
        ),
        occurred_at=optional_iso_date(request.get("occurred_at"), "occurred_at"),
    ).to_dict()


def set_store_currency(
    registry: MasterData, request: dict[str, Any]
) -> dict[str, Any]:
    store = registry.set_store_currency(
        require_nonempty_str(request.get("store_id"), "store_id"),
        require_currency(request.get("currency"), "currency"),
    )
    return {"store_id": store.store_id, "currency": store.currency}


def set_fx_rate(fx: FxService, request: dict[str, Any]) -> dict[str, Any]:
    return fx.set_rate(
        from_currency=require_currency(
            request.get("from_currency"), "from_currency"
        ),
        to_currency=require_currency(request.get("to_currency"), "to_currency"),
        rate_ppm=require_int(request.get("rate_ppm"), "rate_ppm", minimum=1),
        effective_date=require_iso_date(
            request.get("effective_date"), "effective_date"
        ),
    ).to_dict()


def register_price_list(
    prices: PriceListService, request: dict[str, Any]
) -> dict[str, Any]:
    return prices.register(
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        supplier_id=require_nonempty_str(request.get("supplier_id"), "supplier_id"),
        currency=require_currency(request.get("currency"), "currency"),
        unit_price=require_int(request.get("unit_price"), "unit_price", minimum=0),
    ).to_dict()


def get_po_pricing(service: PoService, request: dict[str, Any]) -> dict[str, Any]:
    return service.get(
        require_nonempty_str(request.get("po_id"), "po_id")
    ).pricing_dict()


def discontinue_sku(
    lifecycle: SkuLifecycleService, request: dict[str, Any]
) -> dict[str, Any]:
    return lifecycle.discontinue(
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        replacement_sku_id=optional_nonempty_str(
            request.get("replacement_sku_id"), "replacement_sku_id"
        ),
    ).to_dict()


def set_substitution(
    lifecycle: SkuLifecycleService, request: dict[str, Any]
) -> dict[str, Any]:
    return lifecycle.set_substitution(
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        raw_substitutes=request.get("substitutes"),
    ).to_dict()


def get_substitutable_atp(
    lifecycle: SkuLifecycleService, request: dict[str, Any]
) -> dict[str, Any]:
    return lifecycle.substitutable_atp(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
    ).to_dict()


def set_store_region(
    registry: MasterData, request: dict[str, Any]
) -> dict[str, Any]:
    store_id = require_nonempty_str(request.get("store_id"), "store_id")
    region = require_nonempty_str(request.get("region"), "region")
    store = registry.set_store_region(store_id, region)
    return {"store_id": store.store_id, "region": store.region}


def set_store_dc_affinity(
    affinity: AffinityService, request: dict[str, Any]
) -> dict[str, Any]:
    return affinity.set_affinity(
        store_id=require_nonempty_str(request.get("store_id"), "store_id"),
        raw_priority=request.get("dc_priority"),
    ).to_dict()


def set_sku_order_rules(
    rules: OrderRulesService, request: dict[str, Any]
) -> dict[str, Any]:
    raw_multiple = request.get("order_multiple_each")
    raw_moq = request.get("moq_each")
    return rules.set_rules(
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        order_multiple_each=(
            None
            if raw_multiple is None
            else require_int(raw_multiple, "order_multiple_each", minimum=1)
        ),
        supplier_id=optional_nonempty_str(request.get("supplier_id"), "supplier_id"),
        moq_each=(
            None if raw_moq is None else require_int(raw_moq, "moq_each", minimum=1)
        ),
    ).to_dict()


def get_po(service: PoService, request: dict[str, Any]) -> dict[str, Any]:
    po_id = require_nonempty_str(request.get("po_id"), "po_id")
    return service.get(po_id).to_dict()


def cancel_po(
    cancellations: CancellationService, request: dict[str, Any]
) -> dict[str, Any]:
    return cancellations.cancel(
        po_id=require_nonempty_str(request.get("po_id"), "po_id"),
        reason=require_nonempty_str(request.get("reason"), "reason"),
    ).to_dict()


def amend_po(
    amendments: PoAmendmentService, request: dict[str, Any]
) -> dict[str, Any]:
    return amendments.amend(
        po_id=require_nonempty_str(request.get("po_id"), "po_id"),
        raw_lines=request.get("lines"),
    ).to_dict()


def create_supplier_po(
    receiving: SupplierReceivingService, request: dict[str, Any]
) -> dict[str, Any]:
    return receiving.create_po(
        spo_id=require_nonempty_str(request.get("spo_id"), "spo_id"),
        supplier_id=require_nonempty_str(request.get("supplier_id"), "supplier_id"),
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        quantity=require_int(request.get("quantity"), "quantity", minimum=1),
        unit=require_choice(request.get("unit"), "unit", UNIT_CHOICES),
    ).to_dict()


def acknowledge_supplier_po(
    receiving: SupplierReceivingService, request: dict[str, Any]
) -> dict[str, Any]:
    return receiving.acknowledge(
        require_nonempty_str(request.get("spo_id"), "spo_id")
    ).to_dict()


def receive_supplier_goods(
    receiving: SupplierReceivingService, request: dict[str, Any]
) -> dict[str, Any]:
    return receiving.receive(
        grn_id=require_nonempty_str(request.get("grn_id"), "grn_id"),
        spo_id=require_nonempty_str(request.get("spo_id"), "spo_id"),
        quantity=require_int(request.get("quantity"), "quantity", minimum=1),
        unit=require_choice(request.get("unit"), "unit", UNIT_CHOICES),
    ).to_dict()


def receive_cross_dock(
    cross_dock: CrossDockService, request: dict[str, Any]
) -> dict[str, Any]:
    return cross_dock.receive(
        grn_id=require_nonempty_str(request.get("grn_id"), "grn_id"),
        spo_id=require_nonempty_str(request.get("spo_id"), "spo_id"),
        quantity=require_int(request.get("quantity"), "quantity", minimum=1),
        unit=require_choice(request.get("unit"), "unit", UNIT_CHOICES),
        target_po_id=require_nonempty_str(
            request.get("target_po_id"), "target_po_id"
        ),
    ).to_dict()


def get_cross_dock_atp(
    atp: AtpService, clock: BusinessClock, request: dict[str, Any]
) -> dict[str, Any]:
    return atp.cross_dock_query(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        as_of_date=resolve_as_of_date(
            clock, optional_iso_date(request.get("as_of_date"), "as_of_date")
        ),
    ).to_dict()


def set_clock(clock_service: ClockService, request: dict[str, Any]) -> dict[str, Any]:
    return {"now": clock_service.set_clock(require_iso_date(request.get("now"), "now"))}


def get_clock(clock_service: ClockService, request: dict[str, Any]) -> dict[str, Any]:
    return {"now": clock_service.now()}


def advance_clock(
    clock_service: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    return clock_service.advance(
        require_iso_date(request.get("to"), "to")
    ).to_dict()


def _parse_shipment_event(request: dict[str, Any]) -> tuple[str, str, str, str]:
    """Validate the shared field set of dispatch/receipt ingestion requests.

    Returns ``(event_id, idempotency_key, po_id, shipment_id)``.
    """
    return (
        require_nonempty_str(request.get("event_id"), "event_id"),
        require_nonempty_str(request.get("idempotency_key"), "idempotency_key"),
        require_nonempty_str(request.get("po_id"), "po_id"),
        require_nonempty_str(request.get("shipment_id"), "shipment_id"),
    )


def ingest_wms_dispatch(
    dispatch: WmsDispatchService, request: dict[str, Any]
) -> dict[str, Any]:
    event_id, idempotency_key, po_id, shipment_id = _parse_shipment_event(request)
    return dispatch.ingest(event_id, idempotency_key, po_id, shipment_id).to_dict()


def ingest_store_receipt(
    receipts: StoreReceiptService, request: dict[str, Any]
) -> dict[str, Any]:
    event_id, idempotency_key, po_id, shipment_id = _parse_shipment_event(request)
    return receipts.ingest(event_id, idempotency_key, po_id, shipment_id).to_dict()


def record_store_discrepancy_receipt(
    discrepancies: DiscrepancyReceiptService, request: dict[str, Any]
) -> dict[str, Any]:
    return discrepancies.record(
        receipt_id=require_nonempty_str(request.get("receipt_id"), "receipt_id"),
        po_id=require_nonempty_str(request.get("po_id"), "po_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        good_each=require_int(request.get("good_each"), "good_each", minimum=0),
        damaged_each=require_int(request.get("damaged_each"), "damaged_each", minimum=0),
    ).to_dict()


def create_rma(rma: RmaService, request: dict[str, Any]) -> dict[str, Any]:
    return rma.create(
        rma_id=require_nonempty_str(request.get("rma_id"), "rma_id"),
        store_id=require_nonempty_str(request.get("store_id"), "store_id"),
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        quantity=require_int(request.get("quantity"), "quantity", minimum=1),
        unit=require_choice(request.get("unit"), "unit", UNIT_CHOICES),
        unit_credit=require_int(request.get("unit_credit"), "unit_credit", minimum=0),
        reason=require_nonempty_str(request.get("reason"), "reason"),
    ).to_dict()


def dispose_rma(rma: RmaService, request: dict[str, Any]) -> dict[str, Any]:
    disposed, store_credit_used = rma.dispose(
        rma_id=require_nonempty_str(request.get("rma_id"), "rma_id"),
        disposition=require_choice(
            request.get("disposition"), "disposition", DISPOSITIONS
        ),
    )
    payload = disposed.to_dict()
    payload["store_credit_used"] = store_credit_used
    return payload


def inject_balance_drift(
    reconciliation: ReconciliationService, request: dict[str, Any]
) -> dict[str, Any]:
    return reconciliation.inject_drift(
        bucket=require_nonempty_str(request.get("bucket"), "bucket"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        delta_each=require_int(request.get("delta_each"), "delta_each", nonzero=True),
    ).to_dict()


def reconcile_sku(
    reconciliation: ReconciliationService, request: dict[str, Any]
) -> dict[str, Any]:
    return reconciliation.reconcile(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
    ).to_dict()


def rebuild_projection(
    reconciliation: ReconciliationService, request: dict[str, Any]
) -> dict[str, Any]:
    return reconciliation.rebuild(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
    ).to_dict()


def initiate_dc_transfer(
    transfers: DcTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    return transfers.initiate(
        transfer_id=require_nonempty_str(request.get("transfer_id"), "transfer_id"),
        from_dc_id=require_nonempty_str(request.get("from_dc_id"), "from_dc_id"),
        to_dc_id=require_nonempty_str(request.get("to_dc_id"), "to_dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        quantity=require_int(request.get("quantity"), "quantity", minimum=1),
        unit=require_choice(request.get("unit"), "unit", UNIT_CHOICES),
    ).to_dict()


def complete_dc_transfer(
    transfers: DcTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    return transfers.complete(
        require_nonempty_str(request.get("transfer_id"), "transfer_id")
    ).to_dict()


def get_transfer(
    transfers: DcTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    return transfers.get(
        require_nonempty_str(request.get("transfer_id"), "transfer_id")
    ).to_dict()


def initiate_region_transfer(
    region_transfers: RegionTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    return region_transfers.initiate(
        transfer_id=require_nonempty_str(request.get("transfer_id"), "transfer_id"),
        from_dc_id=require_nonempty_str(request.get("from_dc_id"), "from_dc_id"),
        to_dc_id=require_nonempty_str(request.get("to_dc_id"), "to_dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        quantity=require_int(request.get("quantity"), "quantity", minimum=1),
        unit=require_choice(request.get("unit"), "unit", UNIT_CHOICES),
    ).to_dict()


def complete_region_transfer(
    region_transfers: RegionTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    return region_transfers.complete(
        require_nonempty_str(request.get("transfer_id"), "transfer_id")
    ).to_dict()


def get_region_summary(
    region_summary: RegionSummaryService, request: dict[str, Any]
) -> dict[str, Any]:
    return region_summary.summarize(
        region=require_nonempty_str(request.get("region"), "region"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
    ).to_dict()


def allocate_fair_share(
    fair_share_service: FairShareService,
    clock: BusinessClock,
    request: dict[str, Any],
) -> dict[str, Any]:
    return fair_share_service.allocate(
        allocation_id=require_nonempty_str(
            request.get("allocation_id"), "allocation_id"
        ),
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        raw_requests=request.get("requests"),
        expires_at=resolve_expiry(
            clock, optional_int(request.get("ttl_days"), "ttl_days", minimum=1)
        ),
        allow_cross_region=require_bool(
            request.get("allow_cross_region", False), "allow_cross_region"
        ),
        policy=(
            POLICY_TIER_WEIGHTED
            if request.get("policy") is None
            else require_choice(
                request.get("policy"), "policy", FAIR_SHARE_POLICIES
            )
        ),
        as_of_date=optional_iso_date(request.get("as_of_date"), "as_of_date"),
    ).to_dict()


def set_allocation_policy(
    policies: AllocationPolicyService, request: dict[str, Any]
) -> dict[str, Any]:
    return policies.set_policy(
        request.get("scope"), request.get("policy")
    ).to_dict()


def get_allocation_policy(
    policies: AllocationPolicyService, request: dict[str, Any]
) -> dict[str, Any]:
    return policies.get_policy(request.get("scope")).to_dict()


def place_order(
    policies: AllocationPolicyService,
    po_service: PoService,
    lots: LotService,
    clock: BusinessClock,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Dispatch one order to the path its resolved allocation policy selects.

    The underlying operation keeps its exact behavior: ``ALL_OR_NOTHING`` and
    ``SPLIT_ALLOWED`` reuse the ``submit_po`` handler with the matching split
    flag, while ``FEFO_STRICT`` reuses the ``reserve_fefo_po`` handler fed from the
    order's single line (or the direct ``sku_id``/``quantity``/``unit`` fields).
    """
    policy = _order_policy(policies, request)
    if policy == POLICY_FEFO_STRICT:
        data = reserve_fefo_po(lots, clock, _fefo_request(request))
    else:
        data = submit_po(
            po_service, {**request, "allow_split": policy == POLICY_SPLIT_ALLOWED}
        )
    return {**data, "policy_applied": policy}


def _order_policy(
    policies: AllocationPolicyService, request: dict[str, Any]
) -> str:
    """Return an explicit ``policy`` override, else the policy of the order's DC."""
    raw_policy = request.get("policy")
    if raw_policy is not None:
        return require_choice(raw_policy, "policy", ALLOCATION_POLICIES)
    raw_dc_id = request.get("dc_id")
    dc_id = None if raw_dc_id is None else require_nonempty_str(raw_dc_id, "dc_id")
    return policies.resolve_for_dc(dc_id)


def _fefo_request(request: dict[str, Any]) -> dict[str, Any]:
    """Return a ``reserve_fefo_po`` request built from the order's single line."""
    raw_lines = request.get("lines")
    if raw_lines is None:
        return request
    line = _sole_line(raw_lines)
    return {
        **request,
        "sku_id": line.get("sku_id"),
        "quantity": line.get("quantity"),
        "unit": line.get("unit"),
    }


def _sole_line(raw_lines: Any) -> dict[str, Any]:
    """Return the only line of a FEFO order, rejecting any other shape."""
    if not isinstance(raw_lines, list):
        raise invalid_type("lines", "a list")
    if len(raw_lines) != 1:
        raise invalid_value(
            "lines", "must hold exactly one line under the FEFO_STRICT policy."
        )
    line = raw_lines[0]
    if not isinstance(line, dict):
        raise invalid_type("lines[0]", "a dict")
    return line


def release_allocation(
    fair_share_service: FairShareService, request: dict[str, Any]
) -> dict[str, Any]:
    return fair_share_service.release(
        allocation_id=require_nonempty_str(
            request.get("allocation_id"), "allocation_id"
        )
    ).to_dict()


def receive_lot(lots: LotService, request: dict[str, Any]) -> dict[str, Any]:
    return lots.receive(
        lot_id=require_nonempty_str(request.get("lot_id"), "lot_id"),
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        quantity=require_int(request.get("quantity"), "quantity", minimum=1),
        unit=require_choice(request.get("unit"), "unit", UNIT_CHOICES),
        expiry_date=require_iso_date(request.get("expiry_date"), "expiry_date"),
        supplier_id=optional_nonempty_str(request.get("supplier_id"), "supplier_id"),
    ).to_dict()


def reserve_fefo_po(
    lots: LotService, clock: BusinessClock, request: dict[str, Any]
) -> dict[str, Any]:
    return lots.reserve_fefo(
        po_id=require_nonempty_str(request.get("po_id"), "po_id"),
        store_id=require_nonempty_str(request.get("store_id"), "store_id"),
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        quantity=require_int(request.get("quantity"), "quantity", minimum=1),
        unit=require_choice(request.get("unit"), "unit", UNIT_CHOICES),
        unit_price=optional_int(request.get("unit_price"), "unit_price", minimum=0),
        as_of_date=resolve_as_of_date(
            clock, optional_iso_date(request.get("as_of_date"), "as_of_date")
        ),
        ttl_days=optional_int(request.get("ttl_days"), "ttl_days", minimum=1),
        allow_cross_region=require_bool(
            request.get("allow_cross_region", False), "allow_cross_region"
        ),
        occurred_at=optional_iso_date(request.get("occurred_at"), "occurred_at"),
    ).to_dict()


def quarantine_expired_lots(
    lots: LotService, clock: BusinessClock, request: dict[str, Any]
) -> dict[str, Any]:
    return lots.quarantine_expired(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        as_of_date=resolve_as_of_date(
            clock, optional_iso_date(request.get("as_of_date"), "as_of_date")
        ),
    ).to_dict()


def get_lot_trace(lots: LotService, request: dict[str, Any]) -> dict[str, Any]:
    return lots.trace(
        require_nonempty_str(request.get("lot_id"), "lot_id")
    ).to_dict()


def recall_lot(lots: LotService, request: dict[str, Any]) -> dict[str, Any]:
    return lots.recall(
        lot_id=require_nonempty_str(request.get("lot_id"), "lot_id"),
        reason=require_nonempty_str(request.get("reason"), "reason"),
    ).to_dict()



def get_atp(
    atp: AtpService, clock: BusinessClock, request: dict[str, Any]
) -> dict[str, Any]:
    raw_as_of_date = optional_iso_date(request.get("as_of_date"), "as_of_date")
    return atp.query(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        as_of_date=(
            raw_as_of_date if raw_as_of_date is not None else clock.now()
        ),
    ).to_dict()


def set_vmi_config(vmi: VmiService, request: dict[str, Any]) -> dict[str, Any]:
    return vmi.set_config(
        supplier_id=require_nonempty_str(request.get("supplier_id"), "supplier_id"),
        store_id=require_nonempty_str(request.get("store_id"), "store_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        cover_days=require_int(request.get("cover_days"), "cover_days", minimum=1),
        unit_price=require_int(request.get("unit_price"), "unit_price", minimum=0),
    ).to_dict()


def report_store_consumption(
    vmi: VmiService, request: dict[str, Any]
) -> dict[str, Any]:
    return vmi.report_consumption(
        store_id=require_nonempty_str(request.get("store_id"), "store_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        consumed_each=require_int(
            request.get("consumed_each"), "consumed_each", minimum=1
        ),
        day=require_iso_date(request.get("day"), "day"),
    ).to_dict()


def vmi_replenish(vmi: VmiService, request: dict[str, Any]) -> dict[str, Any]:
    return vmi.replenish(
        po_id=require_nonempty_str(request.get("po_id"), "po_id"),
        supplier_id=require_nonempty_str(request.get("supplier_id"), "supplier_id"),
        store_id=require_nonempty_str(request.get("store_id"), "store_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        quantity=require_int(request.get("quantity"), "quantity", minimum=1),
        unit=require_choice(request.get("unit"), "unit", UNIT_CHOICES),
        as_of_date=optional_iso_date(request.get("as_of_date"), "as_of_date"),
    ).to_dict()


def get_outbox(outbox_service: OutboxService, request: dict[str, Any]) -> dict[str, Any]:    return outbox_service.read(
        after_seq=optional_int(request.get("after_seq"), "after_seq", minimum=0),
        limit=optional_int(request.get("limit"), "limit", minimum=1),
    )


def ack_outbox(outbox_service: OutboxService, request: dict[str, Any]) -> dict[str, Any]:
    return outbox_service.ack(
        seq=require_int(request.get("seq"), "seq", minimum=0)
    )


def get_settlement(
    outbox_service: OutboxService, request: dict[str, Any]
) -> dict[str, Any]:
    return outbox_service.settlement(
        store_id=require_nonempty_str(request.get("store_id"), "store_id")
    )


def submit_cycle_count(
    cycle_counts: CycleCountService, request: dict[str, Any]
) -> dict[str, Any]:
    return cycle_counts.submit(
        count_id=require_nonempty_str(request.get("count_id"), "count_id"),
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        counted_each=require_int(request.get("counted_each"), "counted_each", minimum=0),
    ).to_dict()


def submit_batch(batches: BatchService, request: dict[str, Any]) -> dict[str, Any]:
    """Run a seeded batch; the batch module owns the whole validation order."""
    return batches.submit(request).to_dict()


def register_bin(bins: BinService, request: dict[str, Any]) -> dict[str, Any]:
    return bins.register_bin(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        bin_id=require_nonempty_str(request.get("bin_id"), "bin_id"),
        zone=require_nonempty_str(request.get("zone"), "zone"),
        capacity_each=require_int(
            request.get("capacity_each"), "capacity_each", minimum=1
        ),
    ).to_dict()


def put_away(bins: BinService, request: dict[str, Any]) -> dict[str, Any]:
    return bins.put_away(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        bin_id=require_nonempty_str(request.get("bin_id"), "bin_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        quantity_each=require_int(
            request.get("quantity_each"), "quantity_each", minimum=1
        ),
        lot_id=optional_nonempty_str(request.get("lot_id"), "lot_id"),
    ).to_dict()


def get_bin_balance(bins: BinService, request: dict[str, Any]) -> dict[str, Any]:
    return bins.bin_balance(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        bin_id=require_nonempty_str(request.get("bin_id"), "bin_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
    ).to_dict()


def get_dc_bins_summary(bins: BinService, request: dict[str, Any]) -> dict[str, Any]:
    return bins.dc_summary(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
    ).to_dict()


def set_replenishment_policy(
    replenishment: ReplenishmentService, request: dict[str, Any]
) -> dict[str, Any]:
    return replenishment.set_policy(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        min_each=require_int(request.get("min_each"), "min_each", minimum=0),
        max_each=require_int(request.get("max_each"), "max_each", minimum=0),
        safety_stock_each=require_int(
            request.get("safety_stock_each"), "safety_stock_each", minimum=0
        ),
    ).to_dict()


def set_supplier_lead_time(
    replenishment: ReplenishmentService, request: dict[str, Any]
) -> dict[str, Any]:
    return replenishment.set_lead_time(
        supplier_id=require_nonempty_str(request.get("supplier_id"), "supplier_id"),
        sku_id=require_nonempty_str(request.get("sku_id"), "sku_id"),
        lead_time_days=require_int(
            request.get("lead_time_days"), "lead_time_days", minimum=1
        ),
    ).to_dict()


def run_replenishment(
    replenishment: ReplenishmentService, request: dict[str, Any]
) -> dict[str, Any]:
    """Run the DC replenishment plan; the service resolves the run date."""
    return replenishment.run(
        dc_id=require_nonempty_str(request.get("dc_id"), "dc_id"),
        as_of_date=optional_iso_date(request.get("as_of_date"), "as_of_date"),
    ).to_dict()


def create_checkpoint(
    checkpoints: CheckpointService, request: dict[str, Any]
) -> dict[str, Any]:
    """Snapshot the whole system state under the requested checkpoint id."""
    return checkpoints.create(request.get("checkpoint_id"))


def restore_checkpoint(
    checkpoints: CheckpointService, request: dict[str, Any]
) -> dict[str, Any]:
    """Replace the live system state with a fresh copy of a saved checkpoint."""
    return checkpoints.restore(request.get("checkpoint_id"))


def build_handlers(
    *,
    registry: MasterData,
    ledger: StockLedger,
    credit: CreditBook,
    po_service: PoService,
    receiving: SupplierReceivingService,
    dispatch: WmsDispatchService,
    receipts: StoreReceiptService,
    discrepancies: DiscrepancyReceiptService,
    reconciliation: ReconciliationService,
    affinity: AffinityService,
    transfers: DcTransferService,
    region_transfers: RegionTransferService,
    region_summary: RegionSummaryService,
    replenishment: ReplenishmentService,
    fair_share_service: FairShareService,
    lot_service: LotService,
    lifecycle: SkuLifecycleService,
    atp: AtpService,
    rma: RmaService,
    packs: VendorPackService,
    rules: OrderRulesService,
    cross_dock: CrossDockService,
    cancellations: CancellationService,
    amendments: PoAmendmentService,
    clock: BusinessClock,
    clock_service: ClockService,
    vmi: VmiService,
    outbox_service: OutboxService,
    cycle_counts: CycleCountService,
    audit: AuditService,
    batches: BatchService,
    policies: AllocationPolicyService,
    fx: FxService,
    prices: PriceListService,
    bins: BinService,
    queries: QueryService,
    inventory: InventorySummaryService,
    system_stats: SystemStatsService,
    state_digest: StateDigestService,
    checkpoints: CheckpointService,
) -> dict[str, Handler]:
    """Bind each operation name to its handler against the given collaborators."""
    return {
        "get_system_stats": lambda req: get_system_stats(system_stats, req),
        "get_state_digest": lambda req: get_state_digest(state_digest, req),
        "export_ledger_paged": lambda req: export_ledger_paged(queries, req),
        "create_checkpoint": lambda req: create_checkpoint(checkpoints, req),
        "restore_checkpoint": lambda req: restore_checkpoint(checkpoints, req),
        SUBMIT_BATCH: lambda req: submit_batch(batches, req),
        "query_pos": lambda req: query_pos(queries, req),
        "query_movements": lambda req: query_movements(queries, req),
        "inventory_summary": lambda req: inventory_summary(inventory, req),
        "register_bin": lambda req: register_bin(bins, req),
        "put_away": lambda req: put_away(bins, req),
        "get_bin_balance": lambda req: get_bin_balance(bins, req),
        "get_dc_bins_summary": lambda req: get_dc_bins_summary(bins, req),
        "set_store_currency": lambda req: set_store_currency(registry, req),
        "set_fx_rate": lambda req: set_fx_rate(fx, req),
        "register_price_list": lambda req: register_price_list(prices, req),
        "get_po_pricing": lambda req: get_po_pricing(po_service, req),
        "discontinue_sku": lambda req: discontinue_sku(lifecycle, req),
        "set_substitution": lambda req: set_substitution(lifecycle, req),
        "get_substitutable_atp": (
            lambda req: get_substitutable_atp(lifecycle, req)
        ),
        "set_allocation_policy": lambda req: set_allocation_policy(policies, req),
        "get_allocation_policy": lambda req: get_allocation_policy(policies, req),
        "place_order": (
            lambda req: place_order(
                policies, po_service, lot_service, clock, req
            )
        ),
        "get_movement_meta": lambda req: get_movement_meta(audit, req),
        "get_balance_as_of": lambda req: get_balance_as_of(audit, req),
        "trace_movement": lambda req: trace_movement(audit, req),
        "submit_cycle_count": lambda req: submit_cycle_count(cycle_counts, req),
        "get_outbox": lambda req: get_outbox(outbox_service, req),
        "ack_outbox": lambda req: ack_outbox(outbox_service, req),
        "get_settlement": lambda req: get_settlement(outbox_service, req),
        "set_supplier_credit": lambda req: set_supplier_credit(registry, credit, req),
        "get_supplier_credit": lambda req: get_supplier_credit(registry, credit, req),
        "set_vmi_config": lambda req: set_vmi_config(vmi, req),
        "report_store_consumption": lambda req: report_store_consumption(vmi, req),
        "vmi_replenish": lambda req: vmi_replenish(vmi, req),
        "set_clock": lambda req: set_clock(clock_service, req),
        "get_clock": lambda req: get_clock(clock_service, req),
        "advance_clock": lambda req: advance_clock(clock_service, req),
        "cancel_po": lambda req: cancel_po(cancellations, req),
        "amend_po": lambda req: amend_po(amendments, req),
        "release_allocation": lambda req: release_allocation(fair_share_service, req),
        "receive_cross_dock": lambda req: receive_cross_dock(cross_dock, req),
        "get_cross_dock_atp": lambda req: get_cross_dock_atp(atp, clock, req),
        "set_sku_order_rules": lambda req: set_sku_order_rules(rules, req),

        "record_store_discrepancy_receipt": (
            lambda req: record_store_discrepancy_receipt(discrepancies, req)
        ),
        "create_rma": lambda req: create_rma(rma, req),
        "dispose_rma": lambda req: dispose_rma(rma, req),
        "get_atp": lambda req: get_atp(atp, clock, req),
        "receive_lot": lambda req: receive_lot(lot_service, req),
        "reserve_fefo_po": lambda req: reserve_fefo_po(lot_service, clock, req),
        "quarantine_expired_lots": (
            lambda req: quarantine_expired_lots(lot_service, clock, req)
        ),
        "get_lot_trace": lambda req: get_lot_trace(lot_service, req),
        "recall_lot": lambda req: recall_lot(lot_service, req),
        "allocate_fair_share": (
            lambda req: allocate_fair_share(fair_share_service, clock, req)
        ),
        "set_store_dc_affinity": lambda req: set_store_dc_affinity(affinity, req),
        "register_supplier": lambda req: register_supplier(registry, req),
        "register_dc": lambda req: register_dc(registry, req),
        "register_store": lambda req: register_store(registry, req),
        "register_sku": lambda req: register_sku(registry, req),
        "register_vendor_pack": lambda req: register_vendor_pack(packs, req),
        "convert_uom": lambda req: convert_uom(registry, packs, req),
        "get_entity": lambda req: get_entity(registry, req),
        "stock_in": lambda req: stock_in(registry, ledger, req),
        "stock_out": lambda req: stock_out(registry, ledger, req),
        "get_balance": lambda req: get_balance(registry, ledger, req),
        "export_ledger": lambda req: export_ledger(ledger, req),
        "submit_po": lambda req: submit_po(po_service, req),
        "get_po": lambda req: get_po(po_service, req),
        "create_supplier_po": lambda req: create_supplier_po(receiving, req),
        "acknowledge_supplier_po": lambda req: acknowledge_supplier_po(receiving, req),
        "receive_supplier_goods": lambda req: receive_supplier_goods(receiving, req),
        "ingest_wms_dispatch": lambda req: ingest_wms_dispatch(dispatch, req),
        "ingest_store_receipt": lambda req: ingest_store_receipt(receipts, req),
        "inject_balance_drift": lambda req: inject_balance_drift(reconciliation, req),
        "reconcile_sku": lambda req: reconcile_sku(reconciliation, req),
        "rebuild_projection": lambda req: rebuild_projection(reconciliation, req),
        "initiate_dc_transfer": lambda req: initiate_dc_transfer(transfers, req),
        "complete_dc_transfer": lambda req: complete_dc_transfer(transfers, req),
        "get_transfer": lambda req: get_transfer(transfers, req),
        "set_store_region": lambda req: set_store_region(registry, req),
        "initiate_region_transfer": (
            lambda req: initiate_region_transfer(region_transfers, req)
        ),
        "complete_region_transfer": (
            lambda req: complete_region_transfer(region_transfers, req)
        ),
        "get_region_summary": lambda req: get_region_summary(region_summary, req),
        "set_replenishment_policy": (
            lambda req: set_replenishment_policy(replenishment, req)
        ),
        "set_supplier_lead_time": (
            lambda req: set_supplier_lead_time(replenishment, req)
        ),
        "run_replenishment": lambda req: run_replenishment(replenishment, req),
    }
