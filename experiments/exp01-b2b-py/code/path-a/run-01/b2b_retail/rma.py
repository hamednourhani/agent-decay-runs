"""Reverse logistics: store-to-DC-to-vendor RMA returns and store credit reversal."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .credit import CreditBook
from .errors import invalid_state, invalid_value
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_quarantine_bucket,
    store_on_hand_bucket,
    vendor_credit_bucket,
)
from .master_data import MasterData
from .outbox import (
    EVENT_RMA_CREATED,
    EVENT_RMA_DISPOSED,
    EventDraft,
    Outbox,
)
from .records import RecordBook
from .reconciliation import FreezeBook
from .uom import convert_to_each

STATUS_IN_QUARANTINE = "IN_QUARANTINE"
STATUS_RESTOCKED = "RESTOCKED"
STATUS_RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"

DISPOSITION_RESTOCK = "RESTOCK"
DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
DISPOSITIONS: tuple[str, ...] = (DISPOSITION_RESTOCK, DISPOSITION_RETURN_TO_VENDOR)


@dataclass(frozen=True)
class Rma:
    """One store-to-DC return awaiting a disposition decision."""

    rma_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    total_credit: int
    reason: str
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rma_id": self.rma_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "total_credit": self.total_credit,
            "reason": self.reason,
            "status": self.status,
        }


class RmaBook(RecordBook):
    """Per-system store of return merchandise authorizations."""

    def __init__(self) -> None:
        super().__init__("RMA")


def rma_return_movement_id(rma_id: str) -> str:
    """Return the ledger movement id shipping returned stock to DC quarantine."""
    return f"RMA:{rma_id}:RETURN"


def rma_disposition_movement_id(rma_id: str) -> str:
    """Return the ledger movement id resolving a quarantined RMA."""
    return f"RMA:{rma_id}:DISPOSE"


class RmaService:
    """Creates RMAs and resolves them by restocking or returning to the vendor."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        freezes: FreezeBook,
        credit: CreditBook,
        book: RmaBook,
        outbox: Outbox,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._freezes = freezes
        self._credit = credit
        self._book = book
        self._outbox = outbox

    def create(
        self,
        rma_id: str,
        store_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
        unit_credit: int,
        reason: str,
    ) -> Rma:
        """Validate every rule, then quarantine the store's stock at the DC."""
        self._book.ensure_absent(rma_id)
        self._registry.require_store(store_id)
        self._registry.require_dc(dc_id)
        sku = self._registry.require_sku(sku_id)
        quantity_each = convert_to_each(sku, quantity, unit).quantity_each
        self._move(
            rma_return_movement_id(rma_id),
            store_on_hand_bucket(store_id),
            dc_quarantine_bucket(dc_id),
            sku_id,
            quantity_each,
            cause_id=rma_id,
        )
        rma = self._book.add(
            rma_id,
            Rma(
                rma_id=rma_id,
                store_id=store_id,
                dc_id=dc_id,
                sku_id=sku_id,
                quantity_each=quantity_each,
                total_credit=quantity_each * unit_credit,
                reason=reason,
                status=STATUS_IN_QUARANTINE,
            ),
        )
        self._append(EVENT_RMA_CREATED, rma)
        return rma

    def _append(self, event_type: str, rma: Rma) -> None:
        """Log one outbox event carrying ``rma``'s quantity and total credit."""
        self._outbox.append(
            EventDraft(
                event_type=event_type,
                entity_id=rma.rma_id,
                store_id=rma.store_id,
                dc_id=rma.dc_id,
                sku_id=rma.sku_id,
                quantity_each=rma.quantity_each,
                amount=rma.total_credit,
            )
        )

    def dispose(self, rma_id: str, disposition: str) -> tuple[Rma, int]:
        """Resolve a quarantined RMA and refund its credit to the store.

        The refund lands in the ``(store_id, supplier_id)`` bucket of the SKU's
        supplier, floored at the bucket's consumed credit. Returns the updated RMA
        plus the store's remaining consumed credit summed over all its suppliers.
        """
        rma = self._book.require(rma_id)
        if rma.status != STATUS_IN_QUARANTINE:
            raise invalid_state(
                "RMA", rma_id, rma.status, (STATUS_IN_QUARANTINE,)
            )
        supplier_id = self._registry.require_sku(rma.sku_id).supplier_id
        if disposition == DISPOSITION_RESTOCK:
            status, to_bucket = self._restock_target(rma)
        elif disposition == DISPOSITION_RETURN_TO_VENDOR:
            status, to_bucket = self._vendor_target(supplier_id)
        else:
            raise invalid_value("disposition", f"must be one of {list(DISPOSITIONS)}.")
        self._move(
            rma_disposition_movement_id(rma_id),
            dc_quarantine_bucket(rma.dc_id),
            to_bucket,
            rma.sku_id,
            rma.quantity_each,
            cause_id=rma_id,
        )
        updated = self._book.save(rma_id, replace(rma, status=status))
        self._credit.refund(rma.store_id, supplier_id, rma.total_credit)
        self._append(EVENT_RMA_DISPOSED, updated)
        return updated, self._credit.used_total(rma.store_id)

    def _restock_target(self, rma: Rma) -> tuple[str, str]:
        """Return the restock status/bucket, rejecting a frozen DC location."""
        self._freezes.ensure_unfrozen(rma.dc_id, rma.sku_id)
        return STATUS_RESTOCKED, dc_available_bucket(rma.dc_id)

    def _vendor_target(self, supplier_id: str) -> tuple[str, str]:
        """Return the return-to-vendor status/bucket of the SKU's supplier."""
        return STATUS_RETURNED_TO_VENDOR, vendor_credit_bucket(supplier_id)

    def _move(
        self,
        movement_id: str,
        from_bucket: str,
        to_bucket: str,
        sku_id: str,
        quantity_each: int,
        *,
        cause_id: str,
    ) -> None:
        """Record the double-entry leg for ``cause_id``; rejects insufficient stock."""
        self._ledger.record_leg(
            movement_id=movement_id,
            from_bucket=from_bucket,
            to_bucket=to_bucket,
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=cause_id,
        )
