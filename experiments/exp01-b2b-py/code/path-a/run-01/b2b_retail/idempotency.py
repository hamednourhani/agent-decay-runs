"""Idempotency index shared by event-driven ingestion operations.

The index is the single authority for replay detection: an identical replay of a
succeeded event returns the remembered event, while any reuse of an already-seen
``event_id`` or ``idempotency_key`` with a different partner key or a different
payload is rejected with ``IDEMPOTENCY_CONFLICT`` (and changes no state).
"""

from __future__ import annotations

from typing import Any, Generic, Protocol, TypeVar

from .errors import idempotency_conflict


class IdempotentEvent(Protocol):
    """An event record remembering its own replay keys and public payload."""

    event_id: str
    idempotency_key: str

    def replay_payload(self) -> tuple[str, ...]:
        """Return the request fields that must match for a replay to be accepted."""
        ...

    def to_dict(self) -> dict[str, Any]:
        """Return a fresh dict of the response payload to replay."""
        ...


EventT = TypeVar("EventT", bound=IdempotentEvent)


class IdempotencyIndex(Generic[EventT]):
    """Remembers succeeded events under both their event and idempotency keys."""

    def __init__(self) -> None:
        self._events: dict[str, EventT] = {}

    def resolve(
        self, event_id: str, idempotency_key: str, payload: tuple[str, ...]
    ) -> EventT | None:
        """Return the remembered event for an identical replay, else ``None``.

        ``None`` means neither key has been seen, so the request is a brand-new
        event. A seen key is either an exact replay of the same event (same
        event id, same idempotency key, same ``payload``) or a conflict.
        """
        remembered = self._remembered(event_id, idempotency_key)
        if remembered is None:
            return None
        self._ensure_identical(remembered, event_id, idempotency_key, payload)
        return remembered

    def remember(self, event: EventT) -> EventT:
        """Index ``event`` under both keys so any replay resolves to it."""
        self._events[event.event_id] = event
        self._events[event.idempotency_key] = event
        return event

    def _remembered(self, event_id: str, idempotency_key: str) -> EventT | None:
        """Return the single event referenced by either key, rejecting cross-use."""
        by_event = self._events.get(event_id)
        by_key = self._events.get(idempotency_key)
        if by_event is not None and by_key is not None and by_event is not by_key:
            raise idempotency_conflict(
                event_id,
                idempotency_key,
                "mixes the event id of one ingested event with the idempotency "
                "key of a different one.",
            )
        return by_event if by_event is not None else by_key

    @staticmethod
    def _ensure_identical(
        remembered: EventT,
        event_id: str,
        idempotency_key: str,
        payload: tuple[str, ...],
    ) -> None:
        """Reject a replay that renames a key or changes the payload."""
        if (
            remembered.event_id != event_id
            or remembered.idempotency_key != idempotency_key
        ):
            raise idempotency_conflict(
                event_id,
                idempotency_key,
                f"was already ingested as event '{remembered.event_id}' with "
                f"idempotency key '{remembered.idempotency_key}'.",
            )
        if remembered.replay_payload() != payload:
            raise idempotency_conflict(
                event_id,
                idempotency_key,
                "was already ingested with a different payload.",
            )
