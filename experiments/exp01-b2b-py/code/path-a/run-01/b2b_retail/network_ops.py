"""Handlers for network stock flows: supplier receiving, dispatch, transfers."""

from __future__ import annotations

from typing import Any

from .reconciliation import ReconciliationService
from .supplier_orders import SupplierReceivingService
from .transfers import DcTransferService
from .uom import UNITS as UNIT_CHOICES
from .validation import require_choice, require_int, require_nonempty_str
from .wms import WmsDispatchService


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


def ingest_wms_dispatch(
    dispatch: WmsDispatchService, request: dict[str, Any]
) -> dict[str, Any]:
    return dispatch.ingest(
        event_id=require_nonempty_str(request.get("event_id"), "event_id"),
        idempotency_key=require_nonempty_str(
            request.get("idempotency_key"), "idempotency_key"
        ),
        po_id=require_nonempty_str(request.get("po_id"), "po_id"),
        shipment_id=require_nonempty_str(request.get("shipment_id"), "shipment_id"),
    ).to_dict()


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
