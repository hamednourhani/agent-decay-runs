"""Cross-cutting actor parsing, the mutation permission matrix and ownership checks.

This module is the single authority for *who may run which operation*. The facade
asks :meth:`ActorPolicy.authorize` before dispatching any request, so every
rejected call fails before a handler has a chance to touch state, credit or the
ledger.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .batch import SUBMIT_BATCH
from .errors import forbidden, invalid_type
from .po_records import PurchaseOrderBook
from .supplier_orders import SupplierPoBook
from .validation import require_choice, require_nonempty_str

SYSTEM = "SYSTEM"
ADMIN = "ADMIN"
STORE = "STORE"
SUPPLIER = "SUPPLIER"
WMS = "WMS"

#: Actor types recognised by the system.
ACTOR_TYPES: tuple[str, ...] = (STORE, SUPPLIER, WMS, ADMIN, SYSTEM)


@dataclass(frozen=True)
class Actor:
    """The caller identity attached to a request."""

    type: str
    id: str

    def describe(self) -> str:
        """Return a short label used in error messages."""
        return f"{self.type} '{self.id}'"


#: Actor assumed when a request carries no ``actor`` field (backward compatible).
DEFAULT_ACTOR = Actor(type=SYSTEM, id=SYSTEM)

#: Store-facing operations a STORE actor may run for its own store.
STORE_OPS: frozenset[str] = frozenset(
    {
        "submit_po",
        "place_order",
        "reserve_fefo_po",
        "cancel_po",
        "amend_po",
        "ingest_store_receipt",
        "create_rma",
        "report_store_consumption",
    }
)

#: Supplier-facing operations a SUPPLIER actor may run for itself.
SUPPLIER_OPS: frozenset[str] = frozenset(
    {
        "create_supplier_po",
        "acknowledge_supplier_po",
        "receive_supplier_goods",
        "receive_cross_dock",
        "vmi_replenish",
    }
)

#: Warehouse-facing operations a WMS actor may run.
WMS_OPS: frozenset[str] = frozenset(
    {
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
    }
)

#: Mutating operations reserved for ADMIN/SYSTEM.
ADMIN_OPS: frozenset[str] = frozenset(
    {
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
        "register_bin",
        "set_supplier_credit",
        "set_allocation_policy",
        "discontinue_sku",
        "set_substitution",
        "allocate_fair_share",
        "release_allocation",
        "inject_balance_drift",
        "reconcile_sku",
        "rebuild_projection",
        "dispose_rma",
        "set_clock",
        "advance_clock",
        "set_vmi_config",
        "set_replenishment_policy",
        "set_supplier_lead_time",
        "run_replenishment",
        "record_store_discrepancy_receipt",
        "ack_outbox",
        "recall_lot",
        "create_checkpoint",
        "restore_checkpoint",
        SUBMIT_BATCH,
    }
)

#: Read-only operations: never actor-restricted and never state-mutating.
READ_OPS: frozenset[str] = frozenset(
    {
        "convert_uom",
        "get_entity",
        "get_balance",
        "get_bin_balance",
        "get_dc_bins_summary",
        "export_ledger",
        "export_ledger_paged",
        "get_system_stats",
        "get_state_digest",
        "get_po",
        "get_po_pricing",
        "get_clock",
        "get_atp",
        "get_lot_trace",
        "get_transfer",
        "get_region_summary",
        "get_cross_dock_atp",
        "get_supplier_credit",
        "get_allocation_policy",
        "get_substitutable_atp",
        "get_outbox",
        "get_settlement",
        "get_movement_meta",
        "get_balance_as_of",
        "trace_movement",
        "query_pos",
        "query_movements",
        "inventory_summary",
    }
)

#: Every operation that mutates state and therefore needs an authorised actor.
MUTATING_OPS: frozenset[str] = STORE_OPS | SUPPLIER_OPS | WMS_OPS | ADMIN_OPS

#: The permission matrix: actor type → operations it may run.
ALLOWED_OPS: dict[str, frozenset[str]] = {
    STORE: STORE_OPS,
    SUPPLIER: SUPPLIER_OPS,
    WMS: WMS_OPS,
    ADMIN: MUTATING_OPS,
    SYSTEM: MUTATING_OPS,
}

#: Store-targeted ops naming the target store directly in the request.
_REQUEST_STORE_OPS: frozenset[str] = frozenset(
    {
        "submit_po",
        "place_order",
        "reserve_fefo_po",
        "create_rma",
        "report_store_consumption",
    }
)

#: Supplier-targeted ops naming the target supplier directly in the request.
_REQUEST_SUPPLIER_OPS: frozenset[str] = frozenset(
    {"create_supplier_po", "vmi_replenish"}
)


def parse_actor(request: dict[str, Any]) -> Actor:
    """Return the request's actor, defaulting a missing/``None`` actor to SYSTEM."""
    raw = request.get("actor")
    if raw is None:
        return DEFAULT_ACTOR
    if not isinstance(raw, dict):
        raise invalid_type("actor", "a dict")
    return Actor(
        type=require_choice(raw.get("type"), "actor.type", ACTOR_TYPES),
        id=require_nonempty_str(raw.get("id"), "actor.id"),
    )


def _identifier(value: Any) -> str | None:
    """Return the trimmed identifier carried by ``value``, or ``None``."""
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed or None


class ActorPolicy:
    """Enforces the actor permission matrix before any handler runs.

    STORE and SUPPLIER actors are additionally bound to the identity of the object
    they act on: the request's ``store_id``/``supplier_id``, or the store/supplier
    owning the referenced purchase order.
    """

    def __init__(
        self, orders: PurchaseOrderBook, supplier_orders: SupplierPoBook
    ) -> None:
        self._orders = orders
        self._supplier_orders = supplier_orders

    def authorize(self, op: str, request: dict[str, Any]) -> None:
        """Reject an unauthorised (or malformed) actor for ``op``; reads pass."""
        if op not in MUTATING_OPS:
            return
        actor = parse_actor(request)
        if op not in ALLOWED_OPS[actor.type]:
            raise forbidden(f"Actor {actor.describe()} may not run '{op}'.")
        if actor.type == STORE:
            self._ensure_owner(actor, op, self._store_target(op, request), "store")
        elif actor.type == SUPPLIER:
            self._ensure_owner(
                actor, op, self._supplier_target(op, request), "supplier"
            )

    def _store_target(self, op: str, request: dict[str, Any]) -> str | None:
        """Return the store id ``op`` acts for, from the request or its PO."""
        if op in _REQUEST_STORE_OPS:
            return _identifier(request.get("store_id"))
        po_id = _identifier(request.get("po_id"))
        if po_id is None:
            return None
        return self._orders.require(po_id).store_id

    def _supplier_target(self, op: str, request: dict[str, Any]) -> str | None:
        """Return the supplier id ``op`` acts for, from the request or its SPO."""
        if op in _REQUEST_SUPPLIER_OPS:
            return _identifier(request.get("supplier_id"))
        spo_id = _identifier(request.get("spo_id"))
        if spo_id is None:
            return None
        return self._supplier_orders.require(spo_id).supplier_id

    @staticmethod
    def _ensure_owner(
        actor: Actor, op: str, target: str | None, label: str
    ) -> None:
        """Reject an actor that is not the ``label`` owning ``op``'s target."""
        if target != actor.id:
            raise forbidden(
                f"Actor {actor.describe()} is not the {label} targeted by '{op}' "
                f"(target: {target!r})."
            )


def uncovered_ops(ops: frozenset[str]) -> frozenset[str]:
    """Return the handler names missing from the permission matrix (wiring guard)."""
    return ops - MUTATING_OPS - READ_OPS
