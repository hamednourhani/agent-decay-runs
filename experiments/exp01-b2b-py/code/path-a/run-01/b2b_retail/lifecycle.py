"""SKU lifecycle: discontinuation status, substitution rules and substitute ATP.

This module is the single authority for SKU lifecycle state: whether a SKU may
still take new demand (:meth:`SkuLifecycleService.ensure_orderable`), its ordered
substitution priority list, and the substitute-inclusive ATP read.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .errors import (
    invalid_state,
    invalid_type,
    invalid_value,
    self_substitution,
    sku_discontinued,
)
from .ledger import StockLedger, dc_available_bucket
from .master_data import MasterData
from .reconciliation import FreezeBook
from .validation import require_int, require_nonempty_str

STATUS_ACTIVE = "ACTIVE"
STATUS_DISCONTINUED = "DISCONTINUED"


@dataclass(frozen=True)
class SubstitutionRule:
    """One substitute of a SKU: ``ratio`` substitute eaches fill one original each."""

    sku_id: str
    ratio: int

    def to_dict(self) -> dict[str, Any]:
        return {"sku_id": self.sku_id, "ratio": self.ratio}


@dataclass(frozen=True)
class DiscontinuedSku:
    """The lifecycle outcome of discontinuing one SKU."""

    sku_id: str
    replacement_sku_id: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "status": STATUS_DISCONTINUED,
            "replacement_sku_id": self.replacement_sku_id,
        }


@dataclass(frozen=True)
class SubstitutionPolicy:
    """The ordered substitute priority list configured for one SKU."""

    sku_id: str
    substitutes: tuple[SubstitutionRule, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "substitutes": [rule.to_dict() for rule in self.substitutes],
        }


@dataclass(frozen=True)
class SubstitutableAtp:
    """Direct plus substitute-equivalent availability of one ``(dc_id, sku_id)``."""

    dc_id: str
    sku_id: str
    direct_available_each: int
    substitute_available_equiv_each: int
    total_available_equiv_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "direct_available_each": self.direct_available_each,
            "substitute_available_equiv_each": self.substitute_available_equiv_each,
            "total_available_equiv_each": self.total_available_equiv_each,
        }


class SkuLifecycleBook:
    """Per-system SKU lifecycle state: discontinuations and substitution lists."""

    def __init__(self) -> None:
        self._discontinued: dict[str, str | None] = {}
        self._substitutions: dict[str, tuple[SubstitutionRule, ...]] = {}

    def is_discontinued(self, sku_id: str) -> bool:
        """Return whether ``sku_id`` has been discontinued."""
        return sku_id in self._discontinued

    def rules_for(self, sku_id: str) -> tuple[SubstitutionRule, ...]:
        """Return the ordered substitution priority list of ``sku_id``."""
        return self._substitutions.get(sku_id, ())

    def discontinue(self, sku_id: str, replacement_sku_id: str | None) -> None:
        """Record ``sku_id`` as discontinued with its optional replacement."""
        self._discontinued[sku_id] = replacement_sku_id

    def save_substitutions(
        self, sku_id: str, substitutes: tuple[SubstitutionRule, ...]
    ) -> None:
        """Replace the whole substitution priority list of ``sku_id``."""
        self._substitutions[sku_id] = substitutes


class SkuLifecycleService:
    """Discontinues SKUs, configures substitutions and reports substitute ATP."""

    def __init__(
        self,
        registry: MasterData,
        book: SkuLifecycleBook,
        ledger: StockLedger,
        freezes: FreezeBook,
    ) -> None:
        self._registry = registry
        self._book = book
        self._ledger = ledger
        self._freezes = freezes

    def discontinue(
        self, sku_id: str, replacement_sku_id: str | None
    ) -> DiscontinuedSku:
        """Mark a registered SKU ``DISCONTINUED`` with an optional replacement.

        The SKU must exist and still be active; a provided replacement must be a
        different registered SKU that is itself still active.
        """
        self._registry.require_sku(sku_id)
        if self._book.is_discontinued(sku_id):
            raise invalid_state(
                "SKU", sku_id, STATUS_DISCONTINUED, (STATUS_ACTIVE,)
            )
        if replacement_sku_id is not None:
            self._registry.require_sku(replacement_sku_id)
            if replacement_sku_id == sku_id:
                raise self_substitution(sku_id)
            if self._book.is_discontinued(replacement_sku_id):
                raise sku_discontinued(replacement_sku_id)
        self._book.discontinue(sku_id, replacement_sku_id)
        return DiscontinuedSku(
            sku_id=sku_id, replacement_sku_id=replacement_sku_id
        )

    def set_substitution(
        self, sku_id: str, raw_substitutes: Any
    ) -> SubstitutionPolicy:
        """Replace the ordered substitution priority list of ``sku_id``.

        Every entry names a registered, active substitute SKU and the strict
        positive ``ratio`` of substitute eaches fulfilling one original each.
        """
        self._registry.require_sku(sku_id)
        rules = self._parse_substitutes(sku_id, raw_substitutes)
        self._book.save_substitutions(sku_id, rules)
        return SubstitutionPolicy(sku_id=sku_id, substitutes=rules)

    def ensure_orderable(self, sku_ids: Iterable[str]) -> None:
        """Reject new demand on any discontinued SKU in ``sku_ids``."""
        for sku_id in sku_ids:
            if self._book.is_discontinued(sku_id):
                raise sku_discontinued(sku_id)

    def is_discontinued(self, sku_id: str) -> bool:
        """Return whether ``sku_id`` has been discontinued."""
        return self._book.is_discontinued(sku_id)

    def substitutions_for(self, sku_id: str) -> tuple[SubstitutionRule, ...]:
        """Return the ordered substitution priority list of ``sku_id``."""
        return self._book.rules_for(sku_id)

    def substitutable_atp(self, dc_id: str, sku_id: str) -> SubstitutableAtp:
        """Return direct plus substitute-equivalent availability at ``dc_id``.

        A discontinued or frozen original contributes no direct availability, and
        discontinued or frozen substitutes are ignored; every remaining substitute
        contributes ``available_each // ratio`` original-equivalent eaches.
        """
        self._registry.require_dc(dc_id)
        self._registry.require_sku(sku_id)
        direct = self._direct_available(dc_id, sku_id)
        substitute_equiv = sum(
            self._available_each(dc_id, rule.sku_id) // rule.ratio
            for rule in self._book.rules_for(sku_id)
            if not self._is_unavailable(dc_id, rule.sku_id)
        )
        return SubstitutableAtp(
            dc_id=dc_id,
            sku_id=sku_id,
            direct_available_each=direct,
            substitute_available_equiv_each=substitute_equiv,
            total_available_equiv_each=direct + substitute_equiv,
        )

    def _direct_available(self, dc_id: str, sku_id: str) -> int:
        """Return ``sku_id``'s own availability, zeroed when discontinued or frozen."""
        if self._is_unavailable(dc_id, sku_id):
            return 0
        return self._available_each(dc_id, sku_id)

    def _is_unavailable(self, dc_id: str, sku_id: str) -> bool:
        """Return whether ``sku_id`` is discontinued or frozen at ``dc_id``."""
        return self._book.is_discontinued(sku_id) or self._freezes.is_frozen(
            dc_id, sku_id
        )

    def _available_each(self, dc_id: str, sku_id: str) -> int:
        """Return the materialized available balance of one DC/SKU location."""
        return self._ledger.balance(dc_available_bucket(dc_id), sku_id)

    def _parse_substitutes(
        self, sku_id: str, raw_substitutes: Any
    ) -> tuple[SubstitutionRule, ...]:
        """Validate a whole substitution list before anything is stored."""
        if not isinstance(raw_substitutes, list):
            raise invalid_type("substitutes", "a list")
        if not raw_substitutes:
            raise invalid_value("substitutes", "must be a non-empty list.")
        seen: set[str] = set()
        rules: list[SubstitutionRule] = []
        for index, raw in enumerate(raw_substitutes):
            rules.append(
                self._parse_substitute(sku_id, raw, index, seen)
            )
        return tuple(rules)

    def _parse_substitute(
        self, sku_id: str, raw: Any, index: int, seen: set[str]
    ) -> SubstitutionRule:
        """Validate one ``{"sku_id", "ratio"}`` substitution entry."""
        if not isinstance(raw, dict):
            raise invalid_type(f"substitutes[{index}]", "a dict")
        substitute_sku_id = require_nonempty_str(
            raw.get("sku_id"), f"substitutes[{index}].sku_id"
        )
        if substitute_sku_id == sku_id:
            raise self_substitution(sku_id)
        if substitute_sku_id in seen:
            raise invalid_value(
                f"substitutes[{index}].sku_id",
                f"repeats substitute SKU '{substitute_sku_id}'.",
            )
        self._registry.require_sku(substitute_sku_id)
        if self._book.is_discontinued(substitute_sku_id):
            raise sku_discontinued(substitute_sku_id)
        ratio = require_int(
            raw.get("ratio"), f"substitutes[{index}].ratio", minimum=1
        )
        seen.add(substitute_sku_id)
        return SubstitutionRule(sku_id=substitute_sku_id, ratio=ratio)
