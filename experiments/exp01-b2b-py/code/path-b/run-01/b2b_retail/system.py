"""Core in-memory B2B retail system (master data + UOM conversion)."""

import bisect
import copy
import datetime
import math
import re

from . import auth
from .errors import (
    ApiError,
    CONFLICT,
    CREDIT_LIMIT_EXCEEDED,
    DUPLICATE_ID,
    FORBIDDEN,
    IDEMPOTENCY_CONFLICT,
    INSUFFICIENT_STOCK,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    INVALID_STATE,
    LOCATION_FROZEN,
    NOT_FOUND,
    UNKNOWN_OPERATION,
    VALIDATION,
    VALIDATION_ERROR,
)
from .validation import (
    optional_bool,
    require_choice,
    require_int,
    require_iso_date,
    require_key,
    require_nonempty_str,
)

TIERS = ("FLAGSHIP", "STANDARD", "OUTLET")
UOM_UNITS = ("EACH", "CASE", "PALLET")

# Strict decimal-integer pattern used to parse integer keyset cursors (the
# ``"<total_cost>:<po_id>"`` PO cursor and the ledger ``seq`` cursor). Floats,
# signs other than a leading minus and whitespace are all rejected.
_SIGNED_INT_RE = re.compile(r"\A-?[0-9]+\Z")

# Bucket suffixes that identify a DC-scoped bucket (``DC:<dc_id><suffix>``).
_DC_BUCKET_SUFFIXES = (
    ":AVAILABLE",
    ":RESERVED",
    ":QUARANTINE",
    ":INBOUND_DOCK",
    ":OUTBOUND_STAGING",
)

# Multi-currency: everything the system books (credit limits, credit usage, PO
# total_cost, refunds and settlement) is denominated in the USD base currency,
# and FX rates are registered in parts per million (1_000_000 == 1.0).
BASE_CURRENCY = "USD"
PPM_SCALE = 1_000_000

# Fair-share rationing weights, keyed by store tier.
TIER_WEIGHTS = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}

EXTERNAL_VENDOR_BUCKET = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED_BUCKET = "OUTBOUND_CONSUMED"
IN_TRANSIT_BUCKET = "IN_TRANSIT"
IN_TRANSIT_INTER_DC_BUCKET = "IN_TRANSIT_INTER_DC"
LOSS_EXPIRED_BUCKET = "LOSS:EXPIRED"
LOSS_UNSELLABLE_BUCKET = "LOSS:UNSELLABLE"
EXTERNAL_ADJUSTMENT_BUCKET = "EXTERNAL_ADJUSTMENT"

# Bucket-name prefixes that identify the system's *internal* stock buckets
# (DC, in-transit and store positions). Every other bucket (vendor credit,
# external vendor, losses, outbound consumption, adjustments, ...) is treated
# as an external sink/source and is excluded from ``get_state_digest``.
INTERNAL_BUCKET_PREFIXES = ("DC:", "IN_TRANSIT", "STORE:")

RMA_DISPOSITIONS = ("RESTOCK", "RETURN_TO_VENDOR")

# Pluggable allocation policies (``place_order`` dispatch and the
# ``set_allocation_policy`` / ``get_allocation_policy`` configuration).
ALL_OR_NOTHING = "ALL_OR_NOTHING"
SPLIT_ALLOWED = "SPLIT_ALLOWED"
FEFO_STRICT = "FEFO_STRICT"
ALLOCATION_POLICIES = (ALL_OR_NOTHING, SPLIT_ALLOWED, FEFO_STRICT)
DEFAULT_ALLOCATION_POLICY = ALL_OR_NOTHING

# Fair-share consumption weighting policies.
TIER_WEIGHTED = "TIER_WEIGHTED"
PROPORTIONAL_TO_CONSUMPTION = "PROPORTIONAL_TO_CONSUMPTION"
FAIR_SHARE_POLICIES = (TIER_WEIGHTED, PROPORTIONAL_TO_CONSUMPTION)
DEFAULT_FAIR_SHARE_POLICY = TIER_WEIGHTED

# Purchase-order statuses that may be cancelled pre-dispatch. Any other
# status (DISPATCHED, CANCELLED, EXPIRED, DELIVERED, DELIVERED_WITH_DISCREPANCY,
# RECEIPT_PENDING_DISPATCH) is rejected with zero side effects.
CANCELLABLE_PO_STATUSES = (
    "RESERVED",
    "STAGED",
    "BACKORDERED",
    "SPLIT",
    "PARTIALLY_CANCELLED",
)


def dc_available_bucket(dc_id):
    """Return the DC available-stock bucket name for ``dc_id``."""
    return "DC:%s:AVAILABLE" % dc_id


def dc_reserved_bucket(dc_id):
    """Return the DC reserved-stock bucket name for ``dc_id``."""
    return "DC:%s:RESERVED" % dc_id


def dc_quarantine_bucket(dc_id):
    """Return the DC quarantine bucket name for ``dc_id``."""
    return "DC:%s:QUARANTINE" % dc_id


def dc_inbound_dock_bucket(dc_id):
    """Return the DC inbound-dock bucket name used by cross-docking."""
    return "DC:%s:INBOUND_DOCK" % dc_id


def dc_outbound_staging_bucket(dc_id):
    """Return the DC outbound-staging bucket name used by cross-docking."""
    return "DC:%s:OUTBOUND_STAGING" % dc_id


def store_onhand_bucket(store_id):
    """Return the store on-hand bucket name for ``store_id``."""
    return "STORE:%s:ON_HAND" % store_id


def region_transit_bucket(from_dc_id, to_dc_id):
    """Return the inter-region transit bucket for a DC-to-DC lane."""
    return "IN_TRANSIT_REGION:%s:%s" % (from_dc_id, to_dc_id)


def vendor_credit_bucket(supplier_id):
    """Return the vendor-credit bucket name for ``supplier_id``."""
    return "VENDOR_CREDIT:%s" % supplier_id


class System(object):
    """A fresh, isolated in-memory retail system instance."""

    def __init__(self):
        # Master data registries, keyed by entity id.
        self._suppliers = {}
        self._dcs = {}
        self._stores = {}
        self._skus = {}

        # Append-only stock ledger state.
        self._movements = []            # ordered list of movement records
        self._movement_ids = set()      # ids already used (uniqueness)
        self._balances = {}             # (bucket, sku_id) -> signed int total

        # Business-time index for point-in-time balance queries:
        # (bucket, sku_id) -> {"dates": [sorted ISO dates], "deltas": [...],
        # "prefix": [cumulative sums]}. Lets ``get_balance_as_of`` answer in
        # O(log K) over only the movements touching one bucket/SKU instead of
        # replaying the entire ledger. Updated by ``_add_movement``.
        self._as_of_index = {}

        # Business-time and causal audit metadata for every ledger movement,
        # keyed by movement_id. Kept out of the movement records themselves so
        # ``export_ledger`` keeps its exact 5-key schema.
        self._movement_meta = {}        # movement_id -> meta dict

        # Store credit tracking, enforced independently per
        # (store_id, supplier_id), and purchase orders.
        self._credit_used = {}          # (store_id, supplier_id) -> int used
        self._supplier_credit_limits = {}   # (store_id, supplier_id) -> int
        self._pos = {}                  # po_id -> stored PO dictionary

        # Exact per-supplier credit charges recorded for every PO, plus the
        # per-supplier breakdown of each PO line. Both are kept out of the PO
        # dictionaries so ``get_po`` output stays stable.
        self._po_credit_charges = {}    # po_id -> {supplier_id: charged int}
        self._po_supplier_each = {}     # po_id -> {sku_id: {supplier_id: each}}

        # Unit prices of every PO ever created, kept out of the PO
        # dictionaries so ``get_po`` output stays stable.
        self._po_unit_prices = {}       # po_id -> strict int unit price

        # Per-target-PO sequence counter for partial cross-dock child POs
        # (``<po_id>-CD-<n>``).
        self._cross_dock_seq = {}       # po_id -> last used sequence number

        # Inbound supplier purchase orders and goods-received notes.
        self._supplier_pos = {}         # spo_id -> stored supplier PO dict
        self._grns = set()              # grn_ids already recorded

        # Idempotency caches for WMS dispatch events. Only successful
        # responses are ever remembered here.
        self._dispatch_by_event_id = {}      # event_id -> success data dict
        self._dispatch_by_idempotency = {}   # idempotency_key -> data dict

        # Shipment ids attached to POs by successful dispatches, plus pending
        # store receipts waiting for their out-of-order dispatch. Both are
        # kept out of the PO dictionaries so ``get_po`` output stays stable.
        self._dispatch_shipments = {}        # po_id -> shipment_id
        self._pending_receipts = {}          # po_id -> shipment_id

        # Idempotency caches for store receipt events. Only successful
        # responses are ever remembered here.
        self._receipt_by_event_id = {}       # event_id -> success data dict
        self._receipt_by_idempotency = {}    # idempotency_key -> data dict

        # (dc_id, sku_id) pairs frozen because of detected balance drift.
        self._frozen_locations = set()

        # Store -> ordered list of preferred DC ids (multi-DC affinity).
        self._store_dc_affinity = {}     # store_id -> [dc_id, ...]

        # Optional per-store region assignment. Stores with no entry here are
        # unrestricted (backward compatible with earlier behaviour).
        self._store_regions = {}         # store_id -> region string

        # Multi-currency configuration: each store's currency (defaults to the
        # USD base currency), registered FX rates keyed by
        # ``(from_currency, to_currency)`` and price lists keyed by
        # ``(sku_id, supplier_id, currency)``.
        self._store_currencies = {}      # store_id -> currency code
        self._fx_rates = {}              # (from, to) -> [rate entry dicts]
        self._fx_rate_seq = 0            # monotonic registration sequence
        self._price_lists = {}           # (sku, supplier, currency) -> price

        # Per-PO pricing snapshots (order currency, original-currency cost,
        # locked FX rate and USD base cost) plus the unit price of every
        # ``(sku_id, supplier_id)`` pair used by each PO. Both are kept out of
        # the PO dictionaries so ``get_po`` output stays stable.
        self._po_pricing = {}            # po_id -> pricing snapshot dict
        self._po_pair_prices = {}        # po_id -> {(sku_id, supplier): price}

        # Inter-region (two-phase) stock transfers, keyed by transfer_id.
        self._region_transfers = {}      # transfer_id -> stored transfer dict

        # Inter-DC stock rebalancing transfers, keyed by transfer_id.
        self._transfers = {}             # transfer_id -> stored transfer dict

        # Priority fair-share allocation runs, keyed by allocation_id.
        self._allocations = {}           # allocation_id -> stored result dict

        # Lifecycle status of each fair-share allocation ("ACTIVE" or
        # "RELEASED"), kept out of the stored result dict so the
        # ``allocate_fair_share`` response stays unchanged.
        self._allocation_status = {}     # allocation_id -> status string

        # Lot-level expiry tracking, keyed by lot_id.
        self._lots = {}                  # lot_id -> stored lot dict

        # Lot allocations made by FEFO reservations, keyed by po_id. Kept out
        # of the PO dictionaries so ``get_po`` output stays stable.
        self._po_lot_allocations = {}    # po_id -> [lot allocation dict]

        # Cancellation reasons recorded per cancelled PO (internal only).
        self._po_cancel_reasons = {}     # po_id -> reason string

        # Physical cycle count ids already submitted (uniqueness).
        self._cycle_counts = set()       # count_ids already recorded

        # Store discrepancy receipts (receipt_ids already recorded).
        self._discrepancy_receipts = set()

        # Supplier whose goods were most recently delivered to a
        # (store_id, sku_id) pair, used to pick the credit bucket an RMA
        # refund must be returned to.
        self._store_sku_supplier = {}    # (store_id, sku_id) -> supplier_id

        # Store-to-DC-to-vendor RMA returns, keyed by rma_id.
        self._rmas = {}                  # rma_id -> stored RMA dict

        # Vendor-specific pack configurations, keyed by (sku_id, supplier_id).
        self._vendor_packs = {}          # (sku_id, supplier_id) -> pack dict

        # Per-SKU order multiples and per-(sku, supplier) minimum order
        # quantities. Defaults are implicit: an order multiple of 1 and no
        # configured MOQ.
        self._order_multiples = {}       # sku_id -> strict int >= 1
        self._supplier_moqs = {}         # (sku_id, supplier_id) -> int >= 1

        # Deterministic monotonic business clock, an ISO date string or None.
        self._clock = None

        # Vendor-managed inventory configurations, keyed by
        # (supplier_id, store_id, sku_id).
        self._vmi_configs = {}           # key -> config dict

        # Reported store consumption totals, keyed by
        # (store_id, sku_id, ISO day).
        self._store_consumption = {}     # key -> strict int EACH consumed

        # Reservation time-to-live bookkeeping (kept out of the PO and
        # allocation dictionaries so their responses stay unchanged).
        self._po_expires_at = {}          # po_id -> ISO date string
        self._allocation_expires_at = {}  # allocation_id -> ISO date string

        # Append-only, gap-free event outbox (seq 1..n) plus its read cursor.
        self._outbox = []                 # ordered event dicts
        self._outbox_acked_seq = 0        # highest acknowledged seq

        # Batch ids already submitted via ``submit_batch`` (uniqueness).
        self._batches = set()             # batch_ids already submitted

        # Request-scoped context for ledger movement audit metadata: the name
        # of the operation currently executing and its validated optional
        # ``occurred_at`` override (``None`` when the request omits it).
        self._active_op = None
        self._active_occurred_at = None

        # Pluggable allocation policies: one global policy plus optional
        # per-DC overrides (a DC override wins over the global default).
        self._global_allocation_policy = DEFAULT_ALLOCATION_POLICY
        self._dc_allocation_policies = {}   # dc_id -> policy string

        # SKU lifecycle (discontinuation) and substitution configuration.
        # Discontinued SKUs are kept out of the SKU master records so that
        # ``get_entity`` output stays unchanged.
        self._discontinued_skus = {}     # sku_id -> replacement sku id or None

        # Ordered substitution priority lists:
        # sku_id -> [{"sku_id": sub_sku_id, "ratio": strict int}, ...]
        self._substitutions = {}

        # Substitutions performed by each PO, kept out of the PO dictionaries
        # so ``get_po`` output stays stable.
        self._po_substitutions = {}      # po_id -> [substitution dict]

        # Automated replenishment planning: per (dc_id, sku_id) replenishment
        # policies and per (supplier_id, sku_id) contracted lead times.
        self._replenishment_policies = {}   # (dc_id, sku_id) -> policy dict
        self._supplier_lead_times = {}      # (supplier_id, sku_id) -> int

        # Bins & zones sub-ledger. Bins live inside a DC's AVAILABLE stock as
        # a pure allocation: ``put_away`` never touches the ledger, and any
        # deduction from ``DC:<dc_id>:AVAILABLE`` is taken from named bins
        # (ascending ``bin_id`` order) before it reaches UNASSIGNED stock.
        self._bins = {}                  # (dc_id, bin_id) -> bin record dict
        self._dc_bin_ids = {}            # dc_id -> sorted [bin_id, ...]

        # Full-state checkpoints, keyed by checkpoint_id. Each entry holds a
        # deeply isolated snapshot of every other attribute on the instance;
        # the checkpoint store itself is never part of a snapshot.
        self._checkpoints = {}

        self._ops = {
            "register_supplier": self._register_supplier,
            "register_dc": self._register_dc,
            "register_store": self._register_store,
            "register_sku": self._register_sku,
            "register_vendor_pack": self._register_vendor_pack,
            "set_sku_order_rules": self._set_sku_order_rules,
            "convert_uom": self._convert_uom,
            "get_entity": self._get_entity,
            "stock_in": self._stock_in,
            "stock_out": self._stock_out,
            "get_balance": self._get_balance,
            "export_ledger": self._export_ledger,
            "get_movement_meta": self._get_movement_meta,
            "get_balance_as_of": self._get_balance_as_of,
            "trace_movement": self._trace_movement,
            "set_store_dc_affinity": self._set_store_dc_affinity,
            "set_store_region": self._set_store_region,
            "set_store_currency": self._set_store_currency,
            "set_fx_rate": self._set_fx_rate,
            "register_price_list": self._register_price_list,
            "get_po_pricing": self._get_po_pricing,
            "set_supplier_credit": self._set_supplier_credit,
            "get_supplier_credit": self._get_supplier_credit,
            "submit_po": self._submit_po,
            "place_order": self._place_order,
            "set_allocation_policy": self._set_allocation_policy,
            "get_allocation_policy": self._get_allocation_policy,
            "get_po": self._get_po,
            "cancel_po": self._cancel_po,
            "amend_po": self._amend_po,
            "create_supplier_po": self._create_supplier_po,
            "acknowledge_supplier_po": self._acknowledge_supplier_po,
            "receive_supplier_goods": self._receive_supplier_goods,
            "receive_cross_dock": self._receive_cross_dock,
            "ingest_wms_dispatch": self._ingest_wms_dispatch,
            "ingest_store_receipt": self._ingest_store_receipt,
            "inject_balance_drift": self._inject_balance_drift,
            "reconcile_sku": self._reconcile_sku,
            "rebuild_projection": self._rebuild_projection,
            "initiate_dc_transfer": self._initiate_dc_transfer,
            "complete_dc_transfer": self._complete_dc_transfer,
            "get_transfer": self._get_transfer,
            "initiate_region_transfer": self._initiate_region_transfer,
            "complete_region_transfer": self._complete_region_transfer,
            "get_region_summary": self._get_region_summary,
            "allocate_fair_share": self._allocate_fair_share,
            "release_allocation": self._release_allocation,
            "receive_lot": self._receive_lot,
            "reserve_fefo_po": self._reserve_fefo_po,
            "quarantine_expired_lots": self._quarantine_expired_lots,
            "get_lot_trace": self._get_lot_trace,
            "recall_lot": self._recall_lot,
            "submit_cycle_count": self._submit_cycle_count,
            "get_atp": self._get_atp,
            "get_cross_dock_atp": self._get_cross_dock_atp,
            "record_store_discrepancy_receipt": (
                self._record_store_discrepancy_receipt
            ),
            "create_rma": self._create_rma,
            "dispose_rma": self._dispose_rma,
            "set_clock": self._set_clock,
            "get_clock": self._get_clock,
            "advance_clock": self._advance_clock,
            "set_vmi_config": self._set_vmi_config,
            "report_store_consumption": self._report_store_consumption,
            "vmi_replenish": self._vmi_replenish,
            "get_outbox": self._get_outbox,
            "ack_outbox": self._ack_outbox,
            "get_settlement": self._get_settlement,
            "submit_batch": self._submit_batch,
            "discontinue_sku": self._discontinue_sku,
            "set_substitution": self._set_substitution,
            "get_substitutable_atp": self._get_substitutable_atp,
            "register_bin": self._register_bin,
            "put_away": self._put_away,
            "get_bin_balance": self._get_bin_balance,
            "get_dc_bins_summary": self._get_dc_bins_summary,
            "set_replenishment_policy": self._set_replenishment_policy,
            "set_supplier_lead_time": self._set_supplier_lead_time,
            "run_replenishment": self._run_replenishment,
            "query_pos": self._query_pos,
            "query_movements": self._query_movements,
            "inventory_summary": self._inventory_summary,
            "get_system_stats": self._get_system_stats,
            "get_state_digest": self._get_state_digest,
            "export_ledger_paged": self._export_ledger_paged,
            "create_checkpoint": self._create_checkpoint,
            "restore_checkpoint": self._restore_checkpoint,
        }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def handle(self, request):
        """Process a single request dict and always return a response dict."""
        try:
            if type(request) is not dict:
                raise ApiError(INVALID_REQUEST, "request must be a dict")
            op = request.get("op")
            if type(op) is not str or not op.strip():
                raise ApiError(
                    INVALID_REQUEST, "'op' must be a non-empty string"
                )
            handler = self._ops.get(op)
            if handler is None:
                raise ApiError(UNKNOWN_OPERATION, "unknown operation '%s'" % op)
            # Cross-cutting actor authorization: validated and enforced
            # before the handler runs, so an unauthorized call has zero
            # ledger, credit or state side effects.
            if op in auth.MUTATING_OPS:
                actor = auth.parse_actor(request)
                self._authorize(op, request, actor)
            # Request-scoped audit context: an optional strict ISO
            # ``occurred_at`` stamps every movement this request records.
            occurred_at = self._request_occurred_at(request)
            self._active_op = op
            self._active_occurred_at = occurred_at
            try:
                return {"ok": True, "data": handler(request)}
            finally:
                self._active_op = None
                self._active_occurred_at = None
        except ApiError as exc:
            return exc.to_envelope()
        except Exception as exc:  # pragma: no cover - defensive safety net
            return {
                "ok": False,
                "error": {"code": INTERNAL_ERROR, "message": str(exc)},
            }

    # ------------------------------------------------------------------
    # Actor authorization
    # ------------------------------------------------------------------
    def _authorize(self, op, request, actor):
        """Reject ``op`` unless ``actor`` is permitted to perform it.

        Raises ``ApiError(FORBIDDEN, ...)`` without mutating anything.
        """
        actor_type, actor_id = actor

        if actor_type in auth.FULL_ACCESS_TYPES:
            return

        if actor_type == "STORE":
            if op not in auth.STORE_OPS:
                raise self._forbidden(op, actor)
            target = self._actor_store_target(op, request)
            if target is not None and target != actor_id:
                raise ApiError(
                    FORBIDDEN,
                    "store actor '%s' may not perform '%s' for store '%s'"
                    % (actor_id, op, target),
                )
            return

        if actor_type == "SUPPLIER":
            if op not in auth.SUPPLIER_OPS:
                raise self._forbidden(op, actor)
            target = self._actor_supplier_target(op, request)
            if target is not None and target != actor_id:
                raise ApiError(
                    FORBIDDEN,
                    "supplier actor '%s' may not perform '%s' for supplier "
                    "'%s'" % (actor_id, op, target),
                )
            return

        if actor_type == "WMS":
            if op not in auth.WMS_OPS:
                raise self._forbidden(op, actor)
            return

        raise self._forbidden(op, actor)

    @staticmethod
    def _forbidden(op, actor):
        actor_type, actor_id = actor
        return ApiError(
            FORBIDDEN,
            "actor of type '%s' ('%s') is not permitted to perform '%s'"
            % (actor_type, actor_id, op),
        )

    def _actor_store_target(self, op, request):
        """Return the owning store id targeted by ``op``, or ``None``."""
        if op in ("cancel_po", "amend_po", "ingest_store_receipt"):
            po_id = request.get("po_id")
            if type(po_id) is not str:
                return None
            po = self._pos.get(po_id.strip())
            if po is None:
                return None
            return po["store_id"]
        store_id = request.get("store_id")
        if type(store_id) is not str:
            return None
        store_id = store_id.strip()
        return store_id or None

    def _actor_supplier_target(self, op, request):
        """Return the supplier id targeted by ``op``, or ``None``."""
        if op in (
            "acknowledge_supplier_po",
            "receive_supplier_goods",
            "receive_cross_dock",
        ):
            spo_id = request.get("spo_id")
            if type(spo_id) is not str:
                return None
            spo = self._supplier_pos.get(spo_id.strip())
            if spo is None:
                return None
            return spo["supplier_id"]
        supplier_id = request.get("supplier_id")
        if type(supplier_id) is not str:
            return None
        supplier_id = supplier_id.strip()
        return supplier_id or None

    # ------------------------------------------------------------------
    # Master data registration
    # ------------------------------------------------------------------
    def _register_supplier(self, request):
        supplier_id = require_nonempty_str(request, "supplier_id")
        name = require_nonempty_str(request, "name")
        self._ensure_unique(self._suppliers, supplier_id, "supplier", "supplier_id")

        entity = {"supplier_id": supplier_id, "name": name}
        self._suppliers[supplier_id] = entity
        return dict(entity)

    def _register_dc(self, request):
        dc_id = require_nonempty_str(request, "dc_id")
        name = require_nonempty_str(request, "name")
        region = require_nonempty_str(request, "region")
        self._ensure_unique(self._dcs, dc_id, "dc", "dc_id")

        entity = {"dc_id": dc_id, "name": name, "region": region}
        self._dcs[dc_id] = entity
        return dict(entity)

    def _register_store(self, request):
        store_id = require_nonempty_str(request, "store_id")
        name = require_nonempty_str(request, "name")
        tier = require_choice(request, "tier", TIERS)
        credit_limit = require_int(request, "credit_limit", minimum=0)
        self._ensure_unique(self._stores, store_id, "store", "store_id")

        entity = {
            "store_id": store_id,
            "name": name,
            "tier": tier,
            "credit_limit": credit_limit,
        }
        self._stores[store_id] = entity
        return dict(entity)

    def _register_sku(self, request):
        sku_id = require_nonempty_str(request, "sku_id")
        name = require_nonempty_str(request, "name")
        supplier_id = require_nonempty_str(request, "supplier_id")
        units_per_case = require_int(request, "units_per_case", minimum=1)
        cases_per_pallet = require_int(request, "cases_per_pallet", minimum=1)
        self._ensure_unique(self._skus, sku_id, "sku", "sku_id")

        if supplier_id not in self._suppliers:
            raise ApiError(
                NOT_FOUND, "unknown supplier_id '%s'" % supplier_id
            )

        entity = {
            "sku_id": sku_id,
            "name": name,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._skus[sku_id] = entity
        return dict(entity)

    def _register_vendor_pack(self, request):
        sku_id = require_nonempty_str(request, "sku_id")
        supplier_id = require_nonempty_str(request, "supplier_id")
        units_per_case = require_int(request, "units_per_case", minimum=1)
        cases_per_pallet = require_int(request, "cases_per_pallet", minimum=1)

        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if supplier_id not in self._suppliers:
            raise ApiError(
                NOT_FOUND, "unknown supplier_id '%s'" % supplier_id
            )

        # A pack configuration already exists for every SKU's default
        # registered supplier, so that pair is always a duplicate.
        if supplier_id == sku["supplier_id"]:
            raise ApiError(
                DUPLICATE_ID,
                "sku '%s' already has a pack configuration for its default "
                "supplier '%s'" % (sku_id, supplier_id),
            )
        if (sku_id, supplier_id) in self._vendor_packs:
            raise ApiError(
                DUPLICATE_ID,
                "vendor pack for (sku '%s', supplier '%s') already exists"
                % (sku_id, supplier_id),
            )

        pack = {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._vendor_packs[(sku_id, supplier_id)] = pack
        return dict(pack)

    # ------------------------------------------------------------------
    # Order multiples (per SKU) and minimum order quantities (per pair)
    # ------------------------------------------------------------------
    def _set_sku_order_rules(self, request):
        """Configure a SKU's order multiple and/or a supplier MOQ.

        Both settings are independent: supplying one preserves the other.
        Defaults are an order multiple of 1 and no configured MOQ.
        """
        sku_id = require_nonempty_str(request, "sku_id")
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        has_multiple = "order_multiple_each" in request
        has_supplier = "supplier_id" in request
        has_moq = "moq_each" in request

        if has_supplier != has_moq:
            raise ApiError(
                VALIDATION_ERROR,
                "'supplier_id' and 'moq_each' must be provided together",
            )
        if not has_multiple and not has_supplier:
            raise ApiError(
                VALIDATION_ERROR,
                "at least one of 'order_multiple_each' or ('supplier_id', "
                "'moq_each') must be provided",
            )

        new_multiple = None
        if has_multiple:
            new_multiple = require_int(
                request, "order_multiple_each", minimum=1
            )

        supplier_id = None
        new_moq = None
        if has_supplier:
            supplier_id = require_nonempty_str(request, "supplier_id")
            # Validates the default supplier / registered vendor pack.
            self._resolve_pack(sku, supplier_id)
            new_moq = require_int(request, "moq_each", minimum=1)

        # All checks passed: commit the configured rules.
        if new_multiple is not None:
            self._order_multiples[sku_id] = new_multiple
        if supplier_id is not None:
            self._supplier_moqs[(sku_id, supplier_id)] = new_moq

        supplier_moqs = {}
        for (rule_sku_id, rule_supplier_id), moq_each in (
            self._supplier_moqs.items()
        ):
            if rule_sku_id == sku_id:
                supplier_moqs[rule_supplier_id] = moq_each

        return {
            "sku_id": sku_id,
            "order_multiple_each": self._order_multiple_each(sku_id),
            "supplier_moqs": supplier_moqs,
        }

    def _order_multiple_each(self, sku_id):
        """Return a SKU's configured order multiple (default 1)."""
        return self._order_multiples.get(sku_id, 1)

    def _supplier_moq_each(self, sku_id, supplier_id):
        """Return the MOQ for ``(sku_id, supplier_id)``, or ``None``."""
        return self._supplier_moqs.get((sku_id, supplier_id))

    # ------------------------------------------------------------------
    # SKU lifecycle (discontinuation) and substitution configuration
    # ------------------------------------------------------------------
    def _is_discontinued(self, sku_id):
        """Return ``True`` when ``sku_id`` has been discontinued."""
        return sku_id in self._discontinued_skus

    def _substitutes_for(self, sku_id):
        """Return the ordered substitution list configured for ``sku_id``."""
        return self._substitutions.get(sku_id, [])

    def _discontinue_sku(self, request):
        """Mark a SKU ``DISCONTINUED`` with an optional replacement SKU."""
        sku_id = require_nonempty_str(request, "sku_id")

        raw_replacement = request.get("replacement_sku_id")
        replacement_sku_id = None
        if raw_replacement is not None:
            replacement_sku_id = require_nonempty_str(
                request, "replacement_sku_id"
            )

        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if sku_id in self._discontinued_skus:
            raise ApiError(
                INVALID_STATE,
                "sku '%s' is already DISCONTINUED" % sku_id,
            )

        if replacement_sku_id is not None:
            if replacement_sku_id == sku_id:
                raise ApiError(
                    VALIDATION_ERROR,
                    "sku '%s' cannot be its own replacement" % sku_id,
                )
            if replacement_sku_id not in self._skus:
                raise ApiError(
                    NOT_FOUND,
                    "unknown replacement_sku_id '%s'" % replacement_sku_id,
                )
            if replacement_sku_id in self._discontinued_skus:
                raise ApiError(
                    INVALID_STATE,
                    "replacement sku '%s' is already DISCONTINUED"
                    % replacement_sku_id,
                )

        # All checks passed: commit the lifecycle transition.
        self._discontinued_skus[sku_id] = replacement_sku_id
        return {
            "sku_id": sku_id,
            "status": "DISCONTINUED",
            "replacement_sku_id": replacement_sku_id,
        }

    def _set_substitution(self, request):
        """Define the ordered substitution priority list for ``sku_id``."""
        sku_id = require_nonempty_str(request, "sku_id")
        raw_substitutes = require_key(request, "substitutes")

        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if type(raw_substitutes) is not list or not raw_substitutes:
            raise ApiError(
                VALIDATION_ERROR, "'substitutes' must be a non-empty list"
            )

        parsed = []
        seen = set()
        for index, entry in enumerate(raw_substitutes):
            if type(entry) is not dict:
                raise ApiError(
                    VALIDATION_ERROR, "substitutes[%d] must be a dict" % index
                )
            sub_sku_id = require_nonempty_str(entry, "sku_id")
            ratio = require_int(entry, "ratio", minimum=1)

            if sub_sku_id == sku_id:
                raise ApiError(
                    VALIDATION_ERROR,
                    "sku '%s' cannot substitute for itself" % sku_id,
                )
            if sub_sku_id in seen:
                raise ApiError(
                    VALIDATION_ERROR,
                    "substitutes contains duplicate sku_id '%s'" % sub_sku_id,
                )
            if sub_sku_id not in self._skus:
                raise ApiError(
                    NOT_FOUND, "unknown substitute sku_id '%s'" % sub_sku_id
                )
            if sub_sku_id in self._discontinued_skus:
                raise ApiError(
                    INVALID_STATE,
                    "substitute sku '%s' is DISCONTINUED" % sub_sku_id,
                )
            seen.add(sub_sku_id)
            parsed.append({"sku_id": sub_sku_id, "ratio": ratio})

        # All checks passed: replace any prior priority list.
        self._substitutions[sku_id] = [dict(entry) for entry in parsed]
        return {
            "sku_id": sku_id,
            "substitutes": [dict(entry) for entry in parsed],
        }

    def _get_substitutable_atp(self, request):
        """Read-only substitute-inclusive ATP for a DC/SKU (no mutation)."""
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")

        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        available_bucket = dc_available_bucket(dc_id)

        direct_available_each = 0
        if (
            sku_id not in self._discontinued_skus
            and (dc_id, sku_id) not in self._frozen_locations
        ):
            direct_available_each = self._balances.get(
                (available_bucket, sku_id), 0
            )
            if direct_available_each < 0:
                direct_available_each = 0

        substitute_available_equiv_each = 0
        for entry in self._substitutes_for(sku_id):
            sub_sku_id = entry["sku_id"]
            if sub_sku_id in self._discontinued_skus:
                continue
            if (dc_id, sub_sku_id) in self._frozen_locations:
                continue
            available_sub = self._balances.get(
                (available_bucket, sub_sku_id), 0
            )
            if available_sub <= 0:
                continue
            substitute_available_equiv_each += available_sub // entry["ratio"]

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "direct_available_each": direct_available_each,
            "substitute_available_equiv_each": (
                substitute_available_equiv_each
            ),
            "total_available_equiv_each": (
                direct_available_each + substitute_available_equiv_each
            ),
        }

    # ------------------------------------------------------------------
    # Vendor pack resolution (per-supplier case / pallet configurations)
    # ------------------------------------------------------------------
    @staticmethod
    def _optional_supplier_id(request):
        """Return an optional ``supplier_id`` override, or ``None``."""
        raw = request.get("supplier_id")
        if raw is None:
            return None
        return require_nonempty_str(request, "supplier_id")

    def _resolve_pack(self, sku, supplier_id):
        """Return ``(units_per_case, cases_per_pallet)`` for ``supplier_id``.

        ``None`` (or the SKU's default supplier) resolves to the SKU's own
        registered pack sizes; any other supplier must own a registered
        vendor pack for this SKU.
        """
        if supplier_id is None or supplier_id == sku["supplier_id"]:
            return sku["units_per_case"], sku["cases_per_pallet"]

        sku_id = sku["sku_id"]
        pack = self._vendor_packs.get((sku_id, supplier_id))
        if pack is not None:
            return pack["units_per_case"], pack["cases_per_pallet"]

        if supplier_id not in self._suppliers:
            raise ApiError(
                NOT_FOUND, "unknown supplier_id '%s'" % supplier_id
            )
        raise ApiError(
            VALIDATION_ERROR,
            "supplier '%s' has no pack configuration for sku '%s'"
            % (supplier_id, sku_id),
        )

    # ------------------------------------------------------------------
    # UOM conversion
    # ------------------------------------------------------------------
    def _convert_uom(self, request):
        sku_id = require_nonempty_str(request, "sku_id")
        unit = require_choice(request, "unit", UOM_UNITS)
        quantity = require_int(request, "quantity", minimum=1)
        supplier_id = self._optional_supplier_id(request)

        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        units_per_case, cases_per_pallet = self._resolve_pack(sku, supplier_id)
        quantity_each = self._to_each_pack(
            units_per_case, cases_per_pallet, quantity, unit
        )

        return {"sku_id": sku_id, "quantity_each": quantity_each, "unit": "EACH"}

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------
    def _get_entity(self, request):
        entity_type = require_choice(
            request, "entity_type", ("supplier", "dc", "store", "sku")
        )
        entity_id = require_key(request, "id")
        if type(entity_id) is not str:
            raise ApiError(INVALID_REQUEST, "'id' must be a string")
        entity_id = entity_id.strip()
        if not entity_id:
            raise ApiError(INVALID_REQUEST, "'id' must be a non-empty string")

        registry = {
            "supplier": self._suppliers,
            "dc": self._dcs,
            "store": self._stores,
            "sku": self._skus,
        }[entity_type]

        entity = registry.get(entity_id)
        if entity is None:
            raise ApiError(
                NOT_FOUND, "unknown %s '%s'" % (entity_type, entity_id)
            )
        return dict(entity)

    # ------------------------------------------------------------------
    # Stock ledger (append-only, double-entry)
    # ------------------------------------------------------------------
    def _stock_in(self, request):
        return self._record_movement(request, direction="in")

    def _stock_out(self, request):
        return self._record_movement(request, direction="out")

    def _record_movement(self, request, direction):
        movement_id = require_nonempty_str(request, "movement_id")
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)

        if movement_id in self._movement_ids:
            raise ApiError(
                DUPLICATE_ID,
                "movement_id '%s' is already recorded" % movement_id,
            )
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        quantity_each = self._to_each(sku, quantity, unit)
        dc_bucket = dc_available_bucket(dc_id)

        if direction == "in":
            from_bucket = EXTERNAL_VENDOR_BUCKET
            to_bucket = dc_bucket
        else:
            from_bucket = dc_bucket
            to_bucket = OUTBOUND_CONSUMED_BUCKET
            available = self._balances.get((dc_bucket, sku_id), 0)
            if available - quantity_each < 0:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "insufficient stock in '%s' for sku '%s': have %d, need %d"
                    % (dc_bucket, sku_id, available, quantity_each),
                )

        record = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

        # Append-only commit: no prior record is ever edited or removed.
        self._add_movement(record, movement_id)
        self._apply_delta(from_bucket, sku_id, -quantity_each)
        self._apply_delta(to_bucket, sku_id, quantity_each)

        return dict(record)

    def _get_balance(self, request):
        bucket = require_nonempty_str(request, "bucket")
        sku_id = require_nonempty_str(request, "sku_id")
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "quantity_each": self._balances.get((bucket, sku_id), 0),
        }

    def _export_ledger(self, request):
        return {"movements": [dict(record) for record in self._movements]}

    def _get_movement_meta(self, request):
        movement_id = require_nonempty_str(request, "movement_id")
        meta = self._movement_meta.get(movement_id)
        if meta is None:
            raise ApiError(
                NOT_FOUND, "unknown movement_id '%s'" % movement_id
            )
        return {
            "movement_id": meta["movement_id"],
            "from_bucket": meta["from_bucket"],
            "to_bucket": meta["to_bucket"],
            "sku_id": meta["sku_id"],
            "quantity_each": meta["quantity_each"],
            "occurred_at": meta["occurred_at"],
            "cause_ref": dict(meta["cause_ref"]),
        }

    def _get_balance_as_of(self, request):
        """Replay business-time-stamped movements up to ``as_of_date``."""
        bucket = require_nonempty_str(request, "bucket")
        sku_id = require_nonempty_str(request, "sku_id")
        as_of_date = require_iso_date(request, "as_of_date")

        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        # Indexed by (bucket, sku_id) and business time, so the query only
        # touches movements of this bucket/SKU instead of the whole ledger.
        # Movements with no business-time stamp are outside business time and
        # never contribute to a point-in-time balance.
        total = self._as_of_total(bucket, sku_id, as_of_date)

        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quantity_each": total,
        }

    def _index_as_of_delta(self, bucket, sku_id, occurred_at, delta):
        """Record one business-time movement delta in the as-of index.

        Entries are kept sorted by ``occurred_at`` with parallel prefix sums,
        so point-in-time balances resolve with a binary search.
        """
        if occurred_at is None or delta == 0:
            return
        key = (bucket, sku_id)
        entry = self._as_of_index.get(key)
        if entry is None:
            entry = {"dates": [], "deltas": [], "prefix": []}
            self._as_of_index[key] = entry
        dates = entry["dates"]
        deltas = entry["deltas"]
        pos = bisect.bisect_left(dates, occurred_at)
        if pos < len(dates) and dates[pos] == occurred_at:
            deltas[pos] += delta
        else:
            dates.insert(pos, occurred_at)
            deltas.insert(pos, delta)
        prefix = entry["prefix"]
        del prefix[pos:]
        running = prefix[pos - 1] if pos > 0 else 0
        for index in range(pos, len(deltas)):
            running += deltas[index]
            prefix.append(running)

    def _as_of_total(self, bucket, sku_id, as_of_date):
        """Sum indexed deltas for one bucket/SKU on or before ``as_of_date``."""
        entry = self._as_of_index.get((bucket, sku_id))
        if not entry:
            return 0
        pos = bisect.bisect_right(entry["dates"], as_of_date)
        if pos <= 0:
            return 0
        return entry["prefix"][pos - 1]

    # ------------------------------------------------------------------
    # System stats & paged ledger export (scale / performance budget)
    # ------------------------------------------------------------------
    def _get_system_stats(self, request):
        """Read-only O(1) counts of the registered entities and logs."""
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        return {
            "stores_count": len(self._stores),
            "dcs_count": len(self._dcs),
            "skus_count": len(self._skus),
            "pos_count": len(self._pos),
            "movements_count": len(self._movements),
            "outbox_count": len(self._outbox),
        }

    def _get_state_digest(self, request):
        """Read-only, deterministic digest of the observable system state.

        Every mapping is emitted in ascending key order and zero-valued
        entries are omitted, so two systems that converged on the same
        financial / inventory / lifecycle state produce byte-identical
        digests regardless of the order in which their events arrived.
        """
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)

        balances = {}
        for (bucket, sku_id), quantity_each in self._balances.items():
            if not bucket.startswith(INTERNAL_BUCKET_PREFIXES):
                continue
            if quantity_each == 0:
                continue
            balances["%s|%s" % (bucket, sku_id)] = quantity_each

        credit_used = {}
        for (store_id, supplier_id), amount in self._credit_used.items():
            if amount == 0:
                continue
            credit_used["%s|%s" % (store_id, supplier_id)] = amount

        po_statuses = {}
        for po_id, po in self._pos.items():
            po_statuses[po_id] = po["status"]

        return {
            "balances": {
                key: balances[key] for key in sorted(balances)
            },
            "credit_used": {
                key: credit_used[key] for key in sorted(credit_used)
            },
            "po_statuses": {
                key: po_statuses[key] for key in sorted(po_statuses)
            },
            "outbox_count": len(self._outbox),
            "movement_count": len(self._movements),
        }

    @staticmethod
    def _parse_ledger_cursor(request):
        """Return the non-negative integer ledger cursor (``0`` by default)."""
        raw = request.get("cursor")
        if raw is None:
            return 0
        if type(raw) is not str:
            raise ApiError(VALIDATION, "'cursor' must be a string")
        cursor = raw.strip()
        if not cursor:
            raise ApiError(
                VALIDATION, "'cursor' must be a non-empty string"
            )
        if not _SIGNED_INT_RE.match(cursor):
            raise ApiError(
                VALIDATION,
                "'cursor' must be the string form of a ledger sequence "
                "number",
            )
        value = int(cursor)
        if value < 0:
            raise ApiError(
                VALIDATION, "'cursor' must be >= 0"
            )
        return value

    def _export_ledger_paged(self, request):
        """Return one deterministic page of ledger movements, ascending seq."""
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        limit = require_int(request, "limit", minimum=1)
        cursor = self._parse_ledger_cursor(request)

        total = len(self._movements)
        page = []
        if cursor < total:
            end = cursor + limit
            if end > total:
                end = total
            # Only the requested slice is copied, never the whole ledger.
            page = [dict(record) for record in self._movements[cursor:end]]

        next_cursor = None
        if page and cursor + len(page) < total:
            next_cursor = str(cursor + len(page))

        return {
            "movements": page,
            "next_cursor": next_cursor,
            "total_movements": total,
        }

    def _trace_movement(self, request):
        """Return the causal lineage share ``movement_id``'s entity id."""
        movement_id = require_nonempty_str(request, "movement_id")
        meta = self._movement_meta.get(movement_id)
        if meta is None:
            raise ApiError(
                NOT_FOUND, "unknown movement_id '%s'" % movement_id
            )

        entity_id = meta["cause_ref"]["id"]
        chain = []
        for record in self._movements:
            current_id = record["movement_id"]
            other = self._movement_meta.get(current_id)
            if other is None or other["cause_ref"]["id"] != entity_id:
                continue
            chain.append(
                {
                    "movement_id": current_id,
                    "op": other["cause_ref"]["op"],
                    "from_bucket": other["from_bucket"],
                    "to_bucket": other["to_bucket"],
                    "quantity_each": other["quantity_each"],
                    "occurred_at": other["occurred_at"],
                }
            )
            if current_id == movement_id:
                break

        return {
            "movement_id": movement_id,
            "entity_id": entity_id,
            "chain": chain,
        }

    # ------------------------------------------------------------------
    # Store -> DC affinity (multi-DC routing preferences)
    # ------------------------------------------------------------------
    def _set_store_dc_affinity(self, request):
        store_id = require_nonempty_str(request, "store_id")
        raw_priority = require_key(request, "dc_priority")

        if store_id not in self._stores:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)
        if type(raw_priority) is not list or not raw_priority:
            raise ApiError(
                VALIDATION_ERROR, "'dc_priority' must be a non-empty list"
            )

        priority = []
        seen = set()
        for index, entry in enumerate(raw_priority):
            if type(entry) is not str:
                raise ApiError(
                    VALIDATION_ERROR,
                    "dc_priority[%d] must be a string" % index,
                )
            dc_id = entry.strip()
            if not dc_id:
                raise ApiError(
                    VALIDATION_ERROR,
                    "dc_priority[%d] must be a non-empty string" % index,
                )
            if dc_id in seen:
                raise ApiError(
                    VALIDATION_ERROR,
                    "dc_priority contains duplicate dc_id '%s'" % dc_id,
                )
            if dc_id not in self._dcs:
                raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
            seen.add(dc_id)
            priority.append(dc_id)

        # Replace any prior priority list for this store.
        self._store_dc_affinity[store_id] = priority
        return {"store_id": store_id, "dc_priority": list(priority)}

    # ------------------------------------------------------------------
    # Store region assignment (regional partitioning)
    # ------------------------------------------------------------------
    def _set_store_region(self, request):
        """Assign (or re-assign) the region a store is served from.

        Stores without an assignment stay unrestricted, preserving the
        behaviour of every earlier operation.
        """
        store_id = require_nonempty_str(request, "store_id")
        region = require_nonempty_str(request, "region")

        if store_id not in self._stores:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)

        self._store_regions[store_id] = region
        return {"store_id": store_id, "region": region}

    def _store_region(self, store_id):
        """Return a store's assigned region, or ``None`` when unrestricted."""
        return self._store_regions.get(store_id)

    def _dc_region(self, dc_id):
        """Return the registered region of ``dc_id``."""
        dc = self._dcs.get(dc_id)
        if dc is None:
            return None
        return dc["region"]

    def _store_region_blocker(self, store_id, dc_id):
        """Return a rejection message when ``dc_id`` may not serve ``store_id``.

        ``None`` means the pair is regionally compatible: either the store has
        no assigned region, or the DC belongs to the store's region.
        """
        store_region = self._store_region(store_id)
        if store_region is None:
            return None
        dc_region = self._dc_region(dc_id)
        if dc_region == store_region:
            return None
        return (
            "dc '%s' is in region '%s' but store '%s' is assigned to region "
            "'%s' (pass allow_cross_region: true to override)"
            % (dc_id, dc_region, store_id, store_region)
        )

    # ------------------------------------------------------------------
    # Multi-currency: store currency, FX rates and price lists
    # ------------------------------------------------------------------
    @staticmethod
    def _require_currency(request, field):
        """Return a non-empty currency code string for ``field``."""
        value = require_key(request, field)
        if type(value) is not str:
            raise ApiError(VALIDATION_ERROR, "'%s' must be a string" % field)
        stripped = value.strip()
        if not stripped:
            raise ApiError(
                VALIDATION_ERROR,
                "'%s' must be a non-empty currency code" % field,
            )
        return stripped

    def _store_currency(self, store_id):
        """Return a store's currency (``"USD"`` unless reassigned)."""
        return self._store_currencies.get(store_id, BASE_CURRENCY)

    def _set_store_currency(self, request):
        """Assign the currency a store's price lists and POs are priced in."""
        store_id = require_nonempty_str(request, "store_id")
        currency = self._require_currency(request, "currency")

        if store_id not in self._stores:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)

        self._store_currencies[store_id] = currency
        return {"store_id": store_id, "currency": currency}

    # -- FX rates ------------------------------------------------------
    def _set_fx_rate(self, request):
        """Register a parts-per-million exchange rate for a currency pair."""
        from_currency = self._require_currency(request, "from_currency")
        to_currency = self._require_currency(request, "to_currency")
        rate_ppm = require_int(request, "rate_ppm", minimum=1)
        effective_date = require_iso_date(request, "effective_date")

        self._fx_rate_seq += 1
        entry = {
            "from_currency": from_currency,
            "to_currency": to_currency,
            "rate_ppm": rate_ppm,
            "effective_date": effective_date,
            "seq": self._fx_rate_seq,
        }
        self._fx_rates.setdefault(
            (from_currency, to_currency), []
        ).append(entry)
        return {
            "from_currency": from_currency,
            "to_currency": to_currency,
            "rate_ppm": rate_ppm,
            "effective_date": effective_date,
        }

    def _effective_rate_ppm(self, from_currency, to_currency, as_of_date):
        """Return the effective ``rate_ppm`` for a currency pair.

        Identical currencies always convert at exactly ``1_000_000``. When
        ``as_of_date`` is available the latest registered rate whose
        ``effective_date`` is on or before it wins (ties are broken by the
        most recent registration); without a date the most recently
        registered rate for the pair wins.
        """
        if from_currency == to_currency:
            return PPM_SCALE
        entries = self._fx_rates.get((from_currency, to_currency))
        if not entries:
            raise ApiError(
                NOT_FOUND,
                "no FX rate registered for '%s' -> '%s'"
                % (from_currency, to_currency),
            )
        if as_of_date is None:
            best = max(entries, key=lambda entry: entry["seq"])
            return best["rate_ppm"]
        candidates = [
            entry
            for entry in entries
            if entry["effective_date"] <= as_of_date
        ]
        if not candidates:
            raise ApiError(
                NOT_FOUND,
                "no FX rate effective for '%s' -> '%s' on or before %s"
                % (from_currency, to_currency, as_of_date),
            )
        best = max(
            candidates,
            key=lambda entry: (entry["effective_date"], entry["seq"]),
        )
        return best["rate_ppm"]

    def _order_fx_rate_ppm(self, currency):
        """Return the FX rate applying to an order placed right now."""
        return self._effective_rate_ppm(
            currency, BASE_CURRENCY, self._active_occurred_at
        )

    @staticmethod
    def _to_base_amount(amount, rate_ppm):
        """Convert an order-currency amount into USD (floor division)."""
        return (amount * rate_ppm) // PPM_SCALE

    # -- Price lists ---------------------------------------------------
    def _register_price_list(self, request):
        """Register (or overwrite) a unit price for a SKU/supplier/currency."""
        sku_id = require_nonempty_str(request, "sku_id")
        supplier_id = require_nonempty_str(request, "supplier_id")
        currency = self._require_currency(request, "currency")
        unit_price = require_int(request, "unit_price", minimum=0)

        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if supplier_id not in self._suppliers:
            raise ApiError(
                NOT_FOUND, "unknown supplier_id '%s'" % supplier_id
            )

        self._price_lists[(sku_id, supplier_id, currency)] = unit_price
        return {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "currency": currency,
            "unit_price": unit_price,
        }

    def _price_for(self, explicit_price, sku_id, supplier_id, currency):
        """Resolve the unit price of one ``(sku, supplier)`` order line.

        An explicitly supplied ``unit_price`` always wins; otherwise the
        registered price list for the store's currency applies.
        """
        if explicit_price is not None:
            return explicit_price
        price = self._price_lists.get((sku_id, supplier_id, currency))
        if price is None:
            raise ApiError(
                NOT_FOUND,
                "no price list entry for sku '%s' and supplier '%s' in "
                "currency '%s'" % (sku_id, supplier_id, currency),
            )
        return price

    # -- PO pricing snapshots -----------------------------------------
    def _build_pricing(
        self, currency, supplier_original_costs, pair_prices, rate_ppm
    ):
        """Build one PO's FX-locked pricing snapshot.

        The USD base cost is the strict floor of the order-currency total
        converted at ``rate_ppm``; that base cost is split across the touched
        supplier buckets so that the per-supplier charges always sum exactly
        to the PO's ``base_total_cost``.
        """
        original_total = 0
        for cost in supplier_original_costs.values():
            original_total += cost
        base_total, base_split = self._base_charge_split(
            original_total, rate_ppm, supplier_original_costs
        )
        return {
            "currency": currency,
            "original_total_cost": original_total,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": base_total,
            "fx_rate_ppm": rate_ppm,
            "supplier_base_costs": base_split,
            "pair_prices": dict(pair_prices),
        }

    def _base_charge_split(self, original_total, rate_ppm, supplier_costs):
        """Split ``original_total``'s USD base cost across supplier buckets."""
        base_total = self._to_base_amount(original_total, rate_ppm)
        items = [
            (supplier_id, cost)
            for supplier_id, cost in supplier_costs.items()
            if cost > 0
        ]
        if not items:
            return base_total, {}
        if len(items) == 1:
            return base_total, {items[0][0]: base_total}

        split = {}
        assigned = 0
        for supplier_id, cost in items:
            amount = self._to_base_amount(cost, rate_ppm)
            split[supplier_id] = amount
            assigned += amount
        residual = base_total - assigned
        if residual > 0:
            # Deterministic: the largest original-currency charge (ties
            # resolved by first-seen order) absorbs the rounding residual.
            target = max(items, key=lambda item: item[1])[0]
            split[target] = split[target] + residual
        return base_total, split

    def _record_po_pricing(self, po_id, pricing, original_total=None,
                           base_total=None):
        """Store a PO's locked pricing snapshot (out of the PO dict)."""
        original = (
            pricing["original_total_cost"]
            if original_total is None
            else original_total
        )
        base = (
            pricing["base_total_cost"] if base_total is None else base_total
        )
        self._po_pricing[po_id] = {
            "currency": pricing["currency"],
            "original_total_cost": original,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": base,
            "fx_rate_ppm": pricing["fx_rate_ppm"],
            "supplier_base_costs": dict(
                pricing.get("supplier_base_costs") or {}
            ),
        }
        self._po_pair_prices[po_id] = dict(pricing.get("pair_prices") or {})

    def _po_pricing_record(self, po_id, po=None):
        """Return the locked pricing snapshot for ``po_id``."""
        pricing = self._po_pricing.get(po_id)
        if pricing is not None:
            return dict(pricing)
        total = 0 if po is None else po.get("total_cost", 0)
        return {
            "currency": BASE_CURRENCY,
            "original_total_cost": total,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": total,
            "fx_rate_ppm": PPM_SCALE,
        }

    def _get_po_pricing(self, request):
        """Read-only FX pricing snapshot of one purchase order."""
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        po_id = require_nonempty_str(request, "po_id")

        po = self._pos.get(po_id)
        if po is None:
            raise ApiError(NOT_FOUND, "unknown po_id '%s'" % po_id)

        pricing = self._po_pricing_record(po_id, po)
        return {
            "po_id": po_id,
            "currency": pricing["currency"],
            "original_total_cost": pricing["original_total_cost"],
            "base_currency": pricing["base_currency"],
            "base_total_cost": pricing["base_total_cost"],
            "fx_rate_ppm": pricing["fx_rate_ppm"],
        }

    @staticmethod
    def _supplier_costs_from_lines(
        lines, breakdown_by_sku, pair_prices, fallback_price
    ):
        """Sum each supplier's order-currency cost from current PO lines."""
        costs = {}
        for line in lines:
            sku_id = line["sku_id"]
            remaining = line["quantity_each"]
            breakdown = breakdown_by_sku.get(sku_id) or {}
            for supplier_id, each in breakdown.items():
                if remaining <= 0:
                    break
                take = each if each < remaining else remaining
                if take <= 0:
                    continue
                price = pair_prices.get((sku_id, supplier_id), fallback_price)
                costs[supplier_id] = (
                    costs.get(supplier_id, 0) + take * price
                )
                remaining -= take
        return costs

    # ------------------------------------------------------------------
    # Store credit, enforced independently per (store_id, supplier_id)
    # ------------------------------------------------------------------
    def _credit_limit_for(self, store_id, supplier_id):
        """Return the effective credit limit for a (store, supplier) pair.

        An explicit ``set_supplier_credit`` override wins; otherwise the
        store's registered ``credit_limit`` applies.
        """
        override = self._supplier_credit_limits.get((store_id, supplier_id))
        if override is not None:
            return override
        store = self._stores.get(store_id)
        if store is None:
            return 0
        return store["credit_limit"]

    def _credit_used_for(self, store_id, supplier_id):
        """Return the credit currently consumed by a (store, supplier)."""
        return self._credit_used.get((store_id, supplier_id), 0)

    def _store_credit_used_total(self, store_id):
        """Sum of credit used across every supplier bucket of a store."""
        total = 0
        for (entry_store_id, _supplier_id), used in self._credit_used.items():
            if entry_store_id == store_id:
                total += used
        return total

    def _charge_credit(self, store_id, supplier_id, amount):
        """Add ``amount`` to one (store, supplier) credit bucket."""
        if amount <= 0:
            return
        key = (store_id, supplier_id)
        self._credit_used[key] = self._credit_used.get(key, 0) + amount

    def _refund_credit(self, store_id, supplier_id, amount):
        """Refund ``amount`` from one bucket, floored at ``0``."""
        if amount <= 0:
            return
        key = (store_id, supplier_id)
        used = self._credit_used.get(key, 0) - amount
        if used < 0:
            used = 0
        self._credit_used[key] = used

    def _check_supplier_credit(self, store_id, supplier_id, cost):
        """Reject when ``cost`` exceeds the pair's remaining headroom."""
        used = self._credit_used_for(store_id, supplier_id)
        limit = self._credit_limit_for(store_id, supplier_id)
        if used + cost > limit:
            raise ApiError(
                CREDIT_LIMIT_EXCEEDED,
                "credit limit exceeded for store '%s' and supplier '%s': "
                "used %d, cost %d, limit %d"
                % (store_id, supplier_id, used, cost, limit),
            )

    def _check_credit_costs(self, store_id, supplier_costs):
        """Atomically check every touched supplier bucket's headroom."""
        for supplier_id, cost in supplier_costs.items():
            self._check_supplier_credit(store_id, supplier_id, cost)

    def _charge_credit_costs(self, store_id, po_id, supplier_costs):
        """Charge every supplier bucket and remember the PO's charges."""
        charges = self._po_credit_charges.setdefault(po_id, {})
        for supplier_id, cost in supplier_costs.items():
            if cost <= 0:
                continue
            self._charge_credit(store_id, supplier_id, cost)
            charges[supplier_id] = charges.get(supplier_id, 0) + cost

    def _refund_po_credit(self, po_id, po):
        """Refund the exact bucket(s) charged for ``po_id`` (floored at 0).

        Returns the total amount refunded before flooring.
        """
        charges = self._po_credit_charges.pop(po_id, None)
        if not charges:
            return 0
        store_id = po["store_id"]
        refunded = 0
        for supplier_id, amount in charges.items():
            if amount <= 0:
                continue
            self._refund_credit(store_id, supplier_id, amount)
            refunded += amount
        return refunded

    def _remember_store_sku_suppliers(self, store_id, po_id, po, sku_id=None):
        """Remember which supplier's goods a store now holds for a SKU."""
        breakdown = self._po_supplier_each.get(po_id) or {}
        for line in po["lines"]:
            line_sku_id = line["sku_id"]
            if sku_id is not None and line_sku_id != sku_id:
                continue
            supplier_id = None
            sku_breakdown = breakdown.get(line_sku_id)
            if sku_breakdown:
                supplier_id = max(
                    sku_breakdown.items(), key=lambda item: item[1]
                )[0]
            if supplier_id is None:
                sku = self._skus.get(line_sku_id)
                supplier_id = sku["supplier_id"] if sku is not None else None
            if supplier_id is not None:
                self._store_sku_supplier[(store_id, line_sku_id)] = supplier_id

    def _refund_rma_credit(self, store_id, sku_id, amount):
        """Refund an RMA's credit reversal to the bucket that was charged.

        The bucket of the supplier whose goods the store holds for this SKU
        is refunded first; if that bucket cannot absorb the full amount the
        remainder is spread over the store's other used buckets so the store
        recovers as much of the credit as it actually spent.
        """
        if amount <= 0:
            return
        sku = self._skus.get(sku_id)
        preferred = self._store_sku_supplier.get((store_id, sku_id))
        if preferred is None and sku is not None:
            preferred = sku["supplier_id"]

        remaining = amount
        ordered_suppliers = []
        if preferred is not None:
            ordered_suppliers.append(preferred)
        for (entry_store_id, supplier_id) in sorted(self._credit_used.keys()):
            if entry_store_id != store_id:
                continue
            if supplier_id not in ordered_suppliers:
                ordered_suppliers.append(supplier_id)

        for supplier_id in ordered_suppliers:
            if remaining <= 0:
                break
            used = self._credit_used_for(store_id, supplier_id)
            if used <= 0:
                continue
            take = used if used < remaining else remaining
            self._refund_credit(store_id, supplier_id, take)
            remaining -= take

    @staticmethod
    def _consume_supplier_each(breakdown, quantity_each):
        """Consume ``quantity_each`` from a ``{supplier_id: each}`` mapping.

        Suppliers are consumed in first-seen order. Returns the consumed
        ``{supplier_id: each}`` mapping (which may sum to less than requested
        only when the breakdown is short).
        """
        consumed = {}
        remaining = quantity_each
        for supplier_id, available_each in breakdown.items():
            if remaining <= 0:
                break
            take = available_each if available_each < remaining else remaining
            if take <= 0:
                continue
            consumed[supplier_id] = consumed.get(supplier_id, 0) + take
            remaining -= take
        return consumed

    def _supplier_each_for_po(self, po_id, po):
        """Return the per-supplier breakdown of every PO line, in EACH.

        Falls back to each SKU's default registered supplier when the PO
        predates the per-supplier credit bookkeeping.
        """
        stored = self._po_supplier_each.get(po_id)
        if stored is not None:
            return {
                sku_id: dict(breakdown)
                for sku_id, breakdown in stored.items()
            }
        breakdown = {}
        for line in po["lines"]:
            sku_id = line["sku_id"]
            sku = self._skus.get(sku_id)
            supplier_id = sku["supplier_id"] if sku is not None else ""
            entry = breakdown.setdefault(sku_id, {})
            entry[supplier_id] = (
                entry.get(supplier_id, 0) + line["quantity_each"]
            )
        return breakdown

    # ------------------------------------------------------------------
    # Per-supplier store credit policy (admin-facing configuration)
    # ------------------------------------------------------------------
    def _set_supplier_credit(self, request):
        """Override the credit limit for one (store, supplier) pair."""
        store_id = require_nonempty_str(request, "store_id")
        supplier_id = require_nonempty_str(request, "supplier_id")
        credit_limit = require_int(request, "credit_limit", minimum=0)

        if store_id not in self._stores:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)
        if supplier_id not in self._suppliers:
            raise ApiError(
                NOT_FOUND, "unknown supplier_id '%s'" % supplier_id
            )

        # Overrides only this pair; other suppliers and any already-used
        # credit are left untouched.
        self._supplier_credit_limits[(store_id, supplier_id)] = credit_limit
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
        }

    def _get_supplier_credit(self, request):
        """Report a (store, supplier) pair's limit, usage and headroom."""
        store_id = require_nonempty_str(request, "store_id")
        supplier_id = require_nonempty_str(request, "supplier_id")

        if store_id not in self._stores:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)
        if supplier_id not in self._suppliers:
            raise ApiError(
                NOT_FOUND, "unknown supplier_id '%s'" % supplier_id
            )

        credit_limit = self._credit_limit_for(store_id, supplier_id)
        credit_used = self._credit_used_for(store_id, supplier_id)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
            "credit_used": credit_used,
            "available_credit": credit_limit - credit_used,
        }

    # ------------------------------------------------------------------
    # Pluggable allocation policies (GLOBAL / DC:<dc_id> scoped)
    # ------------------------------------------------------------------
    @staticmethod
    def _policy_scope(request):
        """Validate ``scope`` and return ``(normalized_scope, dc_id)``.

        ``dc_id`` is ``None`` for the ``"GLOBAL"`` scope. The referenced DC
        is *not* required to exist here (that is a separate lookup check).
        """
        scope = require_nonempty_str(request, "scope")
        if scope == "GLOBAL":
            return "GLOBAL", None
        if not scope.startswith("DC:"):
            raise ApiError(
                VALIDATION_ERROR,
                "'scope' must be 'GLOBAL' or 'DC:<dc_id>'",
            )
        dc_id = scope[3:].strip()
        if not dc_id:
            raise ApiError(
                VALIDATION_ERROR,
                "'scope' must be 'GLOBAL' or 'DC:<dc_id>' with a non-empty "
                "dc_id",
            )
        return "DC:%s" % dc_id, dc_id

    def _require_dc_exists(self, dc_id):
        """Reject an unknown ``dc_id`` with ``NOT_FOUND``."""
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)

    def _allocation_policy_for_dc(self, dc_id):
        """Resolve the effective policy for ``dc_id`` (``None`` = global)."""
        if dc_id is not None:
            policy = self._dc_allocation_policies.get(dc_id)
            if policy is not None:
                return policy
        return self._global_allocation_policy

    def _set_allocation_policy(self, request):
        scope, dc_id = self._policy_scope(request)
        policy = require_choice(request, "policy", ALLOCATION_POLICIES)
        if dc_id is not None:
            self._require_dc_exists(dc_id)
            self._dc_allocation_policies[dc_id] = policy
        else:
            self._global_allocation_policy = policy
        return {"scope": scope, "policy": policy}

    def _get_allocation_policy(self, request):
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        scope, dc_id = self._policy_scope(request)
        if dc_id is not None:
            self._require_dc_exists(dc_id)
        return {"scope": scope, "policy": self._allocation_policy_for_dc(dc_id)}

    # ------------------------------------------------------------------
    # Unified order placement (policy-dispatched)
    # ------------------------------------------------------------------
    def _place_order(self, request):
        """Place an order through the resolved (or overridden) policy.

        ``ALL_OR_NOTHING`` delegates to ``submit_po`` with
        ``allow_split=False``, ``SPLIT_ALLOWED`` to ``submit_po`` with
        ``allow_split=True`` and ``FEFO_STRICT`` to ``reserve_fefo_po``
        (single-line ``lines`` or direct ``sku_id``/``quantity``/``unit``).
        The underlying response is returned plus ``"policy_applied"``.
        """
        raw_policy = request.get("policy")
        if raw_policy is None:
            raw_dc_id = request.get("dc_id")
            if raw_dc_id is None:
                dc_id = None
            else:
                dc_id = require_nonempty_str(request, "dc_id")
            policy = self._allocation_policy_for_dc(dc_id)
        else:
            if type(raw_policy) is not str:
                raise ApiError(VALIDATION_ERROR, "'policy' must be a string")
            if raw_policy not in ALLOCATION_POLICIES:
                raise ApiError(
                    VALIDATION_ERROR,
                    "'policy' must be one of %s"
                    % ", ".join(sorted(ALLOCATION_POLICIES)),
                )
            policy = raw_policy

        if policy == FEFO_STRICT:
            data = self._place_order_fefo(request)
        else:
            inner = dict(request)
            inner["allow_split"] = policy == SPLIT_ALLOWED
            data = self._submit_po(inner)

        result = dict(data)
        result["policy_applied"] = policy
        return result

    def _place_order_fefo(self, request):
        """Adapt a ``place_order`` request to ``reserve_fefo_po``."""
        inner = {}
        for field in (
            "po_id",
            "store_id",
            "dc_id",
            "unit_price",
            "as_of_date",
            "ttl_days",
            "allow_cross_region",
        ):
            if field in request:
                inner[field] = request[field]

        sku_id = None
        quantity = None
        unit = None
        raw_lines = request.get("lines")
        if raw_lines is not None:
            if type(raw_lines) is not list:
                raise ApiError(
                    VALIDATION_ERROR, "'lines' must be a non-empty list"
                )
            if len(raw_lines) > 1:
                raise ApiError(
                    VALIDATION_ERROR,
                    "policy 'FEFO_STRICT' requires a single-line order "
                    "(got %d lines)" % len(raw_lines),
                )
            if len(raw_lines) == 1:
                line = raw_lines[0]
                if type(line) is not dict:
                    raise ApiError(
                        VALIDATION_ERROR, "lines[0] must be a dict"
                    )
                sku_id = require_nonempty_str(line, "sku_id")
                quantity = require_int(line, "quantity", minimum=1)
                unit = require_choice(line, "unit", UOM_UNITS)

        if sku_id is None:
            sku_id = require_nonempty_str(request, "sku_id")
            quantity = require_int(request, "quantity", minimum=1)
            unit = require_choice(request, "unit", UOM_UNITS)

        inner["sku_id"] = sku_id
        inner["quantity"] = quantity
        inner["unit"] = unit
        return self._reserve_fefo_po(inner)

    # ------------------------------------------------------------------
    # Store replenishment purchase orders
    # ------------------------------------------------------------------
    def _submit_po(self, request):
        po_id = require_nonempty_str(request, "po_id")
        store_id = require_nonempty_str(request, "store_id")
        # 'dc_id' is optional: omitted or None means "use the store's
        # affinity priority list".
        raw_dc_id = request.get("dc_id")
        if raw_dc_id is None:
            requested_dc_id = None
        else:
            requested_dc_id = require_nonempty_str(request, "dc_id")
        # 'unit_price' is optional: omitted (or None) means "price every line
        # from the store-currency price list".
        raw_unit_price = request.get("unit_price")
        if raw_unit_price is None:
            explicit_unit_price = None
        else:
            explicit_unit_price = require_int(
                request, "unit_price", minimum=0
            )
        raw_lines = require_key(request, "lines")
        # 'allow_split' is optional and must be a strict bool when supplied.
        allow_split = optional_bool(request, "allow_split", False)
        # 'allow_substitution' is optional and must be a strict bool when
        # supplied: it permits discontinued / short SKUs to be covered by the
        # configured substitution priority list.
        allow_substitution = optional_bool(
            request, "allow_substitution", False
        )
        # 'allow_cross_region' is optional and must be a strict bool when
        # supplied; it overrides every regional restriction below.
        allow_cross_region = optional_bool(
            request, "allow_cross_region", False
        )
        # 'ttl_days' is optional: when supplied the reservation expires
        # ``ttl_days`` after the current business clock date.
        ttl_days = self._optional_ttl_days(request)
        expires_at = self._expires_at_for_ttl(ttl_days)

        if po_id in self._pos:
            raise ApiError(DUPLICATE_ID, "po_id '%s' already exists" % po_id)

        store = self._stores.get(store_id)
        if store is None:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)

        if requested_dc_id is not None:
            if requested_dc_id not in self._dcs:
                raise ApiError(
                    NOT_FOUND, "unknown dc_id '%s'" % requested_dc_id
                )
        else:
            affinity = self._store_dc_affinity.get(store_id)
            if not affinity:
                raise ApiError(
                    VALIDATION_ERROR,
                    "no DC affinity configured for store '%s' and 'dc_id' "
                    "was omitted" % store_id,
                )

        # Regional DC restriction for an explicitly requested DC.
        if (
            requested_dc_id is not None
            and not allow_cross_region
        ):
            message = self._store_region_blocker(store_id, requested_dc_id)
            if message is not None:
                raise ApiError(VALIDATION_ERROR, message)

        # Regional routing candidates: only DCs in the store's assigned region
        # are considered unless cross-region routing was explicitly allowed.
        candidates = list(self._store_dc_affinity.get(store_id, []))
        store_region = self._store_region(store_id)
        if store_region is not None and not allow_cross_region:
            candidates = [
                dc_id
                for dc_id in candidates
                if self._dc_region(dc_id) == store_region
            ]

        if type(raw_lines) is not list or not raw_lines:
            raise ApiError(
                VALIDATION_ERROR, "'lines' must be a non-empty list"
            )

        aggregated = {}       # sku_id -> aggregated quantity in EACH
        supplier_each = {}    # sku_id -> {supplier_id: quantity_each}
        ordered_skus = []     # first-seen SKU order
        for index, line in enumerate(raw_lines):
            if type(line) is not dict:
                raise ApiError(
                    VALIDATION_ERROR, "lines[%d] must be a dict" % index
                )
            sku_id = require_nonempty_str(line, "sku_id")
            quantity = require_int(line, "quantity", minimum=1)
            unit = require_choice(line, "unit", UOM_UNITS)
            line_supplier_id = self._optional_supplier_id(line)
            sku = self._skus.get(sku_id)
            if sku is None:
                raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
            units_per_case, cases_per_pallet = self._resolve_pack(
                sku, line_supplier_id
            )
            quantity_each = self._to_each_pack(
                units_per_case, cases_per_pallet, quantity, unit
            )
            if sku_id in aggregated:
                aggregated[sku_id] = aggregated[sku_id] + quantity_each
            else:
                aggregated[sku_id] = quantity_each
                ordered_skus.append(sku_id)
            # A line's supplier is its own 'supplier_id' when provided,
            # otherwise the SKU's default registered supplier.
            effective_supplier_id = (
                line_supplier_id
                if line_supplier_id is not None
                else sku["supplier_id"]
            )
            sku_suppliers = supplier_each.setdefault(sku_id, {})
            sku_suppliers[effective_supplier_id] = (
                sku_suppliers.get(effective_supplier_id, 0) + quantity_each
            )

        total_quantity_each = 0
        for sku_id in ordered_skus:
            total_quantity_each += aggregated[sku_id]

        store_currency = self._store_currency(store_id)

        # Unit price of every ordered (sku, supplier) pair: an explicit
        # 'unit_price' wins, otherwise the store-currency price list applies.
        pair_prices = {}
        sku_prices = {}
        for sku_id in ordered_skus:
            for supplier_id in supplier_each[sku_id]:
                price = self._price_for(
                    explicit_unit_price,
                    sku_id,
                    supplier_id,
                    store_currency,
                )
                pair_prices[(sku_id, supplier_id)] = price
                if sku_id not in sku_prices:
                    sku_prices[sku_id] = price
        scalar_price = sku_prices[ordered_skus[0]] if ordered_skus else 0

        # Cost summed separately per touched supplier, in the store currency.
        supplier_original_costs = {}
        for sku_id in ordered_skus:
            for supplier_id, each in supplier_each[sku_id].items():
                supplier_original_costs[supplier_id] = (
                    supplier_original_costs.get(supplier_id, 0)
                    + each * pair_prices[(sku_id, supplier_id)]
                )

        # Convert the store-currency total into the USD base currency at the
        # effective FX rate for this order; the rate is locked with the PO so
        # later FX moves never alter its refunds.
        pricing = self._build_pricing(
            store_currency,
            supplier_original_costs,
            pair_prices,
            self._order_fx_rate_ppm(store_currency),
        )
        total_cost = pricing["base_total_cost"]
        supplier_costs = pricing["supplier_base_costs"]

        # Order-multiple invariant: every aggregated SKU quantity must be an
        # exact multiple of that SKU's configured order multiple (atomic
        # reject, checked before any state change).
        for sku_id in ordered_skus:
            multiple = self._order_multiple_each(sku_id)
            if multiple > 1 and aggregated[sku_id] % multiple != 0:
                raise ApiError(
                    VALIDATION_ERROR,
                    "aggregated quantity %d for sku '%s' is not a multiple of "
                    "its order_multiple_each %d"
                    % (aggregated[sku_id], sku_id, multiple),
                )

        # Substitution is only available for an explicitly addressed DC with
        # splitting disabled; otherwise the request follows its normal path.
        substitution_dc_id = None
        if (
            allow_substitution
            and not allow_split
            and requested_dc_id is not None
        ):
            substitution_dc_id = requested_dc_id

        # SKU lifecycle invariant: a DISCONTINUED SKU can never be newly
        # ordered, unless substitution is enabled for this request (in which
        # case the substitution planner below decides whether substitutes can
        # cover the shortage).
        for sku_id in ordered_skus:
            if sku_id in self._discontinued_skus and (
                substitution_dc_id is None
            ):
                raise ApiError(
                    INVALID_STATE,
                    "sku '%s' is DISCONTINUED and cannot be ordered"
                    % sku_id,
                )

        if allow_split:
            return self._submit_po_split(
                po_id=po_id,
                store=store,
                store_id=store_id,
                requested_dc_id=requested_dc_id,
                unit_price=scalar_price,
                aggregated=aggregated,
                ordered_skus=ordered_skus,
                total_cost=total_cost,
                supplier_each=supplier_each,
                supplier_costs=supplier_costs,
                expires_at=expires_at,
                candidates=candidates,
                pricing=pricing,
                pair_prices=pair_prices,
                sku_prices=sku_prices,
            )

        if substitution_dc_id is not None:
            return self._submit_po_substitution(
                po_id=po_id,
                store_id=store_id,
                dc_id=substitution_dc_id,
                unit_price=scalar_price,
                aggregated=aggregated,
                ordered_skus=ordered_skus,
                supplier_each=supplier_each,
                total_cost=total_cost,
                expires_at=expires_at,
                pair_prices=pair_prices,
                sku_prices=sku_prices,
                rate_ppm=pricing["fx_rate_ppm"],
                store_currency=store_currency,
            )

        # Frozen-location invariant for an explicitly requested DC (checked
        # before any state change, preserving single-DC behaviour).
        if requested_dc_id is not None:
            for sku_id in ordered_skus:
                if (requested_dc_id, sku_id) in self._frozen_locations:
                    raise ApiError(
                        LOCATION_FROZEN,
                        "location (dc '%s', sku '%s') is frozen pending "
                        "reconciliation" % (requested_dc_id, sku_id),
                    )

        # Credit invariant: every touched supplier's (store, supplier) bucket
        # must have enough headroom (checked atomically before any charge).
        self._check_credit_costs(store_id, supplier_costs)

        # Route selection:
        #   * explicit dc_id -> that DC must be fully eligible, else reject;
        #   * affinity routing -> first DC in priority order that is neither
        #     frozen for any ordered SKU nor short of any aggregated SKU.
        if requested_dc_id is not None:
            blocker = self._dc_blocker(
                requested_dc_id, ordered_skus, aggregated
            )
            if blocker is not None:
                code, message = blocker
                raise ApiError(code, message)
            dc_id = requested_dc_id
        else:
            affinity = candidates
            if not affinity:
                raise ApiError(
                    VALIDATION_ERROR,
                    "no DC in region '%s' is configured for store '%s'"
                    % (store_region, store_id),
                )
            dc_id = None
            for candidate in affinity:
                if self._dc_blocker(candidate, ordered_skus, aggregated) is None:
                    dc_id = candidate
                    break
            if dc_id is None:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "no eligible DC for store '%s': none of %s can fulfill "
                    "every SKU in full"
                    % (store_id, ", ".join(affinity)),
                )

        # All checks passed: commit every mutation atomically.
        self._reserve_stock(
            po_id,
            dc_id,
            [(sku_id, aggregated[sku_id]) for sku_id in ordered_skus],
        )

        self._charge_credit_costs(store_id, po_id, supplier_costs)
        self._po_supplier_each[po_id] = {
            sku_id: dict(breakdown)
            for sku_id, breakdown in supplier_each.items()
        }

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": [
                {"sku_id": sku_id, "quantity_each": aggregated[sku_id]}
                for sku_id in ordered_skus
            ],
        }
        self._pos[po_id] = po
        self._po_unit_prices[po_id] = scalar_price
        self._record_po_pricing(po_id, pricing)
        if expires_at is not None:
            self._po_expires_at[po_id] = expires_at
        self._emit_event(
            "PO_RESERVED",
            po_id,
            store_id,
            dc_id,
            self._single_sku_id(po["lines"]),
            total_quantity_each,
            total_cost,
        )
        return self._copy_po(po)

    def _submit_po_split(
        self,
        po_id,
        store,
        store_id,
        requested_dc_id,
        unit_price,
        aggregated,
        ordered_skus,
        total_cost,
        supplier_each=None,
        supplier_costs=None,
        expires_at=None,
        candidates=None,
        pricing=None,
        pair_prices=None,
        sku_prices=None,
    ):
        """``submit_po`` with ``allow_split=True`` semantics.

        Partial availability is split deterministically into an immediate
        reservation child PO (``<po_id>-A``) and a backorder child PO
        (``<po_id>-B``) under a ``SPLIT`` root PO.
        """
        if supplier_each is None:
            supplier_each = {}
        if supplier_costs is None:
            supplier_costs = {}
        if pair_prices is None:
            pair_prices = {}
        if sku_prices is None:
            sku_prices = {}
        if pricing is None:
            pricing = {
                "currency": BASE_CURRENCY,
                "original_total_cost": total_cost,
                "base_currency": BASE_CURRENCY,
                "base_total_cost": total_cost,
                "fx_rate_ppm": PPM_SCALE,
            }
        rate_ppm = pricing["fx_rate_ppm"]
        store_currency = pricing["currency"]

        # Full-order credit invariant: the full requested cost is checked for
        # every touched supplier before any state change.
        self._check_credit_costs(store_id, supplier_costs)

        # DC selection: an explicit dc_id is used as given; otherwise the
        # non-frozen DC in dc_priority that can immediately fulfill the
        # largest total EACH wins (ties broken by dc_priority order).
        if requested_dc_id is not None:
            dc_id = requested_dc_id
            frozen_sku = self._first_frozen_sku(dc_id, ordered_skus)
            if frozen_sku is not None:
                raise ApiError(
                    LOCATION_FROZEN,
                    "location (dc '%s', sku '%s') is frozen pending "
                    "reconciliation" % (dc_id, frozen_sku),
                )
        else:
            affinity = (
                list(self._store_dc_affinity.get(store_id, []))
                if candidates is None
                else list(candidates)
            )
            if not affinity:
                raise ApiError(
                    VALIDATION_ERROR,
                    "no DC in region '%s' is configured for store '%s'"
                    % (self._store_region(store_id), store_id),
                )
            dc_id = None
            best_fulfillable = -1
            any_eligible = False
            for candidate in affinity:
                if self._first_frozen_sku(candidate, ordered_skus) is not None:
                    continue
                any_eligible = True
                fulfillable = self._fulfillable_each(
                    candidate, ordered_skus, aggregated
                )
                if fulfillable > best_fulfillable:
                    best_fulfillable = fulfillable
                    dc_id = candidate
            if dc_id is None:
                if not any_eligible:
                    raise ApiError(
                        LOCATION_FROZEN,
                        "no eligible DC for store '%s': every DC in "
                        "dc_priority (%s) is frozen for an ordered SKU"
                        % (store_id, ", ".join(affinity)),
                    )
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "no eligible DC for store '%s' among %s"
                    % (store_id, ", ".join(affinity)),
                )

        available_bucket = dc_available_bucket(dc_id)
        immediate = []       # [(sku_id, immediate_each), ...] first-seen order
        backordered = []     # [(sku_id, backorder_each), ...] first-seen order
        for sku_id in ordered_skus:
            available = self._balances.get((available_bucket, sku_id), 0)
            if available < 0:
                available = 0
            requested = aggregated[sku_id]
            raw_immediate = available if available < requested else requested
            # Immediate reservations are floored to whole order multiples;
            # the remainder is backordered.
            multiple = self._order_multiple_each(sku_id)
            immediate_each = (raw_immediate // multiple) * multiple
            backorder_each = requested - immediate_each
            if immediate_each > 0:
                immediate.append((sku_id, immediate_each))
            if backorder_each > 0:
                backordered.append((sku_id, backorder_each))

        root_lines = [
            {"sku_id": sku_id, "quantity_each": aggregated[sku_id]}
            for sku_id in ordered_skus
        ]

        # (1) Full availability: a single RESERVED PO, as in all-or-nothing
        #     mode but reserving exactly the aggregated quantities.
        if not backordered:
            self._reserve_stock(po_id, dc_id, list(immediate))
            self._charge_credit_costs(store_id, po_id, supplier_costs)
            self._po_supplier_each[po_id] = {
                sku_id: dict(breakdown)
                for sku_id, breakdown in supplier_each.items()
            }
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "RESERVED",
                "total_cost": total_cost,
                "lines": root_lines,
            }
            self._pos[po_id] = po
            self._po_unit_prices[po_id] = unit_price
            self._record_po_pricing(po_id, pricing)
            if expires_at is not None:
                self._po_expires_at[po_id] = expires_at
            reserved_now_each = 0
            for _sku_id, quantity_each in immediate:
                reserved_now_each += quantity_each
            self._emit_event(
                "PO_RESERVED",
                po_id,
                store_id,
                dc_id,
                self._single_sku_id(po["lines"]),
                reserved_now_each,
                total_cost,
            )
            return self._copy_po(po)

        # (2) Zero availability: a single BACKORDERED PO with no ledger
        #     movement and no credit charged.
        if not immediate:
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "BACKORDERED",
                "total_cost": 0,
                "lines": root_lines,
            }
            self._pos[po_id] = po
            self._po_unit_prices[po_id] = unit_price
            self._record_po_pricing(
                po_id, pricing, original_total=0, base_total=0
            )
            return self._copy_po(po)

        # (3) Partial availability: split into child A (reserved) and child B
        #     (backordered) under a SPLIT root PO.
        child_a_id = "%s-A" % po_id
        child_b_id = "%s-B" % po_id
        for child_id in (child_a_id, child_b_id):
            if child_id in self._pos:
                raise ApiError(
                    DUPLICATE_ID, "po_id '%s' already exists" % child_id
                )

        immediate_total_each = 0
        for _sku_id, quantity_each in immediate:
            immediate_total_each += quantity_each

        # Only the immediately reserved portion is charged, split per
        # supplier (the full requested cost was already checked above). The
        # charge is converted into the USD base currency at this PO's locked
        # FX rate.
        immediate_supplier_each = {}
        immediate_supplier_original = {}
        for sku_id, quantity_each in immediate:
            consumed = self._consume_supplier_each(
                supplier_each.get(sku_id, {}), quantity_each
            )
            immediate_supplier_each[sku_id] = consumed
            for supplier_id, each in consumed.items():
                immediate_supplier_original[supplier_id] = (
                    immediate_supplier_original.get(supplier_id, 0)
                    + each
                    * pair_prices.get(
                        (sku_id, supplier_id), sku_prices.get(sku_id, 0)
                    )
                )

        immediate_pricing = self._build_pricing(
            store_currency,
            immediate_supplier_original,
            pair_prices,
            rate_ppm,
        )
        immediate_cost = immediate_pricing["base_total_cost"]
        immediate_supplier_costs = immediate_pricing["supplier_base_costs"]

        backorder_total_each = 0
        for _sku_id, quantity_each in backordered:
            backorder_total_each += quantity_each
        backorder_original_cost = 0
        for sku_id, quantity_each in backordered:
            backorder_original_cost += quantity_each * sku_prices.get(
                sku_id, unit_price
            )
        backorder_cost = self._to_base_amount(
            backorder_original_cost, rate_ppm
        )

        # Atomic commit: ledger movements, credit and all three POs together.
        self._reserve_stock(child_a_id, dc_id, list(immediate))
        self._charge_credit_costs(
            store_id, child_a_id, immediate_supplier_costs
        )
        self._po_supplier_each[child_a_id] = {
            sku_id: dict(breakdown)
            for sku_id, breakdown in immediate_supplier_each.items()
        }

        child_a = {
            "po_id": child_a_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": immediate_cost,
            "lines": [
                {"sku_id": sku_id, "quantity_each": quantity_each}
                for sku_id, quantity_each in immediate
            ],
        }
        child_b = {
            "po_id": child_b_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "BACKORDERED",
            "total_cost": backorder_cost,
            "lines": [
                {"sku_id": sku_id, "quantity_each": quantity_each}
                for sku_id, quantity_each in backordered
            ],
        }
        root = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "SPLIT",
            "total_cost": immediate_cost,
            "children": [child_a_id, child_b_id],
            "lines": root_lines,
        }

        self._pos[child_a_id] = child_a
        self._pos[child_b_id] = child_b
        self._pos[po_id] = root
        self._po_unit_prices[child_a_id] = unit_price
        self._po_unit_prices[child_b_id] = unit_price
        self._po_unit_prices[po_id] = unit_price
        self._record_po_pricing(child_a_id, immediate_pricing)
        self._record_po_pricing(po_id, immediate_pricing)
        backorder_supplier_original = {}
        for sku_id, quantity_each in backordered:
            remaining = quantity_each
            breakdown = supplier_each.get(sku_id) or {}
            for supplier_id, each in breakdown.items():
                if remaining <= 0:
                    break
                take = each if each < remaining else remaining
                if take <= 0:
                    continue
                backorder_supplier_original[supplier_id] = (
                    backorder_supplier_original.get(supplier_id, 0)
                    + take
                    * pair_prices.get(
                        (sku_id, supplier_id), sku_prices.get(sku_id, 0)
                    )
                )
                remaining -= take
        backorder_pricing = self._build_pricing(
            store_currency, backorder_supplier_original, pair_prices, rate_ppm
        )
        self._record_po_pricing(
            child_b_id,
            backorder_pricing,
            original_total=backorder_pricing["original_total_cost"],
            base_total=backorder_cost,
        )
        # TTL applies to the RESERVED child only; the backordered child (and
        # the root) never expire.
        if expires_at is not None:
            self._po_expires_at[child_a_id] = expires_at
        self._emit_event(
            "PO_RESERVED",
            child_a_id,
            store_id,
            dc_id,
            self._single_sku_id(child_a["lines"]),
            immediate_total_each,
            immediate_cost,
        )
        return self._copy_po(root)

    def _submit_po_substitution(
        self,
        po_id,
        store_id,
        dc_id,
        unit_price,
        aggregated,
        ordered_skus,
        supplier_each,
        total_cost,
        expires_at=None,
        pair_prices=None,
        sku_prices=None,
        rate_ppm=None,
        store_currency=None,
    ):
        """``submit_po`` with ``allow_substitution=True`` semantics.

        Available stock of each requested SKU is allocated first (rounded down
        to its order multiple), and any remaining original-equivalent shortage
        is covered by the configured substitute priority lists. Every
        substitute unit is priced at the original unit price and charged
        against the substitute SKU supplier's (store, supplier) credit bucket.
        The whole plan is computed before anything is mutated, so a shortage or
        credit rejection leaves zero side effects.
        """
        if pair_prices is None:
            pair_prices = {}
        if sku_prices is None:
            sku_prices = {}
        if rate_ppm is None:
            rate_ppm = PPM_SCALE
        if store_currency is None:
            store_currency = BASE_CURRENCY

        def price_of(sku_id, supplier_id):
            price = pair_prices.get((sku_id, supplier_id))
            if price is not None:
                return price
            return sku_prices.get(sku_id, unit_price)

        available_bucket = dc_available_bucket(dc_id)

        # Local mirror of the DC's available balances, so the plan can be
        # computed without touching the ledger until every check has passed.
        local_available = {}

        def available_for(sku_id):
            if sku_id not in local_available:
                value = self._balances.get((available_bucket, sku_id), 0)
                local_available[sku_id] = value if value > 0 else 0
            return local_available[sku_id]

        reserved_lines = []   # [[sku_id, quantity_each], ...] first-seen order
        line_index = {}

        def add_reserved_line(sku_id, quantity_each):
            if quantity_each <= 0:
                return
            if sku_id in line_index:
                reserved_lines[line_index[sku_id]][1] += quantity_each
            else:
                line_index[sku_id] = len(reserved_lines)
                reserved_lines.append([sku_id, quantity_each])

        substitutions = []
        supplier_costs = {}
        supplier_each_actual = {}

        for original_sku_id in ordered_skus:
            requested = aggregated[original_sku_id]
            multiple = self._order_multiple_each(original_sku_id)

            # (1) Direct allocation of the requested SKU when it is neither
            #     discontinued nor frozen at this DC.
            direct_each = 0
            if (
                original_sku_id not in self._discontinued_skus
                and (dc_id, original_sku_id) not in self._frozen_locations
            ):
                usable = available_for(original_sku_id)
                take = requested if requested < usable else usable
                direct_each = (take // multiple) * multiple
                if direct_each > 0:
                    local_available[original_sku_id] = usable - direct_each

            add_reserved_line(original_sku_id, direct_each)
            if direct_each > 0:
                consumed = self._consume_supplier_each(
                    supplier_each.get(original_sku_id, {}), direct_each
                )
                supplier_each_actual[original_sku_id] = consumed
                for supplier_id, each in consumed.items():
                    supplier_costs[supplier_id] = (
                        supplier_costs.get(supplier_id, 0)
                        + each * price_of(original_sku_id, supplier_id)
                    )

            # (2) Cover the remaining original-equivalent shortage with the
            #     configured substitutes, in priority order.
            remaining_equiv = requested - direct_each
            for entry in self._substitutes_for(original_sku_id):
                if remaining_equiv <= 0:
                    break
                sub_sku_id = entry["sku_id"]
                ratio = entry["ratio"]
                if sub_sku_id in self._discontinued_skus:
                    continue
                if (dc_id, sub_sku_id) in self._frozen_locations:
                    continue

                sub_available = available_for(sub_sku_id)
                max_equiv = sub_available // ratio
                take_equiv = (
                    remaining_equiv
                    if remaining_equiv < max_equiv
                    else max_equiv
                )
                if take_equiv <= 0:
                    continue
                # Round the equivalent quantity down so that the resulting
                # substitute quantity is a whole multiple of the substitute
                # SKU's own order multiple.
                sub_multiple = self._order_multiple_each(sub_sku_id)
                if sub_multiple > 1:
                    step = sub_multiple // math.gcd(ratio, sub_multiple)
                    take_equiv = (take_equiv // step) * step
                if take_equiv <= 0:
                    continue
                take_sub = take_equiv * ratio

                local_available[sub_sku_id] = sub_available - take_sub
                add_reserved_line(sub_sku_id, take_sub)
                remaining_equiv -= take_equiv

                substitutions.append(
                    {
                        "original_sku_id": original_sku_id,
                        "substitute_sku_id": sub_sku_id,
                        "original_equiv_each": take_equiv,
                        "substitute_each": take_sub,
                    }
                )
                sub_supplier_id = self._skus[sub_sku_id]["supplier_id"]
                substitute_price = price_of(original_sku_id, sub_supplier_id)
                supplier_costs[sub_supplier_id] = (
                    supplier_costs.get(sub_supplier_id, 0)
                    + take_equiv * substitute_price
                )
                sub_breakdown = supplier_each_actual.setdefault(
                    sub_sku_id, {}
                )
                sub_breakdown[sub_supplier_id] = (
                    sub_breakdown.get(sub_supplier_id, 0) + take_sub
                )
                pair_prices[(sub_sku_id, sub_supplier_id)] = (
                    (take_equiv * substitute_price) // take_sub
                )

            if remaining_equiv > 0:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "insufficient stock at dc '%s' for sku '%s': short by %d "
                    "original-equivalent EACH even with the configured "
                    "substitutes"
                    % (dc_id, original_sku_id, remaining_equiv),
                )

        # Credit invariant: every touched supplier bucket must have enough
        # headroom (checked atomically before any charge). Costs are computed
        # in the store currency and converted into the USD base currency at
        # the order's FX rate.
        pricing = self._build_pricing(
            store_currency, supplier_costs, pair_prices, rate_ppm
        )
        base_supplier_costs = pricing["supplier_base_costs"]
        total_cost = pricing["base_total_cost"]
        self._check_credit_costs(store_id, base_supplier_costs)

        # All checks passed: commit ledger, credit and PO state atomically.
        reserve_lines = [
            (sku_id, quantity_each) for sku_id, quantity_each in reserved_lines
        ]
        self._reserve_stock(po_id, dc_id, reserve_lines)
        self._charge_credit_costs(store_id, po_id, base_supplier_costs)
        self._po_supplier_each[po_id] = {
            sku_id: dict(breakdown)
            for sku_id, breakdown in supplier_each_actual.items()
        }

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": [
                {"sku_id": sku_id, "quantity_each": quantity_each}
                for sku_id, quantity_each in reserved_lines
            ],
        }
        self._pos[po_id] = po
        self._po_unit_prices[po_id] = unit_price
        self._record_po_pricing(po_id, pricing)
        if expires_at is not None:
            self._po_expires_at[po_id] = expires_at
        self._po_substitutions[po_id] = [
            dict(entry) for entry in substitutions
        ]

        total_reserved_each = 0
        for _sku_id, quantity_each in reserved_lines:
            total_reserved_each += quantity_each
        self._emit_event(
            "PO_RESERVED",
            po_id,
            store_id,
            dc_id,
            self._single_sku_id(po["lines"]),
            total_reserved_each,
            total_cost,
        )

        data = self._copy_po(po)
        data["substitutions"] = [dict(entry) for entry in substitutions]
        return data

    def _first_frozen_sku(self, dc_id, ordered_skus):
        """Return the first ordered SKU frozen at ``dc_id``, else ``None``."""
        for sku_id in ordered_skus:
            if (dc_id, sku_id) in self._frozen_locations:
                return sku_id
        return None

    def _fulfillable_each(self, dc_id, ordered_skus, aggregated):
        """Total EACH ``dc_id`` can immediately reserve for this PO.

        Each SKU's immediately reservable quantity is floored to a whole
        multiple of its configured ``order_multiple_each``.
        """
        available_bucket = dc_available_bucket(dc_id)
        total = 0
        for sku_id in ordered_skus:
            available = self._balances.get((available_bucket, sku_id), 0)
            if available < 0:
                available = 0
            requested = aggregated[sku_id]
            raw = available if available < requested else requested
            multiple = self._order_multiple_each(sku_id)
            total += (raw // multiple) * multiple
        return total

    def _reserve_stock(self, po_id, dc_id, lines):
        """Move ``lines`` (``[(sku_id, each), ...]``) available -> reserved."""
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        for sku_id, quantity_each in lines:
            movement_id = "PO:%s:%s" % (po_id, sku_id)
            record = {
                "movement_id": movement_id,
                "from_bucket": available_bucket,
                "to_bucket": reserved_bucket,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
            }
            self._add_movement(record, cause_id=po_id)
            self._apply_delta(available_bucket, sku_id, -quantity_each)
            self._apply_delta(reserved_bucket, sku_id, quantity_each)

    def _dc_blocker(self, dc_id, ordered_skus, aggregated):
        """Return ``(code, message)`` when ``dc_id`` cannot serve this PO.

        ``None`` means the DC is eligible: no ordered SKU is frozen there and
        every aggregated SKU is available in full.
        """
        for sku_id in ordered_skus:
            if (dc_id, sku_id) in self._frozen_locations:
                return (
                    LOCATION_FROZEN,
                    "location (dc '%s', sku '%s') is frozen pending "
                    "reconciliation" % (dc_id, sku_id),
                )

        available_bucket = dc_available_bucket(dc_id)
        for sku_id in ordered_skus:
            available = self._balances.get((available_bucket, sku_id), 0)
            needed = aggregated[sku_id]
            if available < needed:
                return (
                    INSUFFICIENT_STOCK,
                    "insufficient stock in '%s' for sku '%s': have %d, "
                    "need %d" % (available_bucket, sku_id, available, needed),
                )
        return None

    def _get_po(self, request):
        po_id = require_nonempty_str(request, "po_id")
        po = self._pos.get(po_id)
        if po is None:
            raise ApiError(NOT_FOUND, "unknown po_id '%s'" % po_id)
        return self._copy_po(po)

    @staticmethod
    def _copy_po(po):
        copy = dict(po)
        copy["lines"] = [dict(line) for line in po["lines"]]
        if "children" in po:
            copy["children"] = list(po["children"])
        return copy

    # ------------------------------------------------------------------
    # Pre-dispatch PO cancellation
    # ------------------------------------------------------------------
    def _cancel_po(self, request):
        po_id = require_nonempty_str(request, "po_id")
        reason = require_nonempty_str(request, "reason")

        po = self._pos.get(po_id)
        if po is None:
            raise ApiError(NOT_FOUND, "unknown po_id '%s'" % po_id)

        status = po["status"]
        is_root = status in ("SPLIT", "PARTIALLY_CANCELLED")

        if is_root:
            # Cascade: every non-cancelled child must be cancellable, checked
            # up front so the whole operation is atomic.
            targets = []
            for child_id in po.get("children", []):
                child = self._pos.get(child_id)
                if child is None:
                    raise ApiError(
                        NOT_FOUND, "unknown po_id '%s'" % child_id
                    )
                if child["status"] == "CANCELLED":
                    continue
                if child["status"] not in CANCELLABLE_PO_STATUSES:
                    raise ApiError(
                        INVALID_STATE,
                        "purchase order '%s' cannot be cancelled from status "
                        "'%s'" % (child_id, child["status"]),
                    )
                targets.append(child)
        else:
            if status not in CANCELLABLE_PO_STATUSES:
                raise ApiError(
                    INVALID_STATE,
                    "purchase order '%s' cannot be cancelled from status '%s'"
                    % (po_id, status),
                )
            targets = [po]

        # All checks passed: commit every release atomically.
        released_each = 0
        refunded_credit = 0
        for target in targets:
            released, refunded = self._cancel_single_po(target, reason)
            released_each += released
            refunded_credit += refunded
            self._emit_event(
                "PO_CANCELLED",
                target["po_id"],
                target["store_id"],
                target["dc_id"],
                self._single_sku_id(target["lines"]),
                released,
                refunded,
            )

        self._po_cancel_reasons[po_id] = reason

        if is_root:
            po["status"] = "CANCELLED"
        else:
            parent = self._parent_root_of(po_id)
            if parent is not None:
                self._refresh_root_status(parent)

        return {
            "po_id": po_id,
            "status": "CANCELLED",
            "released_each": released_each,
            "refunded_credit": refunded_credit,
        }

    def _cancel_single_po(self, po, reason):
        """Release the stock/credit held by one PO and mark it cancelled.

        Returns ``(released_each, refunded_credit)``.
        """
        po_id = po["po_id"]
        status = po["status"]
        dc_id = po["dc_id"]
        store_id = po["store_id"]

        if status == "RESERVED":
            from_bucket = dc_reserved_bucket(dc_id)
            to_bucket = dc_available_bucket(dc_id)
        elif status == "STAGED":
            from_bucket = dc_outbound_staging_bucket(dc_id)
            to_bucket = dc_available_bucket(dc_id)
        else:  # BACKORDERED: no stock movement and no credit refund.
            from_bucket = None
            to_bucket = None

        released_each = 0
        refunded_credit = 0

        if from_bucket is not None:
            for line in po["lines"]:
                quantity_each = line["quantity_each"]
                if quantity_each <= 0:
                    continue
                sku_id = line["sku_id"]
                movement_id = self._unique_movement_id(
                    "CANCEL:%s:%s" % (po_id, sku_id)
                )
                self._commit_movement(
                    movement_id,
                    from_bucket,
                    to_bucket,
                    sku_id,
                    quantity_each,
                    cause_id=po_id,
                )
                released_each += quantity_each

            # Restore any FEFO lot allocations (reserved -> available).
            lot_allocations = self._po_lot_allocations.pop(po_id, None)
            if lot_allocations:
                for entry in lot_allocations:
                    lot = self._lots.get(entry["lot_id"])
                    if lot is None:
                        continue
                    quantity_each = entry["quantity_each"]
                    lot["available_each"] += quantity_each
                    lot["reserved_each"] -= quantity_each

            # Refund the exact (store, supplier) bucket(s) charged.
            refunded_credit = self._refund_po_credit(po_id, po)

        po["status"] = "CANCELLED"
        self._po_cancel_reasons[po_id] = reason
        self._po_expires_at.pop(po_id, None)
        return released_each, refunded_credit

    def _parent_root_of(self, po_id):
        """Return the SPLIT/PARTIALLY_CANCELLED root owning ``po_id``."""
        for po in self._pos.values():
            children = po.get("children")
            if not children:
                continue
            if po_id in children:
                return po
        return None

    # ------------------------------------------------------------------
    # Decrease-only PO amendments (RESERVED, non-FEFO leaf POs only)
    # ------------------------------------------------------------------
    def _amend_po(self, request):
        po_id = require_nonempty_str(request, "po_id")
        raw_lines = require_key(request, "lines")

        po = self._pos.get(po_id)
        if po is None:
            raise ApiError(NOT_FOUND, "unknown po_id '%s'" % po_id)
        if "children" in po:
            raise ApiError(
                INVALID_STATE,
                "purchase order '%s' is a split root and cannot be amended"
                % po_id,
            )
        if po["status"] != "RESERVED":
            raise ApiError(
                INVALID_STATE,
                "purchase order '%s' cannot be amended from status '%s'"
                % (po_id, po["status"]),
            )
        if self._po_lot_allocations.get(po_id):
            raise ApiError(
                INVALID_STATE,
                "purchase order '%s' is FEFO lot-allocated and cannot be "
                "amended" % po_id,
            )
        if type(raw_lines) is not list or not raw_lines:
            raise ApiError(
                VALIDATION_ERROR, "'lines' must be a non-empty list"
            )

        aggregated = {}   # sku_id -> aggregated quantity in EACH
        ordered_skus = []
        for index, line in enumerate(raw_lines):
            if type(line) is not dict:
                raise ApiError(
                    VALIDATION_ERROR, "lines[%d] must be a dict" % index
                )
            sku_id = require_nonempty_str(line, "sku_id")
            quantity = require_int(line, "quantity", minimum=1)
            unit = require_choice(line, "unit", UOM_UNITS)
            line_supplier_id = self._optional_supplier_id(line)
            sku = self._skus.get(sku_id)
            if sku is None:
                raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
            units_per_case, cases_per_pallet = self._resolve_pack(
                sku, line_supplier_id
            )
            quantity_each = self._to_each_pack(
                units_per_case, cases_per_pallet, quantity, unit
            )
            if sku_id in aggregated:
                aggregated[sku_id] = aggregated[sku_id] + quantity_each
            else:
                aggregated[sku_id] = quantity_each
                ordered_skus.append(sku_id)

        existing = {}       # sku_id -> current quantity in EACH
        existing_order = []  # existing PO line order
        for line in po["lines"]:
            existing[line["sku_id"]] = line["quantity_each"]
            existing_order.append(line["sku_id"])

        # Decrease-only invariants (checked before any state change).
        for sku_id in ordered_skus:
            if sku_id not in existing:
                raise ApiError(
                    VALIDATION_ERROR,
                    "amendment introduces new sku '%s' not on purchase order "
                    "'%s'" % (sku_id, po_id),
                )
            new_quantity_each = aggregated[sku_id]
            old_quantity_each = existing[sku_id]
            if new_quantity_each > old_quantity_each:
                raise ApiError(
                    VALIDATION_ERROR,
                    "amendment increases quantity for sku '%s' from %d to %d"
                    % (sku_id, old_quantity_each, new_quantity_each),
                )
            multiple = self._order_multiple_each(sku_id)
            if multiple > 1 and new_quantity_each % multiple != 0:
                raise ApiError(
                    VALIDATION_ERROR,
                    "amended quantity %d for sku '%s' is not a multiple of "
                    "its order_multiple_each %d"
                    % (new_quantity_each, sku_id, multiple),
                )

        # Omitting a SKU entirely reduces it to zero.
        resulting = {}
        for sku_id in existing_order:
            resulting[sku_id] = aggregated.get(sku_id, 0)

        total_new_each = 0
        total_old_each = 0
        for sku_id in existing_order:
            total_new_each += resulting[sku_id]
            total_old_each += existing[sku_id]

        if total_new_each == 0:
            raise ApiError(
                VALIDATION_ERROR,
                "amended purchase order '%s' would have zero total quantity"
                % po_id,
            )
        if total_new_each >= total_old_each:
            raise ApiError(
                VALIDATION_ERROR,
                "amendment to purchase order '%s' makes no net reduction "
                "(total %d -> %d)"
                % (po_id, total_old_each, total_new_each),
            )

        # All checks passed: commit ledger moves, credit refund and PO state.
        dc_id = po["dc_id"]
        store_id = po["store_id"]
        unit_price = self._po_unit_prices.get(po_id, 0)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)

        released_each = 0
        for sku_id in existing_order:
            delta_each = existing[sku_id] - resulting[sku_id]
            if delta_each <= 0:
                continue
            movement_id = self._unique_movement_id(
                "AMEND:%s:%s" % (po_id, sku_id)
            )
            self._commit_movement(
                movement_id,
                reserved_bucket,
                available_bucket,
                sku_id,
                delta_each,
                cause_id=po_id,
            )
            released_each += delta_each

        # Refund the exact (store, supplier) bucket(s) originally charged:
        # each SKU's reduction is mapped onto its supplier breakdown. The
        # PO's locked FX rate is applied to the reduced original-currency
        # cost, so later FX moves can never alter the refund.
        supplier_each = self._supplier_each_for_po(po_id, po)
        for sku_id in existing_order:
            delta_each = existing[sku_id] - resulting[sku_id]
            if delta_each <= 0:
                continue
            breakdown = supplier_each.get(sku_id)
            if breakdown is None:
                breakdown = {}
                supplier_each[sku_id] = breakdown
            remaining = delta_each
            for supplier_id in list(breakdown.keys()):
                if remaining <= 0:
                    break
                available_each = breakdown[supplier_id]
                take = (
                    available_each if available_each < remaining else remaining
                )
                if take <= 0:
                    continue
                breakdown[supplier_id] = available_each - take
                remaining -= take

        locked = self._po_pricing_record(po_id, po)
        locked_rate_ppm = locked["fx_rate_ppm"]
        old_base_total = locked["base_total_cost"]
        old_base_split = locked.get("supplier_base_costs")
        if not old_base_split:
            old_base_split = (
                self._po_credit_charges.get(po_id) or {}
            )
        pair_prices = self._po_pair_prices.get(po_id) or {}

        new_supplier_original = self._supplier_costs_from_lines(
            [
                {"sku_id": sku_id, "quantity_each": resulting[sku_id]}
                for sku_id in existing_order
                if resulting[sku_id] > 0
            ],
            supplier_each,
            pair_prices,
            unit_price,
        )
        new_original_total = 0
        for cost in new_supplier_original.values():
            new_original_total += cost
        new_total_cost, new_base_split = self._base_charge_split(
            new_original_total, locked_rate_ppm, new_supplier_original
        )

        refunds_by_supplier = {}
        for supplier_id in set(old_base_split) | set(new_base_split):
            delta = old_base_split.get(supplier_id, 0) - new_base_split.get(
                supplier_id, 0
            )
            if delta:
                refunds_by_supplier[supplier_id] = delta

        refunded_credit = 0
        charges = self._po_credit_charges.get(po_id)
        for supplier_id, amount in refunds_by_supplier.items():
            if amount <= 0:
                continue
            self._refund_credit(store_id, supplier_id, amount)
            refunded_credit += amount
            if charges is not None:
                left = charges.get(supplier_id, 0) - amount
                charges[supplier_id] = left if left > 0 else 0
        self._po_supplier_each[po_id] = supplier_each

        amended_sku_id = self._single_sku_id(po["lines"])
        po["total_cost"] = new_total_cost
        po["lines"] = [
            {"sku_id": sku_id, "quantity_each": resulting[sku_id]}
            for sku_id in existing_order
            if resulting[sku_id] > 0
        ]
        self._po_pricing[po_id] = {
            "currency": locked["currency"],
            "original_total_cost": new_original_total,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": new_total_cost,
            "fx_rate_ppm": locked_rate_ppm,
            "supplier_base_costs": dict(new_base_split),
        }

        self._emit_event(
            "PO_AMENDED",
            po_id,
            store_id,
            dc_id,
            amended_sku_id,
            released_each,
            refunded_credit,
        )

        return {
            "po_id": po_id,
            "status": "RESERVED",
            "released_each": released_each,
            "refunded_credit": refunded_credit,
            "total_cost": new_total_cost,
            "lines": [dict(line) for line in po["lines"]],
        }

    # ------------------------------------------------------------------
    # Inbound supplier purchase orders (EDI 855) and dock receiving
    # ------------------------------------------------------------------
    def _create_supplier_po(self, request):
        spo_id = require_nonempty_str(request, "spo_id")
        supplier_id = require_nonempty_str(request, "supplier_id")
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)

        if spo_id in self._supplier_pos:
            raise ApiError(
                DUPLICATE_ID, "spo_id '%s' already exists" % spo_id
            )
        if supplier_id not in self._suppliers:
            raise ApiError(
                NOT_FOUND, "unknown supplier_id '%s'" % supplier_id
            )
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        # SKU lifecycle invariant: no new inbound PO may reference a
        # DISCONTINUED SKU.
        if sku_id in self._discontinued_skus:
            raise ApiError(
                INVALID_STATE,
                "sku '%s' is DISCONTINUED and cannot be ordered" % sku_id,
            )
        if (
            sku["supplier_id"] != supplier_id
            and (sku_id, supplier_id) not in self._vendor_packs
        ):
            raise ApiError(
                VALIDATION_ERROR,
                "sku '%s' is supplied by '%s', not '%s'"
                % (sku_id, sku["supplier_id"], supplier_id),
            )

        units_per_case, cases_per_pallet = self._resolve_pack(
            sku, supplier_id
        )
        ordered_each = self._to_each_pack(
            units_per_case, cases_per_pallet, quantity, unit
        )

        # Supplier MOQ invariant (only when an MOQ is configured for the
        # (sku_id, supplier_id) pair) and whole-supplier-case invariant.
        moq_each = self._supplier_moq_each(sku_id, supplier_id)
        if moq_each is not None and ordered_each < moq_each:
            raise ApiError(
                VALIDATION_ERROR,
                "ordered_each %d is below the minimum order quantity %d for "
                "(sku '%s', supplier '%s')"
                % (ordered_each, moq_each, sku_id, supplier_id),
            )
        if ordered_each % units_per_case != 0:
            raise ApiError(
                VALIDATION_ERROR,
                "ordered_each %d is not a whole number of supplier '%s' "
                "cases (units_per_case %d) for sku '%s'"
                % (ordered_each, supplier_id, units_per_case, sku_id),
            )

        spo = {
            "spo_id": spo_id,
            "supplier_id": supplier_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "ordered_each": ordered_each,
            "received_each": 0,
            "status": "CREATED",
        }
        self._supplier_pos[spo_id] = spo
        return dict(spo)

    def _acknowledge_supplier_po(self, request):
        spo_id = require_nonempty_str(request, "spo_id")
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise ApiError(
                NOT_FOUND, "unknown spo_id '%s'" % spo_id
            )
        if spo["status"] != "CREATED":
            raise ApiError(
                INVALID_STATE,
                "supplier PO '%s' cannot be acknowledged from status '%s'"
                % (spo_id, spo["status"]),
            )
        spo["status"] = "ACKNOWLEDGED"
        return dict(spo)

    def _receive_supplier_goods(self, request):
        grn_id = require_nonempty_str(request, "grn_id")
        spo_id = require_nonempty_str(request, "spo_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)

        if grn_id in self._grns:
            raise ApiError(
                DUPLICATE_ID, "grn_id '%s' is already recorded" % grn_id
            )
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise ApiError(NOT_FOUND, "unknown spo_id '%s'" % spo_id)
        if spo["status"] not in ("ACKNOWLEDGED", "PARTIALLY_RECEIVED"):
            raise ApiError(
                INVALID_STATE,
                "supplier PO '%s' cannot receive goods from status '%s'"
                % (spo_id, spo["status"]),
            )

        sku = self._skus[spo["sku_id"]]
        units_per_case, cases_per_pallet = self._resolve_pack(
            sku, spo["supplier_id"]
        )
        quantity_each = self._to_each_pack(
            units_per_case, cases_per_pallet, quantity, unit
        )

        total_received_each = spo["received_each"] + quantity_each
        # Over-receipt invariant: checked before any mutation (atomic reject).
        if total_received_each > spo["ordered_each"]:
            raise ApiError(
                INVALID_STATE,
                "over-receipt for supplier PO '%s': ordered %d, already "
                "received %d, receiving %d more"
                % (
                    spo_id,
                    spo["ordered_each"],
                    spo["received_each"],
                    quantity_each,
                ),
            )

        dc_id = spo["dc_id"]
        sku_id = spo["sku_id"]
        from_bucket = EXTERNAL_VENDOR_BUCKET
        to_bucket = dc_available_bucket(dc_id)
        movement_id = "GRN:%s" % grn_id
        record = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

        # Atomic commit: ledger, balances, GRN registry and PO state together.
        self._add_movement(record, cause_id=grn_id)
        self._grns.add(grn_id)
        self._apply_delta(from_bucket, sku_id, -quantity_each)
        self._apply_delta(to_bucket, sku_id, quantity_each)

        spo["received_each"] = total_received_each
        if total_received_each == spo["ordered_each"]:
            spo["status"] = "RECEIVED"
        else:
            spo["status"] = "PARTIALLY_RECEIVED"

        self._emit_event(
            "SPO_RECEIVED",
            spo_id,
            None,
            dc_id,
            sku_id,
            quantity_each,
            0,
        )

        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "received_each": quantity_each,
            "total_received_each": total_received_each,
            "status": spo["status"],
        }

    # ------------------------------------------------------------------
    # Direct dock-to-staging cross-docking
    # ------------------------------------------------------------------
    def _receive_cross_dock(self, request):
        """Receive inbound supplier goods straight into outbound staging.

        The stock never touches ``DC:<dc_id>:AVAILABLE``: it lands in the
        inbound dock bucket and is immediately moved to the outbound staging
        bucket, fulfilling a ``BACKORDERED`` store PO along the way.
        """
        grn_id = require_nonempty_str(request, "grn_id")
        spo_id = require_nonempty_str(request, "spo_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)
        target_po_id = require_nonempty_str(request, "target_po_id")

        # Shared GRN uniqueness with receive_supplier_goods.
        if grn_id in self._grns:
            raise ApiError(
                DUPLICATE_ID, "grn_id '%s' is already recorded" % grn_id
            )

        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise ApiError(NOT_FOUND, "unknown spo_id '%s'" % spo_id)
        if spo["status"] not in ("ACKNOWLEDGED", "PARTIALLY_RECEIVED"):
            raise ApiError(
                INVALID_STATE,
                "supplier PO '%s' cannot cross-dock goods from status '%s'"
                % (spo_id, spo["status"]),
            )

        target_po = self._pos.get(target_po_id)
        if target_po is None:
            raise ApiError(NOT_FOUND, "unknown po_id '%s'" % target_po_id)
        if target_po["status"] != "BACKORDERED":
            raise ApiError(
                INVALID_STATE,
                "purchase order '%s' cannot receive a cross-dock from status "
                "'%s'" % (target_po_id, target_po["status"]),
            )

        dc_id = spo["dc_id"]
        sku_id = spo["sku_id"]
        if target_po["dc_id"] != dc_id:
            raise ApiError(
                VALIDATION_ERROR,
                "purchase order '%s' is sourced from dc '%s', not '%s'"
                % (target_po_id, target_po["dc_id"], dc_id),
            )

        matching_lines = [
            line for line in target_po["lines"] if line["sku_id"] == sku_id
        ]
        if len(matching_lines) != 1:
            raise ApiError(
                VALIDATION_ERROR,
                "purchase order '%s' must have exactly one line for sku '%s' "
                "(found %d)" % (target_po_id, sku_id, len(matching_lines)),
            )
        target_line = matching_lines[0]

        if (dc_id, sku_id) in self._frozen_locations:
            raise ApiError(
                LOCATION_FROZEN,
                "location (dc '%s', sku '%s') is frozen pending reconciliation"
                % (dc_id, sku_id),
            )

        sku = self._skus[sku_id]
        units_per_case, cases_per_pallet = self._resolve_pack(
            sku, spo["supplier_id"]
        )
        quantity_each = self._to_each_pack(
            units_per_case, cases_per_pallet, quantity, unit
        )

        # Over-receipt invariant against the supplier PO.
        total_received_each = spo["received_each"] + quantity_each
        if total_received_each > spo["ordered_each"]:
            raise ApiError(
                INVALID_STATE,
                "over-receipt for supplier PO '%s': ordered %d, already "
                "received %d, cross-docking %d more"
                % (
                    spo_id,
                    spo["ordered_each"],
                    spo["received_each"],
                    quantity_each,
                ),
            )

        line_each = target_line["quantity_each"]
        if quantity_each > line_each:
            raise ApiError(
                VALIDATION_ERROR,
                "cross-dock quantity %d exceeds the backordered quantity %d "
                "of purchase order '%s' for sku '%s'"
                % (quantity_each, line_each, target_po_id, sku_id),
            )

        store_id = target_po["store_id"]
        unit_price = self._po_unit_prices.get(target_po_id, 0)
        cost = quantity_each * unit_price

        # Cross-docked goods are supplied by the supplier PO's vendor, so the
        # matching (store_id, supplier_id) credit bucket is charged.
        credit_supplier_id = spo["supplier_id"]
        self._check_supplier_credit(store_id, credit_supplier_id, cost)

        # All checks passed: commit ledger, GRN, SPO, credit and PO state
        # atomically.
        inbound_bucket = dc_inbound_dock_bucket(dc_id)
        staging_bucket = dc_outbound_staging_bucket(dc_id)
        self._commit_movement(
            self._unique_movement_id("CROSSDOCK:%s:INBOUND" % grn_id),
            EXTERNAL_VENDOR_BUCKET,
            inbound_bucket,
            sku_id,
            quantity_each,
            cause_id=grn_id,
        )
        self._commit_movement(
            self._unique_movement_id("CROSSDOCK:%s:STAGING" % grn_id),
            inbound_bucket,
            staging_bucket,
            sku_id,
            quantity_each,
            cause_id=grn_id,
        )
        self._grns.add(grn_id)

        spo["received_each"] = total_received_each
        if total_received_each == spo["ordered_each"]:
            spo["status"] = "RECEIVED"
        else:
            spo["status"] = "PARTIALLY_RECEIVED"

        remaining = line_each - quantity_each
        if remaining == 0:
            # Full cross-dock: the target PO itself becomes staged.
            target_po["status"] = "STAGED"
            staged_po_id = target_po_id
            remaining_backorder_each = 0
        else:
            # Partial cross-dock: split the fulfilled quantity into a staged
            # child PO and leave the remainder backordered on the target.
            sequence = self._cross_dock_seq.get(target_po_id, 0)
            child_id = None
            while True:
                sequence += 1
                candidate = "%s-CD-%d" % (target_po_id, sequence)
                if candidate not in self._pos:
                    child_id = candidate
                    break
            self._cross_dock_seq[target_po_id] = sequence

            child = {
                "po_id": child_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "STAGED",
                "total_cost": quantity_each * unit_price,
                "lines": [
                    {"sku_id": sku_id, "quantity_each": quantity_each}
                ],
            }
            self._pos[child_id] = child
            self._po_unit_prices[child_id] = unit_price

            target_line["quantity_each"] = remaining
            if target_po["total_cost"] > 0:
                target_po["total_cost"] = remaining * unit_price
            else:
                target_po["total_cost"] = 0
            staged_po_id = child_id
            remaining_backorder_each = remaining

        # Charge the (store_id, supplier_id) bucket of the vendor that
        # cross-docked the goods, and remember the exact attribution so a
        # later cancellation refunds the same bucket.
        self._charge_credit_costs(
            store_id, staged_po_id, {credit_supplier_id: cost}
        )
        breakdown = self._po_supplier_each.setdefault(staged_po_id, {})
        breakdown[sku_id] = {credit_supplier_id: quantity_each}

        self._emit_event(
            "PO_STAGED",
            staged_po_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            cost,
        )

        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "target_po_id": target_po_id,
            "staged_po_id": staged_po_id,
            "staged_each": quantity_each,
            "remaining_backorder_each": remaining_backorder_each,
            "spo_status": spo["status"],
        }

    # ------------------------------------------------------------------
    # Idempotency replay / conflict resolution
    # ------------------------------------------------------------------
    @staticmethod
    def _resolve_idempotent_replay(
        by_event_id, by_key, event_id, idempotency_key, po_id, shipment_id
    ):
        """Return the original success data for an exact replay, else ``None``.

        A brand new ``(event_id, idempotency_key)`` pair returns ``None`` so
        the caller proceeds normally. A pair that was already processed is
        idempotent only when *both* keys belong to the same earlier event and
        the replayed payload (``po_id`` / ``shipment_id``) is unchanged.

        Raises ``ApiError(IDEMPOTENCY_CONFLICT, ...)`` when:

        * one key was seen before and the other is brand new (mixing), or
        * the two keys belong to two different earlier events, or
        * the keys match an earlier event but ``po_id`` / ``shipment_id``
          differ from the original payload.

        Nothing is ever mutated here, so every rejection leaves zero state
        change behind.
        """
        seen_event = by_event_id.get(event_id)
        seen_key = by_key.get(idempotency_key)
        if seen_event is None and seen_key is None:
            return None

        if seen_event is None or seen_key is None:
            raise ApiError(
                IDEMPOTENCY_CONFLICT,
                "idempotency conflict: event_id '%s' and idempotency_key "
                "'%s' must both be new or both belong to the same earlier "
                "event" % (event_id, idempotency_key),
            )

        if (
            seen_event.get("event_id") != event_id
            or seen_event.get("idempotency_key") != idempotency_key
            or seen_key.get("event_id") != event_id
            or seen_key.get("idempotency_key") != idempotency_key
        ):
            raise ApiError(
                IDEMPOTENCY_CONFLICT,
                "idempotency conflict: event_id '%s' and idempotency_key "
                "'%s' belong to different earlier events"
                % (event_id, idempotency_key),
            )

        if (
            seen_event.get("po_id") != po_id
            or seen_event.get("shipment_id") != shipment_id
        ):
            raise ApiError(
                IDEMPOTENCY_CONFLICT,
                "idempotency conflict: replay of event_id '%s' changed the "
                "payload (po_id '%s' -> '%s', shipment_id '%s' -> '%s')"
                % (
                    event_id,
                    seen_event.get("po_id"),
                    po_id,
                    seen_event.get("shipment_id"),
                    shipment_id,
                ),
            )

        return dict(seen_event)

    # ------------------------------------------------------------------
    # WMS dispatch notification ingestion (idempotent)
    # ------------------------------------------------------------------
    def _ingest_wms_dispatch(self, request):
        # The idempotency keys and the payload identity are validated first so
        # a replay can be recognized safely; a replay (or a conflicting one)
        # always wins over any other validation because it produces zero
        # additional effects.
        event_id = require_nonempty_str(request, "event_id")
        idempotency_key = require_nonempty_str(request, "idempotency_key")
        po_id = require_nonempty_str(request, "po_id")
        shipment_id = require_nonempty_str(request, "shipment_id")

        replay = self._resolve_idempotent_replay(
            self._dispatch_by_event_id,
            self._dispatch_by_idempotency,
            event_id,
            idempotency_key,
            po_id,
            shipment_id,
        )
        if replay is not None:
            # Exact original success response, zero additional effects.
            return replay

        po = self._pos.get(po_id)
        if po is None:
            raise ApiError(NOT_FOUND, "unknown po_id '%s'" % po_id)

        if po["status"] == "RECEIPT_PENDING_DISPATCH":
            return self._dispatch_pending_receipt(
                po=po,
                po_id=po_id,
                shipment_id=shipment_id,
                event_id=event_id,
                idempotency_key=idempotency_key,
            )

        if po["status"] == "CANCELLED":
            # A cancelled PO never dispatches (and no cache entry exists, so
            # this is always a brand new event).
            raise ApiError(
                INVALID_STATE,
                "purchase order '%s' is CANCELLED and cannot be dispatched"
                % po_id,
            )

        if po["status"] == "EXPIRED":
            # An expired reservation has released its stock and credit, so it
            # never dispatches (new events only; replays are cached above).
            raise ApiError(
                INVALID_STATE,
                "purchase order '%s' is EXPIRED and cannot be dispatched"
                % po_id,
            )

        if po["status"] not in ("RESERVED", "STAGED"):
            raise ApiError(
                INVALID_STATE,
                "purchase order '%s' cannot be dispatched from status '%s'"
                % (po_id, po["status"]),
            )

        dc_id = po["dc_id"]
        if po["status"] == "STAGED":
            # Cross-docked stock ships straight out of outbound staging.
            from_bucket = dc_outbound_staging_bucket(dc_id)
        else:
            from_bucket = dc_reserved_bucket(dc_id)
        to_bucket = IN_TRANSIT_BUCKET

        total_dispatched_each = 0
        for line in po["lines"]:
            total_dispatched_each += line["quantity_each"]

        # All checks passed: commit ledger movements and PO state atomically.
        for line in po["lines"]:
            sku_id = line["sku_id"]
            quantity_each = line["quantity_each"]
            movement_id = "WMS:%s:%s" % (event_id, sku_id)
            record = {
                "movement_id": movement_id,
                "from_bucket": from_bucket,
                "to_bucket": to_bucket,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
            }
            self._add_movement(record, cause_id=po_id)
            self._apply_delta(from_bucket, sku_id, -quantity_each)
            self._apply_delta(to_bucket, sku_id, quantity_each)

        po["status"] = "DISPATCHED"
        # Lot identity: any FEFO lot reservations now travel in transit.
        self._lot_after_dispatch(po_id)
        # Remembered so a later store receipt can verify its shipment_id.
        self._dispatch_shipments[po_id] = shipment_id

        self._emit_event(
            "PO_DISPATCHED",
            po_id,
            po["store_id"],
            dc_id,
            self._single_sku_id(po["lines"]),
            total_dispatched_each,
            po.get("total_cost", 0),
        )

        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": "DISPATCHED",
            "total_dispatched_each": total_dispatched_each,
        }
        # Remember the response under both keys (failures are never cached).
        self._dispatch_by_event_id[event_id] = data
        self._dispatch_by_idempotency[idempotency_key] = data
        return dict(data)

    def _dispatch_pending_receipt(
        self, po, po_id, shipment_id, event_id, idempotency_key
    ):
        """Dispatch a PO whose store receipt already arrived out of order.

        Both ledger legs are applied here so ``IN_TRANSIT`` never goes
        negative, and the PO lands in the same ``DELIVERED`` state (with the
        same balances) as the normal receipt-after-dispatch ordering.
        """
        pending_shipment_id = self._pending_receipts.get(po_id)
        if shipment_id != pending_shipment_id:
            raise ApiError(
                VALIDATION_ERROR,
                "shipment_id '%s' does not match pending receipt shipment "
                "'%s' for purchase order '%s'"
                % (shipment_id, pending_shipment_id, po_id),
            )

        dc_id = po["dc_id"]
        store_id = po["store_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        onhand_bucket = store_onhand_bucket(store_id)

        total_dispatched_each = 0
        for line in po["lines"]:
            total_dispatched_each += line["quantity_each"]

        # All checks passed: commit every ledger movement and PO state change.
        # Leg 1 (reserved -> in transit) for every line, then leg 2
        # (in transit -> store on hand) for every line, mirroring the exact
        # movement sequence produced by the normal dispatch/receipt ordering.
        for line in po["lines"]:
            sku_id = line["sku_id"]
            quantity_each = line["quantity_each"]
            movement_id = "WMS:%s:%s:DISPATCH" % (event_id, sku_id)
            record = {
                "movement_id": movement_id,
                "from_bucket": reserved_bucket,
                "to_bucket": IN_TRANSIT_BUCKET,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
            }
            self._add_movement(record, cause_id=po_id)
            self._apply_delta(reserved_bucket, sku_id, -quantity_each)
            self._apply_delta(IN_TRANSIT_BUCKET, sku_id, quantity_each)

        for line in po["lines"]:
            sku_id = line["sku_id"]
            quantity_each = line["quantity_each"]
            movement_id = "WMS:%s:%s:RECEIPT" % (event_id, sku_id)
            record = {
                "movement_id": movement_id,
                "from_bucket": IN_TRANSIT_BUCKET,
                "to_bucket": onhand_bucket,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
            }
            self._add_movement(record, cause_id=po_id)
            self._apply_delta(IN_TRANSIT_BUCKET, sku_id, -quantity_each)
            self._apply_delta(onhand_bucket, sku_id, quantity_each)

        po["status"] = "DELIVERED"
        # Lot identity: reserved -> in transit -> store on hand, exactly as
        # the normal dispatch-then-receipt ordering records it.
        self._lot_after_dispatch(po_id)
        self._lot_after_receipt(po_id, store_id)
        self._remember_store_sku_suppliers(store_id, po_id, po)
        self._pending_receipts.pop(po_id, None)
        self._dispatch_shipments[po_id] = shipment_id

        self._emit_event(
            "PO_DISPATCHED",
            po_id,
            store_id,
            dc_id,
            self._single_sku_id(po["lines"]),
            total_dispatched_each,
            po.get("total_cost", 0),
        )
        self._emit_event(
            "GOODS_RECEIVED",
            po_id,
            store_id,
            dc_id,
            self._single_sku_id(po["lines"]),
            total_dispatched_each,
            po.get("total_cost", 0),
        )

        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": "DELIVERED",
            "total_dispatched_each": total_dispatched_each,
        }
        # Remember the response under both keys (failures are never cached).
        self._dispatch_by_event_id[event_id] = data
        self._dispatch_by_idempotency[idempotency_key] = data
        return dict(data)

    # ------------------------------------------------------------------
    # Store receipt ingestion (idempotent, order-independent)
    # ------------------------------------------------------------------
    def _ingest_store_receipt(self, request):
        # Idempotency keys and the payload identity are validated first so a
        # replay (or a conflicting replay) always wins over any other
        # validation; both produce zero additional effects.
        event_id = require_nonempty_str(request, "event_id")
        idempotency_key = require_nonempty_str(request, "idempotency_key")
        po_id = require_nonempty_str(request, "po_id")
        shipment_id = require_nonempty_str(request, "shipment_id")

        replay = self._resolve_idempotent_replay(
            self._receipt_by_event_id,
            self._receipt_by_idempotency,
            event_id,
            idempotency_key,
            po_id,
            shipment_id,
        )
        if replay is not None:
            # Exact original success response, zero additional effects.
            return replay

        po = self._pos.get(po_id)
        if po is None:
            raise ApiError(NOT_FOUND, "unknown po_id '%s'" % po_id)

        store_id = po["store_id"]
        total_received_each = 0
        for line in po["lines"]:
            total_received_each += line["quantity_each"]

        status = po["status"]

        if status == "RESERVED":
            # Out-of-order receipt: the dispatch has not happened yet, so no
            # ledger movement is appended (IN_TRANSIT must never go
            # negative). The pending receipt is remembered for the dispatch.
            po["status"] = "RECEIPT_PENDING_DISPATCH"
            self._pending_receipts[po_id] = shipment_id
            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": store_id,
                "status": "RECEIPT_PENDING_DISPATCH",
                "total_received_each": total_received_each,
                "anomaly": "OUT_OF_ORDER_RECEIPT",
            }
            # Remember the response under both keys (failures never cached).
            self._receipt_by_event_id[event_id] = data
            self._receipt_by_idempotency[idempotency_key] = data
            return dict(data)

        if status != "DISPATCHED":
            raise ApiError(
                INVALID_STATE,
                "purchase order '%s' cannot receive a store receipt from "
                "status '%s'" % (po_id, status),
            )

        dispatched_shipment_id = self._dispatch_shipments.get(po_id)
        if shipment_id != dispatched_shipment_id:
            raise ApiError(
                VALIDATION_ERROR,
                "shipment_id '%s' does not match dispatched shipment '%s' "
                "for purchase order '%s'"
                % (shipment_id, dispatched_shipment_id, po_id),
            )

        onhand_bucket = store_onhand_bucket(store_id)
        for line in po["lines"]:
            sku_id = line["sku_id"]
            quantity_each = line["quantity_each"]
            movement_id = "RECEIPT:%s:%s" % (event_id, sku_id)
            record = {
                "movement_id": movement_id,
                "from_bucket": IN_TRANSIT_BUCKET,
                "to_bucket": onhand_bucket,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
            }
            self._add_movement(record, cause_id=po_id)
            self._apply_delta(IN_TRANSIT_BUCKET, sku_id, -quantity_each)
            self._apply_delta(onhand_bucket, sku_id, quantity_each)

        po["status"] = "DELIVERED"
        # Lot identity: any FEFO lot in transit now sits at the store.
        self._lot_after_receipt(po_id, store_id)

        self._emit_event(
            "GOODS_RECEIVED",
            po_id,
            store_id,
            po["dc_id"],
            self._single_sku_id(po["lines"]),
            total_received_each,
            po.get("total_cost", 0),
        )

        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "store_id": store_id,
            "status": "DELIVERED",
            "total_received_each": total_received_each,
            "anomaly": None,
        }
        # Remember the response under both keys (failures never cached).
        self._receipt_by_event_id[event_id] = data
        self._receipt_by_idempotency[idempotency_key] = data
        return dict(data)

    # ------------------------------------------------------------------
    # Store receipt discrepancies (good / damaged / short conservation)
    # ------------------------------------------------------------------
    def _record_store_discrepancy_receipt(self, request):
        receipt_id = require_nonempty_str(request, "receipt_id")
        po_id = require_nonempty_str(request, "po_id")
        sku_id = require_nonempty_str(request, "sku_id")
        good_each = require_int(request, "good_each", minimum=0)
        damaged_each = require_int(request, "damaged_each", minimum=0)

        if receipt_id in self._discrepancy_receipts:
            raise ApiError(
                DUPLICATE_ID,
                "receipt_id '%s' is already recorded" % receipt_id,
            )

        po = self._pos.get(po_id)
        if po is None:
            raise ApiError(NOT_FOUND, "unknown po_id '%s'" % po_id)
        if po["status"] != "DISPATCHED":
            raise ApiError(
                INVALID_STATE,
                "purchase order '%s' cannot record a discrepancy receipt "
                "from status '%s'" % (po_id, po["status"]),
            )

        shipped_each = None
        for line in po["lines"]:
            if line["sku_id"] != sku_id:
                continue
            if shipped_each is None:
                shipped_each = line["quantity_each"]
            else:
                shipped_each += line["quantity_each"]
        if shipped_each is None:
            raise ApiError(
                VALIDATION_ERROR,
                "purchase order '%s' has no line for sku '%s'"
                % (po_id, sku_id),
            )

        if good_each + damaged_each > shipped_each:
            raise ApiError(
                VALIDATION_ERROR,
                "good_each + damaged_each (%d) exceeds shipped quantity (%d) "
                "for purchase order '%s'"
                % (good_each + damaged_each, shipped_each, po_id),
            )

        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each
        store_id = po["store_id"]
        store_bucket = store_onhand_bucket(store_id)

        # All checks passed: commit every ledger movement and PO state change.
        if good_each > 0:
            self._remember_store_sku_suppliers(
                store_id, po_id, po, sku_id=sku_id
            )
            movement_id = self._unique_movement_id(
                "DISCREPANCY:%s:%s:GOOD" % (receipt_id, sku_id)
            )
            self._commit_movement(
                movement_id,
                IN_TRANSIT_BUCKET,
                store_bucket,
                sku_id,
                good_each,
                cause_id=po_id,
            )
        if loss_each > 0:
            movement_id = self._unique_movement_id(
                "DISCREPANCY:%s:%s:LOSS" % (receipt_id, sku_id)
            )
            self._commit_movement(
                movement_id,
                IN_TRANSIT_BUCKET,
                LOSS_UNSELLABLE_BUCKET,
                sku_id,
                loss_each,
                cause_id=po_id,
            )

        if loss_each > 0:
            status = "DELIVERED_WITH_DISCREPANCY"
        else:
            status = "DELIVERED"
        po["status"] = status
        self._discrepancy_receipts.add(receipt_id)

        unit_price = self._po_unit_prices.get(po_id, 0)
        self._emit_event(
            "DISCREPANCY_RECORDED",
            po_id,
            store_id,
            po["dc_id"],
            sku_id,
            loss_each,
            loss_each * unit_price,
        )

        return {
            "receipt_id": receipt_id,
            "po_id": po_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "shipped_each": shipped_each,
            "good_each": good_each,
            "damaged_each": damaged_each,
            "short_each": short_each,
            "status": status,
        }

    # ------------------------------------------------------------------
    # Reverse logistics: store -> DC quarantine -> restock or vendor credit
    # ------------------------------------------------------------------
    def _create_rma(self, request):
        rma_id = require_nonempty_str(request, "rma_id")
        store_id = require_nonempty_str(request, "store_id")
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)
        unit_credit = require_int(request, "unit_credit", minimum=0)
        reason = require_nonempty_str(request, "reason")

        if rma_id in self._rmas:
            raise ApiError(
                DUPLICATE_ID, "rma_id '%s' already exists" % rma_id
            )
        if store_id not in self._stores:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        quantity_each = self._to_each(sku, quantity, unit)

        store_bucket = store_onhand_bucket(store_id)
        available = self._balances.get((store_bucket, sku_id), 0)
        if available < quantity_each:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient stock in '%s' for sku '%s': have %d, need %d"
                % (store_bucket, sku_id, available, quantity_each),
            )

        quarantine_bucket = dc_quarantine_bucket(dc_id)

        # All checks passed: commit ledger movement and RMA record together.
        movement_id = self._unique_movement_id("RMA:%s:CREATE" % rma_id)
        self._commit_movement(
            movement_id,
            store_bucket,
            quarantine_bucket,
            sku_id,
            quantity_each,
            cause_id=rma_id,
        )

        rma = {
            "rma_id": rma_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_credit": quantity_each * unit_credit,
            "reason": reason,
            "status": "IN_QUARANTINE",
        }
        self._rmas[rma_id] = rma
        self._emit_event(
            "RMA_CREATED",
            rma_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            rma["total_credit"],
        )
        return dict(rma)

    def _dispose_rma(self, request):
        rma_id = require_nonempty_str(request, "rma_id")
        disposition = require_choice(request, "disposition", RMA_DISPOSITIONS)

        rma = self._rmas.get(rma_id)
        if rma is None:
            raise ApiError(NOT_FOUND, "unknown rma_id '%s'" % rma_id)
        if rma["status"] != "IN_QUARANTINE":
            raise ApiError(
                INVALID_STATE,
                "RMA '%s' cannot be disposed from status '%s'"
                % (rma_id, rma["status"]),
            )

        dc_id = rma["dc_id"]
        sku_id = rma["sku_id"]
        quantity_each = rma["quantity_each"]
        quarantine_bucket = dc_quarantine_bucket(dc_id)
        supplier_id = self._skus[sku_id]["supplier_id"]

        if disposition == "RESTOCK":
            if (dc_id, sku_id) in self._frozen_locations:
                raise ApiError(
                    LOCATION_FROZEN,
                    "location (dc '%s', sku '%s') is frozen pending "
                    "reconciliation" % (dc_id, sku_id),
                )
            to_bucket = dc_available_bucket(dc_id)
            new_status = "RESTOCKED"
        else:  # RETURN_TO_VENDOR
            to_bucket = vendor_credit_bucket(supplier_id)
            new_status = "RETURNED_TO_VENDOR"

        # All checks passed: commit ledger movement, RMA state and credit.
        movement_id = self._unique_movement_id("RMA:%s:DISPOSE" % rma_id)
        self._commit_movement(
            movement_id,
            quarantine_bucket,
            to_bucket,
            sku_id,
            quantity_each,
            cause_id=rma_id,
        )

        rma["status"] = new_status

        # Refund the (store_id, supplier_id) credit bucket that the SKU's
        # goods were procured against, floored at 0.
        store_id = rma["store_id"]
        self._refund_rma_credit(store_id, sku_id, rma["total_credit"])

        self._emit_event(
            "RMA_DISPOSED",
            rma_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            rma["total_credit"],
        )

        data = dict(rma)
        # Reported total spans every supplier bucket of the store.
        data["store_credit_used"] = self._store_credit_used_total(store_id)
        return data

    # ------------------------------------------------------------------
    # Inter-DC stock transfers (rebalancing via an explicit transit bucket)
    # ------------------------------------------------------------------
    def _initiate_dc_transfer(self, request):
        transfer_id = require_nonempty_str(request, "transfer_id")
        from_dc_id = require_nonempty_str(request, "from_dc_id")
        to_dc_id = require_nonempty_str(request, "to_dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)

        if transfer_id in self._transfers:
            raise ApiError(
                DUPLICATE_ID, "transfer_id '%s' already exists" % transfer_id
            )
        if from_dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown from_dc_id '%s'" % from_dc_id)
        if to_dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown to_dc_id '%s'" % to_dc_id)
        if from_dc_id == to_dc_id:
            raise ApiError(
                VALIDATION_ERROR,
                "'from_dc_id' and 'to_dc_id' must be distinct (both '%s')"
                % from_dc_id,
            )
        from_region = self._dcs[from_dc_id]["region"]
        to_region = self._dcs[to_dc_id]["region"]
        if from_region != to_region:
            raise ApiError(
                INVALID_STATE,
                "inter-DC transfers must stay within one region: dc '%s' is "
                "in region '%s' and dc '%s' is in region '%s' (use "
                "'initiate_region_transfer' for cross-region moves)"
                % (from_dc_id, from_region, to_dc_id, to_region),
            )
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        quantity_each = self._to_each(sku, quantity, unit)

        # Frozen-location invariant for both endpoints, checked before any
        # state change (atomic reject).
        for dc_id in (from_dc_id, to_dc_id):
            if (dc_id, sku_id) in self._frozen_locations:
                raise ApiError(
                    LOCATION_FROZEN,
                    "location (dc '%s', sku '%s') is frozen pending "
                    "reconciliation" % (dc_id, sku_id),
                )

        from_bucket = dc_available_bucket(from_dc_id)
        available = self._balances.get((from_bucket, sku_id), 0)
        if available < quantity_each:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient stock in '%s' for sku '%s': have %d, need %d"
                % (from_bucket, sku_id, available, quantity_each),
            )

        # All checks passed: commit ledger movement and transfer record together.
        movement_id = "TRANSFER:%s:OUT" % transfer_id
        record = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": IN_TRANSIT_INTER_DC_BUCKET,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }
        self._add_movement(record, cause_id=transfer_id)
        self._apply_delta(from_bucket, sku_id, -quantity_each)
        self._apply_delta(IN_TRANSIT_INTER_DC_BUCKET, sku_id, quantity_each)

        transfer = {
            "transfer_id": transfer_id,
            "from_dc_id": from_dc_id,
            "to_dc_id": to_dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "status": "IN_TRANSIT",
        }
        self._transfers[transfer_id] = transfer
        return dict(transfer)

    def _complete_dc_transfer(self, request):
        transfer_id = require_nonempty_str(request, "transfer_id")
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise ApiError(
                NOT_FOUND, "unknown transfer_id '%s'" % transfer_id
            )
        if transfer["status"] != "IN_TRANSIT":
            raise ApiError(
                INVALID_STATE,
                "transfer '%s' cannot be completed from status '%s'"
                % (transfer_id, transfer["status"]),
            )

        to_dc_id = transfer["to_dc_id"]
        sku_id = transfer["sku_id"]
        if (to_dc_id, sku_id) in self._frozen_locations:
            raise ApiError(
                LOCATION_FROZEN,
                "location (dc '%s', sku '%s') is frozen pending reconciliation"
                % (to_dc_id, sku_id),
            )

        quantity_each = transfer["quantity_each"]
        to_bucket = dc_available_bucket(to_dc_id)

        # All checks passed: commit ledger movement and transfer state together.
        movement_id = "TRANSFER:%s:IN" % transfer_id
        record = {
            "movement_id": movement_id,
            "from_bucket": IN_TRANSIT_INTER_DC_BUCKET,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }
        self._add_movement(record, cause_id=transfer_id)
        self._apply_delta(IN_TRANSIT_INTER_DC_BUCKET, sku_id, -quantity_each)
        self._apply_delta(to_bucket, sku_id, quantity_each)

        transfer["status"] = "COMPLETED"
        return dict(transfer)

    def _get_transfer(self, request):
        transfer_id = require_nonempty_str(request, "transfer_id")
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise ApiError(
                NOT_FOUND, "unknown transfer_id '%s'" % transfer_id
            )
        return dict(transfer)

    # ------------------------------------------------------------------
    # Inter-region transfers (two-phase, via a region transit bucket)
    # ------------------------------------------------------------------
    def _initiate_region_transfer(self, request):
        """Move stock from a DC's available bucket into region transit."""
        transfer_id = require_nonempty_str(request, "transfer_id")
        from_dc_id = require_nonempty_str(request, "from_dc_id")
        to_dc_id = require_nonempty_str(request, "to_dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)

        if transfer_id in self._region_transfers:
            raise ApiError(
                DUPLICATE_ID,
                "region transfer '%s' already exists" % transfer_id,
            )
        if from_dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown from_dc_id '%s'" % from_dc_id)
        if to_dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown to_dc_id '%s'" % to_dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        from_region = self._dcs[from_dc_id]["region"]
        to_region = self._dcs[to_dc_id]["region"]
        if from_region == to_region:
            raise ApiError(
                INVALID_STATE,
                "region transfers must cross regions: dc '%s' and dc '%s' "
                "are both in region '%s'"
                % (from_dc_id, to_dc_id, from_region),
            )

        quantity_each = self._to_each(sku, quantity, unit)

        # Frozen-location invariant for both endpoints, checked before any
        # state change (atomic reject).
        for dc_id in (from_dc_id, to_dc_id):
            if (dc_id, sku_id) in self._frozen_locations:
                raise ApiError(
                    LOCATION_FROZEN,
                    "location (dc '%s', sku '%s') is frozen pending "
                    "reconciliation" % (dc_id, sku_id),
                )

        from_bucket = dc_available_bucket(from_dc_id)
        available = self._balances.get((from_bucket, sku_id), 0)
        if available < quantity_each:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient stock in '%s' for sku '%s': have %d, need %d"
                % (from_bucket, sku_id, available, quantity_each),
            )

        transit_bucket = region_transit_bucket(from_dc_id, to_dc_id)

        # All checks passed: commit ledger movement and transfer record
        # together.
        self._commit_movement(
            self._unique_movement_id("REGION_TRANSFER:%s:OUT" % transfer_id),
            from_bucket,
            transit_bucket,
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )

        transfer = {
            "transfer_id": transfer_id,
            "from_dc_id": from_dc_id,
            "to_dc_id": to_dc_id,
            "from_region": from_region,
            "to_region": to_region,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "status": "IN_TRANSIT",
        }
        self._region_transfers[transfer_id] = transfer
        return dict(transfer)

    def _complete_region_transfer(self, request):
        """Move in-transit region stock into the destination DC's available."""
        transfer_id = require_nonempty_str(request, "transfer_id")
        transfer = self._region_transfers.get(transfer_id)
        if transfer is None:
            raise ApiError(
                NOT_FOUND, "unknown transfer_id '%s'" % transfer_id
            )
        if transfer["status"] != "IN_TRANSIT":
            raise ApiError(
                INVALID_STATE,
                "region transfer '%s' cannot be completed from status '%s'"
                % (transfer_id, transfer["status"]),
            )

        from_dc_id = transfer["from_dc_id"]
        to_dc_id = transfer["to_dc_id"]
        sku_id = transfer["sku_id"]
        if (to_dc_id, sku_id) in self._frozen_locations:
            raise ApiError(
                LOCATION_FROZEN,
                "location (dc '%s', sku '%s') is frozen pending reconciliation"
                % (to_dc_id, sku_id),
            )

        quantity_each = transfer["quantity_each"]
        transit_bucket = region_transit_bucket(from_dc_id, to_dc_id)
        to_bucket = dc_available_bucket(to_dc_id)

        # All checks passed: commit ledger movement and transfer state
        # together.
        self._commit_movement(
            self._unique_movement_id("REGION_TRANSFER:%s:IN" % transfer_id),
            transit_bucket,
            to_bucket,
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )

        transfer["status"] = "COMPLETED"
        return dict(transfer)

    # ------------------------------------------------------------------
    # Regional inventory summary (read-only aggregation over a region)
    # ------------------------------------------------------------------
    def _get_region_summary(self, request):
        region = require_nonempty_str(request, "region")
        sku_id = require_nonempty_str(request, "sku_id")
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        dc_available_each = 0
        dc_reserved_each = 0
        region_dc_ids = set()
        for dc_id in sorted(self._dcs):
            if self._dcs[dc_id]["region"] != region:
                continue
            region_dc_ids.add(dc_id)
            dc_available_each += self._balances.get(
                (dc_available_bucket(dc_id), sku_id), 0
            )
            dc_reserved_each += self._balances.get(
                (dc_reserved_bucket(dc_id), sku_id), 0
            )

        in_transit_outbound_each = 0
        in_transit_inbound_each = 0
        for transfer in self._region_transfers.values():
            if transfer["status"] != "IN_TRANSIT":
                continue
            if transfer["sku_id"] != sku_id:
                continue
            if transfer["from_dc_id"] in region_dc_ids:
                in_transit_outbound_each += transfer["quantity_each"]
            if transfer["to_dc_id"] in region_dc_ids:
                in_transit_inbound_each += transfer["quantity_each"]

        return {
            "region": region,
            "sku_id": sku_id,
            "dc_available_each": dc_available_each,
            "dc_reserved_each": dc_reserved_each,
            "in_transit_outbound_each": in_transit_outbound_each,
            "in_transit_inbound_each": in_transit_inbound_each,
        }

    # ------------------------------------------------------------------
    # Priority fair-share allocation (tier-weighted rationing)
    # ------------------------------------------------------------------
    def _allocate_fair_share(self, request):
        allocation_id = require_nonempty_str(request, "allocation_id")
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        raw_requests = require_key(request, "requests")
        ttl_days = self._optional_ttl_days(request)
        expires_at = self._expires_at_for_ttl(ttl_days)
        # 'allow_cross_region' is optional and must be a strict bool when
        # supplied.
        allow_cross_region = optional_bool(
            request, "allow_cross_region", False
        )
        # 'policy' is optional and selects the weighting basis: tier weights
        # (default, legacy behaviour) or trailing consumption.
        raw_policy = request.get("policy")
        if raw_policy is None:
            policy = DEFAULT_FAIR_SHARE_POLICY
        else:
            if type(raw_policy) is not str:
                raise ApiError(VALIDATION_ERROR, "'policy' must be a string")
            if raw_policy not in FAIR_SHARE_POLICIES:
                raise ApiError(
                    VALIDATION_ERROR,
                    "'policy' must be one of %s"
                    % ", ".join(sorted(FAIR_SHARE_POLICIES)),
                )
            policy = raw_policy
        if policy == PROPORTIONAL_TO_CONSUMPTION:
            # Consumption weighting needs a reference date: an explicit
            # 'as_of_date' or the active business clock.
            as_of_date = self._resolve_as_of_date(request, required=True)
        else:
            as_of_date = None
            if request.get("as_of_date") is not None:
                as_of_date = require_iso_date(request, "as_of_date")

        if allocation_id in self._allocations:
            raise ApiError(
                DUPLICATE_ID,
                "allocation_id '%s' already exists" % allocation_id,
            )
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if (dc_id, sku_id) in self._frozen_locations:
            raise ApiError(
                LOCATION_FROZEN,
                "location (dc '%s', sku '%s') is frozen pending reconciliation"
                % (dc_id, sku_id),
            )

        if type(raw_requests) is not list or not raw_requests:
            raise ApiError(
                VALIDATION_ERROR, "'requests' must be a non-empty list"
            )

        store_ids = []       # input order
        requested_each = []  # aligned with store_ids
        weights = []         # aligned with store_ids
        seen = set()
        multiple = self._order_multiple_each(sku_id)
        for index, entry in enumerate(raw_requests):
            if type(entry) is not dict:
                raise ApiError(
                    VALIDATION_ERROR, "requests[%d] must be a dict" % index
                )
            store_id = require_nonempty_str(entry, "store_id")
            quantity = require_int(entry, "quantity", minimum=1)
            unit = require_choice(entry, "unit", UOM_UNITS)

            store = self._stores.get(store_id)
            if store is None:
                raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)
            # Fair-share regional restriction: every requested store must
            # belong to the target DC's region unless cross-region allocation
            # was explicitly allowed (checked before any state change, so a
            # rejection is fully atomic).
            if not allow_cross_region:
                message = self._store_region_blocker(store_id, dc_id)
                if message is not None:
                    raise ApiError(VALIDATION_ERROR, message)
            if store_id in seen:
                raise ApiError(
                    VALIDATION_ERROR,
                    "requests contains duplicate store_id '%s'" % store_id,
                )
            seen.add(store_id)

            quantity_each = self._to_each(sku, quantity, unit)
            # Order-multiple invariant: every store's request must be an
            # exact multiple of the SKU's order multiple (atomic reject,
            # checked before any state change).
            if multiple > 1 and quantity_each % multiple != 0:
                raise ApiError(
                    VALIDATION_ERROR,
                    "requested quantity %d for store '%s' and sku '%s' is not "
                    "a multiple of its order_multiple_each %d"
                    % (quantity_each, store_id, sku_id, multiple),
                )

            store_ids.append(store_id)
            requested_each.append(quantity_each)
            if policy == PROPORTIONAL_TO_CONSUMPTION:
                # Weight = trailing 7-day consumption of this store/SKU,
                # floored at 1 so a store with no history still receives a
                # proportional (never zero) share.
                weight = self._trailing_consumption_each(
                    store_id, sku_id, as_of_date
                )
                if weight < 1:
                    weight = 1
            else:
                weight = TIER_WEIGHTS[store["tier"]]
            weights.append(weight)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available = self._balances.get((available_bucket, sku_id), 0)
        if available < 0:
            available = 0

        # Allocation operates in whole order multiples: the pool and every
        # store's request are divided by the multiple, the weighted
        # proportional rationing runs on whole units, and each granted unit
        # is converted back to EACH. Any leftover below one multiple stays in
        # DC:<dc_id>:AVAILABLE.
        pool_units = available // multiple
        requested_units = [
            quantity_each // multiple for quantity_each in requested_each
        ]

        total_requested_units = 0
        for units in requested_units:
            total_requested_units += units

        if total_requested_units <= pool_units:
            allocated_units = list(requested_units)
        else:
            allocated_units = self._ration_scarce(
                pool_units, requested_units, weights, store_ids
            )

        allocated = [units * multiple for units in allocated_units]

        total_allocated_each = 0
        for quantity_each in allocated:
            total_allocated_each += quantity_each

        # Commit the stock moves (input order, only stores receiving stock).
        for index, store_id in enumerate(store_ids):
            quantity_each = allocated[index]
            if quantity_each <= 0:
                continue
            movement_id = "ALLOCATION:%s:%s" % (allocation_id, store_id)
            record = {
                "movement_id": movement_id,
                "from_bucket": available_bucket,
                "to_bucket": reserved_bucket,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
            }
            self._add_movement(record, cause_id=allocation_id)
            self._apply_delta(available_bucket, sku_id, -quantity_each)
            self._apply_delta(reserved_bucket, sku_id, quantity_each)

        result = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": total_allocated_each,
            "allocations": [
                {
                    "store_id": store_ids[index],
                    "tier": self._stores[store_ids[index]]["tier"],
                    "requested_each": requested_each[index],
                    "allocated_each": allocated[index],
                }
                for index in range(len(store_ids))
            ],
        }
        self._allocations[allocation_id] = result
        self._allocation_status[allocation_id] = "ACTIVE"
        if expires_at is not None:
            self._allocation_expires_at[allocation_id] = expires_at
        return self._copy_allocation(result)

    @staticmethod
    def _ration_scarce(pool, needs, weights, store_ids):
        """Split a scarce ``pool`` of whole ``Each`` units across stores.

        Iteratively grants ``(remaining_pool * weight) // active_weight_sum``
        (capped at each store's remaining need) until no unsatisfied store
        receives a whole weighted unit, then hands out the leftover units one
        ``Each`` at a time ordered by ``(-tier_weight, store_id)``.
        """
        count = len(needs)
        allocated = [0] * count
        remaining = list(needs)

        while pool > 0:
            active = [i for i in range(count) if remaining[i] > 0]
            if not active:
                break
            weight_sum = 0
            for i in active:
                weight_sum += weights[i]
            granted_total = 0
            for i in active:
                share = (pool * weights[i]) // weight_sum
                if share > remaining[i]:
                    share = remaining[i]
                if share > 0:
                    allocated[i] += share
                    remaining[i] -= share
                    granted_total += share
            if granted_total <= 0:
                break
            pool -= granted_total

        while pool > 0:
            candidates = [i for i in range(count) if remaining[i] > 0]
            if not candidates:
                break
            candidates.sort(key=lambda i: (-weights[i], store_ids[i]))
            winner = candidates[0]
            allocated[winner] += 1
            remaining[winner] -= 1
            pool -= 1

        return allocated

    def _release_allocation(self, request):
        """Release an active fair-share allocation back to DC available stock.

        Every store's granted quantity moves from ``DC:<dc_id>:RESERVED`` back
        to ``DC:<dc_id>:AVAILABLE`` and the allocation is marked ``RELEASED``.
        """
        allocation_id = require_nonempty_str(request, "allocation_id")
        allocation = self._allocations.get(allocation_id)
        if allocation is None:
            raise ApiError(
                NOT_FOUND, "unknown allocation_id '%s'" % allocation_id
            )
        if self._allocation_status.get(allocation_id, "ACTIVE") != "ACTIVE":
            raise ApiError(
                INVALID_STATE,
                "allocation '%s' is already %s"
                % (
                    allocation_id,
                    self._allocation_status.get(allocation_id, "ACTIVE"),
                ),
            )

        dc_id = allocation["dc_id"]
        sku_id = allocation["sku_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)

        released_each = 0
        for entry in allocation["allocations"]:
            quantity_each = entry["allocated_each"]
            if quantity_each <= 0:
                continue
            store_id = entry["store_id"]
            movement_id = self._unique_movement_id(
                "ALLOCATION_RELEASE:%s:%s" % (allocation_id, store_id)
            )
            self._commit_movement(
                movement_id,
                reserved_bucket,
                available_bucket,
                sku_id,
                quantity_each,
                cause_id=allocation_id,
            )
            released_each += quantity_each

        self._allocation_status[allocation_id] = "RELEASED"
        return {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "released_each": released_each,
            "status": "RELEASED",
        }

    @staticmethod
    def _copy_allocation(allocation):
        copy = dict(allocation)
        copy["allocations"] = [
            dict(entry) for entry in allocation["allocations"]
        ]
        return copy

    # ------------------------------------------------------------------
    # Batch & FEFO lot management (lot-level expiry tracking)
    # ------------------------------------------------------------------
    def _receive_lot(self, request):
        lot_id = require_nonempty_str(request, "lot_id")
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)
        expiry_date = require_iso_date(request, "expiry_date")
        supplier_id = self._optional_supplier_id(request)

        if lot_id in self._lots:
            raise ApiError(
                DUPLICATE_ID, "lot_id '%s' already exists" % lot_id
            )
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if (dc_id, sku_id) in self._frozen_locations:
            raise ApiError(
                LOCATION_FROZEN,
                "location (dc '%s', sku '%s') is frozen pending reconciliation"
                % (dc_id, sku_id),
            )

        units_per_case, cases_per_pallet = self._resolve_pack(
            sku, supplier_id
        )
        quantity_each = self._to_each_pack(
            units_per_case, cases_per_pallet, quantity, unit
        )
        from_bucket = EXTERNAL_VENDOR_BUCKET
        to_bucket = dc_available_bucket(dc_id)
        movement_id = "LOT:%s:RECEIVE" % lot_id

        record = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

        # Atomic commit: ledger movement, balances and lot record together.
        self._add_movement(record, cause_id=lot_id)
        self._apply_delta(from_bucket, sku_id, -quantity_each)
        self._apply_delta(to_bucket, sku_id, quantity_each)

        lot = {
            "lot_id": lot_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expiry_date": expiry_date,
            "status": "ACTIVE",
            "available_each": quantity_each,
            "reserved_each": 0,
            "in_transit_each": 0,
            "store_on_hand": {},
            "quarantined_each": 0,
            "expired_each": 0,
            "in_transit_flagged_each": 0,
        }
        self._lots[lot_id] = lot
        return {
            "lot_id": lot_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expiry_date": expiry_date,
            "available_each": quantity_each,
            "reserved_each": 0,
            "expired_each": 0,
        }

    def _reserve_fefo_po(self, request):
        po_id = require_nonempty_str(request, "po_id")
        store_id = require_nonempty_str(request, "store_id")
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)
        # 'unit_price' is optional: omitted (or None) means "price the line
        # from the store-currency price list".
        raw_unit_price = request.get("unit_price")
        if raw_unit_price is None:
            explicit_unit_price = None
        else:
            explicit_unit_price = require_int(
                request, "unit_price", minimum=0
            )
        as_of_date = self._resolve_as_of_date(request, required=True)
        ttl_days = self._optional_ttl_days(request)
        expires_at = self._expires_at_for_ttl(ttl_days)
        # 'allow_cross_region' is optional and must be a strict bool when
        # supplied.
        allow_cross_region = optional_bool(
            request, "allow_cross_region", False
        )

        if po_id in self._pos:
            raise ApiError(DUPLICATE_ID, "po_id '%s' already exists" % po_id)
        store = self._stores.get(store_id)
        if store is None:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        # Regional DC restriction for the explicitly requested DC.
        if not allow_cross_region:
            message = self._store_region_blocker(store_id, dc_id)
            if message is not None:
                raise ApiError(VALIDATION_ERROR, message)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        # SKU lifecycle invariant: a DISCONTINUED SKU cannot be newly
        # reserved (FEFO reservations require an active SKU).
        if sku_id in self._discontinued_skus:
            raise ApiError(
                INVALID_STATE,
                "sku '%s' is DISCONTINUED and cannot be reserved" % sku_id,
            )
        if (dc_id, sku_id) in self._frozen_locations:
            raise ApiError(
                LOCATION_FROZEN,
                "location (dc '%s', sku '%s') is frozen pending reconciliation"
                % (dc_id, sku_id),
            )

        quantity_each = self._to_each(sku, quantity, unit)

        # Order-multiple invariant: the ordered quantity must be an exact
        # multiple of the SKU's order multiple (checked before any state
        # change). Individual lots consumed need not be multiples themselves.
        multiple = self._order_multiple_each(sku_id)
        if multiple > 1 and quantity_each % multiple != 0:
            raise ApiError(
                VALIDATION_ERROR,
                "quantity %d for sku '%s' is not a multiple of its "
                "order_multiple_each %d" % (quantity_each, sku_id, multiple),
            )

        credit_supplier_id = sku["supplier_id"]
        store_currency = self._store_currency(store_id)
        unit_price = self._price_for(
            explicit_unit_price, sku_id, credit_supplier_id, store_currency
        )
        rate_ppm = self._order_fx_rate_ppm(store_currency)
        original_cost = quantity_each * unit_price
        total_cost = self._to_base_amount(original_cost, rate_ppm)
        pricing = {
            "currency": store_currency,
            "original_total_cost": original_cost,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": total_cost,
            "fx_rate_ppm": rate_ppm,
            "supplier_base_costs": (
                {credit_supplier_id: total_cost} if total_cost > 0 else {}
            ),
        }

        # Credit invariant: the SKU's default supplier's (store, supplier)
        # bucket must have enough headroom (checked before any state change).
        self._check_supplier_credit(store_id, credit_supplier_id, total_cost)


        # Eligible lots: only ACTIVE (never recalled), non-expired lots with
        # stock on hand.
        candidates = [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id
            and lot["sku_id"] == sku_id
            and lot.get("status", "ACTIVE") == "ACTIVE"
            and lot["expiry_date"] > as_of_date
            and lot["available_each"] > 0
        ]
        candidates.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))

        allocations = []
        remaining = quantity_each
        for lot in candidates:
            if remaining <= 0:
                break
            take = lot["available_each"]
            if take > remaining:
                take = remaining
            allocations.append((lot, take))
            remaining -= take

        # Lot invariant: reject atomically when eligible stock is short.
        if remaining > 0:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient eligible (non-expired) lot stock at dc '%s' for "
                "sku '%s' as of %s: short by %d"
                % (dc_id, sku_id, as_of_date, remaining),
            )

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        lot_allocations = []
        for lot, take in allocations:
            movement_id = "FEFO:%s:%s" % (po_id, lot["lot_id"])
            record = {
                "movement_id": movement_id,
                "from_bucket": available_bucket,
                "to_bucket": reserved_bucket,
                "sku_id": sku_id,
                "quantity_each": take,
            }
            self._add_movement(record, cause_id=po_id)
            self._apply_delta(available_bucket, sku_id, -take)
            self._apply_delta(reserved_bucket, sku_id, take)
            lot["available_each"] -= take
            lot["reserved_each"] += take
            lot_allocations.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "quantity_each": take,
                }
            )

        self._charge_credit_costs(
            store_id, po_id, {credit_supplier_id: total_cost}
        )
        self._po_supplier_each[po_id] = {
            sku_id: {credit_supplier_id: quantity_each}
        }

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        self._pos[po_id] = po
        self._po_unit_prices[po_id] = unit_price
        self._record_po_pricing(po_id, pricing)
        # Remembered (out of the PO dict) so a cancellation can restore the
        # lot-level available/reserved split exactly.
        self._po_lot_allocations[po_id] = [
            dict(entry) for entry in lot_allocations
        ]
        if expires_at is not None:
            self._po_expires_at[po_id] = expires_at

        self._emit_event(
            "PO_RESERVED",
            po_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            total_cost,
        )

        return {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "quantity_each": quantity_each,
            "lot_allocations": lot_allocations,
        }

    def _quarantine_expired_lots(self, request):
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        as_of_date = self._resolve_as_of_date(request, required=True)

        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        expired = [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id
            and lot["sku_id"] == sku_id
            and lot["expiry_date"] <= as_of_date
            and lot["available_each"] > 0
        ]
        expired.sort(key=lambda lot: lot["lot_id"])

        available_bucket = dc_available_bucket(dc_id)
        quarantined_total = 0
        lots = []
        for lot in expired:
            quantity_each = lot["available_each"]
            movement_id = "QUARANTINE:%s:%s" % (dc_id, lot["lot_id"])
            record = {
                "movement_id": movement_id,
                "from_bucket": available_bucket,
                "to_bucket": LOSS_EXPIRED_BUCKET,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
            }
            self._add_movement(record, cause_id=lot["lot_id"])
            self._apply_delta(available_bucket, sku_id, -quantity_each)
            self._apply_delta(LOSS_EXPIRED_BUCKET, sku_id, quantity_each)

            lot["available_each"] = 0
            lot["expired_each"] += quantity_each
            quarantined_total += quantity_each
            lots.append(
                {"lot_id": lot["lot_id"], "quarantined_each": quantity_each}
            )

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quarantined_each": quarantined_total,
            "lots": lots,
        }

    # ------------------------------------------------------------------
    # End-to-end lot identity: trace and recall
    # ------------------------------------------------------------------
    def _lot_after_dispatch(self, po_id):
        """Move a FEFO PO's lot reservations into lot in-transit balances."""
        allocations = self._po_lot_allocations.get(po_id)
        if not allocations:
            return
        for entry in allocations:
            quantity_each = entry["quantity_each"]
            if quantity_each <= 0:
                continue
            lot = self._lots.get(entry["lot_id"])
            if lot is None:
                continue
            reserved_each = lot["reserved_each"] - quantity_each
            lot["reserved_each"] = reserved_each if reserved_each > 0 else 0
            lot["in_transit_each"] += quantity_each

    def _lot_after_receipt(self, po_id, store_id):
        """Move a FEFO PO's in-transit lot balances onto the store's books."""
        allocations = self._po_lot_allocations.get(po_id)
        if not allocations:
            return
        for entry in allocations:
            quantity_each = entry["quantity_each"]
            if quantity_each <= 0:
                continue
            lot = self._lots.get(entry["lot_id"])
            if lot is None:
                continue
            in_transit_each = lot["in_transit_each"] - quantity_each
            lot["in_transit_each"] = (
                in_transit_each if in_transit_each > 0 else 0
            )
            on_hand = lot["store_on_hand"]
            on_hand[store_id] = on_hand.get(store_id, 0) + quantity_each

    def _get_lot_trace(self, request):
        """Read-only current location breakdown of one lot (conserving qty)."""
        # Any *valid* actor is allowed; a malformed actor is still rejected.
        auth.parse_actor(request)
        lot_id = require_nonempty_str(request, "lot_id")

        lot = self._lots.get(lot_id)
        if lot is None:
            raise ApiError(NOT_FOUND, "unknown lot_id '%s'" % lot_id)

        on_hand = lot["store_on_hand"]
        store_breakdown = []
        store_on_hand_each = 0
        for store_id in sorted(on_hand):
            quantity_each = on_hand[store_id]
            if quantity_each <= 0:
                continue
            store_breakdown.append(
                {"store_id": store_id, "quantity_each": quantity_each}
            )
            store_on_hand_each += quantity_each

        return {
            "lot_id": lot["lot_id"],
            "dc_id": lot["dc_id"],
            "sku_id": lot["sku_id"],
            "expiry_date": lot["expiry_date"],
            "status": lot.get("status", "ACTIVE"),
            "available_each": lot["available_each"],
            "reserved_each": lot["reserved_each"],
            "in_transit_each": lot["in_transit_each"],
            "store_on_hand_each": store_on_hand_each,
            "quarantined_each": lot["quarantined_each"],
            "expired_each": lot["expired_each"],
            "store_breakdown": store_breakdown,
        }

    def _recall_lot(self, request):
        """Flag a lot ``RECALLED`` and quarantine every piece of its stock."""
        lot_id = require_nonempty_str(request, "lot_id")
        lot = self._lots.get(lot_id)
        if lot is None:
            raise ApiError(NOT_FOUND, "unknown lot_id '%s'" % lot_id)
        if lot.get("status", "ACTIVE") == "RECALLED":
            raise ApiError(
                INVALID_STATE, "lot '%s' is already RECALLED" % lot_id
            )
        reason = require_nonempty_str(request, "reason")

        dc_id = lot["dc_id"]
        sku_id = lot["sku_id"]
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        quarantine_bucket = dc_quarantine_bucket(dc_id)

        lot["status"] = "RECALLED"

        # (1) DC available stock of the recalled lot -> quarantine.
        quarantined_available_each = lot["available_each"]
        if quarantined_available_each > 0:
            self._commit_movement(
                self._unique_movement_id("RECALL:%s:AVAILABLE" % lot_id),
                available_bucket,
                quarantine_bucket,
                sku_id,
                quarantined_available_each,
                cause_id=lot_id,
            )
            lot["available_each"] = 0
            lot["quarantined_each"] += quarantined_available_each
        else:
            quarantined_available_each = 0

        # (2) Undispatched RESERVED FEFO POs still holding recalled stock.
        quarantined_reserved_each = 0
        repicked_pos = []
        backordered_pos = []
        holding_po_ids = []
        for po_id in sorted(self._pos):
            po = self._pos[po_id]
            if po["status"] != "RESERVED":
                continue
            allocations = self._po_lot_allocations.get(po_id)
            if not allocations:
                continue
            for entry in allocations:
                if (
                    entry["lot_id"] == lot_id
                    and entry["quantity_each"] > 0
                ):
                    holding_po_ids.append(po_id)
                    break

        for po_id in holding_po_ids:
            po = self._pos[po_id]
            allocations = self._po_lot_allocations.get(po_id) or []
            recalled_each = 0
            other_allocations = []
            for entry in allocations:
                if entry["lot_id"] == lot_id:
                    recalled_each += entry["quantity_each"]
                else:
                    other_allocations.append(entry)
            if recalled_each <= 0:
                continue

            # (2a) The recalled lot's reserved stock -> quarantine.
            self._commit_movement(
                self._unique_movement_id(
                    "RECALL:%s:RESERVED:%s" % (lot_id, po_id)
                ),
                reserved_bucket,
                quarantine_bucket,
                sku_id,
                recalled_each,
                cause_id=lot_id,
            )
            reserved_each = lot["reserved_each"] - recalled_each
            lot["reserved_each"] = reserved_each if reserved_each > 0 else 0
            lot["quarantined_each"] += recalled_each
            quarantined_reserved_each += recalled_each

            # (2b) Try to re-pick from other eligible ACTIVE lots.
            rewritten = self._recall_repick(
                po_id, dc_id, sku_id, lot_id, recalled_each
            )
            if rewritten is not None:
                merged = list(other_allocations) + rewritten
                merged.sort(
                    key=lambda entry: (
                        entry["expiry_date"],
                        entry["lot_id"],
                    )
                )
                self._po_lot_allocations[po_id] = merged
                repicked_pos.append(po_id)
                continue

            # (2c) Not enough eligible stock: release the PO's remaining
            #      non-recalled lot allocations, refund its credit and
            #      backorder it.
            for entry in other_allocations:
                quantity_each = entry["quantity_each"]
                if quantity_each <= 0:
                    continue
                other_lot = self._lots.get(entry["lot_id"])
                self._commit_movement(
                    self._unique_movement_id(
                        "RECALL:%s:RELEASE:%s:%s"
                        % (lot_id, po_id, entry["lot_id"])
                    ),
                    reserved_bucket,
                    available_bucket,
                    sku_id,
                    quantity_each,
                    cause_id=po_id,
                )
                if other_lot is not None:
                    other_reserved = (
                        other_lot["reserved_each"] - quantity_each
                    )
                    other_lot["reserved_each"] = (
                        other_reserved if other_reserved > 0 else 0
                    )
                    other_lot["available_each"] += quantity_each
            self._po_lot_allocations[po_id] = []
            self._refund_po_credit(po_id, po)
            po["status"] = "BACKORDERED"
            po["total_cost"] = 0
            self._po_expires_at.pop(po_id, None)
            backordered_pos.append(po_id)

        # (3) Store on-hand stock of the recalled lot -> DC quarantine.
        quarantined_store_each = 0
        recall_rmas = []
        on_hand = lot["store_on_hand"]
        store_ids = [
            store_id
            for store_id in sorted(on_hand)
            if on_hand[store_id] > 0
        ]
        for store_id in store_ids:
            quantity_each = on_hand[store_id]
            self._commit_movement(
                self._unique_movement_id(
                    "RECALL:%s:STORE:%s" % (lot_id, store_id)
                ),
                store_onhand_bucket(store_id),
                quarantine_bucket,
                sku_id,
                quantity_each,
                cause_id=lot_id,
            )
            on_hand[store_id] = 0
            lot["quarantined_each"] += quantity_each
            quarantined_store_each += quantity_each

            rma_id = "RCL-%s-%s" % (lot_id, store_id)
            self._rmas[rma_id] = {
                "rma_id": rma_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
                "total_credit": 0,
                "reason": reason,
                "status": "IN_QUARANTINE",
            }
            recall_rmas.append(rma_id)

        # (4) In-transit stock stays in transit but is flagged.
        in_transit_flagged_each = lot["in_transit_each"]
        lot["in_transit_flagged_each"] = in_transit_flagged_each

        # (5) Outbox: one LOT_RECALLED event for the whole recall.
        total_quarantined_now = (
            quarantined_available_each
            + quarantined_reserved_each
            + quarantined_store_each
        )
        self._emit_event(
            "LOT_RECALLED",
            lot_id,
            None,
            dc_id,
            sku_id,
            total_quarantined_now,
            0,
        )

        return {
            "lot_id": lot_id,
            "status": "RECALLED",
            "quarantined_available_each": quarantined_available_each,
            "quarantined_reserved_each": quarantined_reserved_each,
            "quarantined_store_each": quarantined_store_each,
            "in_transit_flagged_each": in_transit_flagged_each,
            "repicked_pos": repicked_pos,
            "backordered_pos": backordered_pos,
            "recall_rmas": recall_rmas,
        }

    def _recall_repick(self, po_id, dc_id, sku_id, recalled_lot_id, need_each):
        """Re-pick ``need_each`` for ``po_id`` from other eligible lots.

        Returns the new ``lot allocation`` entries when at least ``need_each``
        is available across other ``ACTIVE`` (non-recalled) lots of the same
        ``(dc_id, sku_id)`` — committing the AVAILABLE -> RESERVED moves — or
        ``None`` when the eligible stock is insufficient (nothing mutated).
        Lots are consumed in FEFO order and never-expired lots are preferred
        when the business clock is set.
        """
        if need_each <= 0:
            return []

        as_of_date = self._clock
        candidates = []
        for lot in self._lots.values():
            if lot["lot_id"] == recalled_lot_id:
                continue
            if lot["dc_id"] != dc_id or lot["sku_id"] != sku_id:
                continue
            if lot.get("status", "ACTIVE") != "ACTIVE":
                continue
            if lot["available_each"] <= 0:
                continue
            if as_of_date is not None and lot["expiry_date"] <= as_of_date:
                continue
            candidates.append(lot)
        candidates.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))

        available_total = 0
        for lot in candidates:
            available_total += lot["available_each"]
        if available_total < need_each:
            return None

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        entries = []
        remaining = need_each
        for lot in candidates:
            if remaining <= 0:
                break
            take = lot["available_each"]
            if take > remaining:
                take = remaining
            if take <= 0:
                continue
            self._commit_movement(
                self._unique_movement_id(
                    "RECALL_REPICK:%s:%s:%s"
                    % (recalled_lot_id, po_id, lot["lot_id"])
                ),
                available_bucket,
                reserved_bucket,
                sku_id,
                take,
                cause_id=po_id,
            )
            lot["available_each"] -= take
            lot["reserved_each"] += take
            entries.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "quantity_each": take,
                }
            )
            remaining -= take
        return entries

    # ------------------------------------------------------------------
    # Physical cycle counts (counted stock vs. materialized balances)
    # ------------------------------------------------------------------
    def _submit_cycle_count(self, request):
        """Reconcile a physical count against a DC/SKU's materialized stock.

        Zero variance is a no-op; a gain books the surplus from
        ``EXTERNAL_ADJUSTMENT`` into available stock; a loss first consumes
        available stock (and its lots, nearest-expiry first) and then reaches
        into reserved stock, short-picking the newest ``RESERVED`` POs that
        still hold the SKU at that DC.
        """
        count_id = require_nonempty_str(request, "count_id")
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        counted_each = require_int(request, "counted_each", minimum=0)

        if count_id in self._cycle_counts:
            raise ApiError(
                DUPLICATE_ID, "count_id '%s' already exists" % count_id
            )
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available = self._balances.get((available_bucket, sku_id), 0)
        reserved = self._balances.get((reserved_bucket, sku_id), 0)

        expected_each = max(0, available) + max(0, reserved)
        variance_each = counted_each - expected_each

        # All validation passed: the count id is consumed even when the
        # count shows zero variance.
        self._cycle_counts.add(count_id)

        short_picked_pos = []
        if variance_each > 0:
            movement_id = self._unique_movement_id(
                "CYCLE_COUNT:%s:GAIN" % count_id
            )
            self._commit_movement(
                movement_id,
                EXTERNAL_ADJUSTMENT_BUCKET,
                available_bucket,
                sku_id,
                variance_each,
                cause_id=count_id,
            )
        elif variance_each < 0:
            loss = -variance_each
            take_avail = min(max(0, available), loss)
            if take_avail > 0:
                movement_id = self._unique_movement_id(
                    "CYCLE_COUNT:%s:AVAILABLE" % count_id
                )
                self._commit_movement(
                    movement_id,
                    available_bucket,
                    EXTERNAL_ADJUSTMENT_BUCKET,
                    sku_id,
                    take_avail,
                    cause_id=count_id,
                )
                self._cycle_count_reduce_lots(dc_id, sku_id, take_avail)

            remaining_loss = loss - take_avail
            if remaining_loss > 0:
                reserved_deduct = min(remaining_loss, max(0, reserved))
                short_picked_pos = self._cycle_count_short_pick_pos(
                    dc_id, sku_id, reserved_deduct
                )
                if reserved_deduct > 0:
                    movement_id = self._unique_movement_id(
                        "CYCLE_COUNT:%s:RESERVED" % count_id
                    )
                    self._commit_movement(
                        movement_id,
                        reserved_bucket,
                        EXTERNAL_ADJUSTMENT_BUCKET,
                        sku_id,
                        reserved_deduct,
                        cause_id=count_id,
                    )

        if variance_each != 0:
            self._emit_event(
                "CYCLE_COUNT_ADJUSTED",
                count_id,
                None,
                dc_id,
                sku_id,
                abs(variance_each),
                0,
            )

        return {
            "count_id": count_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expected_each": expected_each,
            "counted_each": counted_each,
            "variance_each": variance_each,
            "short_picked_pos": short_picked_pos,
        }

    def _cycle_count_reduce_lots(self, dc_id, sku_id, quantity_each):
        """Reduce active lots at a location, nearest-expiry first."""
        remaining = quantity_each
        if remaining <= 0:
            return
        lots = [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id
            and lot["sku_id"] == sku_id
            and lot["available_each"] > 0
        ]
        lots.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))
        for lot in lots:
            if remaining <= 0:
                break
            available_each = lot["available_each"]
            take = available_each if available_each < remaining else remaining
            lot["available_each"] = available_each - take
            remaining -= take

    def _cycle_count_short_pick_pos(self, dc_id, sku_id, quantity_each):
        """Short-pick the newest ``RESERVED`` POs holding a DC/SKU.

        Returns the ``short_picked_pos`` report list. A PO is only touched
        (and reported) when at least one EACH is removed from it.
        """
        if quantity_each <= 0:
            return []

        candidates = []
        for po in self._pos.values():
            if po["status"] != "RESERVED" or po["dc_id"] != dc_id:
                continue
            if "children" in po:
                continue
            for line in po["lines"]:
                if line["sku_id"] == sku_id and line["quantity_each"] > 0:
                    candidates.append(po)
                    break
        # Newest creation first (reverse insertion order).
        candidates.reverse()

        remaining = quantity_each
        short_picked = []
        for po in candidates:
            if remaining <= 0:
                break
            po_id = po["po_id"]
            unit_price = self._po_unit_prices.get(po_id, 0)
            line_total = 0
            for line in po["lines"]:
                if line["sku_id"] == sku_id and line["quantity_each"] > 0:
                    line_total += line["quantity_each"]
            if line_total <= 0:
                continue
            shorted_total = line_total if line_total < remaining else remaining
            if shorted_total <= 0:
                continue
            remaining -= shorted_total

            # Reduce the matching line(s) by the shorted quantity.
            to_remove = shorted_total
            for line in po["lines"]:
                if to_remove <= 0:
                    break
                if line["sku_id"] != sku_id:
                    continue
                line_qty = line["quantity_each"]
                if line_qty <= 0:
                    continue
                take = line_qty if line_qty < to_remove else to_remove
                line["quantity_each"] = line_qty - take
                to_remove -= take

            # Undo the matching FEFO lot reservations, newest lot first.
            self._cycle_count_release_lots(po_id, shorted_total)

            refunded_credit = self._cycle_count_refund_credit(
                po, sku_id, shorted_total, unit_price
            )

            new_total_cost = po.get("total_cost", 0) - shorted_total * unit_price
            if new_total_cost < 0:
                new_total_cost = 0
            po["total_cost"] = new_total_cost
            po["status"] = "SHORT_PICKED"
            self._po_expires_at.pop(po_id, None)

            short_picked.append(
                {
                    "po_id": po_id,
                    "shorted_each": shorted_total,
                    "refunded_credit": refunded_credit,
                }
            )

        return short_picked

    def _cycle_count_release_lots(self, po_id, quantity_each):
        """Release ``quantity_each`` of a PO's FEFO lot reservations.

        Lots are released in reverse allocation order (the latest-expiry lots
        are given back first), and the stored allocation entries are shrunk
        so any later cancel/expire restores the exact remaining split.
        """
        lot_allocations = self._po_lot_allocations.get(po_id)
        if not lot_allocations:
            return
        remaining = quantity_each
        for entry in reversed(lot_allocations):
            if remaining <= 0:
                break
            entry_each = entry["quantity_each"]
            if entry_each <= 0:
                continue
            take = entry_each if entry_each < remaining else remaining
            lot = self._lots.get(entry["lot_id"])
            if lot is not None:
                reserved_each = lot["reserved_each"] - take
                lot["reserved_each"] = reserved_each if reserved_each > 0 else 0
            entry["quantity_each"] = entry_each - take
            remaining -= take

    def _cycle_count_refund_credit(self, po, sku_id, shorted_each, unit_price):
        """Refund a short-pick's credit to the bucket(s) the PO charged.

        The shorted quantity is mapped onto the PO's per-supplier breakdown
        for the SKU (first-seen order) and each touched ``(store_id,
        supplier_id)`` bucket is refunded (floored at ``0``). Returns the
        total nominal amount refunded.
        """
        po_id = po["po_id"]
        store_id = po["store_id"]
        supplier_each = self._supplier_each_for_po(po_id, po)
        breakdown = supplier_each.get(sku_id)
        if breakdown is None:
            breakdown = {}
            supplier_each[sku_id] = breakdown

        refunds_by_supplier = {}
        remaining = shorted_each
        for supplier_id in list(breakdown.keys()):
            if remaining <= 0:
                break
            available_each = breakdown[supplier_id]
            take = available_each if available_each < remaining else remaining
            if take <= 0:
                continue
            breakdown[supplier_id] = available_each - take
            remaining -= take
            refunds_by_supplier[supplier_id] = (
                refunds_by_supplier.get(supplier_id, 0) + take * unit_price
            )
        self._po_supplier_each[po_id] = supplier_each

        refunded_credit = 0
        charges = self._po_credit_charges.get(po_id)
        for supplier_id, amount in refunds_by_supplier.items():
            if amount <= 0:
                continue
            self._refund_credit(store_id, supplier_id, amount)
            refunded_credit += amount
            if charges is not None:
                left = charges.get(supplier_id, 0) - amount
                charges[supplier_id] = left if left > 0 else 0
        return refunded_credit

    # ------------------------------------------------------------------
    # Cross-echelon available-to-promise query (read-only)
    # ------------------------------------------------------------------
    def _get_atp(self, request):
        """Read-only synthesis of every availability signal at a DC/SKU."""
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        # 'as_of_date' is optional: omitted/None defaults to the business
        # clock when set, and to "no expiry filter" when the clock is unset.
        as_of_date = self._resolve_as_of_date(request, required=False)

        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        components = self._atp_components(dc_id, sku_id, as_of_date)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "available_each": components["available_each"],
            "reserved_each": components["reserved_each"],
            "inbound_po_each": components["inbound_po_each"],
            "in_transit_in_each": components["in_transit_in_each"],
            "backordered_each": components["backordered_each"],
            "net_atp_each": components["net_atp_each"],
            "lots": components["lots"],
        }

    def _atp_components(self, dc_id, sku_id, as_of_date):
        """Compute every ATP signal for a DC/SKU (read-only, no mutation)."""
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)

        # Materialized ledger balances (no replay, no mutation).
        available_each = self._balances.get((available_bucket, sku_id), 0)
        reserved_each = self._balances.get((reserved_bucket, sku_id), 0)

        lots_at_location = [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id
            and lot["sku_id"] == sku_id
            and lot.get("status", "ACTIVE") == "ACTIVE"
        ]

        # Lot-level expiry adjustment: expired-but-not-yet-quarantined stock
        # is not actually available as of the requested date.
        if as_of_date is not None:
            expired_each = 0
            for lot in lots_at_location:
                if (
                    lot["expiry_date"] <= as_of_date
                    and lot["available_each"] > 0
                ):
                    expired_each += lot["available_each"]
            available_each -= expired_each

        # Inbound supplier purchase orders still owed to this DC/SKU.
        inbound_po_each = 0
        for spo in self._supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in (
                "CREATED",
                "ACKNOWLEDGED",
                "PARTIALLY_RECEIVED",
            ):
                continue
            inbound_po_each += spo["ordered_each"] - spo["received_each"]

        # Inter-DC transfers already shipped toward this DC/SKU.
        in_transit_in_each = 0
        for transfer in self._transfers.values():
            if (
                transfer["to_dc_id"] == dc_id
                and transfer["sku_id"] == sku_id
                and transfer["status"] == "IN_TRANSIT"
            ):
                in_transit_in_each += transfer["quantity_each"]

        # Backordered replenishment demand at this DC/SKU (root or child).
        backordered_each = 0
        for po in self._pos.values():
            if po["dc_id"] != dc_id or po["status"] != "BACKORDERED":
                continue
            for line in po["lines"]:
                if line["sku_id"] == sku_id:
                    backordered_each += line["quantity_each"]

        net_atp_each = (
            available_each
            + inbound_po_each
            + in_transit_in_each
            - backordered_each
        )

        lots = []
        for lot in lots_at_location:
            if lot["available_each"] <= 0:
                continue
            if as_of_date is not None and lot["expiry_date"] <= as_of_date:
                continue
            lots.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "available_each": lot["available_each"],
                }
            )
        lots.sort(key=lambda row: (row["expiry_date"], row["lot_id"]))

        return {
            "available_each": available_each,
            "reserved_each": reserved_each,
            "inbound_po_each": inbound_po_each,
            "in_transit_in_each": in_transit_in_each,
            "backordered_each": backordered_each,
            "net_atp_each": net_atp_each,
            "lots": lots,
        }

    def _get_cross_dock_atp(self, request):
        """Cross-dock aware ATP: available, staging and dock stock."""
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        as_of_date = self._resolve_as_of_date(request, required=True)

        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        components = self._atp_components(dc_id, sku_id, as_of_date)
        staging_bucket = dc_outbound_staging_bucket(dc_id)
        dock_bucket = dc_inbound_dock_bucket(dc_id)

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "available_each": components["available_each"],
            "staged_each": self._balances.get((staging_bucket, sku_id), 0),
            "inbound_dock_each": self._balances.get((dock_bucket, sku_id), 0),
            "net_atp_each": components["net_atp_each"],
        }

    # ------------------------------------------------------------------
    # Deterministic monotonic business clock & reservation TTL expiry
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_iso_date(value):
        """Return a ``datetime.date`` for a validated ISO date string."""
        return datetime.date(
            int(value[0:4]), int(value[5:7]), int(value[8:10])
        )

    def _set_clock(self, request):
        """Set the initial business clock or move it strictly forward.

        Does not trigger any reservation expiry (use ``advance_clock``).
        """
        now = require_iso_date(request, "now")
        if self._clock is not None and now < self._clock:
            raise ApiError(
                VALIDATION_ERROR,
                "'now' (%s) cannot move the business clock backwards from %s"
                % (now, self._clock),
            )
        self._clock = now
        return {"now": self._clock}

    def _get_clock(self, request):
        return {"now": self._clock}

    def _advance_clock(self, request):
        """Move the clock forward and expire everything now past due."""
        to = require_iso_date(request, "to")
        if self._clock is None:
            raise ApiError(
                VALIDATION_ERROR,
                "business clock is not set; call 'set_clock' before "
                "'advance_clock'",
            )
        if to < self._clock:
            raise ApiError(
                VALIDATION_ERROR,
                "'to' (%s) must be >= the current business clock (%s)"
                % (to, self._clock),
            )

        # Collect every expiry due at (or before) ``to`` and order them
        # deterministically by ``(expires_at, id)``.
        candidates = []
        for po_id, expires_at in self._po_expires_at.items():
            po = self._pos.get(po_id)
            if po is None or po["status"] != "RESERVED":
                continue
            if expires_at <= to:
                candidates.append((expires_at, po_id, "PO"))
        for allocation_id, expires_at in self._allocation_expires_at.items():
            allocation = self._allocations.get(allocation_id)
            if allocation is None:
                continue
            if self._allocation_status.get(allocation_id, "ACTIVE") != "ACTIVE":
                continue
            if expires_at <= to:
                candidates.append((expires_at, allocation_id, "ALLOCATION"))
        candidates.sort(key=lambda item: (item[0], item[1]))

        self._clock = to

        expired_ids = []
        released_each = 0
        refunded_credit = 0
        for _expires_at, target_id, kind in candidates:
            if kind == "PO":
                released, refunded = self._expire_single_po(target_id)
            else:
                released = self._expire_single_allocation(target_id)
                refunded = 0
            expired_ids.append(target_id)
            released_each += released
            refunded_credit += refunded

        return {
            "now": self._clock,
            "expired_ids": expired_ids,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
        }

    def _expire_single_po(self, po_id):
        """Release a RESERVED PO's stock/credit and mark it ``EXPIRED``.

        Returns ``(released_each, refunded_credit)``.
        """
        po = self._pos[po_id]
        dc_id = po["dc_id"]
        store_id = po["store_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)

        released_each = 0
        for line in po["lines"]:
            quantity_each = line["quantity_each"]
            if quantity_each <= 0:
                continue
            sku_id = line["sku_id"]
            movement_id = self._unique_movement_id(
                "EXPIRE:%s:%s" % (po_id, sku_id)
            )
            self._commit_movement(
                movement_id,
                reserved_bucket,
                available_bucket,
                sku_id,
                quantity_each,
                cause_id=po_id,
            )
            released_each += quantity_each

        # Restore any FEFO lot allocations (reserved -> available).
        lot_allocations = self._po_lot_allocations.pop(po_id, None)
        if lot_allocations:
            for entry in lot_allocations:
                lot = self._lots.get(entry["lot_id"])
                if lot is None:
                    continue
                quantity_each = entry["quantity_each"]
                lot["available_each"] += quantity_each
                lot["reserved_each"] -= quantity_each

        # Refund the exact (store, supplier) bucket(s) charged.
        refunded_credit = self._refund_po_credit(po_id, po)

        po["status"] = "EXPIRED"
        self._po_expires_at.pop(po_id, None)

        self._emit_event(
            "PO_EXPIRED",
            po_id,
            store_id,
            dc_id,
            self._single_sku_id(po["lines"]),
            released_each,
            refunded_credit,
        )

        parent = self._parent_root_of(po_id)
        if parent is not None and parent["status"] in (
            "SPLIT",
            "PARTIALLY_CANCELLED",
        ):
            self._refresh_root_status(parent)

        return released_each, refunded_credit

    def _refresh_root_status(self, root):
        """Derive a split root's status from its children's statuses."""
        statuses = []
        for child_id in root.get("children", []):
            child = self._pos.get(child_id)
            statuses.append(child["status"] if child is not None else None)

        if statuses and all(status == "EXPIRED" for status in statuses):
            root["status"] = "EXPIRED"
        elif statuses and all(status == "CANCELLED" for status in statuses):
            root["status"] = "CANCELLED"
        else:
            root["status"] = "PARTIALLY_CANCELLED"

    def _expire_single_allocation(self, allocation_id):
        """Release an active fair-share allocation and mark it ``EXPIRED``.

        Returns the number of EACH released back to DC available stock.
        """
        allocation = self._allocations[allocation_id]
        dc_id = allocation["dc_id"]
        sku_id = allocation["sku_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)

        released_each = 0
        for entry in allocation["allocations"]:
            quantity_each = entry["allocated_each"]
            if quantity_each <= 0:
                continue
            store_id = entry["store_id"]
            movement_id = self._unique_movement_id(
                "ALLOCATION_EXPIRE:%s:%s" % (allocation_id, store_id)
            )
            self._commit_movement(
                movement_id,
                reserved_bucket,
                available_bucket,
                sku_id,
                quantity_each,
            )
            released_each += quantity_each

        self._allocation_status[allocation_id] = "EXPIRED"
        self._allocation_expires_at.pop(allocation_id, None)
        return released_each

    # ------------------------------------------------------------------
    # Vendor-managed inventory (VMI) replenishment
    # ------------------------------------------------------------------
    def _set_vmi_config(self, request):
        """Register (or replace) a supplier's VMI config for a store/SKU."""
        supplier_id = require_nonempty_str(request, "supplier_id")
        store_id = require_nonempty_str(request, "store_id")
        sku_id = require_nonempty_str(request, "sku_id")
        dc_id = require_nonempty_str(request, "dc_id")
        cover_days = require_int(request, "cover_days", minimum=1)
        unit_price = require_int(request, "unit_price", minimum=0)

        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if supplier_id not in self._suppliers:
            raise ApiError(
                NOT_FOUND, "unknown supplier_id '%s'" % supplier_id
            )
        if (
            sku["supplier_id"] != supplier_id
            and (sku_id, supplier_id) not in self._vendor_packs
        ):
            raise ApiError(
                VALIDATION_ERROR,
                "sku '%s' is supplied by '%s', not '%s'"
                % (sku_id, sku["supplier_id"], supplier_id),
            )
        if store_id not in self._stores:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)

        config = {
            "supplier_id": supplier_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "dc_id": dc_id,
            "cover_days": cover_days,
            "unit_price": unit_price,
        }
        # Replaces any prior configuration for this (supplier, store, sku).
        self._vmi_configs[(supplier_id, store_id, sku_id)] = config
        return dict(config)

    def _report_store_consumption(self, request):
        """Accumulate observed store consumption for a store/SKU/day."""
        store_id = require_nonempty_str(request, "store_id")
        sku_id = require_nonempty_str(request, "sku_id")
        consumed_each = require_int(request, "consumed_each", minimum=1)
        day = require_iso_date(request, "day")

        if store_id not in self._stores:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        key = (store_id, sku_id, day)
        total = self._store_consumption.get(key, 0) + consumed_each
        self._store_consumption[key] = total
        return {
            "store_id": store_id,
            "sku_id": sku_id,
            "day": day,
            "total_consumed_day_each": total,
        }

    def _trailing_consumption_each(self, store_id, sku_id, as_of_date):
        """Sum reported consumption over ``[as_of - 6 days, as_of]``."""
        end = self._parse_iso_date(as_of_date)
        start = end - datetime.timedelta(days=6)
        total = 0
        for (entry_store, entry_sku, day), consumed in (
            self._store_consumption.items()
        ):
            if entry_store != store_id or entry_sku != sku_id:
                continue
            consumed_date = self._parse_iso_date(day)
            if start <= consumed_date <= end:
                total += consumed
        return total

    def _vmi_replenish(self, request):
        """Supplier-initiated replenishment capped by trailing consumption."""
        po_id = require_nonempty_str(request, "po_id")
        supplier_id = require_nonempty_str(request, "supplier_id")
        store_id = require_nonempty_str(request, "store_id")
        sku_id = require_nonempty_str(request, "sku_id")
        quantity = require_int(request, "quantity", minimum=1)
        unit = require_choice(request, "unit", UOM_UNITS)
        as_of_date = self._resolve_as_of_date(request, required=True)

        config = self._vmi_configs.get((supplier_id, store_id, sku_id))
        if config is None:
            raise ApiError(
                NOT_FOUND,
                "no VMI configuration for (supplier '%s', store '%s', sku "
                "'%s')" % (supplier_id, store_id, sku_id),
            )
        if po_id in self._pos:
            raise ApiError(DUPLICATE_ID, "po_id '%s' already exists" % po_id)

        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        store = self._stores.get(store_id)
        if store is None:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)

        units_per_case, cases_per_pallet = self._resolve_pack(
            sku, supplier_id
        )
        quantity_each = self._to_each_pack(
            units_per_case, cases_per_pallet, quantity, unit
        )

        dc_id = config["dc_id"]
        cover_days = config["cover_days"]
        unit_price = config["unit_price"]

        trailing_7d_each = self._trailing_consumption_each(
            store_id, sku_id, as_of_date
        )
        max_replenish_each = (trailing_7d_each * cover_days) // 7

        # Consumption cap invariant (checked before any state change).
        if quantity_each > max_replenish_each:
            raise ApiError(
                VALIDATION_ERROR,
                "quantity_each %d exceeds max_replenish_each %d for store "
                "'%s' and sku '%s' as of %s (trailing 7-day consumption %d, "
                "cover_days %d)"
                % (
                    quantity_each,
                    max_replenish_each,
                    store_id,
                    sku_id,
                    as_of_date,
                    trailing_7d_each,
                    cover_days,
                ),
            )

        # Order-multiple invariant (checked before any state change).
        multiple = self._order_multiple_each(sku_id)
        if multiple > 1 and quantity_each % multiple != 0:
            raise ApiError(
                VALIDATION_ERROR,
                "quantity %d for sku '%s' is not a multiple of its "
                "order_multiple_each %d" % (quantity_each, sku_id, multiple),
            )

        if (dc_id, sku_id) in self._frozen_locations:
            raise ApiError(
                LOCATION_FROZEN,
                "location (dc '%s', sku '%s') is frozen pending "
                "reconciliation" % (dc_id, sku_id),
            )

        available_bucket = dc_available_bucket(dc_id)
        available = self._balances.get((available_bucket, sku_id), 0)
        if available - quantity_each < 0:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient stock in '%s' for sku '%s': have %d, need %d"
                % (available_bucket, sku_id, available, quantity_each),
            )

        store_currency = self._store_currency(store_id)
        rate_ppm = self._order_fx_rate_ppm(store_currency)
        original_cost = quantity_each * unit_price
        total_cost = self._to_base_amount(original_cost, rate_ppm)
        pricing = {
            "currency": store_currency,
            "original_total_cost": original_cost,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": total_cost,
            "fx_rate_ppm": rate_ppm,
            "supplier_base_costs": (
                {supplier_id: total_cost} if total_cost > 0 else {}
            ),
        }
        # VMI replenishment is supplied by the configured vendor, so the
        # matching (store_id, supplier_id) credit bucket is charged.
        self._check_supplier_credit(store_id, supplier_id, total_cost)

        # All checks passed: commit reservation, credit and PO atomically.
        self._reserve_stock(po_id, dc_id, [(sku_id, quantity_each)])
        self._charge_credit_costs(
            store_id, po_id, {supplier_id: total_cost}
        )
        self._po_supplier_each[po_id] = {
            sku_id: {supplier_id: quantity_each}
        }

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        self._pos[po_id] = po
        self._po_unit_prices[po_id] = unit_price
        self._record_po_pricing(po_id, pricing)

        self._emit_event(
            "PO_RESERVED",
            po_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            total_cost,
        )

        return {
            "po_id": po_id,
            "supplier_id": supplier_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_cost": total_cost,
            "max_replenish_each": max_replenish_each,
            "status": "RESERVED",
        }

    # ------------------------------------------------------------------
    # Reservation TTL / as_of_date resolution helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _optional_ttl_days(request):
        """Return an optional strict ``int >= 1`` TTL, or ``None``.

        Omitted or ``None`` means "the reservation never expires".
        """
        if "ttl_days" not in request:
            return None
        value = request["ttl_days"]
        if value is None:
            return None
        if type(value) is not int:
            raise ApiError(VALIDATION_ERROR, "'ttl_days' must be an integer")
        if value < 1:
            raise ApiError(VALIDATION_ERROR, "'ttl_days' must be >= 1")
        return value

    def _expires_at_for_ttl(self, ttl_days):
        """Return the ISO expiry date for ``ttl_days`` on the current clock."""
        if ttl_days is None:
            return None
        if self._clock is None:
            raise ApiError(
                VALIDATION_ERROR,
                "'ttl_days' requires the business clock to be set",
            )
        expires = self._parse_iso_date(self._clock) + datetime.timedelta(
            days=ttl_days
        )
        return expires.isoformat()

    def _resolve_as_of_date(self, request, required):
        """Resolve an optional ``as_of_date`` against the business clock.

        An explicit ``as_of_date`` always wins. When omitted or ``None`` the
        current business clock is used; if that is unset too, the request is
        rejected when ``required`` is true (and ``None`` is returned
        otherwise, preserving legacy behaviour).
        """
        raw = request.get("as_of_date")
        if raw is None:
            if self._clock is not None:
                return self._clock
            if required:
                raise ApiError(
                    VALIDATION_ERROR,
                    "'as_of_date' is required when the business clock is "
                    "not set",
                )
            return None
        return require_iso_date(request, "as_of_date")

    # ------------------------------------------------------------------
    # Ledger reconciliation and drift handling
    # ------------------------------------------------------------------
    def _inject_balance_drift(self, request):
        bucket = require_nonempty_str(request, "bucket")
        sku_id = require_nonempty_str(request, "sku_id")
        delta_each = require_int(request, "delta_each")

        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if delta_each == 0:
            raise ApiError(
                VALIDATION_ERROR, "'delta_each' must be a non-zero integer"
            )

        # Materialized-only mutation: no ledger movement is appended.
        self._apply_delta(bucket, sku_id, delta_each)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "materialized_each": self._balances.get((bucket, sku_id), 0),
        }

    def _reconcile_sku(self, request):
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)

        available_materialized = self._balances.get(
            (available_bucket, sku_id), 0
        )
        reserved_materialized = self._balances.get((reserved_bucket, sku_id), 0)
        available_replayed = self._replayed_balance(available_bucket, sku_id)
        reserved_replayed = self._replayed_balance(reserved_bucket, sku_id)

        drift_detected = (
            available_materialized != available_replayed
            or reserved_materialized != reserved_replayed
        )
        key = (dc_id, sku_id)
        if drift_detected:
            self._frozen_locations.add(key)

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "drift_detected": drift_detected,
            "frozen": key in self._frozen_locations,
            "available_materialized": available_materialized,
            "available_replayed": available_replayed,
            "reserved_materialized": reserved_materialized,
            "reserved_replayed": reserved_replayed,
        }

    def _rebuild_projection(self, request):
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_each = self._replayed_balance(available_bucket, sku_id)
        reserved_each = self._replayed_balance(reserved_bucket, sku_id)

        self._balances[(available_bucket, sku_id)] = available_each
        self._balances[(reserved_bucket, sku_id)] = reserved_each
        # Bins & zones sub-ledger conservation: a rebuilt AVAILABLE total can
        # never leave more stock assigned to bins than the DC actually holds,
        # so bin allocations are trimmed (ascending bin_id) when needed.
        self._clamp_bins_to_available(dc_id, sku_id, available_each)
        self._frozen_locations.discard((dc_id, sku_id))

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "frozen": False,
            "available_each": available_each,
            "reserved_each": reserved_each,
        }

    def _replayed_balance(self, bucket, sku_id):
        """Recompute a bucket/SKU balance from the append-only ledger."""
        total = 0
        for record in self._movements:
            if record["sku_id"] != sku_id:
                continue
            if record["to_bucket"] == bucket:
                total += record["quantity_each"]
            if record["from_bucket"] == bucket:
                total -= record["quantity_each"]
        return total

    # ------------------------------------------------------------------
    # Event outbox (append-only, gap-free) and settlement read side
    # ------------------------------------------------------------------
    @staticmethod
    def _single_sku_id(lines):
        """Return the sole SKU id of ``lines``, or ``None`` when ambiguous."""
        skus = []
        for line in lines:
            sku_id = line["sku_id"]
            if sku_id not in skus:
                skus.append(sku_id)
        if len(skus) == 1:
            return skus[0]
        return None

    def _emit_event(
        self,
        event_type,
        entity_id,
        store_id,
        dc_id,
        sku_id,
        quantity_each,
        amount,
    ):
        """Append one gap-free outbox event and return it."""
        event = {
            "seq": len(self._outbox) + 1,
            "event_type": event_type,
            "entity_id": entity_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": int(quantity_each),
            "amount": int(amount),
        }
        self._outbox.append(event)
        return event

    @staticmethod
    def _optional_strict_int(request, field, default, minimum):
        """Return an optional strict ``int >= minimum`` field or ``default``."""
        if field not in request:
            return default
        value = request[field]
        if type(value) is not int:
            raise ApiError(VALIDATION_ERROR, "'%s' must be an integer" % field)
        if value < minimum:
            raise ApiError(
                VALIDATION_ERROR, "'%s' must be >= %d" % (field, minimum)
            )
        return value

    def _get_outbox(self, request):
        after_seq = self._optional_strict_int(request, "after_seq", 0, 0)
        limit = self._optional_strict_int(request, "limit", 100, 1)
        events = []
        for event in self._outbox:
            if event["seq"] <= after_seq:
                continue
            if len(events) >= limit:
                break
            events.append(dict(event))
        return {
            "events": events,
            "last_seq": len(self._outbox),
            "acked_seq": self._outbox_acked_seq,
        }

    def _ack_outbox(self, request):
        seq = require_int(request, "seq", minimum=0)
        last_seq = len(self._outbox)
        if seq < self._outbox_acked_seq or seq > last_seq:
            raise ApiError(
                VALIDATION_ERROR,
                "'seq' (%d) must be between acked_seq (%d) and last_seq (%d)"
                % (seq, self._outbox_acked_seq, last_seq),
            )
        self._outbox_acked_seq = seq
        return {"acked_seq": self._outbox_acked_seq}

    def _get_settlement(self, request):
        store_id = require_nonempty_str(request, "store_id")
        if store_id not in self._stores:
            raise ApiError(NOT_FOUND, "unknown store_id '%s'" % store_id)

        dispatched_cost = 0
        rma_credits = 0
        discrepancy_credits = 0
        for event in self._outbox:
            if event["store_id"] != store_id:
                continue
            event_type = event["event_type"]
            if event_type == "PO_DISPATCHED":
                dispatched_cost += event["amount"]
            elif event_type == "RMA_DISPOSED":
                rma_credits += event["amount"]
            elif event_type == "DISCREPANCY_RECORDED":
                discrepancy_credits += event["amount"]

        return {
            "store_id": store_id,
            "dispatched_cost": dispatched_cost,
            "rma_credits": rma_credits,
            "discrepancy_credits": discrepancy_credits,
            "net_payable": (
                dispatched_cost - rma_credits - discrepancy_credits
            ),
        }

    # ------------------------------------------------------------------
    # Deterministic seeded batch execution
    # ------------------------------------------------------------------
    def _submit_batch(self, request):
        """Apply a list of requests in a deterministic seed-permuted order.

        Validation is fully atomic: nothing is executed (and no batch id is
        consumed) until every batch-level check has passed. Individual inner
        requests keep their own validation, actor checks and atomicity; a
        failing inner request is recorded but never rolls back an earlier
        successful one.
        """
        batch_id = require_nonempty_str(request, "batch_id")

        raw_requests = require_key(request, "requests")
        if type(raw_requests) is not list or not raw_requests:
            raise ApiError(
                VALIDATION_ERROR, "'requests' must be a non-empty list"
            )
        for index, entry in enumerate(raw_requests):
            if type(entry) is not dict:
                raise ApiError(
                    VALIDATION_ERROR, "requests[%d] must be a dict" % index
                )
            inner_op = entry.get("op")
            if type(inner_op) is str and inner_op.strip() == "submit_batch":
                raise ApiError(
                    VALIDATION_ERROR,
                    "nested 'submit_batch' in requests[%d] is not allowed"
                    % index,
                )

        # ``require_int`` enforces a strict ``int`` (bool/float/str/None are
        # all rejected).
        seed = require_int(request, "seed")

        if batch_id in self._batches:
            raise ApiError(
                CONFLICT,
                "batch_id '%s' has already been submitted" % batch_id,
            )

        # Deterministic Fisher-Yates shuffle driven by a 31-bit LCG.
        order = list(range(len(raw_requests)))
        state = seed & 0x7FFFFFFF
        for i in range(len(order) - 1, 0, -1):
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            j = state % (i + 1)
            order[i], order[j] = order[j], order[i]

        # All checks passed: consume the batch id before executing anything.
        self._batches.add(batch_id)

        results = []
        succeeded = 0
        failed = 0
        for index in order:
            response = self.handle(raw_requests[index])
            ok = response.get("ok") is True
            if ok:
                succeeded += 1
            else:
                failed += 1
            results.append(
                {"index": index, "ok": ok, "response": response}
            )

        return {
            "batch_id": batch_id,
            "seed": seed,
            "total": len(raw_requests),
            "succeeded": succeeded,
            "failed": failed,
            "execution_order": list(order),
            "results": results,
        }

    # ------------------------------------------------------------------
    # Bins & zones sub-ledger (bin allocations inside DC AVAILABLE stock)
    # ------------------------------------------------------------------
    def _register_bin(self, request):
        """Register a named storage bin (zone + capacity) at a DC."""
        dc_id = require_nonempty_str(request, "dc_id")
        bin_id = require_nonempty_str(request, "bin_id")
        zone = require_nonempty_str(request, "zone")
        capacity_each = require_int(request, "capacity_each", minimum=1)

        self._require_dc_exists(dc_id)
        if (dc_id, bin_id) in self._bins:
            raise ApiError(
                CONFLICT,
                "bin '%s' is already registered at dc '%s'"
                % (bin_id, dc_id),
            )

        self._bins[(dc_id, bin_id)] = {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "zone": zone,
            "capacity_each": capacity_each,
            "stock": {},
        }
        bisect.insort(self._dc_bin_ids.setdefault(dc_id, []), bin_id)
        return {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "zone": zone,
            "capacity_each": capacity_each,
        }

    def _put_away(self, request):
        """Assign existing UNASSIGNED available stock into a named bin.

        The DC's ``AVAILABLE`` ledger total is unchanged: a put-away is a
        sub-ledger allocation inside ``AVAILABLE``. Every check runs before
        any state change, so a rejection is fully atomic.
        """
        dc_id = require_nonempty_str(request, "dc_id")
        bin_id = require_nonempty_str(request, "bin_id")
        sku_id = require_nonempty_str(request, "sku_id")
        quantity_each = require_int(request, "quantity_each", minimum=1)
        raw_lot_id = request.get("lot_id")
        lot_id = None
        if raw_lot_id is not None:
            lot_id = require_nonempty_str(request, "lot_id")

        self._require_dc_exists(dc_id)
        bin_record = self._bins.get((dc_id, bin_id))
        if bin_record is None:
            raise ApiError(
                NOT_FOUND,
                "unknown bin_id '%s' at dc '%s'" % (bin_id, dc_id),
            )
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if lot_id is not None:
            lot = self._lots.get(lot_id)
            if lot is None:
                raise ApiError(NOT_FOUND, "unknown lot_id '%s'" % lot_id)
            if lot["dc_id"] != dc_id or lot["sku_id"] != sku_id:
                raise ApiError(
                    NOT_FOUND,
                    "lot '%s' does not hold sku '%s' at dc '%s'"
                    % (lot_id, sku_id, dc_id),
                )

        # Capacity invariant: the bin's total across every SKU (plus the
        # put-away) may never exceed its registered capacity.
        bin_total_each = self._bin_total_each(bin_record)
        capacity_each = bin_record["capacity_each"]
        if bin_total_each + quantity_each > capacity_each:
            raise ApiError(
                VALIDATION,
                "put-away of %d exceeds the remaining capacity %d of bin "
                "'%s' at dc '%s' (capacity %d, in use %d)"
                % (
                    quantity_each,
                    capacity_each - bin_total_each,
                    bin_id,
                    dc_id,
                    capacity_each,
                    bin_total_each,
                ),
            )

        unassigned_each = self._dc_unassigned_each(dc_id, sku_id)
        if quantity_each > unassigned_each:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient UNASSIGNED available stock at dc '%s' for sku "
                "'%s': have %d, need %d"
                % (dc_id, sku_id, unassigned_each, quantity_each),
            )

        # All checks passed: commit the sub-ledger allocation.
        stock = bin_record["stock"]
        stock[sku_id] = stock.get(sku_id, 0) + quantity_each
        return {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "bin_total_each": bin_total_each + quantity_each,
            "unassigned_each": unassigned_each - quantity_each,
        }

    def _get_bin_balance(self, request):
        """Read-only balance of one SKU in a bin plus remaining capacity."""
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        dc_id = require_nonempty_str(request, "dc_id")
        bin_id = require_nonempty_str(request, "bin_id")
        sku_id = require_nonempty_str(request, "sku_id")

        self._require_dc_exists(dc_id)
        bin_record = self._bins.get((dc_id, bin_id))
        if bin_record is None:
            raise ApiError(
                NOT_FOUND,
                "unknown bin_id '%s' at dc '%s'" % (bin_id, dc_id),
            )
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        capacity_each = bin_record["capacity_each"]
        return {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "sku_id": sku_id,
            "quantity_each": bin_record["stock"].get(sku_id, 0),
            "capacity_each": capacity_each,
            "available_capacity_each": (
                capacity_each - self._bin_total_each(bin_record)
            ),
        }

    def _get_dc_bins_summary(self, request):
        """Read-only assigned / unassigned split of a DC/SKU's stock."""
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")

        self._require_dc_exists(dc_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        bins = []
        assigned_each = 0
        for bin_id in self._dc_bin_ids.get(dc_id, ()):
            bin_record = self._bins.get((dc_id, bin_id))
            if bin_record is None:
                continue
            quantity_each = bin_record["stock"].get(sku_id, 0)
            if quantity_each <= 0:
                continue
            assigned_each += quantity_each
            bins.append(
                {
                    "bin_id": bin_id,
                    "zone": bin_record["zone"],
                    "quantity_each": quantity_each,
                }
            )

        total_available_each = self._balances.get(
            (dc_available_bucket(dc_id), sku_id), 0
        )
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_available_each": total_available_each,
            "assigned_each": assigned_each,
            "unassigned_each": total_available_each - assigned_each,
            "bins": bins,
        }

    # -- bins & zones sub-ledger helpers -------------------------------
    @staticmethod
    def _dc_from_available_bucket(bucket):
        """Return the DC id of a ``DC:<dc_id>:AVAILABLE`` bucket, else None."""
        prefix = "DC:"
        suffix = ":AVAILABLE"
        if not bucket.startswith(prefix) or not bucket.endswith(suffix):
            return None
        dc_id = bucket[len(prefix):-len(suffix)]
        return dc_id or None

    @staticmethod
    def _bin_total_each(bin_record):
        """Total quantity held in one bin across every SKU."""
        total = 0
        for quantity_each in bin_record["stock"].values():
            total += quantity_each
        return total

    def _assigned_each(self, dc_id, sku_id):
        """Total quantity of ``sku_id`` assigned to bins at ``dc_id``."""
        total = 0
        for bin_id in self._dc_bin_ids.get(dc_id, ()):
            bin_record = self._bins.get((dc_id, bin_id))
            if bin_record is None:
                continue
            total += bin_record["stock"].get(sku_id, 0)
        return total

    def _dc_unassigned_each(self, dc_id, sku_id):
        """UNASSIGNED available stock of ``sku_id`` at ``dc_id``."""
        total_available_each = self._balances.get(
            (dc_available_bucket(dc_id), sku_id), 0
        )
        return total_available_each - self._assigned_each(dc_id, sku_id)

    def _consume_bins(self, dc_id, sku_id, quantity_each):
        """Deduct ``quantity_each`` from bins in ascending ``bin_id`` order.

        Returns the quantity that could not be taken from any bin (which is
        therefore deducted from UNASSIGNED stock).
        """
        remaining = quantity_each
        if remaining <= 0:
            return 0
        for bin_id in self._dc_bin_ids.get(dc_id, ()):
            if remaining <= 0:
                break
            bin_record = self._bins.get((dc_id, bin_id))
            if bin_record is None:
                continue
            stock = bin_record["stock"]
            have = stock.get(sku_id, 0)
            if have <= 0:
                continue
            take = have if have < remaining else remaining
            left = have - take
            if left > 0:
                stock[sku_id] = left
            else:
                stock.pop(sku_id, None)
            remaining -= take
        return remaining

    def _clamp_bins_to_available(self, dc_id, sku_id, total_available_each):
        """Trim bin allocations so assigned stock never exceeds AVAILABLE."""
        excess = (
            self._assigned_each(dc_id, sku_id) - total_available_each
        )
        if excess > 0:
            self._consume_bins(dc_id, sku_id, excess)

    # ------------------------------------------------------------------
    # Automated replenishment planning
    # ------------------------------------------------------------------
    def _set_replenishment_policy(self, request):
        """Configure (or overwrite) a DC/SKU's replenishment parameters."""
        dc_id = require_nonempty_str(request, "dc_id")
        sku_id = require_nonempty_str(request, "sku_id")
        min_each = require_int(request, "min_each", minimum=0)
        max_each = require_int(request, "max_each", minimum=0)
        safety_stock_each = require_int(
            request, "safety_stock_each", minimum=0
        )

        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)
        if min_each > max_each:
            raise ApiError(
                VALIDATION,
                "'min_each' (%d) must be <= 'max_each' (%d)"
                % (min_each, max_each),
            )

        policy = {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "min_each": min_each,
            "max_each": max_each,
            "safety_stock_each": safety_stock_each,
        }
        # Overwrites any existing policy for (dc_id, sku_id).
        self._replenishment_policies[(dc_id, sku_id)] = policy
        return dict(policy)

    def _set_supplier_lead_time(self, request):
        """Configure the contracted lead time (days) for a supplier/SKU."""
        supplier_id = require_nonempty_str(request, "supplier_id")
        sku_id = require_nonempty_str(request, "sku_id")
        lead_time_days = require_int(request, "lead_time_days", minimum=1)

        if supplier_id not in self._suppliers:
            raise ApiError(
                NOT_FOUND, "unknown supplier_id '%s'" % supplier_id
            )
        if sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        self._supplier_lead_times[(supplier_id, sku_id)] = lead_time_days
        return {
            "supplier_id": supplier_id,
            "sku_id": sku_id,
            "lead_time_days": lead_time_days,
        }

    def _run_replenishment(self, request):
        """Plan and create replenishment supplier POs for one DC."""
        dc_id = require_nonempty_str(request, "dc_id")
        as_of_date = self._resolve_as_of_date(request, required=True)

        if dc_id not in self._dcs:
            raise ApiError(NOT_FOUND, "unknown dc_id '%s'" % dc_id)

        created_spos = []
        skipped_count = 0

        # Ascending sku_id order makes the plan (and created_spos) fully
        # deterministic regardless of policy registration order.
        configured_sku_ids = sorted(
            sku_id
            for (policy_dc_id, sku_id) in self._replenishment_policies
            if policy_dc_id == dc_id
        )

        for sku_id in configured_sku_ids:
            # Discontinued SKUs and frozen locations are never replenished
            # (and they do not count towards ``skipped_count``).
            if sku_id in self._discontinued_skus:
                continue
            if (dc_id, sku_id) in self._frozen_locations:
                continue

            # Idempotency: this (dc_id, sku_id, as_of_date) plan already
            # produced its deterministic replenishment SPO, so it is skipped
            # (and counted) instead of being planned or duplicated again.
            spo_id = "REPL-%s-%s-%s" % (dc_id, sku_id, as_of_date)
            if spo_id in self._supplier_pos:
                skipped_count += 1
                continue

            policy = self._replenishment_policies[(dc_id, sku_id)]
            position_each = self._replenishment_position_each(dc_id, sku_id)
            trigger_each = policy["min_each"] + policy["safety_stock_each"]
            if position_each >= trigger_each:
                continue

            needed = (
                policy["max_each"] + policy["safety_stock_each"]
            ) - position_each

            supplier_id = self._replenishment_supplier(sku_id)
            sku = self._skus.get(sku_id)
            if sku is None or supplier_id is None:
                continue

            units_per_case = self._resolve_pack(sku, supplier_id)[0]
            moq_each = self._supplier_moq_each(sku_id, supplier_id)
            if moq_each is None:
                moq_each = 1

            # Round the needed quantity up to a whole supplier case and then
            # enforce the (sku_id, supplier_id) minimum order quantity.
            cases = -(-needed // units_per_case)
            order_each = cases * units_per_case
            if order_each < moq_each:
                order_each = moq_each

            self._supplier_pos[spo_id] = {
                "spo_id": spo_id,
                "supplier_id": supplier_id,
                "dc_id": dc_id,
                "sku_id": sku_id,
                "ordered_each": order_each,
                "received_each": 0,
                "status": "CREATED",
            }
            created_spos.append(
                {
                    "spo_id": spo_id,
                    "sku_id": sku_id,
                    "supplier_id": supplier_id,
                    "ordered_each": order_each,
                    "position_each": position_each,
                }
            )

        return {
            "dc_id": dc_id,
            "as_of_date": as_of_date,
            "created_spos": created_spos,
            "skipped_count": skipped_count,
        }

    def _replenishment_position_each(self, dc_id, sku_id):
        """Return the DC/SKU's net inventory position, in EACH."""
        available_each = self._balances.get(
            (dc_available_bucket(dc_id), sku_id), 0
        )
        staged_each = self._balances.get(
            (dc_outbound_staging_bucket(dc_id), sku_id), 0
        )

        # Still-open inbound supplier POs owed to this DC/SKU.
        open_spo_remaining = 0
        for spo in self._supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in (
                "CREATED",
                "ACKNOWLEDGED",
                "PARTIALLY_RECEIVED",
            ):
                continue
            open_spo_remaining += spo["ordered_each"] - spo["received_each"]

        # Stock already shipped toward this DC by an in-transit transfer
        # (inter-DC or cross-region).
        inbound_transfer = 0
        for transfer in self._transfers.values():
            if (
                transfer["to_dc_id"] == dc_id
                and transfer["sku_id"] == sku_id
                and transfer["status"] == "IN_TRANSIT"
            ):
                inbound_transfer += transfer["quantity_each"]
        for transfer in self._region_transfers.values():
            if (
                transfer["to_dc_id"] == dc_id
                and transfer["sku_id"] == sku_id
                and transfer["status"] == "IN_TRANSIT"
            ):
                inbound_transfer += transfer["quantity_each"]

        # Backordered demand still owed out of this DC/SKU.
        backordered = 0
        for po in self._pos.values():
            if po["dc_id"] != dc_id or po["status"] != "BACKORDERED":
                continue
            for line in po["lines"]:
                if line["sku_id"] == sku_id:
                    backordered += line["quantity_each"]

        return (
            available_each
            + open_spo_remaining
            + inbound_transfer
            + staged_each
            - backordered
        )

    def _replenishment_supplier(self, sku_id):
        """Return the top-ranked eligible supplier for ``sku_id``."""
        sku = self._skus.get(sku_id)
        if sku is None:
            return None

        # The SKU's primary supplier plus any supplier holding a registered
        # vendor pack for the SKU.
        candidates = [sku["supplier_id"]]
        for (pack_sku_id, supplier_id) in sorted(self._vendor_packs):
            if pack_sku_id != sku_id:
                continue
            if supplier_id not in candidates:
                candidates.append(supplier_id)

        def rank(supplier_id):
            lead_time_days = self._supplier_lead_times.get(
                (supplier_id, sku_id)
            )
            usd_price = self._price_lists.get(
                (sku_id, supplier_id, BASE_CURRENCY)
            )
            return (
                lead_time_days if lead_time_days is not None else 999999,
                usd_price if usd_price is not None else 999999999,
                supplier_id,
            )

        return min(candidates, key=rank)

    # ------------------------------------------------------------------
    # Query & read-model API (read-only projections)
    # ------------------------------------------------------------------
    @staticmethod
    def _optional_query_str(request, field):
        """Return an optional non-empty string filter, or ``None``.

        An omitted (or ``None``) field means "do not filter by this field".
        """
        raw = request.get(field)
        if raw is None:
            return None
        return require_nonempty_str(request, field)

    @staticmethod
    def _optional_query_cursor(request):
        """Return a validated optional keyset cursor, or ``None``.

        An omitted (or ``None``) cursor means "start at the first item"; any
        other non-string or blank value is malformed and rejected.
        """
        raw = request.get("cursor")
        if raw is None:
            return None
        if type(raw) is not str:
            raise ApiError(VALIDATION_ERROR, "'cursor' must be a string")
        cursor = raw.strip()
        if not cursor:
            raise ApiError(
                VALIDATION_ERROR, "'cursor' must be a non-empty string"
            )
        return cursor

    @staticmethod
    def _parse_pos_cost_cursor(cursor):
        """Parse a ``"<total_cost>:<po_id>"`` keyset cursor."""
        message = (
            "'cursor' must be '<total_cost>:<po_id>' when 'sort_by' is "
            "'total_cost'"
        )
        if ":" not in cursor:
            raise ApiError(VALIDATION_ERROR, message)
        raw_cost, _separator, raw_po_id = cursor.partition(":")
        raw_cost = raw_cost.strip()
        po_id = raw_po_id.strip()
        if not _SIGNED_INT_RE.match(raw_cost) or not po_id:
            raise ApiError(VALIDATION_ERROR, message)
        return int(raw_cost), po_id

    def _query_pos(self, request):
        """Filtered, keyset-paginated query over every stored purchase order.

        ``total_matched`` always counts the POs matching the filter *before*
        the cursor and page limit, and both cursor formats compare strictly
        after the last returned item so the page boundary stays stable while
        new POs are inserted between fetches.
        """
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        store_id = self._optional_query_str(request, "store_id")
        dc_id = self._optional_query_str(request, "dc_id")
        status = self._optional_query_str(request, "status")

        raw_sort_by = request.get("sort_by")
        if raw_sort_by is None:
            sort_by = "po_id"
        else:
            if type(raw_sort_by) is not str or raw_sort_by not in (
                "po_id",
                "total_cost",
            ):
                raise ApiError(
                    VALIDATION_ERROR,
                    "'sort_by' must be one of 'po_id', 'total_cost'",
                )
            sort_by = raw_sort_by

        limit = self._optional_strict_int(request, "limit", 50, 1)
        cursor = self._optional_query_cursor(request)

        matched = []
        for po_id in sorted(self._pos):
            po = self._pos[po_id]
            if store_id is not None and po["store_id"] != store_id:
                continue
            if dc_id is not None and po["dc_id"] != dc_id:
                continue
            if status is not None and po["status"] != status:
                continue
            matched.append(po)

        total_matched = len(matched)

        if sort_by == "po_id":
            matched.sort(key=lambda po: (po["po_id"],))
            if cursor is not None:
                matched = [po for po in matched if po["po_id"] > cursor]
        else:
            matched.sort(
                key=lambda po: (po.get("total_cost", 0), po["po_id"])
            )
            if cursor is not None:
                after_cost, after_po_id = self._parse_pos_cost_cursor(cursor)
                matched = [
                    po
                    for po in matched
                    if (po.get("total_cost", 0), po["po_id"])
                    > (after_cost, after_po_id)
                ]

        page = matched[:limit]
        next_cursor = None
        if len(matched) > limit:
            last = page[-1]
            if sort_by == "po_id":
                next_cursor = last["po_id"]
            else:
                next_cursor = "%d:%s" % (
                    last.get("total_cost", 0),
                    last["po_id"],
                )

        return {
            "items": [self._copy_po(po) for po in page],
            "next_cursor": next_cursor,
            "total_matched": total_matched,
        }

    def _query_movements(self, request):
        """Filtered, seq-paginated query over the append-only stock ledger.

        Items are ordered strictly by their ascending 1-based ledger sequence
        number; ``total_matched`` counts the movements matching the filter
        before the cursor and page limit are applied.
        """
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        sku_id = self._optional_query_str(request, "sku_id")
        bucket = self._optional_query_str(request, "bucket")
        # The operation-name filter is supplied as 'cause_op' (the request
        # envelope already uses 'op' for the operation being invoked).
        cause_op = self._optional_query_str(request, "cause_op")
        from_date = None
        if request.get("from_date") is not None:
            from_date = require_iso_date(request, "from_date")
        to_date = None
        if request.get("to_date") is not None:
            to_date = require_iso_date(request, "to_date")
        limit = self._optional_strict_int(request, "limit", 50, 1)
        cursor = self._optional_query_cursor(request)

        after_seq = 0
        if cursor is not None:
            if not _SIGNED_INT_RE.match(cursor):
                raise ApiError(
                    VALIDATION_ERROR,
                    "'cursor' must be the string form of a ledger sequence "
                    "number",
                )
            after_seq = int(cursor)

        matched = []
        for index, record in enumerate(self._movements):
            seq = index + 1
            meta = self._movement_meta.get(record["movement_id"]) or {}
            occurred_at = meta.get("occurred_at")
            cause_ref = meta.get("cause_ref") or {}
            op_name = cause_ref.get("op")

            if sku_id is not None and record["sku_id"] != sku_id:
                continue
            if bucket is not None and (
                record["from_bucket"] != bucket
                and record["to_bucket"] != bucket
            ):
                continue
            if cause_op is not None and op_name != cause_op:
                continue
            if from_date is not None or to_date is not None:
                # Movements with no business-time stamp are outside business
                # time and never match a date filter.
                if occurred_at is None:
                    continue
                if from_date is not None and occurred_at < from_date:
                    continue
                if to_date is not None and occurred_at > to_date:
                    continue

            matched.append(
                {
                    "seq": seq,
                    "movement_id": record["movement_id"],
                    "from_bucket": record["from_bucket"],
                    "to_bucket": record["to_bucket"],
                    "sku_id": record["sku_id"],
                    "quantity_each": record["quantity_each"],
                    "occurred_at": occurred_at,
                    "op": op_name,
                }
            )

        total_matched = len(matched)
        after_cursor = [
            item for item in matched if item["seq"] > after_seq
        ]
        page = after_cursor[:limit]
        next_cursor = None
        if len(after_cursor) > limit:
            next_cursor = str(page[-1]["seq"])

        return {
            "items": page,
            "next_cursor": next_cursor,
            "total_matched": total_matched,
        }

    def _inventory_summary(self, request):
        """Read-only, deterministically sorted inventory balances by group."""
        # Read-only, but any actor that is supplied must still be valid.
        auth.parse_actor(request)
        group_by = require_choice(
            request, "group_by", ("dc", "region", "sku", "lot")
        )
        sku_id = self._optional_query_str(request, "sku_id")
        if sku_id is not None and sku_id not in self._skus:
            raise ApiError(NOT_FOUND, "unknown sku_id '%s'" % sku_id)

        if group_by == "dc":
            groups = self._summary_groups_by_dc(sku_id)
        elif group_by == "region":
            groups = self._summary_groups_by_region(sku_id)
        elif group_by == "sku":
            groups = self._summary_groups_by_sku(sku_id)
        else:
            groups = self._summary_groups_by_lot(sku_id)

        return {"group_by": group_by, "groups": groups}

    def _bucket_sum(self, bucket, sku_id=None):
        """Total of one bucket, optionally restricted to a single SKU."""
        if sku_id is not None:
            return self._balances.get((bucket, sku_id), 0)
        total = 0
        for (entry_bucket, _entry_sku), quantity_each in (
            self._balances.items()
        ):
            if entry_bucket == bucket:
                total += quantity_each
        return total

    @staticmethod
    def _dc_id_from_bucket(bucket):
        """Return the DC id of a ``DC:<dc_id>:<KIND>`` bucket, else ``None``."""
        if not bucket.startswith("DC:"):
            return None
        for suffix in _DC_BUCKET_SUFFIXES:
            if bucket.endswith(suffix):
                dc_id = bucket[3:-len(suffix)]
                return dc_id or None
        return None

    def _summary_groups_by_dc(self, sku_id):
        """One group per DC (sorted by ``dc_id``)."""
        dc_ids = set(self._dcs)
        for (bucket, _entry_sku) in self._balances:
            dc_id = self._dc_id_from_bucket(bucket)
            if dc_id is not None:
                dc_ids.add(dc_id)

        groups = []
        for dc_id in sorted(dc_ids):
            groups.append(
                {
                    "dc_id": dc_id,
                    "available_each": self._bucket_sum(
                        dc_available_bucket(dc_id), sku_id
                    ),
                    "reserved_each": self._bucket_sum(
                        dc_reserved_bucket(dc_id), sku_id
                    ),
                    "staged_each": self._bucket_sum(
                        dc_outbound_staging_bucket(dc_id), sku_id
                    ),
                    "quarantine_each": self._bucket_sum(
                        dc_quarantine_bucket(dc_id), sku_id
                    ),
                }
            )
        return groups

    def _summary_groups_by_region(self, sku_id):
        """One group per DC region (sorted by ``region``)."""
        regions = {}
        for dc_id in sorted(self._dcs):
            region = self._dcs[dc_id]["region"]
            entry = regions.get(region)
            if entry is None:
                entry = {
                    "available_each": 0,
                    "reserved_each": 0,
                    "in_transit_inbound_each": 0,
                    "in_transit_outbound_each": 0,
                }
                regions[region] = entry
            entry["available_each"] += self._bucket_sum(
                dc_available_bucket(dc_id), sku_id
            )
            entry["reserved_each"] += self._bucket_sum(
                dc_reserved_bucket(dc_id), sku_id
            )

        for transfer in self._region_transfers.values():
            if transfer["status"] != "IN_TRANSIT":
                continue
            if sku_id is not None and transfer["sku_id"] != sku_id:
                continue
            quantity_each = transfer["quantity_each"]
            from_region = transfer.get("from_region")
            to_region = transfer.get("to_region")
            if from_region in regions:
                regions[from_region]["in_transit_outbound_each"] += (
                    quantity_each
                )
            if to_region in regions:
                regions[to_region]["in_transit_inbound_each"] += (
                    quantity_each
                )

        groups = []
        for region in sorted(regions):
            entry = regions[region]
            groups.append(
                {
                    "region": region,
                    "available_each": entry["available_each"],
                    "reserved_each": entry["reserved_each"],
                    "in_transit_inbound_each": entry[
                        "in_transit_inbound_each"
                    ],
                    "in_transit_outbound_each": entry[
                        "in_transit_outbound_each"
                    ],
                }
            )
        return groups

    def _summary_groups_by_sku(self, sku_id):
        """One group per SKU (sorted by ``sku_id``)."""
        available_by_sku = {}
        reserved_by_sku = {}
        on_hand_by_sku = {}
        for (bucket, entry_sku), quantity_each in self._balances.items():
            if bucket.startswith("DC:") and bucket.endswith(":AVAILABLE"):
                available_by_sku[entry_sku] = (
                    available_by_sku.get(entry_sku, 0) + quantity_each
                )
            elif bucket.startswith("DC:") and bucket.endswith(":RESERVED"):
                reserved_by_sku[entry_sku] = (
                    reserved_by_sku.get(entry_sku, 0) + quantity_each
                )
            elif bucket.startswith("STORE:") and bucket.endswith(
                ":ON_HAND"
            ):
                on_hand_by_sku[entry_sku] = (
                    on_hand_by_sku.get(entry_sku, 0) + quantity_each
                )

        sku_ids = sorted(self._skus) if sku_id is None else [sku_id]
        groups = []
        for entry_sku in sku_ids:
            groups.append(
                {
                    "sku_id": entry_sku,
                    "dc_available_each": available_by_sku.get(entry_sku, 0),
                    "dc_reserved_each": reserved_by_sku.get(entry_sku, 0),
                    "in_transit_each": self._balances.get(
                        (IN_TRANSIT_BUCKET, entry_sku), 0
                    ),
                    "store_on_hand_each": on_hand_by_sku.get(entry_sku, 0),
                }
            )
        return groups

    def _summary_groups_by_lot(self, sku_id):
        """One group per lot (sorted by ``lot_id``)."""
        groups = []
        for lot_id in sorted(self._lots):
            lot = self._lots[lot_id]
            if sku_id is not None and lot["sku_id"] != sku_id:
                continue
            groups.append(
                {
                    "lot_id": lot["lot_id"],
                    "dc_id": lot["dc_id"],
                    "sku_id": lot["sku_id"],
                    "status": lot.get("status", "ACTIVE"),
                    "available_each": lot["available_each"],
                    "reserved_each": lot["reserved_each"],
                    "in_transit_each": lot["in_transit_each"],
                    "quarantined_each": lot["quarantined_each"],
                    "expired_each": lot["expired_each"],
                }
            )
        return groups

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _unique_movement_id(self, base):
        """Return ``base`` or a suffixed variant unused in the ledger."""
        candidate = base
        suffix = 1
        while candidate in self._movement_ids:
            suffix += 1
            candidate = "%s#%d" % (base, suffix)
        return candidate

    def _request_occurred_at(self, request):
        """Resolve the business-time stamp for a request's movements.

        An explicit, strict ISO ``"occurred_at"`` always wins; when it is
        absent (or ``None``) the current business clock date is used, and
        when that is unset too the movements are stamped ``None``.
        """
        raw = request.get("occurred_at")
        if raw is None:
            return self._clock
        return require_iso_date(request, "occurred_at")

    def _add_movement(self, record, cause_id=None, op=None, occurred_at=None):
        """Append ``record`` to the ledger plus its audit metadata.

        The audit metadata (business-time stamp and causal reference) lives
        beside the ledger so ``export_ledger`` keeps its 5-key schema.
        """
        movement_id = record["movement_id"]
        self._movements.append(record)
        self._movement_ids.add(movement_id)

        if occurred_at is None:
            occurred_at = self._active_occurred_at
        if op is None:
            op = self._active_op or "UNKNOWN"
        if cause_id is None:
            cause_id = movement_id

        meta = dict(record)
        meta["occurred_at"] = occurred_at
        meta["cause_ref"] = {"op": op, "id": cause_id}
        self._movement_meta[movement_id] = meta

        # Keep the business-time balance index in sync with the append-only
        # ledger (one entry per bucket the movement touches).
        from_bucket = record["from_bucket"]
        to_bucket = record["to_bucket"]
        if from_bucket != to_bucket:
            quantity_each = record["quantity_each"]
            sku_id = record["sku_id"]
            self._index_as_of_delta(
                from_bucket, sku_id, occurred_at, -quantity_each
            )
            self._index_as_of_delta(
                to_bucket, sku_id, occurred_at, quantity_each
            )
        return record

    def _commit_movement(
        self,
        movement_id,
        from_bucket,
        to_bucket,
        sku_id,
        quantity_each,
        cause_id=None,
        op=None,
        occurred_at=None,
    ):
        """Append one ledger movement and apply both balance deltas."""
        record = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }
        self._add_movement(
            record, cause_id=cause_id, op=op, occurred_at=occurred_at
        )
        self._apply_delta(from_bucket, sku_id, -quantity_each)
        self._apply_delta(to_bucket, sku_id, quantity_each)
        return record

    def _apply_delta(self, bucket, sku_id, delta):
        key = (bucket, sku_id)
        self._balances[key] = self._balances.get(key, 0) + delta
        if delta < 0:
            # Bins & zones sub-ledger: every deduction from a DC's AVAILABLE
            # bucket is taken out of the named bins holding the SKU (ascending
            # ``bin_id`` order) before it reaches UNASSIGNED stock. Stock that
            # enters or returns to AVAILABLE leaves the bins untouched, so it
            # always lands in UNASSIGNED.
            dc_id = self._dc_from_available_bucket(bucket)
            if dc_id is not None and self._dc_bin_ids.get(dc_id):
                self._consume_bins(dc_id, sku_id, -delta)

    @staticmethod
    def _to_each_pack(units_per_case, cases_per_pallet, quantity, unit):
        """Convert ``quantity`` in ``unit`` to EACH using explicit pack sizes."""
        if unit == "EACH":
            return quantity
        if unit == "CASE":
            return quantity * units_per_case
        return quantity * cases_per_pallet * units_per_case

    @classmethod
    def _to_each(cls, sku, quantity, unit):
        """Convert using the SKU's default (registered) pack sizes."""
        return cls._to_each_pack(
            sku["units_per_case"],
            sku["cases_per_pallet"],
            quantity,
            unit,
        )

    @staticmethod
    def _ensure_unique(registry, entity_id, entity_type, field):
        if entity_id in registry:
            raise ApiError(
                DUPLICATE_ID,
                "%s '%s' is already registered (duplicate '%s')"
                % (entity_type, entity_id, field),
            )

    # ------------------------------------------------------------------
    # Full state checkpoint & restore
    # ------------------------------------------------------------------
    #: Instance attributes that are never part of a checkpoint: the
    #: operation dispatch table (bound methods), the checkpoint store itself
    #: and the request-scoped audit context.
    _CHECKPOINT_EXCLUDED = frozenset((
        "_ops",
        "_checkpoints",
        "_active_op",
        "_active_occurred_at",
    ))

    def _capture_state(self):
        """Return an isolated deep snapshot of all observable state.

        Every attribute of the instance except the excluded few is captured
        in one ``deepcopy`` call, so cross-attribute object sharing inside
        the snapshot matches the live state while no object is shared
        *with* the live state.
        """
        state = {}
        for key, value in self.__dict__.items():
            if key in self._CHECKPOINT_EXCLUDED:
                continue
            state[key] = value
        return copy.deepcopy(state)

    def _create_checkpoint(self, request):
        checkpoint_id = require_nonempty_str(request, "checkpoint_id")
        if checkpoint_id in self._checkpoints:
            raise ApiError(
                CONFLICT,
                "checkpoint_id '%s' already exists" % checkpoint_id,
            )
        self._checkpoints[checkpoint_id] = self._capture_state()
        return {
            "checkpoint_id": checkpoint_id,
            "movement_count": len(self._movements),
            "outbox_last_seq": len(self._outbox),
        }

    def _restore_checkpoint(self, request):
        checkpoint_id = require_nonempty_str(request, "checkpoint_id")
        snapshot = self._checkpoints.get(checkpoint_id)
        if snapshot is None:
            raise ApiError(
                NOT_FOUND,
                "unknown checkpoint_id '%s'" % checkpoint_id,
            )

        # Copy before mutating so the stored snapshot stays intact and the
        # same checkpoint can be restored repeatedly with identical replays.
        restored = copy.deepcopy(snapshot)

        # Request-scoped audit context is preserved across the restore so the
        # surrounding ``handle`` call still unwinds cleanly.
        active_op = self.__dict__.get("_active_op")
        active_occurred_at = self.__dict__.get("_active_occurred_at")

        for key in list(self.__dict__.keys()):
            if key in self._CHECKPOINT_EXCLUDED:
                continue
            del self.__dict__[key]
        self.__dict__.update(restored)

        self._active_op = active_op
        self._active_occurred_at = active_occurred_at

        return {
            "checkpoint_id": checkpoint_id,
            "movement_count": len(self._movements),
            "outbox_last_seq": len(self._outbox),
        }
