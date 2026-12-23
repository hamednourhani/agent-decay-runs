"""Purchase order records: status vocabulary, the order record and its book."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .errors import duplicate, not_found, shipment_mismatch
from .fx import BASE_CURRENCY, PPM
from .po_lines import PoLine, per_sku_totals

STATUS_RESERVED = "RESERVED"
STATUS_DISPATCHED = "DISPATCHED"
STATUS_BACKORDERED = "BACKORDERED"
STATUS_SPLIT = "SPLIT"
STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"
STATUS_DELIVERED = "DELIVERED"
STATUS_DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
STATUS_STAGED = "STAGED"
STATUS_CANCELLED = "CANCELLED"
STATUS_PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"
STATUS_EXPIRED = "EXPIRED"
STATUS_SHORT_PICKED = "SHORT_PICKED"

#: Root statuses whose children are tracked individually by the root itself.
ROOT_STATUSES: tuple[str, ...] = (STATUS_SPLIT, STATUS_PARTIALLY_CANCELLED)


@dataclass(frozen=True)
class PurchaseOrder:
    """A submitted store replenishment purchase order (root or split child).

    ``shipment_id`` binds the order to its shipment: the dispatched shipment once
    ``DISPATCHED``/``DELIVERED``, or the receipt's shipment id while the order is
    ``RECEIPT_PENDING_DISPATCH`` (a receipt that arrived before its dispatch).

    ``total_cost`` is the amount the order charges, booked in the base currency:
    it equals the order's ``original_total_cost`` (priced in ``currency``)
    converted at the ``fx_rate_ppm`` locked when the order was placed. Those three
    pricing fields are internal state, never serialized by :meth:`to_dict` (they
    are what ``get_po_pricing`` exposes), and so are ``cancel_reason``, the reason
    recorded by a pre-dispatch cancellation, ``expires_at``, the business date its
    reservation lapses on (``None`` when the reservation never expires), and
    ``supplier_costs``, the ``(supplier_id, base cost)`` credit buckets the order
    actually charged.
    """

    po_id: str
    store_id: str
    dc_id: str
    status: str
    total_cost: int
    lines: tuple[PoLine, ...]
    children: tuple[str, ...] = ()
    shipment_id: str | None = None
    cancel_reason: str | None = None
    expires_at: str | None = None
    supplier_costs: tuple[tuple[str, int], ...] = ()
    currency: str = BASE_CURRENCY
    original_total_cost: int = 0
    fx_rate_ppm: int = PPM

    def to_dict(self) -> dict[str, Any]:
        """Return the public dict shape; ``children`` appears only for split roots.

        Lines are aggregated per SKU: a SKU ordered from several suppliers is one
        public line (its per-supplier split only shows in the credit buckets).
        """
        payload: dict[str, Any] = {
            "po_id": self.po_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "status": self.status,
            "total_cost": self.total_cost,
            "lines": [
                {"sku_id": sku_id, "quantity_each": quantity_each}
                for sku_id, quantity_each in per_sku_totals(self.lines)
            ],
        }
        if self.children:
            payload["children"] = list(self.children)
        return payload

    def pricing_dict(self) -> dict[str, Any]:
        """Return the order's FX-locked pricing shape (see ``get_po_pricing``)."""
        return {
            "po_id": self.po_id,
            "currency": self.currency,
            "original_total_cost": self.original_total_cost,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": self.total_cost,
            "fx_rate_ppm": self.fx_rate_ppm,
        }


class PurchaseOrderBook:
    """Per-system store of submitted purchase orders."""

    def __init__(self) -> None:
        self._orders: dict[str, PurchaseOrder] = {}

    def ensure_absent(self, po_id: str) -> None:
        """Reject a ``po_id`` that is already present in the book."""
        if po_id in self._orders:
            raise duplicate("Purchase order", po_id)

    def add(self, order: PurchaseOrder) -> PurchaseOrder:
        self.ensure_absent(order.po_id)
        return self.save(order)

    def save(self, order: PurchaseOrder) -> PurchaseOrder:
        """Store ``order`` under its id, replacing any previous version."""
        self._orders[order.po_id] = order
        return order

    def require(self, po_id: str) -> PurchaseOrder:
        """Return the stored order for ``po_id``, rejecting unknown ids."""
        order = self._orders.get(po_id)
        if order is None:
            raise not_found("Purchase order", po_id)
        return order

    def orders(self) -> tuple[PurchaseOrder, ...]:
        """Return every stored order, roots and split children alike."""
        return tuple(self._orders.values())

    def count(self) -> int:
        """Return how many purchase orders (roots and split children) are stored."""
        return len(self._orders)

    def root_of(self, po_id: str) -> PurchaseOrder | None:
        """Return the split root whose ``children`` include ``po_id``, if any."""
        for order in self._orders.values():
            if po_id in order.children:
                return order
        return None

    def reserved_at(self, dc_id: str, sku_id: str) -> tuple[PurchaseOrder, ...]:
        """Return the active ``RESERVED`` orders holding ``sku_id`` at ``dc_id``.

        Orders come back newest-creation-first, the order in which reservations
        are shortened when a location loses more stock than it has available.
        """
        return tuple(
            order
            for order in reversed(tuple(self._orders.values()))
            if order.status == STATUS_RESERVED
            and order.dc_id == dc_id
            and any(line.sku_id == sku_id for line in order.lines)
        )


def derive_root_status(children: tuple[PurchaseOrder, ...]) -> str:
    """Derive a split root's status from the statuses of its children.

    A root whose children all expired is ``EXPIRED``, one whose children are all
    cancelled is ``CANCELLED``; any other mix leaves it ``PARTIALLY_CANCELLED``.
    """
    statuses = {child.status for child in children}
    if statuses == {STATUS_EXPIRED}:
        return STATUS_EXPIRED
    if statuses == {STATUS_CANCELLED}:
        return STATUS_CANCELLED
    return STATUS_PARTIALLY_CANCELLED


def refresh_root_status(book: PurchaseOrderBook, po_id: str) -> None:
    """Re-derive the status of the split root tracking ``po_id``, if there is one.

    Only a root still in ``ROOT_STATUSES`` tracks its children; a root already
    closed (``CANCELLED``/``EXPIRED``) keeps its status.
    """
    root = book.root_of(po_id)
    if root is None or root.status not in ROOT_STATUSES:
        return
    children = tuple(book.require(child_id) for child_id in root.children)
    book.save(replace(root, status=derive_root_status(children)))


def reservation_movement_id(po_id: str, sku_id: str) -> str:
    """Return the deterministic ledger movement id for one PO line."""
    return f"PO:{po_id}:{sku_id}"


def require_shipment_match(order: PurchaseOrder, shipment_id: str) -> None:
    """Reject a ``shipment_id`` that disagrees with the order's bound shipment."""
    if order.shipment_id != shipment_id:
        raise shipment_mismatch(order.po_id, order.shipment_id, shipment_id)
