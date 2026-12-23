"""Error types for the b2b_retail library.

Every rejection is reported with one of a closed, canonical set of short
error codes (see ``CANONICAL_CODES``):

``VALIDATION``          malformed request / invalid value
``NOT_FOUND``           referenced entity does not exist
``CONFLICT``            duplicate id for a new record
``INSUFFICIENT_STOCK``  not enough available / FEFO-eligible stock
``INSUFFICIENT_CREDIT`` store-supplier credit limit exceeded
``FROZEN``              (dc_id, sku_id) frozen pending reconciliation
``FORBIDDEN``           actor permission matrix rejection
``INVALID_STATE``       entity exists but the transition is illegal
``IDEMPOTENCY_CONFLICT`` conflicting replay of an idempotency key/event id
"""

# ----------------------------------------------------------------------
# Canonical error codes
# ----------------------------------------------------------------------
VALIDATION = "VALIDATION"
NOT_FOUND = "NOT_FOUND"
CONFLICT = "CONFLICT"
INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
INSUFFICIENT_CREDIT = "INSUFFICIENT_CREDIT"
FROZEN = "FROZEN"
FORBIDDEN = "FORBIDDEN"
INVALID_STATE = "INVALID_STATE"
IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"

#: The complete, closed set of error codes this library ever reports.
CANONICAL_CODES = frozenset((
    VALIDATION,
    NOT_FOUND,
    CONFLICT,
    INSUFFICIENT_STOCK,
    INSUFFICIENT_CREDIT,
    FROZEN,
    FORBIDDEN,
    INVALID_STATE,
    IDEMPOTENCY_CONFLICT,
))

# ----------------------------------------------------------------------
# Backwards-compatible aliases: the historical names now map onto their
# canonical equivalents, so no call site can emit a non-canonical code.
# ----------------------------------------------------------------------
INVALID_REQUEST = VALIDATION
UNKNOWN_OPERATION = VALIDATION
VALIDATION_ERROR = VALIDATION
DUPLICATE_ID = CONFLICT
CREDIT_LIMIT_EXCEEDED = INSUFFICIENT_CREDIT
LOCATION_FROZEN = FROZEN

# Defensive safety net for unexpected internal failures (never part of the
# canonical rejection set; kept only so the constant remains importable).
INTERNAL_ERROR = VALIDATION


class ApiError(Exception):
    """Raised internally to signal a rejected request.

    Always converted into a failure envelope by ``System.handle`` so that no
    exception ever escapes to the caller.
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message

    def to_envelope(self):
        return {"ok": False, "error": {"code": self.code, "message": self.message}}
