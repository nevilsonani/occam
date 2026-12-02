"""Ambient request context.

A correlation id and the acting principal need to reach every log line without
being threaded through every function signature. `contextvars` is the right
tool: unlike thread-locals it follows `await` boundaries, so a value set in
middleware is still visible inside a task the handler spawned.

Nothing here is a security control. The tenant id in the context is for
*observability*; authorisation reads the tenant from the `Principal` that the
dependency layer resolved, and queries carry it explicitly. Trusting ambient
state for access control is how one forgotten reset leaks a tenant's data into
another's request.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)
_actor_id: ContextVar[str | None] = ContextVar("actor_id", default=None)
_actor_kind: ContextVar[str | None] = ContextVar("actor_kind", default=None)
_tenant_id: ContextVar[str | None] = ContextVar("tenant_id", default=None)
_investigation_id: ContextVar[str | None] = ContextVar("investigation_id", default=None)


@dataclass(slots=True)
class ContextTokens:
    """Reset handles, so a scope restores exactly what it replaced.

    Resetting to `None` instead would corrupt the outer scope of nested
    contexts -- a worker running a job inside a request, for instance.
    """

    correlation: Token
    actor: Token
    kind: Token
    tenant: Token
    investigation: Token


def bind_context(
    *,
    correlation_id: str | None = None,
    actor_id: str | None = None,
    actor_kind: str | None = None,
    tenant_id: str | None = None,
    investigation_id: str | None = None,
) -> ContextTokens:
    return ContextTokens(
        correlation=_correlation_id.set(correlation_id),
        actor=_actor_id.set(actor_id),
        kind=_actor_kind.set(actor_kind),
        tenant=_tenant_id.set(tenant_id),
        investigation=_investigation_id.set(investigation_id),
    )


def reset_context(tokens: ContextTokens) -> None:
    _correlation_id.reset(tokens.correlation)
    _actor_id.reset(tokens.actor)
    _actor_kind.reset(tokens.kind)
    _tenant_id.reset(tokens.tenant)
    _investigation_id.reset(tokens.investigation)


def set_investigation_id(value: str | None) -> Token:
    """Set just the investigation id, for a worker picking up a queued run."""
    return _investigation_id.set(value)


def current_correlation_id() -> str | None:
    return _correlation_id.get()


def current_actor_id() -> str | None:
    return _actor_id.get()


def current_actor_kind() -> str | None:
    return _actor_kind.get()


def current_tenant_id() -> str | None:
    return _tenant_id.get()


def current_investigation_id() -> str | None:
    return _investigation_id.get()


def context_fields() -> dict[str, Any]:
    """The context as log fields, omitting whatever is unset.

    Omitting rather than emitting nulls keeps log lines scannable and avoids
    implying that an anonymous request had an actor whose id happened to be
    null.
    """
    fields = {
        "correlation_id": _correlation_id.get(),
        "actor_id": _actor_id.get(),
        "actor_kind": _actor_kind.get(),
        "tenant_id": _tenant_id.get(),
        "investigation_id": _investigation_id.get(),
    }
    return {key: value for key, value in fields.items() if value is not None}
