"""Named storage bins: the zone sub-ledger that lives inside DC availability.

A bin allocation never changes the ``DC:<dc_id>:AVAILABLE`` ledger total — it
only splits that total into ``assigned_each`` (eaches sitting in named bins)
and ``unassigned_each``. Conservation therefore holds by construction:

    unassigned_each = total_available_each - assigned_each

Whenever any operation withdraws from a DC's AVAILABLE bucket, the bin
sub-ledger drains the named bins holding that SKU in ascending ``bin_id`` order
first and lets only the remainder fall on unassigned stock
(:meth:`BinService.on_available_deducted`, registered as a ledger withdrawal
listener). Any inflow into AVAILABLE needs no hook: it lands in unassigned
stock automatically, because unassigned is derived, never stored.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .errors import duplicate, insufficient_stock, invalid_value, not_found
from .ledger import StockLedger, dc_available_bucket, dc_id_from_available_bucket
from .lots import LotBook
from .master_data import MasterData


def bin_label(dc_id: str, bin_id: str) -> str:
    """Return the human-readable identifier of one ``(dc_id, bin_id)`` bin."""
    return f"{dc_id}/{bin_id}"


def unassigned_label(dc_id: str) -> str:
    """Return the pseudo-bucket label reported for unassigned DC availability."""
    return f"{dc_available_bucket(dc_id)}:UNASSIGNED"


@dataclass(frozen=True)
class Bin:
    """One named storage bin of a distribution center."""

    dc_id: str
    bin_id: str
    zone: str
    capacity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "bin_id": self.bin_id,
            "zone": self.zone,
            "capacity_each": self.capacity_each,
        }


@dataclass(frozen=True)
class PutAwayOutcome:
    """Result of putting unassigned DC stock away into a named bin."""

    dc_id: str
    bin_id: str
    sku_id: str
    quantity_each: int
    bin_total_each: int
    unassigned_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "bin_id": self.bin_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "bin_total_each": self.bin_total_each,
            "unassigned_each": self.unassigned_each,
        }


@dataclass(frozen=True)
class BinBalance:
    """One bin's holding of one SKU plus the capacity left in the whole bin."""

    dc_id: str
    bin_id: str
    sku_id: str
    quantity_each: int
    capacity_each: int
    available_capacity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "bin_id": self.bin_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "capacity_each": self.capacity_each,
            "available_capacity_each": self.available_capacity_each,
        }


@dataclass(frozen=True)
class BinStock:
    """The eaches of one SKU held by a single non-empty bin."""

    bin_id: str
    zone: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "bin_id": self.bin_id,
            "zone": self.zone,
            "quantity_each": self.quantity_each,
        }


@dataclass(frozen=True)
class DcBinsSummary:
    """The assigned/unassigned split of a DC/SKU location plus its bins."""

    dc_id: str
    sku_id: str
    total_available_each: int
    assigned_each: int
    unassigned_each: int
    bins: tuple[BinStock, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "total_available_each": self.total_available_each,
            "assigned_each": self.assigned_each,
            "unassigned_each": self.unassigned_each,
            "bins": [stock.to_dict() for stock in self.bins],
        }


class BinBook:
    """Per-system registry of named bins, keyed by ``(dc_id, bin_id)``.

    The book is also the single authority for bin ordering: every traversal of a
    DC's bins is ascending by ``bin_id`` so bin allocation stays deterministic.
    """

    def __init__(self) -> None:
        self._bins: dict[tuple[str, str], Bin] = {}

    def add(self, record: Bin) -> Bin:
        """Store ``record``, rejecting a duplicate ``(dc_id, bin_id)`` pair."""
        key = (record.dc_id, record.bin_id)
        if key in self._bins:
            raise duplicate("Bin", bin_label(record.dc_id, record.bin_id))
        self._bins[key] = record
        return record

    def require(self, dc_id: str, bin_id: str) -> Bin:
        """Return the stored bin, rejecting unknown ``(dc_id, bin_id)`` pairs."""
        record = self._bins.get((dc_id, bin_id))
        if record is None:
            raise not_found("Bin", bin_label(dc_id, bin_id))
        return record

    def ordered_for_dc(self, dc_id: str) -> tuple[Bin, ...]:
        """Return every bin of ``dc_id`` in ascending ``bin_id`` order."""
        return tuple(
            sorted(
                (record for (owner, _), record in self._bins.items() if owner == dc_id),
                key=lambda record: record.bin_id,
            )
        )


class BinLedger:
    """Per-system holdings of eaches inside named bins."""

    def __init__(self) -> None:
        self._by_bin: dict[tuple[str, str], dict[str, int]] = {}
        self._assigned: dict[tuple[str, str], int] = {}

    def quantity(self, dc_id: str, bin_id: str, sku_id: str) -> int:
        """Return the eaches of ``sku_id`` held by ``(dc_id, bin_id)``."""
        return self._by_bin.get((dc_id, bin_id), {}).get(sku_id, 0)

    def bin_total(self, dc_id: str, bin_id: str) -> int:
        """Return the eaches held by ``(dc_id, bin_id)`` across every SKU."""
        return sum(self._by_bin.get((dc_id, bin_id), {}).values())

    def assigned(self, dc_id: str, sku_id: str) -> int:
        """Return the eaches of ``sku_id`` assigned to any bin of ``dc_id``."""
        return self._assigned.get((dc_id, sku_id), 0)

    def store(self, dc_id: str, bin_id: str, sku_id: str, quantity_each: int) -> None:
        """Add ``quantity_each`` of ``sku_id`` into ``(dc_id, bin_id)``."""
        holdings = self._by_bin.setdefault((dc_id, bin_id), {})
        holdings[sku_id] = holdings.get(sku_id, 0) + quantity_each
        key = (dc_id, sku_id)
        self._assigned[key] = self._assigned.get(key, 0) + quantity_each

    def drain(
        self,
        dc_id: str,
        sku_id: str,
        ordered_bin_ids: Iterable[str],
        quantity_each: int,
    ) -> None:
        """Take ``quantity_each`` of ``sku_id`` out of bins in ``ordered_bin_ids``.

        Only what the bins actually hold is removed; the remainder is left to the
        unassigned pool, which the ledger already debited.
        """
        remaining = quantity_each
        for bin_id in ordered_bin_ids:
            if remaining <= 0:
                return
            held = self.quantity(dc_id, bin_id, sku_id)
            taken = min(held, remaining)
            if not taken:
                continue
            left = held - taken
            if left:
                self._by_bin[(dc_id, bin_id)][sku_id] = left
            else:
                del self._by_bin[(dc_id, bin_id)][sku_id]
            self._release_assigned(dc_id, sku_id, taken)
            remaining -= taken

    def _release_assigned(self, dc_id: str, sku_id: str, quantity_each: int) -> None:
        """Reduce the assigned total of ``(dc_id, sku_id)`` by ``quantity_each``."""
        key = (dc_id, sku_id)
        left = self._assigned.get(key, 0) - quantity_each
        if left > 0:
            self._assigned[key] = left
        else:
            self._assigned.pop(key, None)


class BinService:
    """Registers bins, puts stock away and answers bin/conservation queries."""

    def __init__(
        self,
        registry: MasterData,
        ledger: StockLedger,
        book: BinBook,
        quantities: BinLedger,
        lots: LotBook,
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._book = book
        self._quantities = quantities
        self._lots = lots

    def register_bin(
        self, *, dc_id: str, bin_id: str, zone: str, capacity_each: int
    ) -> Bin:
        """Register a named bin of a registered DC."""
        self._registry.require_dc(dc_id)
        return self._book.add(
            Bin(dc_id=dc_id, bin_id=bin_id, zone=zone, capacity_each=capacity_each)
        )

    def put_away(
        self,
        *,
        dc_id: str,
        bin_id: str,
        sku_id: str,
        quantity_each: int,
        lot_id: str | None,
    ) -> PutAwayOutcome:
        """Move unassigned DC availability of ``sku_id`` into ``bin_id``."""
        self._registry.require_dc(dc_id)
        record = self._book.require(dc_id, bin_id)
        self._registry.require_sku(sku_id)
        if lot_id is not None:
            self._require_lot_at(lot_id, dc_id, sku_id)
        held = self._quantities.bin_total(dc_id, bin_id)
        if held + quantity_each > record.capacity_each:
            raise invalid_value(
                "quantity_each",
                f"exceeds the {record.capacity_each - held} each still free in "
                f"bin '{bin_label(dc_id, bin_id)}'.",
            )
        unassigned = self._unassigned(dc_id, sku_id)
        if quantity_each > unassigned:
            raise insufficient_stock(
                unassigned_label(dc_id), sku_id, unassigned, quantity_each
            )
        self._quantities.store(dc_id, bin_id, sku_id, quantity_each)
        return PutAwayOutcome(
            dc_id=dc_id,
            bin_id=bin_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            bin_total_each=self._quantities.bin_total(dc_id, bin_id),
            unassigned_each=self._unassigned(dc_id, sku_id),
        )

    def bin_balance(self, *, dc_id: str, bin_id: str, sku_id: str) -> BinBalance:
        """Return one bin's holding of ``sku_id`` and its remaining capacity."""
        self._registry.require_dc(dc_id)
        record = self._book.require(dc_id, bin_id)
        self._registry.require_sku(sku_id)
        return BinBalance(
            dc_id=dc_id,
            bin_id=bin_id,
            sku_id=sku_id,
            quantity_each=self._quantities.quantity(dc_id, bin_id, sku_id),
            capacity_each=record.capacity_each,
            available_capacity_each=record.capacity_each
            - self._quantities.bin_total(dc_id, bin_id),
        )

    def dc_summary(self, *, dc_id: str, sku_id: str) -> DcBinsSummary:
        """Return the assigned/unassigned split and non-empty bins of a location."""
        self._registry.require_dc(dc_id)
        self._registry.require_sku(sku_id)
        total_available = self._ledger.balance(dc_available_bucket(dc_id), sku_id)
        assigned = self._quantities.assigned(dc_id, sku_id)
        return DcBinsSummary(
            dc_id=dc_id,
            sku_id=sku_id,
            total_available_each=total_available,
            assigned_each=assigned,
            unassigned_each=total_available - assigned,
            bins=self._non_empty_bins(dc_id, sku_id),
        )

    def on_available_deducted(
        self, bucket: str, sku_id: str, quantity_each: int
    ) -> None:
        """Drain bins first after a withdrawal from a DC's AVAILABLE bucket.

        Registered as a ledger withdrawal listener, so *every* operation that
        debits ``DC:<dc_id>:AVAILABLE`` keeps the bin sub-ledger consistent.
        """
        dc_id = dc_id_from_available_bucket(bucket)
        if dc_id is None or quantity_each <= 0:
            return
        self._quantities.drain(
            dc_id,
            sku_id,
            (record.bin_id for record in self._book.ordered_for_dc(dc_id)),
            quantity_each,
        )

    def _non_empty_bins(self, dc_id: str, sku_id: str) -> tuple[BinStock, ...]:
        """Return the DC's bins holding more than zero of ``sku_id``, ascending."""
        stocks = (
            BinStock(
                bin_id=record.bin_id,
                zone=record.zone,
                quantity_each=self._quantities.quantity(dc_id, record.bin_id, sku_id),
            )
            for record in self._book.ordered_for_dc(dc_id)
        )
        return tuple(stock for stock in stocks if stock.quantity_each > 0)

    def _unassigned(self, dc_id: str, sku_id: str) -> int:
        """Return the DC's unassigned availability for ``sku_id``."""
        total = self._ledger.balance(dc_available_bucket(dc_id), sku_id)
        return total - self._quantities.assigned(dc_id, sku_id)

    def _require_lot_at(self, lot_id: str, dc_id: str, sku_id: str) -> None:
        """Reject a lot that is unknown or belongs to another DC/SKU location."""
        lot = self._lots.require(lot_id)
        if lot.dc_id != dc_id or lot.sku_id != sku_id:
            raise not_found("Lot", lot_id)
