"""Append-only double-entry stock ledger with derived per-bucket balances."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable, Iterator, Sequence

from .clock import BusinessClock
from .errors import duplicate, insufficient_stock, not_found

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
EXTERNAL_ADJUSTMENT = "EXTERNAL_ADJUSTMENT"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"

#: Prefix of the per-lane buckets holding stock moving between two regions.
IN_TRANSIT_REGION_PREFIX = "IN_TRANSIT_REGION"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"

#: Buckets that represent an unbounded supply and may therefore go negative.
UNBOUNDED_BUCKETS: frozenset[str] = frozenset({EXTERNAL_VENDOR, EXTERNAL_ADJUSTMENT})

BalanceKey = tuple[str, str]

#: Signature of a callback notified after a withdrawal from a bucket.
WithdrawalListener = Callable[[str, str, int], None]

_DC_PREFIX = "DC:"
_AVAILABLE_SUFFIX = ":AVAILABLE"


def _dc_bucket(dc_id: str, suffix: str) -> str:
    """Return the ``DC:<dc_id>:<suffix>`` bucket name."""
    return f"DC:{dc_id}:{suffix}"


def dc_available_bucket(dc_id: str) -> str:
    """Return the available-stock bucket name for ``dc_id``."""
    return _dc_bucket(dc_id, "AVAILABLE")


def dc_id_from_available_bucket(bucket: str) -> str | None:
    """Return the DC id of a ``DC:<dc_id>:AVAILABLE`` bucket, else ``None``.

    The inverse of :func:`dc_available_bucket`, used by sub-ledgers that hang off
    DC availability and must react to every withdrawal from it.
    """
    if not bucket.startswith(_DC_PREFIX) or not bucket.endswith(_AVAILABLE_SUFFIX):
        return None
    return bucket[len(_DC_PREFIX) : -len(_AVAILABLE_SUFFIX)] or None


def dc_reserved_bucket(dc_id: str) -> str:
    """Return the reserved-stock bucket name for ``dc_id``."""
    return _dc_bucket(dc_id, "RESERVED")


def dc_quarantine_bucket(dc_id: str) -> str:
    """Return the quarantine bucket holding returned stock at ``dc_id``."""
    return _dc_bucket(dc_id, "QUARANTINE")


def dc_inbound_dock_bucket(dc_id: str) -> str:
    """Return the inbound-dock bucket holding cross-dock stock at ``dc_id``."""
    return _dc_bucket(dc_id, "INBOUND_DOCK")


def dc_outbound_staging_bucket(dc_id: str) -> str:
    """Return the outbound-staging bucket holding staged cross-dock stock at ``dc_id``."""
    return _dc_bucket(dc_id, "OUTBOUND_STAGING")


def store_on_hand_bucket(store_id: str) -> str:
    """Return the on-hand-stock bucket name for ``store_id``."""
    return f"STORE:{store_id}:ON_HAND"


def region_transit_bucket(from_dc_id: str, to_dc_id: str) -> str:
    """Return the transit bucket carrying stock between two regions.

    The lane is named after the two DCs it connects, so an inter-region transfer
    is the only writer and reader of its bucket.
    """
    return f"{IN_TRANSIT_REGION_PREFIX}:{from_dc_id}:{to_dc_id}"


def vendor_credit_bucket(supplier_id: str) -> str:
    """Return the vendor-credit bucket name for ``supplier_id``."""
    return f"VENDOR_CREDIT:{supplier_id}"


@dataclass(frozen=True)
class CauseRef:
    """The operation and primary entity identifier that caused a movement."""

    op: str
    id: str

    def to_dict(self) -> dict[str, str]:
        return {"op": self.op, "id": self.id}


@dataclass(frozen=True)
class RequestAttribution:
    """The operation (and optional explicit business date) of the running request."""

    op: str
    occurred_at: str | None = None


@dataclass(frozen=True)
class Movement:
    """One immutable ledger entry transferring stock between two buckets.

    ``cause_id`` is the primary entity the appending service acts on (a PO id, a
    GRN id, a movement id, ...). The ledger stamps ``cause_op`` and ``occurred_at``
    from the request attribution active when the movement is recorded, so the
    audit metadata is set in exactly one place.
    """

    movement_id: str
    from_bucket: str
    to_bucket: str
    sku_id: str
    quantity_each: int
    cause_id: str = ""
    cause_op: str = ""
    occurred_at: str | None = None

    @property
    def cause_ref(self) -> CauseRef:
        """Return the operation/entity pair that caused this movement."""
        return CauseRef(op=self.cause_op, id=self.cause_id)

    def attributed(self, op: str, occurred_at: str | None) -> Movement:
        """Return a copy of this movement stamped with ``op`` and ``occurred_at``."""
        return replace(self, cause_op=op, occurred_at=occurred_at)

    def to_dict(self) -> dict[str, Any]:
        """Return the public ledger schema (five keys, no audit metadata)."""
        return {
            "movement_id": self.movement_id,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
        }

    def meta_dict(self) -> dict[str, Any]:
        """Return the public ledger schema plus business time and cause reference."""
        return {
            **self.to_dict(),
            "occurred_at": self.occurred_at,
            "cause_ref": self.cause_ref.to_dict(),
        }

    def chain_dict(self) -> dict[str, Any]:
        """Return the lineage view of this movement (its causing op, not its date)."""
        return {
            "movement_id": self.movement_id,
            "op": self.cause_op,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "quantity_each": self.quantity_each,
            "occurred_at": self.occurred_at,
        }


def _bucket_delta(movement: Movement, bucket: str) -> int:
    """Return how ``movement`` changes the balance of ``bucket``."""
    delta = 0
    if movement.from_bucket == bucket:
        delta -= movement.quantity_each
    if movement.to_bucket == bucket:
        delta += movement.quantity_each
    return delta


class StockLedger:
    """Append-only movement log; bucket balances are derived state."""

    def __init__(self, clock: BusinessClock) -> None:
        self._clock = clock
        self._movements: list[Movement] = []
        self._by_id: dict[str, Movement] = {}
        self._by_location: dict[BalanceKey, list[Movement]] = {}
        self._balances: dict[BalanceKey, int] = {}
        self._attribution = RequestAttribution(op="")
        self._withdrawal_listeners: list[WithdrawalListener] = []

    def add_withdrawal_listener(self, listener: WithdrawalListener) -> None:
        """Register a callback notified after every withdrawal from a bucket.

        Sub-ledgers that allocate inside a bucket (named bins inside DC
        availability) subscribe here so that *every* debit of that bucket keeps
        them consistent, whatever operation caused it.
        """
        self._withdrawal_listeners.append(listener)

    @contextmanager
    def attribution(self, op: str, occurred_at: str | None = None) -> Iterator[None]:
        """Stamp every movement appended inside the scope with ``op``/``occurred_at``.

        The facade opens exactly one scope per request, so the audit metadata of a
        movement is derived from the request that caused it.
        """
        previous = self._attribution
        self._attribution = RequestAttribution(op=op, occurred_at=occurred_at)
        try:
            yield
        finally:
            self._attribution = previous

    def balance(self, bucket: str, sku_id: str) -> int:
        """Return the balance of ``(bucket, sku_id)``, or ``0`` when untouched."""
        return self._balances.get((bucket, sku_id), 0)

    def nonzero_balances(self) -> tuple[tuple[str, str, int], ...]:
        """Return ``(bucket, sku_id, quantity_each)`` for every non-zero balance.

        The materialized projection is the only complete view of which locations
        currently hold stock, so read models that must enumerate *all* balances
        (rather than probe one location) ask the ledger here.
        """
        return tuple(
            (bucket, sku_id, quantity)
            for (bucket, sku_id), quantity in self._balances.items()
            if quantity != 0
        )

    def movement_count(self) -> int:
        """Return how many movements have been appended to the log."""
        return len(self._movements)

    def has_movement(self, movement_id: str) -> bool:
        return movement_id in self._by_id

    def unique_movement_id(self, base: str) -> str:
        """Return ``base``, or the first unused ``<base>:<n>`` suffix (``n >= 2``).

        A transition that may touch the same entity more than once (a re-picked
        order, a repeated release) takes a numeric suffix instead of reusing an id.
        """
        if not self.has_movement(base):
            return base
        index = 2
        while self.has_movement(f"{base}:{index}"):
            index += 1
        return f"{base}:{index}"

    def require_movement(self, movement_id: str) -> Movement:
        """Return the recorded movement ``movement_id``, or raise ``NOT_FOUND``."""
        movement = self._by_id.get(movement_id)
        if movement is None:
            raise not_found("Movement", movement_id)
        return movement

    def replayed_balance(self, bucket: str, sku_id: str) -> int:
        """Recompute ``(bucket, sku_id)`` from its own movements alone."""
        return sum(
            _bucket_delta(movement, bucket)
            for movement in self._movements_at(bucket, sku_id)
        )

    def balance_as_of(self, bucket: str, sku_id: str, as_of_date: str) -> int:
        """Replay ``(bucket, sku_id)`` over movements dated on or before a date.

        Business time: movements recorded later but dated earlier are included in
        the earlier balance, while undated movements (``occurred_at is None``) are
        excluded from every point-in-time query. Only the movements that touch the
        queried location are replayed, so the cost does not grow with the whole log.
        """
        total = 0
        for movement in self._movements_at(bucket, sku_id):
            if movement.occurred_at is None or movement.occurred_at > as_of_date:
                continue
            total += _bucket_delta(movement, bucket)
        return total

    def cause_chain(self, movement_id: str) -> tuple[str, tuple[Movement, ...]]:
        """Return ``movement_id``'s cause entity id and its lineage in append order.

        The chain holds every movement sharing that cause entity id up to and
        including ``movement_id``.
        """
        target = self.require_movement(movement_id)
        chain: list[Movement] = []
        for movement in self._movements:
            if movement.cause_id == target.cause_id:
                chain.append(movement)
            if movement is target:
                break
        return target.cause_id, tuple(chain)

    def movement_meta(self, movement_id: str) -> dict[str, Any]:
        """Return the movement's public fields plus its audit metadata."""
        return self.require_movement(movement_id).meta_dict()

    def inject_drift(self, bucket: str, sku_id: str, delta_each: int) -> int:
        """Shift the materialized balance only; the movement log stays untouched.

        A negative drift is a withdrawal from the bucket, so sub-ledger listeners
        see it exactly like a recorded withdrawal.
        """
        self._apply(bucket, sku_id, delta_each)
        if delta_each < 0:
            self._notify_withdrawal(bucket, sku_id, -delta_each)
        return self.balance(bucket, sku_id)

    def rebuild_balance(self, bucket: str, sku_id: str) -> int:
        """Reset a materialized balance to its ledger replay and return it."""
        replayed = self.replayed_balance(bucket, sku_id)
        self._balances[(bucket, sku_id)] = replayed
        return replayed

    def ensure_recordable(self, movements: Iterable[Movement]) -> None:
        """Reject a whole batch up-front when recording it would fail.

        Checks duplicate movement ids and running bounded-bucket balances without
        appending anything, so callers can commit several legs atomically.
        """
        pending_ids: set[str] = set()
        pending_deltas: dict[BalanceKey, int] = {}
        for movement in movements:
            if movement.movement_id in pending_ids or self.has_movement(
                movement.movement_id
            ):
                raise duplicate("Movement", movement.movement_id)
            pending_ids.add(movement.movement_id)
            if movement.from_bucket not in UNBOUNDED_BUCKETS:
                source = (movement.from_bucket, movement.sku_id)
                available = (
                    self.balance(movement.from_bucket, movement.sku_id)
                    + pending_deltas.get(source, 0)
                )
                if available < movement.quantity_each:
                    raise insufficient_stock(
                        movement.from_bucket,
                        movement.sku_id,
                        available,
                        movement.quantity_each,
                    )
            for bucket, delta in (
                (movement.from_bucket, -movement.quantity_each),
                (movement.to_bucket, movement.quantity_each),
            ):
                key = (bucket, movement.sku_id)
                pending_deltas[key] = pending_deltas.get(key, 0) + delta

    def record_batch(self, movements: Iterable[Movement]) -> tuple[Movement, ...]:
        """Validate a whole batch up-front, then append every movement."""
        batch = tuple(movements)
        self.ensure_recordable(batch)
        return tuple(self.record(movement) for movement in batch)

    def record(self, movement: Movement) -> Movement:
        """Validate, stamp with the active attribution and append ``movement``."""
        if self.has_movement(movement.movement_id):
            raise duplicate("Movement", movement.movement_id)
        self._ensure_sufficient(movement)
        stamped = movement.attributed(self._attribution.op, self._occurred_at())
        self._movements.append(stamped)
        self._by_id[stamped.movement_id] = stamped
        self._index(stamped)
        self._apply(stamped.from_bucket, stamped.sku_id, -stamped.quantity_each)
        self._apply(stamped.to_bucket, stamped.sku_id, stamped.quantity_each)
        self._notify_withdrawal(
            stamped.from_bucket, stamped.sku_id, stamped.quantity_each
        )
        return stamped

    def record_leg(
        self,
        *,
        movement_id: str,
        from_bucket: str,
        to_bucket: str,
        sku_id: str,
        quantity_each: int,
        cause_id: str,
    ) -> Movement:
        """Build one movement for ``cause_id`` and append it."""
        return self.record(
            Movement(
                movement_id=movement_id,
                from_bucket=from_bucket,
                to_bucket=to_bucket,
                sku_id=sku_id,
                quantity_each=quantity_each,
                cause_id=cause_id,
            )
        )

    def movements(self) -> list[dict[str, Any]]:
        """Return fresh dict copies of every movement in append order."""
        return [movement.to_dict() for movement in self._movements]

    def movements_from(self, after_seq: int, limit: int) -> tuple[Movement, ...]:
        """Return up to ``limit`` movements whose 1-based ``seq`` exceeds ``after_seq``.

        A movement's ``seq`` is its 1-based position in the append-only log, so a
        page is a plain slice of the log and never copies the whole ledger.
        """
        start = max(after_seq, 0)
        return tuple(self._movements[start : start + limit])

    def records(self) -> tuple[Movement, ...]:
        """Return every recorded movement in append order as immutable records.

        The records carry the audit metadata (``cause_op``/``occurred_at``) that
        the public five-key ``movements()`` view omits, so query read models can
        filter on it without reaching into the log itself.
        """
        return tuple(self._movements)

    def _occurred_at(self) -> str | None:
        """Return the request's explicit business date, else the current clock date."""
        if self._attribution.occurred_at is not None:
            return self._attribution.occurred_at
        return self._clock.now()

    def _ensure_sufficient(self, movement: Movement) -> None:
        """Reject a withdrawal that would push a bounded bucket negative."""
        if movement.from_bucket in UNBOUNDED_BUCKETS:
            return
        available = self.balance(movement.from_bucket, movement.sku_id)
        if available < movement.quantity_each:
            raise insufficient_stock(
                movement.from_bucket, movement.sku_id, available, movement.quantity_each
            )

    def _index(self, movement: Movement) -> None:
        """Record ``movement`` under every ``(bucket, sku_id)`` location it touches.

        The index is what keeps replayed and as-of balances proportional to one
        location's movements instead of the whole log.
        """
        for bucket in (movement.from_bucket, movement.to_bucket):
            entries = self._by_location.setdefault((bucket, movement.sku_id), [])
            if not entries or entries[-1] is not movement:
                entries.append(movement)

    def _movements_at(self, bucket: str, sku_id: str) -> Sequence[Movement]:
        """Return the movements touching ``(bucket, sku_id)`` in append order.

        The returned sequence is the ledger's own read-only view of the location;
        callers must only iterate it, never mutate it.
        """
        return self._by_location.get((bucket, sku_id), ())

    def _apply(self, bucket: str, sku_id: str, delta: int) -> None:
        key = (bucket, sku_id)
        self._balances[key] = self._balances.get(key, 0) + delta

    def _notify_withdrawal(
        self, bucket: str, sku_id: str, quantity_each: int
    ) -> None:
        """Tell every registered sub-ledger listener about a bucket withdrawal."""
        for listener in self._withdrawal_listeners:
            listener(bucket, sku_id, quantity_each)
