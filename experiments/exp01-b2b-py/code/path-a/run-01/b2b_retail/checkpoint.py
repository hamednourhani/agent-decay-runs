"""Full-state checkpoints: isolated deep snapshots that can be restored verbatim.

The live system is a graph of small per-system books/services created inside
``create_system()``. A checkpoint captures the *data* state of every one of those
objects: plain containers and immutable records are copied, while the collaborator
objects themselves are kept by identity (so references between them stay wired
after a restore). Restoring replays that capture in reverse — each object's
``__dict__`` is replaced by a fresh deep copy of its saved data — so no state can
leak across a restore and a saved checkpoint stays reusable forever.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from typing import Any, Iterable

from .errors import duplicate, not_found
from .ledger import StockLedger
from .outbox import Outbox
from .validation import require_nonempty_str

#: Root package of the classes that own mutable system state.
_PACKAGE_ROOT = "b2b_retail"

#: Immutable scalars, shared safely between a snapshot and the live state.
_SCALARS = (str, bytes, int, float, bool, type(None))


def _is_frozen_record(value: Any) -> bool:
    """Return whether ``value`` is an instance of an immutable record class."""
    if isinstance(value, type) or not is_dataclass(value):
        return False
    params = getattr(type(value), "__dataclass_params__", None)
    return bool(params is not None and params.frozen)


def _is_state_holder(value: Any) -> bool:
    """Return whether ``value`` is a package object that owns mutable state."""
    if isinstance(value, type) or _is_frozen_record(value):
        return False
    if not hasattr(value, "__dict__"):
        return False
    return type(value).__module__.split(".", 1)[0] == _PACKAGE_ROOT


def _referenced_objects(value: Any) -> Iterable[Any]:
    """Yield the objects ``value`` references, for state-holder discovery."""
    if isinstance(value, dict):
        for entry_key, entry_value in value.items():
            yield entry_key
            yield entry_value
    elif isinstance(value, (list, tuple, set, frozenset)):
        yield from value
    elif not isinstance(value, type) and is_dataclass(value):
        for field in fields(value):
            yield getattr(value, field.name)


def collect_state_holders(roots: Iterable[Any]) -> tuple[Any, ...]:
    """Return every package object owning mutable state, reachable from ``roots``.

    The result is a stable, ordered tuple computed once at assembly time; it is
    the complete list of objects a checkpoint has to capture.
    """
    holders: list[Any] = []
    seen: set[int] = set()
    pending = list(roots)
    while pending:
        candidate = pending.pop()
        if id(candidate) in seen:
            continue
        seen.add(id(candidate))
        if _is_state_holder(candidate):
            holders.append(candidate)
            pending.extend(vars(candidate).values())
            continue
        pending.extend(_referenced_objects(candidate))
    return tuple(holders)


def _copy_state(value: Any, holder_ids: frozenset[int], memo: dict[int, Any]) -> Any:
    """Return an isolated copy of ``value``, keeping collaborators by reference.

    Containers and immutable records are copied recursively (``memo`` preserves
    the sharing between them within one pass); live collaborators — the state
    holders themselves, bound callbacks, functions and classes — are returned
    unchanged so the wiring between system objects survives a restore.
    """
    if isinstance(value, _SCALARS):
        return value
    key = id(value)
    if key in memo:
        return memo[key]
    if key in holder_ids:
        return value
    if isinstance(value, dict):
        copied_dict: dict[Any, Any] = {}
        memo[key] = copied_dict
        for entry_key, entry_value in value.items():
            copied_dict[_copy_state(entry_key, holder_ids, memo)] = _copy_state(
                entry_value, holder_ids, memo
            )
        return copied_dict
    if isinstance(value, list):
        copied_list: list[Any] = []
        memo[key] = copied_list
        copied_list.extend(
            _copy_state(item, holder_ids, memo) for item in value
        )
        return copied_list
    if isinstance(value, tuple):
        copied_tuple = tuple(_copy_state(item, holder_ids, memo) for item in value)
        memo[key] = copied_tuple
        return copied_tuple
    if isinstance(value, (set, frozenset)):
        copied_items = (_copy_state(item, holder_ids, memo) for item in value)
        copied_set = frozenset(copied_items) if isinstance(value, frozenset) else set(copied_items)
        memo[key] = copied_set
        return copied_set
    if _is_frozen_record(value):
        clone = object.__new__(type(value))
        memo[key] = clone
        for field in fields(value):
            object.__setattr__(
                clone,
                field.name,
                _copy_state(getattr(value, field.name), holder_ids, memo),
            )
        return clone
    return value


@dataclass(frozen=True)
class _Snapshot:
    """One saved checkpoint: the captured data of every state holder, in order."""

    checkpoint_id: str
    state: tuple[dict[str, Any], ...]


class CheckpointStore:
    """Per-system registry of saved checkpoints.

    The saved snapshots are never handed out and never mutated, so one checkpoint
    can be restored any number of times and always replay the same state.
    """

    def __init__(self, roots: Iterable[Any]) -> None:
        self._holders = collect_state_holders(roots)
        self._holder_ids = frozenset(id(holder) for holder in self._holders)
        self._snapshots: dict[str, _Snapshot] = {}

    def save(self, checkpoint_id: str) -> _Snapshot:
        """Capture the live state as a new checkpoint, rejecting a duplicate id."""
        if checkpoint_id in self._snapshots:
            raise duplicate("Checkpoint", checkpoint_id)
        memo: dict[int, Any] = {}
        snapshot = _Snapshot(
            checkpoint_id=checkpoint_id,
            state=tuple(
                self._copy_fields(vars(holder), memo) for holder in self._holders
            ),
        )
        self._snapshots[checkpoint_id] = snapshot
        return snapshot

    def require(self, checkpoint_id: str) -> _Snapshot:
        """Return the saved checkpoint, rejecting an unknown id with ``NOT_FOUND``."""
        snapshot = self._snapshots.get(checkpoint_id)
        if snapshot is None:
            raise not_found("Checkpoint", checkpoint_id)
        return snapshot

    def restore(self, snapshot: _Snapshot) -> None:
        """Replace every holder's data with a fresh copy of ``snapshot``'s state."""
        memo: dict[int, Any] = {}
        for holder, saved in zip(self._holders, snapshot.state):
            fresh = self._copy_fields(saved, memo)
            live = vars(holder)
            live.clear()
            live.update(fresh)

    def _copy_fields(
        self, source: dict[str, Any], memo: dict[int, Any]
    ) -> dict[str, Any]:
        """Copy one object's captured attributes within the pass-wide ``memo``."""
        return {
            name: _copy_state(value, self._holder_ids, memo)
            for name, value in source.items()
        }


class CheckpointService:
    """Creates checkpoints of the live system and restores the live system from them."""

    def __init__(
        self, store: CheckpointStore, ledger: StockLedger, outbox: Outbox
    ) -> None:
        self._store = store
        self._ledger = ledger
        self._outbox = outbox

    def create(self, raw_id: Any) -> dict[str, Any]:
        """Snapshot the whole system under ``raw_id`` and summarise what was saved."""
        checkpoint_id = require_nonempty_str(raw_id, "checkpoint_id")
        self._store.save(checkpoint_id)
        return self._summary(checkpoint_id)

    def restore(self, raw_id: Any) -> dict[str, Any]:
        """Replace the live state with a fresh copy of the named checkpoint."""
        checkpoint_id = require_nonempty_str(raw_id, "checkpoint_id")
        self._store.restore(self._store.require(checkpoint_id))
        return self._summary(checkpoint_id)

    def _summary(self, checkpoint_id: str) -> dict[str, Any]:
        """Return the checkpoint response: its id plus the ledger/outbox watermarks."""
        return {
            "checkpoint_id": checkpoint_id,
            "movement_count": self._ledger.movement_count(),
            "outbox_last_seq": self._outbox.last_seq(),
        }
