"""The error taxonomy.

Every failure the system can produce lands in exactly one of these classes, and
each class maps to one HTTP status and one stable machine-readable code. The
code is part of the API contract: clients branch on it, so it is never changed
to improve its prose.

The hierarchy exists so that the API layer can map errors without knowing which
subsystem raised them -- a new domain error inherits a sensible status by
choosing its parent.
"""

from __future__ import annotations

from typing import Any


class OccamError(Exception):
    """Root of every error this system raises deliberately.

    Anything that escapes without inheriting from this is a bug, and the API
    layer reports it as a 500 with no detail -- an unexpected exception may
    carry internal state in its message.
    """

    code = "internal_error"
    status = 500

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


# --------------------------------------------------------------------------
# Client errors
# --------------------------------------------------------------------------


class ValidationError(OccamError):
    code = "validation_error"
    status = 422


class NotFoundError(OccamError):
    """Also raised for cross-tenant reads.

    A distinguishable "exists but is not yours" response confirms which ids are
    real, which hands an attacker an inventory of another tenant's data without
    reading any of it. See docs/SECURITY.md.
    """

    code = "not_found"
    status = 404


class ConflictError(OccamError):
    code = "conflict"
    status = 409


class DuplicateError(ConflictError):
    code = "duplicate"


class OptimisticConcurrencyError(ConflictError):
    """Two writers raced and the second one lost. The caller should re-read."""

    code = "optimistic_concurrency"


class IllegalStateTransitionError(ConflictError):
    code = "illegal_state_transition"


class PayloadTooLargeError(OccamError):
    code = "payload_too_large"
    status = 413


class RateLimitedError(OccamError):
    code = "rate_limited"
    status = 429

    def __init__(self, message: str, retry_after_seconds: int = 60, **details: Any) -> None:
        super().__init__(message, retry_after_seconds=retry_after_seconds, **details)
        self.retry_after_seconds = retry_after_seconds


# --------------------------------------------------------------------------
# Authentication and authorisation
# --------------------------------------------------------------------------


class AuthenticationError(OccamError):
    """Deliberately uniform.

    Wrong password, unknown user, expired token and revoked key all produce the
    same message. A distinguishable response is an account-enumeration oracle.
    """

    code = "unauthenticated"
    status = 401


class PermissionDeniedError(OccamError):
    code = "permission_denied"
    status = 403


class TenantIsolationError(OccamError):
    """Raised when a request would cross a tenant boundary.

    This is the last line, not the first: queries are tenant-leading, so
    reaching this means a defence-in-depth layer caught what a query should
    already have excluded. It is logged at ERROR for that reason.
    """

    code = "tenant_isolation_violation"
    status = 403


class ApprovalRequiredError(OccamError):
    """A remediation needs a human decision before it can execute."""

    code = "approval_required"
    status = 403


class BudgetExceededError(OccamError):
    """The tenant's inference budget is spent.

    Separate from rate limiting: a rate limit says "slow down", this says
    "stop". Retrying does not help until the budget window rolls over.
    """

    code = "budget_exceeded"
    status = 402


# --------------------------------------------------------------------------
# Reasoning and retrieval
# --------------------------------------------------------------------------


class ReasoningError(OccamError):
    """Base for anything the reasoning layer can do wrong."""

    code = "reasoning_error"
    status = 502


class EngineUnavailableError(ReasoningError):
    """The requested engine cannot be reached.

    Recoverable by definition -- the router falls back to the next engine, and
    ultimately to the deterministic one, which has no external dependency.
    """

    code = "engine_unavailable"
    status = 503


class EngineTimeoutError(ReasoningError):
    code = "engine_timeout"
    status = 504


class MalformedOutputError(ReasoningError):
    """The engine returned something that is not the requested schema.

    Carries the raw text so the repair attempt has something to work with, and
    so the failure is diagnosable from the trajectory rather than from a log
    line someone has to go find.
    """

    code = "malformed_output"
    status = 502

    def __init__(self, message: str, raw: str = "", **details: Any) -> None:
        super().__init__(message, **details)
        self.raw = raw


class CircuitOpenError(ReasoningError):
    code = "circuit_open"
    status = 503


class InsufficientEvidenceError(OccamError):
    """Not an error in the usual sense -- a refusal to guess.

    Raised when retrieval returns nothing that bears on the question. The
    correct response to an empty evidence set is to say so, which is why this
    is modelled explicitly rather than allowed to become an empty report.
    """

    code = "insufficient_evidence"
    status = 422


class ToolExecutionError(OccamError):
    code = "tool_execution_error"
    status = 502


class IntegrationError(OccamError):
    code = "integration_error"
    status = 502
