"""Deterministic seeded batch execution (``submit_batch``).

This module is the single authority for batch semantics: atomic up-front
validation (field order fixed so ``CONFLICT`` outranks later ``VALIDATION``
errors), the 31-bit LCG Fisher-Yates permutation, and sequential execution of the
inner requests through the system's own ``handle`` boundary so every inner
request keeps its own actor checks, atomicity, ledger and outbox effects.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .errors import invalid_type, invalid_value
from .records import RecordBook
from .validation import require_int, require_nonempty_str

#: Operation name of the batch entry point (single source for wiring/guards).
SUBMIT_BATCH = "submit_batch"

#: Response of one request, i.e. the system's own envelope.
Envelope = dict[str, Any]

#: Callable executing one inner request (the facade's ``handle``).
Dispatch = Callable[[dict[str, Any]], Envelope]

#: 31-bit linear congruential generator constants of the permutation.
_LCG_MULTIPLIER = 1103515245
_LCG_INCREMENT = 12345
_LCG_MASK = 0x7FFFFFFF


def seeded_order(count: int, seed: int) -> tuple[int, ...]:
    """Return the deterministic Fisher-Yates permutation of ``range(count)``.

    The 31-bit LCG is seeded with ``seed & 0x7FFFFFFF`` and walked from the last
    index down to ``1``, so the same ``(count, seed)`` pair always yields the same
    execution order.
    """
    order = list(range(count))
    state = seed & _LCG_MASK
    for i in range(len(order) - 1, 0, -1):
        state = (state * _LCG_MULTIPLIER + _LCG_INCREMENT) & _LCG_MASK
        j = state % (i + 1)
        order[i], order[j] = order[j], order[i]
    return tuple(order)


def parse_requests(value: Any) -> tuple[dict[str, Any], ...]:
    """Return the batch's inner requests, rejecting anything but plain dicts.

    A batch may not nest another batch: ``submit_batch`` inside ``requests`` is
    rejected up-front, so execution can never re-enter this service.
    """
    if type(value) is not list:
        raise invalid_type("requests", "a list of request dicts")
    if not value:
        raise invalid_value("requests", "must be a non-empty list.")
    parsed: list[dict[str, Any]] = []
    for position, item in enumerate(value):
        if not isinstance(item, dict):
            raise invalid_type(f"requests[{position}]", "a dict")
        if item.get("op") == SUBMIT_BATCH:
            raise invalid_value(
                f"requests[{position}]", "must not nest 'submit_batch'."
            )
        parsed.append(item)
    return tuple(parsed)


@dataclass(frozen=True)
class BatchEntry:
    """One executed inner request: its original index, verdict and envelope."""

    index: int
    ok: bool
    response: Envelope

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "ok": self.ok, "response": self.response}


@dataclass(frozen=True)
class BatchResult:
    """The immutable outcome of one submitted batch."""

    batch_id: str
    seed: int
    execution_order: tuple[int, ...]
    entries: tuple[BatchEntry, ...]

    @property
    def succeeded(self) -> int:
        """Count of inner responses that succeeded."""
        return sum(1 for entry in self.entries if entry.ok)

    @property
    def failed(self) -> int:
        """Count of inner responses that failed."""
        return sum(1 for entry in self.entries if not entry.ok)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "seed": self.seed,
            "total": len(self.entries),
            "succeeded": self.succeeded,
            "failed": self.failed,
            "execution_order": list(self.execution_order),
            "results": [entry.to_dict() for entry in self.entries],
        }


class BatchService:
    """Validates a batch atomically, then executes it in seeded order."""

    def __init__(self, batches: RecordBook, dispatch: Dispatch) -> None:
        self._batches = batches
        self._dispatch = dispatch

    def submit(self, request: dict[str, Any]) -> BatchResult:
        """Validate ``request`` before running anything, then execute its batch."""
        batch_id = require_nonempty_str(request.get("batch_id"), "batch_id")
        self._batches.ensure_absent(batch_id)
        requests = parse_requests(request.get("requests"))
        seed = require_int(request.get("seed"), "seed")
        order = seeded_order(len(requests), seed)
        entries = self._execute(requests, order)
        result = BatchResult(
            batch_id=batch_id,
            seed=seed,
            execution_order=order,
            entries=entries,
        )
        self._batches.add(batch_id, result)
        return result

    def _execute(
        self, requests: tuple[dict[str, Any], ...], order: tuple[int, ...]
    ) -> tuple[BatchEntry, ...]:
        """Run every inner request in ``order``; a failure leaves earlier work in place."""
        entries: list[BatchEntry] = []
        for index in order:
            response = self._dispatch(requests[index])
            entries.append(
                BatchEntry(
                    index=index,
                    ok=response.get("ok") is True,
                    response=response,
                )
            )
        return tuple(entries)
