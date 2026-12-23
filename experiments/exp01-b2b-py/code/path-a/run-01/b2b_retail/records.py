"""Generic keyed store of immutable records with duplicate/existence checks."""

from __future__ import annotations

from typing import Any

from .errors import duplicate, not_found


class RecordBook:
    """Keyed store of immutable records with duplicate and existence checks."""

    def __init__(self, label: str) -> None:
        self._label = label
        self._records: dict[str, Any] = {}

    def ensure_absent(self, identifier: str) -> None:
        """Reject an ``identifier`` that is already on file."""
        if identifier in self._records:
            raise duplicate(self._label, identifier)

    def has(self, identifier: str) -> bool:
        """Return whether a record is on file under ``identifier``."""
        return identifier in self._records

    def add(self, identifier: str, record: Any) -> Any:
        """Insert ``record``, rejecting an identifier already on file."""
        self.ensure_absent(identifier)
        return self.save(identifier, record)

    def save(self, identifier: str, record: Any) -> Any:
        """Store ``record`` under ``identifier``, replacing any previous value."""
        self._records[identifier] = record
        return record

    def require(self, identifier: str) -> Any:
        """Return the stored record, rejecting unknown identifiers."""
        record = self._records.get(identifier)
        if record is None:
            raise not_found(self._label, identifier)
        return record

    def values(self) -> tuple[Any, ...]:
        """Return every stored record in insertion order."""
        return tuple(self._records.values())
