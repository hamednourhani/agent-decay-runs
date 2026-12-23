"""Paginated read models: purchase-order and ledger-movement queries.

This module owns the single keyset-pagination rule of the package: rows are
ordered by an ascending key tuple, a cursor names the key of the last row already
seen and the next page returns strictly greater keys. Because a cursor carries key
values (never an offset), a page stays stable when rows are inserted between two
fetches.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from .errors import invalid_value
from .ledger import Movement, StockLedger
from .po_records import PurchaseOrder, PurchaseOrderBook
from .validation import require_choice, require_int

#: Sort fields accepted by ``query_pos`` (both ascending, tie-broken by ``po_id``).
PO_SORT_FIELDS: tuple[str, ...] = ("po_id", "total_cost")
DEFAULT_PO_SORT = "po_id"

#: Page size used by every paged query when the request omits ``limit``.
DEFAULT_PAGE_LIMIT = 50

_SIGNED_INT = re.compile(r"-?[0-9]+")
_DIGITS = re.compile(r"[0-9]+")


def parse_limit(value: Any) -> int:
    """Return the page size: a strict positive int, defaulting to 50."""
    if value is None:
        return DEFAULT_PAGE_LIMIT
    return require_int(value, "limit", minimum=1)


def parse_sort_by(value: Any) -> str:
    """Return the PO sort field, defaulting to ``po_id``."""
    if value is None:
        return DEFAULT_PO_SORT
    return require_choice(value, "sort_by", PO_SORT_FIELDS)


def _strict_int(text: str) -> int:
    """Parse ``text`` as a strict base-10 integer, rejecting anything else."""
    if _SIGNED_INT.fullmatch(text) is None:
        raise invalid_value("cursor", "is malformed.")
    return int(text)


def parse_seq_cursor(cursor: str) -> int:
    """Parse a movement cursor (the string of a 1-based ``seq``).

    ``"0"`` means "from the beginning"; anything non-numeric (including a
    negative number) is a ``VALIDATION`` error.
    """
    if _DIGITS.fullmatch(cursor) is None:
        raise invalid_value("cursor", "must be the string of a 1-based seq.")
    return int(cursor)


def _parse_cost_cursor(cursor: str) -> tuple[int, str]:
    """Parse a ``"<total_cost>:<po_id>"`` cursor into its key tuple."""
    cost_text, separator, po_id = cursor.partition(":")
    if not separator or not po_id:
        raise invalid_value("cursor", "must be '<total_cost>:<po_id>'.")
    return (_strict_int(cost_text), po_id)


@dataclass(frozen=True)
class Page:
    """One keyset page of rows plus the cursor that resumes after it."""

    items: tuple[Any, ...]
    next_cursor: str | None


def keyset_page(
    rows: Sequence[Any],
    *,
    limit: int,
    key_of: Callable[[Any], tuple[Any, ...]],
    after: tuple[Any, ...] | None,
    render_cursor: Callable[[Any], str],
) -> Page:
    """Slice ``rows`` (already sorted ascending by ``key_of``) to one page.

    ``after`` is the decoded key of the previous page's last row: only strictly
    greater keys are returned. ``next_cursor`` is the cursor of the last returned
    row when more rows follow, otherwise ``None``.
    """
    remaining = [row for row in rows if after is None or key_of(row) > after]
    page = tuple(remaining[:limit])
    next_cursor = render_cursor(page[-1]) if len(remaining) > limit else None
    return Page(items=page, next_cursor=next_cursor)


@dataclass(frozen=True)
class MovementRow:
    """One ledger movement with its 1-based sequence number."""

    seq: int
    movement: Movement

    def to_dict(self) -> dict[str, Any]:
        """Return the exact public shape of one queried movement."""
        return {
            "seq": self.seq,
            "movement_id": self.movement.movement_id,
            "from_bucket": self.movement.from_bucket,
            "to_bucket": self.movement.to_bucket,
            "sku_id": self.movement.sku_id,
            "quantity_each": self.movement.quantity_each,
            "occurred_at": self.movement.occurred_at,
            "op": self.movement.cause_op,
        }


def _po_key(sort_by: str) -> Callable[[PurchaseOrder], tuple[Any, ...]]:
    """Return the ascending sort key of a PO for ``sort_by``."""
    if sort_by == "total_cost":
        return lambda order: (order.total_cost, order.po_id)
    return lambda order: (order.po_id,)


def _po_cursor(sort_by: str, cursor: str | None) -> tuple[Any, ...] | None:
    """Decode a ``query_pos`` cursor into the key tuple of the last row seen."""
    if cursor is None:
        return None
    if sort_by == "total_cost":
        return _parse_cost_cursor(cursor)
    return (cursor,)


def _po_cursor_text(sort_by: str) -> Callable[[PurchaseOrder], str]:
    """Return the cursor rendering of a PO for ``sort_by``."""
    if sort_by == "total_cost":
        return lambda order: f"{order.total_cost}:{order.po_id}"
    return lambda order: order.po_id


def _matches_order(
    order: PurchaseOrder,
    *,
    store_id: str | None,
    dc_id: str | None,
    status: str | None,
) -> bool:
    """Return whether ``order`` satisfies every supplied PO filter."""
    if store_id is not None and order.store_id != store_id:
        return False
    if dc_id is not None and order.dc_id != dc_id:
        return False
    if status is not None and order.status != status:
        return False
    return True


def _matches_dates(
    movement: Movement, from_date: str | None, to_date: str | None
) -> bool:
    """Return whether the movement's business date falls inside the date window.

    An undated movement (``occurred_at is None``) never matches a date filter.
    """
    if from_date is None and to_date is None:
        return True
    occurred_at = movement.occurred_at
    if occurred_at is None:
        return False
    if from_date is not None and occurred_at < from_date:
        return False
    if to_date is not None and occurred_at > to_date:
        return False
    return True


def _matches_movement(
    movement: Movement,
    *,
    sku_id: str | None,
    bucket: str | None,
    cause_op: str | None,
    from_date: str | None,
    to_date: str | None,
) -> bool:
    """Return whether ``movement`` satisfies every supplied movement filter."""
    if sku_id is not None and movement.sku_id != sku_id:
        return False
    if bucket is not None and bucket not in (movement.from_bucket, movement.to_bucket):
        return False
    if cause_op is not None and movement.cause_op != cause_op:
        return False
    return _matches_dates(movement, from_date, to_date)


class QueryService:
    """Answers the paged reads over purchase orders and the stock ledger."""

    def __init__(self, orders: PurchaseOrderBook, ledger: StockLedger) -> None:
        self._orders = orders
        self._ledger = ledger

    def pos(
        self,
        *,
        store_id: str | None,
        dc_id: str | None,
        status: str | None,
        sort_by: str,
        limit: int,
        cursor: str | None,
    ) -> dict[str, Any]:
        """Return one filtered, sorted, keyset-paged page of purchase orders."""
        matched = sorted(
            (
                order
                for order in self._orders.orders()
                if _matches_order(
                    order, store_id=store_id, dc_id=dc_id, status=status
                )
            ),
            key=_po_key(sort_by),
        )
        page = keyset_page(
            matched,
            limit=limit,
            key_of=_po_key(sort_by),
            after=_po_cursor(sort_by, cursor),
            render_cursor=_po_cursor_text(sort_by),
        )
        return {
            "items": [order.to_dict() for order in page.items],
            "next_cursor": page.next_cursor,
            "total_matched": len(matched),
        }

    def movements(
        self,
        *,
        sku_id: str | None,
        bucket: str | None,
        cause_op: str | None,
        from_date: str | None,
        to_date: str | None,
        limit: int,
        cursor: str | None,
    ) -> dict[str, Any]:
        """Return one filtered page of movements in ascending ledger sequence."""
        matched = [
            MovementRow(seq=seq, movement=movement)
            for seq, movement in enumerate(self._ledger.records(), start=1)
            if _matches_movement(
                movement,
                sku_id=sku_id,
                bucket=bucket,
                cause_op=cause_op,
                from_date=from_date,
                to_date=to_date,
            )
        ]
        page = keyset_page(
            matched,
            limit=limit,
            key_of=lambda row: (row.seq,),
            after=None if cursor is None else (parse_seq_cursor(cursor),),
            render_cursor=lambda row: str(row.seq),
        )
        return {
            "items": [row.to_dict() for row in page.items],
            "next_cursor": page.next_cursor,
            "total_matched": len(matched),
        }

    def ledger_page(self, *, limit: int, cursor: str | None) -> dict[str, Any]:
        """Return one unfiltered page of movements in ascending 1-based seq order.

        ``seq`` is a movement's 1-based position in the append-only log, so the
        page is a plain slice of the requested width: the ledger is never copied
        and the cost of a page depends on ``limit``, not on the log size.
        """
        after_seq = 0 if cursor is None else parse_seq_cursor(cursor)
        total = self._ledger.movement_count()
        rows = self._ledger.movements_from(after_seq, limit)
        last_seq = after_seq + len(rows)
        return {
            "movements": [row.to_dict() for row in rows],
            "next_cursor": str(last_seq) if rows and last_seq < total else None,
            "total_movements": total,
        }
