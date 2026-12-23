"""Cross-cutting actor permission enforcement.

Every *mutating* operation accepts an optional ``"actor"`` field:

    {"type": "STORE" | "SUPPLIER" | "WMS" | "ADMIN" | "SYSTEM", "id": str}

Omitted (or ``None``) defaults to ``SYSTEM``, which preserves full backward
compatibility. Validation and authorization happen *before* the operation
handler runs, so an unauthorized call can never touch ledger balances, store
credit or any other piece of state.
"""

from .errors import ApiError, VALIDATION_ERROR

ACTOR_TYPES = ("STORE", "SUPPLIER", "WMS", "ADMIN", "SYSTEM")

# Default actor used when "actor" is omitted or None.
DEFAULT_ACTOR = ("SYSTEM", "SYSTEM")

# Actor types permitted on every mutating operation.
FULL_ACCESS_TYPES = frozenset(("SYSTEM", "ADMIN"))

# Operations a STORE actor may perform, but only when its id matches the
# target store (or the target purchase order's owning store).
STORE_OPS = frozenset((
    "submit_po",
    "place_order",
    "reserve_fefo_po",
    "cancel_po",
    "amend_po",
    "ingest_store_receipt",
    "create_rma",
    "report_store_consumption",
))

# Operations a SUPPLIER actor may perform, but only when its id matches the
# request's (or the supplier purchase order's) supplier_id.
SUPPLIER_OPS = frozenset((
    "create_supplier_po",
    "acknowledge_supplier_po",
    "receive_supplier_goods",
    "receive_cross_dock",
    "vmi_replenish",
))

# Operations a WMS actor may perform (no per-entity scoping).
WMS_OPS = frozenset((
    "ingest_wms_dispatch",
    "ingest_store_receipt",
    "stock_in",
    "stock_out",
    "receive_lot",
    "quarantine_expired_lots",
    "initiate_dc_transfer",
    "complete_dc_transfer",
    "initiate_region_transfer",
    "complete_region_transfer",
    "submit_cycle_count",
    "put_away",
))

# Operations requiring ADMIN or SYSTEM.
ADMIN_ONLY_OPS = frozenset((
    "register_supplier",
    "register_dc",
    "register_store",
    "register_sku",
    "register_vendor_pack",
    "set_sku_order_rules",
    "set_store_dc_affinity",
    "set_store_region",
    "set_store_currency",
    "set_fx_rate",
    "register_price_list",
    "set_supplier_credit",
    "set_allocation_policy",
    "allocate_fair_share",
    "release_allocation",
    "inject_balance_drift",
    "reconcile_sku",
    "rebuild_projection",
    "dispose_rma",
    "set_clock",
    "advance_clock",
    "set_vmi_config",
    "record_store_discrepancy_receipt",
    "ack_outbox",
    "submit_batch",
    "discontinue_sku",
    "set_substitution",
    "recall_lot",
    "register_bin",
    "set_replenishment_policy",
    "set_supplier_lead_time",
    "run_replenishment",
    "create_checkpoint",
    "restore_checkpoint",
))

MUTATING_OPS = ADMIN_ONLY_OPS | STORE_OPS | SUPPLIER_OPS | WMS_OPS

# Read-only operations never require an actor.
READ_ONLY_OPS = frozenset((
    "convert_uom",
    "get_entity",
    "get_balance",
    "export_ledger",
    "get_po",
    "get_po_pricing",
    "get_transfer",
    "get_region_summary",
    "get_atp",
    "get_cross_dock_atp",
    "get_clock",
    "get_supplier_credit",
    "get_outbox",
    "get_settlement",
    "get_allocation_policy",
    "get_substitutable_atp",
    "get_lot_trace",
    "get_bin_balance",
    "get_dc_bins_summary",
    "query_pos",
    "query_movements",
    "inventory_summary",
    "get_system_stats",
    "export_ledger_paged",
    "get_state_digest",
))


def parse_actor(request):
    """Validate and normalize ``request["actor"]`` into ``(type, id)``."""
    if "actor" not in request or request["actor"] is None:
        return DEFAULT_ACTOR

    actor = request["actor"]
    if type(actor) is not dict:
        raise ApiError(VALIDATION_ERROR, "'actor' must be a dict")

    actor_type = actor.get("type")
    if type(actor_type) is not str:
        raise ApiError(
            VALIDATION_ERROR, "'actor.type' must be a string"
        )
    if actor_type not in ACTOR_TYPES:
        raise ApiError(
            VALIDATION_ERROR,
            "'actor.type' must be one of %s"
            % ", ".join(sorted(ACTOR_TYPES)),
        )

    actor_id = actor.get("id")
    if type(actor_id) is not str:
        raise ApiError(VALIDATION_ERROR, "'actor.id' must be a string")
    actor_id = actor_id.strip()
    if not actor_id:
        raise ApiError(
            VALIDATION_ERROR, "'actor.id' must be a non-empty string"
        )
    return actor_type, actor_id
