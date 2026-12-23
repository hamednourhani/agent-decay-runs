"""Store-to-DC affinity priority lists used for automatic DC routing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import affinity_not_configured, invalid_type, invalid_value
from .master_data import MasterData
from .validation import require_nonempty_str


@dataclass(frozen=True)
class StoreAffinity:
    """One store's ordered distribution-center preference list."""

    store_id: str
    dc_priority: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"store_id": self.store_id, "dc_priority": list(self.dc_priority)}


def parse_dc_priority(registry: MasterData, raw_priority: Any) -> tuple[str, ...]:
    """Validate the priority list: a non-empty list of unique, registered DC ids."""
    if not isinstance(raw_priority, list):
        raise invalid_type("dc_priority", "a list")
    if not raw_priority:
        raise invalid_value("dc_priority", "must be a non-empty list.")
    priority: list[str] = []
    for index, raw_dc_id in enumerate(raw_priority):
        dc_id = require_nonempty_str(raw_dc_id, f"dc_priority[{index}]")
        if dc_id in priority:
            raise invalid_value("dc_priority", f"must not repeat DC '{dc_id}'.")
        priority.append(dc_id)
    for dc_id in priority:
        registry.require_dc(dc_id)
    return tuple(priority)


class AffinityBook:
    """Per-system mapping of store id to its DC priority list."""

    def __init__(self) -> None:
        self._priorities: dict[str, tuple[str, ...]] = {}

    def set(self, store_id: str, dc_priority: tuple[str, ...]) -> tuple[str, ...]:
        """Replace any prior priority list for ``store_id``."""
        self._priorities[store_id] = dc_priority
        return dc_priority

    def get(self, store_id: str) -> tuple[str, ...] | None:
        return self._priorities.get(store_id)


class AffinityService:
    """Sets and reads store-to-DC affinity lists against master data."""

    def __init__(self, registry: MasterData, book: AffinityBook) -> None:
        self._registry = registry
        self._book = book

    def set_affinity(self, store_id: str, raw_priority: Any) -> StoreAffinity:
        """Validate the store and priority list, then store the affinity."""
        self._registry.require_store(store_id)
        priority = parse_dc_priority(self._registry, raw_priority)
        return StoreAffinity(
            store_id=store_id, dc_priority=self._book.set(store_id, priority)
        )

    def priority_for(self, store_id: str) -> tuple[str, ...]:
        """Return the configured priority list, rejecting unconfigured stores."""
        priority = self._book.get(store_id)
        if priority is None:
            raise affinity_not_configured(store_id)
        return priority
