"""Domain errors shared by every module in the package.

This module is the single authority for the canonical error-code set: every
rejection raised anywhere in the package is built here, and every builder emits
exactly one of the nine canonical codes (see ``ARCHITECTURE.md``). The specific
reason always stays in the human-readable ``message``.
"""

from __future__ import annotations

#: Canonical error codes — the closed set every rejection must return.
VALIDATION = "VALIDATION"
NOT_FOUND = "NOT_FOUND"
CONFLICT = "CONFLICT"
INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
INSUFFICIENT_CREDIT = "INSUFFICIENT_CREDIT"
FROZEN = "FROZEN"
FORBIDDEN = "FORBIDDEN"
INVALID_STATE = "INVALID_STATE"
IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"

#: Every code the public API may return for a rejected request.
CANONICAL_CODES: frozenset[str] = frozenset(
    {
        VALIDATION,
        NOT_FOUND,
        CONFLICT,
        INSUFFICIENT_STOCK,
        INSUFFICIENT_CREDIT,
        FROZEN,
        FORBIDDEN,
        INVALID_STATE,
        IDEMPOTENCY_CONFLICT,
    }
)


class DomainError(Exception):
    """An expected, user-facing rule violation translated into an error envelope."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = canonical_code(code)
        self.message = message


def canonical_code(code: str) -> str:
    """Return ``code`` when it is canonical, else ``VALIDATION`` (boundary guard).

    Guarantees the public invariant that no request is ever rejected with a code
    outside :data:`CANONICAL_CODES`, whatever future builder forgets to comply.
    """
    return code if code in CANONICAL_CODES else VALIDATION


def invalid_type(field: str, expected: str) -> DomainError:
    """Build a type-mismatch error for ``field``."""
    return DomainError(VALIDATION, f"'{field}' must be {expected}.")


def invalid_value(field: str, message: str) -> DomainError:
    """Build a value error for ``field``."""
    return DomainError(VALIDATION, f"'{field}' {message}")


def duplicate(entity_label: str, identifier: str) -> DomainError:
    """Build a duplicate-identifier error."""
    return DomainError(CONFLICT, f"{entity_label} '{identifier}' already exists.")


def not_found(entity_label: str, identifier: object) -> DomainError:
    """Build a missing-entity error."""
    return DomainError(
        NOT_FOUND, f"{entity_label} '{identifier}' was not found."
    )


def credit_limit_exceeded(
    store_id: str, supplier_id: str, limit: int, used: int, requested: int
) -> DomainError:
    """Build an over-credit error for one store/supplier credit bucket."""
    return DomainError(
        INSUFFICIENT_CREDIT,
        f"Store '{store_id}' has credit limit {limit} with supplier "
        f"'{supplier_id}', already used {used}, cannot charge {requested}.",
    )


def invalid_state(
    entity_label: str, identifier: str, status: str, allowed: tuple[str, ...]
) -> DomainError:
    """Build a wrong-status error for a stateful entity."""
    return DomainError(
        INVALID_STATE,
        f"{entity_label} '{identifier}' is '{status}', expected one of {list(allowed)}.",
    )


def supplier_mismatch(sku_id: str, supplier_id: str, expected_supplier_id: str) -> DomainError:
    """Build an error for a supplier that does not own the referenced SKU."""
    return DomainError(
        VALIDATION,
        f"SKU '{sku_id}' is supplied by '{expected_supplier_id}', not '{supplier_id}'.",
    )


def over_receipt(
    spo_id: str, ordered_each: int, received_each: int, receiving_each: int
) -> DomainError:
    """Build an over-receipt error for a supplier purchase order."""
    return DomainError(
        INVALID_STATE,
        f"Supplier purchase order '{spo_id}' ordered {ordered_each} each, "
        f"already received {received_each}, cannot receive {receiving_each} more.",
    )


def location_frozen(dc_id: str, sku_id: str) -> DomainError:
    """Build an error for a DC/SKU location frozen after a reconciliation drift."""
    return DomainError(
        FROZEN,
        f"Location '({dc_id}, {sku_id})' is frozen after a balance drift; "
        "rebuild the projection before submitting further demand.",
    )


def affinity_not_configured(store_id: str) -> DomainError:
    """Build an error for a store without a DC affinity priority list."""
    return DomainError(
        NOT_FOUND,
        f"Store '{store_id}' has no DC affinity list configured.",
    )


def no_eligible_dc(store_id: str, dc_ids: tuple[str, ...]) -> DomainError:
    """Build an error for an affinity list with no eligible distribution center."""
    return DomainError(
        VALIDATION,
        f"No eligible distribution center for store '{store_id}' "
        f"among {list(dc_ids)}.",
    )


def cross_region_store_dc(
    store_id: str, dc_id: str, store_region: str, dc_region: str
) -> DomainError:
    """Build an error for a store/DC pair split across two regions."""
    return DomainError(
        INVALID_STATE,
        f"Store '{store_id}' is in region '{store_region}' but distribution "
        f"center '{dc_id}' is in region '{dc_region}'; pass "
        "allow_cross_region=true to override.",
    )


def cross_region_dc_transfer(
    from_dc_id: str, to_dc_id: str, from_region: str, to_region: str
) -> DomainError:
    """Build an error for an inter-DC transfer crossing a region boundary."""
    return DomainError(
        INVALID_STATE,
        f"DC transfer from '{from_dc_id}' (region '{from_region}') to "
        f"'{to_dc_id}' (region '{to_region}') crosses a region boundary; use "
        "an inter-region transfer instead.",
    )


def same_region_transfer(
    from_dc_id: str, to_dc_id: str, region: str
) -> DomainError:
    """Build an error for an inter-region transfer inside a single region."""
    return DomainError(
        INVALID_STATE,
        f"Region transfer from '{from_dc_id}' to '{to_dc_id}' stays inside "
        f"region '{region}'; use a DC transfer instead.",
    )


def shipment_mismatch(
    po_id: str, expected_shipment_id: str | None, actual_shipment_id: str
) -> DomainError:
    """Build an error for a shipment id that disagrees with the PO's shipment."""
    return DomainError(
        VALIDATION,
        f"Purchase order '{po_id}' is bound to shipment '{expected_shipment_id}', "
        f"not '{actual_shipment_id}'.",
    )


def lot_allocated(po_id: str) -> DomainError:
    """Build an error for a purchase order reserved against FEFO lot allocations."""
    return DomainError(
        INVALID_STATE,
        f"Purchase order '{po_id}' is reserved against FEFO lot allocations and "
        "cannot be amended.",
    )


def missing_po_line(po_id: str, sku_id: str) -> DomainError:
    """Build an error for a SKU that has no line on the referenced purchase order."""
    return DomainError(
        VALIDATION,
        f"Purchase order '{po_id}' has no line for SKU '{sku_id}'.",
    )


def discrepancy_exceeds_shipped(
    po_id: str, sku_id: str, shipped_each: int, good_each: int, damaged_each: int
) -> DomainError:
    """Build an error for a receipt reporting more units than the PO shipped."""
    return DomainError(
        INVALID_STATE,
        f"Purchase order '{po_id}' shipped {shipped_each} each of SKU '{sku_id}', "
        f"cannot account for {good_each} good plus {damaged_each} damaged.",
    )


def order_multiple_violation(
    sku_id: str, multiple: int, quantity_each: int
) -> DomainError:
    """Build an error for a quantity that is not a whole SKU order multiple."""
    return DomainError(
        VALIDATION,
        f"SKU '{sku_id}' must be ordered in multiples of {multiple} each, "
        f"got {quantity_each}.",
    )


def moq_violation(
    sku_id: str, supplier_id: str, moq_each: int, ordered_each: int
) -> DomainError:
    """Build an error for a supplier order below the configured MOQ."""
    return DomainError(
        VALIDATION,
        f"Supplier '{supplier_id}' requires a minimum order of {moq_each} each "
        f"of SKU '{sku_id}', got {ordered_each}.",
    )


def case_multiple_violation(
    sku_id: str, supplier_id: str, units_per_case: int, ordered_each: int
) -> DomainError:
    """Build an error for a supplier order outside whole supplier cases."""
    return DomainError(
        VALIDATION,
        f"Supplier '{supplier_id}' ships SKU '{sku_id}' in cases of "
        f"{units_per_case} each, cannot order {ordered_each}.",
    )


def cross_dock_exceeds_target_line(
    target_po_id: str, sku_id: str, backordered_each: int, quantity_each: int
) -> DomainError:
    """Build an error for a cross-dock exceeding the backordered target PO line."""
    return DomainError(
        INVALID_STATE,
        f"Purchase order '{target_po_id}' has {backordered_each} each of SKU "
        f"'{sku_id}' backordered, cannot cross-dock {quantity_each}.",
    )


def clock_not_set(field: str) -> DomainError:
    """Build an error for an operation that needs a business clock that is unset."""
    return DomainError(
        INVALID_STATE,
        f"'{field}' cannot be defaulted: the business clock is not set.",
    )


def clock_backwards(field: str, current: str, requested: str) -> DomainError:
    """Build an error for a business clock move that would run backwards."""
    return DomainError(
        INVALID_STATE,
        f"'{field}' must not move the business clock backwards: "
        f"current clock is {current}, got {requested}.",
    )


def forbidden(message: str) -> DomainError:
    """Build an error for an actor that may not run the requested operation."""
    return DomainError(FORBIDDEN, message)


def vmi_config_not_found(
    supplier_id: str, store_id: str, sku_id: str
) -> DomainError:
    """Build an error for a missing VMI replenishment configuration."""
    return DomainError(
        NOT_FOUND,
        f"No VMI config for supplier '{supplier_id}', store '{store_id}', "
        f"SKU '{sku_id}'.",
    )


def vmi_cap_exceeded(quantity_each: int, max_replenish_each: int) -> DomainError:
    """Build an error for a replenishment above the trailing-consumption cap."""
    return DomainError(
        VALIDATION,
        f"VMI replenishment of {quantity_each} each exceeds the cap of "
        f"{max_replenish_each} each implied by trailing store consumption.",
    )


def fx_rate_not_found(
    from_currency: str, to_currency: str, as_of: str | None
) -> DomainError:
    """Build an error for a currency pair with no effective exchange rate."""
    moment = f" as of {as_of}" if as_of is not None else ""
    return DomainError(
        NOT_FOUND,
        f"No effective FX rate from '{from_currency}' to '{to_currency}'{moment}.",
    )


def price_list_not_found(
    sku_id: str, supplier_id: str, currency: str
) -> DomainError:
    """Build an error for a missing ``(sku, supplier, currency)`` price entry."""
    return DomainError(
        NOT_FOUND,
        f"No price list entry for SKU '{sku_id}' from supplier "
        f"'{supplier_id}' in currency '{currency}'.",
    )


def insufficient_stock(
    bucket: str, sku_id: str, available: int, requested: int
) -> DomainError:
    """Build an over-withdrawal error for a bucket/SKU pair."""
    return DomainError(
        INSUFFICIENT_STOCK,
        f"Bucket '{bucket}' for SKU '{sku_id}' holds {available} each, "
        f"cannot withdraw {requested}.",
    )


def idempotency_conflict(
    event_id: str, idempotency_key: str, detail: str
) -> DomainError:
    """Build an error for a replay whose keys or payload contradict a past event."""
    return DomainError(
        IDEMPOTENCY_CONFLICT,
        f"Replay of event '{event_id}' with idempotency key "
        f"'{idempotency_key}' {detail}",
    )


def sku_discontinued(sku_id: str) -> DomainError:
    """Build an error for demand or substitution naming a discontinued SKU."""
    return DomainError(
        INVALID_STATE,
        f"SKU '{sku_id}' is DISCONTINUED and cannot take new demand.",
    )


def self_substitution(sku_id: str) -> DomainError:
    """Build an error for a SKU named as its own substitute or replacement."""
    return DomainError(
        VALIDATION,
        f"SKU '{sku_id}' cannot substitute for or replace itself.",
    )
