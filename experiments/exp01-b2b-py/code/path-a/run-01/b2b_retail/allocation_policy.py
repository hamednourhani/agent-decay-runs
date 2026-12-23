"""Allocation policies: per-scope settings and the policy-resolution rule.

``AllocationPolicyBook`` is the single store of allocation policies: one global
policy plus per-DC overrides, where a DC-level policy always overrides the global
one. ``AllocationPolicyService`` owns scope parsing and the DC-existence check,
so ``set_allocation_policy``/``get_allocation_policy`` and the ``place_order``
policy dispatch all read the same authoritative resolution.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import invalid_type, invalid_value
from .master_data import MasterData
from .validation import require_choice, require_nonempty_str

POLICY_ALL_OR_NOTHING = "ALL_OR_NOTHING"
POLICY_SPLIT_ALLOWED = "SPLIT_ALLOWED"
POLICY_FEFO_STRICT = "FEFO_STRICT"

#: Every allocation policy a scope may be set to.
ALLOCATION_POLICIES: tuple[str, ...] = (
    POLICY_ALL_OR_NOTHING,
    POLICY_SPLIT_ALLOWED,
    POLICY_FEFO_STRICT,
)

#: Policy in force for a scope that was never set (also every DC fallback).
DEFAULT_POLICY = POLICY_ALL_OR_NOTHING

#: The single global scope; DC scopes are spelled ``"DC:<dc_id>"``.
SCOPE_GLOBAL = "GLOBAL"

_DC_KIND = "DC"
_DC_PREFIX = "DC:"


@dataclass(frozen=True)
class PolicySetting:
    """The policy in force for one scope, as reported by the policy operations."""

    scope: str
    policy: str

    def to_dict(self) -> dict[str, Any]:
        return {"scope": self.scope, "policy": self.policy}


def dc_scope(dc_id: str) -> str:
    """Return the canonical scope name of ``dc_id``."""
    return f"{_DC_PREFIX}{dc_id}"


def parse_scope(raw_scope: Any) -> tuple[str, str | None]:
    """Return ``(SCOPE_GLOBAL, None)`` or ``("DC", dc_id)`` for a valid scope."""
    if not isinstance(raw_scope, str):
        raise invalid_type("scope", "a string")
    if raw_scope == SCOPE_GLOBAL:
        return SCOPE_GLOBAL, None
    if raw_scope.startswith(_DC_PREFIX):
        return (
            _DC_KIND,
            require_nonempty_str(raw_scope[len(_DC_PREFIX) :], "scope"),
        )
    raise invalid_value(
        "scope", f"must be '{SCOPE_GLOBAL}' or 'DC:<dc_id>'."
    )


class AllocationPolicyBook:
    """Per-system policy settings: one global policy plus per-DC overrides."""

    def __init__(self) -> None:
        self._global: str = DEFAULT_POLICY
        self._by_dc: dict[str, str] = {}

    def set_global(self, policy: str) -> str:
        """Set the global policy and return it."""
        self._global = policy
        return policy

    def set_dc(self, dc_id: str, policy: str) -> str:
        """Set the policy override of ``dc_id`` and return it."""
        self._by_dc[dc_id] = policy
        return policy

    def global_policy(self) -> str:
        """Return the global policy."""
        return self._global

    def resolve(self, dc_id: str | None) -> str:
        """Return the policy in force at ``dc_id``, falling back to the global one."""
        if dc_id is None:
            return self._global
        return self._by_dc.get(dc_id, self._global)


class AllocationPolicyService:
    """Validates policy scopes and is the single reader of the policy book."""

    def __init__(self, registry: MasterData, book: AllocationPolicyBook) -> None:
        self._registry = registry
        self._book = book

    def set_policy(self, raw_scope: Any, raw_policy: Any) -> PolicySetting:
        """Store the policy of one scope, validating scope, policy and DC."""
        scope, dc_id = parse_scope(raw_scope)
        policy = require_choice(raw_policy, "policy", ALLOCATION_POLICIES)
        if dc_id is None:
            self._book.set_global(policy)
            return PolicySetting(scope=SCOPE_GLOBAL, policy=policy)
        self._registry.require_dc(dc_id)
        self._book.set_dc(dc_id, policy)
        return PolicySetting(scope=dc_scope(dc_id), policy=policy)

    def get_policy(self, raw_scope: Any) -> PolicySetting:
        """Return the policy in force for one scope.

        A DC scope without an override reports the global policy while echoing the
        DC scope it was asked about.
        """
        scope, dc_id = parse_scope(raw_scope)
        if dc_id is None:
            return PolicySetting(
                scope=SCOPE_GLOBAL, policy=self._book.global_policy()
            )
        self._registry.require_dc(dc_id)
        return PolicySetting(scope=dc_scope(dc_id), policy=self._book.resolve(dc_id))

    def resolve_for_dc(self, dc_id: str | None) -> str:
        """Return the policy governing an order for ``dc_id`` (``None`` → global).

        No DC lookup happens here: an unknown DC has no override, and the order
        itself rejects it with the shared master-data rules.
        """
        return self._book.resolve(dc_id)
