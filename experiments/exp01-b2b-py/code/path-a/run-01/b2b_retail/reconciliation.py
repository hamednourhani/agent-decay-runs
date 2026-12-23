"""Balance drift simulation, reconciliation and projection rebuild from the ledger."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import location_frozen
from .ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import MasterData

Location = tuple[str, str]


@dataclass(frozen=True)
class DriftInjection:
    """Result of a simulated materialized-balance drift."""

    bucket: str
    sku_id: str
    materialized_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "bucket": self.bucket,
            "sku_id": self.sku_id,
            "materialized_each": self.materialized_each,
        }


@dataclass(frozen=True)
class ReconciliationReport:
    """Materialized versus replayed balances for one DC/SKU location."""

    dc_id: str
    sku_id: str
    drift_detected: bool
    frozen: bool
    available_materialized: int
    available_replayed: int
    reserved_materialized: int
    reserved_replayed: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "drift_detected": self.drift_detected,
            "frozen": self.frozen,
            "available_materialized": self.available_materialized,
            "available_replayed": self.available_replayed,
            "reserved_materialized": self.reserved_materialized,
            "reserved_replayed": self.reserved_replayed,
        }


@dataclass(frozen=True)
class ProjectionRebuild:
    """Result of restoring one DC/SKU location's projection from the ledger."""

    dc_id: str
    sku_id: str
    available_each: int
    reserved_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "frozen": False,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
        }


class FreezeBook:
    """Per-system set of frozen ``(dc_id, sku_id)`` stock locations."""

    def __init__(self) -> None:
        self._frozen: set[Location] = set()

    def is_frozen(self, dc_id: str, sku_id: str) -> bool:
        return (dc_id, sku_id) in self._frozen

    def ensure_unfrozen(self, dc_id: str, sku_id: str) -> None:
        """Reject touching a location frozen after a reconciliation drift."""
        if self.is_frozen(dc_id, sku_id):
            raise location_frozen(dc_id, sku_id)

    def freeze(self, dc_id: str, sku_id: str) -> None:
        self._frozen.add((dc_id, sku_id))

    def release(self, dc_id: str, sku_id: str) -> None:
        self._frozen.discard((dc_id, sku_id))


class ReconciliationService:
    """Detects ledger drift, freezes drifted locations and rebuilds projections."""

    def __init__(
        self, registry: MasterData, ledger: StockLedger, freezes: FreezeBook
    ) -> None:
        self._registry = registry
        self._ledger = ledger
        self._freezes = freezes

    def inject_drift(self, bucket: str, sku_id: str, delta_each: int) -> DriftInjection:
        """Move the materialized balance of ``(bucket, sku_id)`` without a movement."""
        self._registry.require_sku(sku_id)
        materialized = self._ledger.inject_drift(bucket, sku_id, delta_each)
        return DriftInjection(
            bucket=bucket, sku_id=sku_id, materialized_each=materialized
        )

    def reconcile(self, dc_id: str, sku_id: str) -> ReconciliationReport:
        """Compare DC materialized balances with the ledger replay; freeze on drift."""
        self._require_location(dc_id, sku_id)
        available_materialized, available_replayed = self._dc_pair(
            dc_available_bucket(dc_id), sku_id
        )
        reserved_materialized, reserved_replayed = self._dc_pair(
            dc_reserved_bucket(dc_id), sku_id
        )
        drift_detected = (
            available_materialized != available_replayed
            or reserved_materialized != reserved_replayed
        )
        if drift_detected:
            self._freezes.freeze(dc_id, sku_id)
        return ReconciliationReport(
            dc_id=dc_id,
            sku_id=sku_id,
            drift_detected=drift_detected,
            frozen=self._freezes.is_frozen(dc_id, sku_id),
            available_materialized=available_materialized,
            available_replayed=available_replayed,
            reserved_materialized=reserved_materialized,
            reserved_replayed=reserved_replayed,
        )

    def rebuild(self, dc_id: str, sku_id: str) -> ProjectionRebuild:
        """Restore both DC projections from the ledger and lift any freeze."""
        self._require_location(dc_id, sku_id)
        available = self._ledger.rebuild_balance(dc_available_bucket(dc_id), sku_id)
        reserved = self._ledger.rebuild_balance(dc_reserved_bucket(dc_id), sku_id)
        self._freezes.release(dc_id, sku_id)
        return ProjectionRebuild(
            dc_id=dc_id,
            sku_id=sku_id,
            available_each=available,
            reserved_each=reserved,
        )

    def _require_location(self, dc_id: str, sku_id: str) -> None:
        self._registry.require_dc(dc_id)
        self._registry.require_sku(sku_id)

    def _dc_pair(self, bucket: str, sku_id: str) -> tuple[int, int]:
        """Return the ``(materialized, replayed)`` balance pair of one bucket."""
        return (
            self._ledger.balance(bucket, sku_id),
            self._ledger.replayed_balance(bucket, sku_id),
        )
