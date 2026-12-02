"""Request-scoped dependencies.

Where a credential becomes a `Principal`, and where a session becomes a set of
repositories. Both resolve once per request.

Authentication accepts either a bearer token or an API key and produces the
same `Principal` from both, so every downstream check applies identically
regardless of how the caller arrived.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..application.ports.repositories import IncidentRepository, InvestigationRepository
from ..application.ports.telemetry_store import TelemetryStore
from ..core.clock import Clock, system_clock
from ..core.config import Settings, get_settings
from ..core.context import bind_context
from ..core.errors import AuthenticationError
from ..domain.identity.models import Principal, PrincipalKind, Role, Scope
from ..infrastructure.db import models as db
from ..infrastructure.db.engine import get_session_factory
from ..infrastructure.repositories.incidents import (
    SqlIncidentRepository,
    SqlInvestigationRepository,
)
from ..infrastructure.security.credentials import (
    TokenType,
    decode_token,
    parse_api_key,
    verify_api_key,
)
from ..infrastructure.telemetry.sql_store import SqlTelemetryStore


def settings_dependency() -> Settings:
    return get_settings()


def clock_dependency() -> Clock:
    return system_clock()


async def session_dependency() -> AsyncIterator[AsyncSession]:
    """One transactional session per request.

    Commit on success, roll back on any exception. Handlers therefore never
    commit explicitly, which means a handler that raises half way cannot leave
    a partial write behind.
    """
    factory = get_session_factory()
    session = factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


@dataclass(slots=True)
class Repositories:
    incidents: IncidentRepository
    investigations: InvestigationRepository
    telemetry: TelemetryStore


def repositories_dependency(
    session: AsyncSession = Depends(session_dependency),
    clock: Clock = Depends(clock_dependency),
) -> Repositories:
    return Repositories(
        incidents=SqlIncidentRepository(session, clock),
        investigations=SqlInvestigationRepository(session, clock),
        telemetry=SqlTelemetryStore(session),
    )


async def _principal_from_token(
    token: str, session: AsyncSession, settings: Settings
) -> Principal:
    payload = decode_token(
        token, secret_key=settings.secret_key, expected_type=TokenType.ACCESS
    )
    user = (
        await session.execute(
            select(db.User).where(
                db.User.id == payload["sub"], db.User.tenant_id == payload["tid"]
            )
        )
    ).scalar_one_or_none()

    if user is None or not user.is_active:
        raise AuthenticationError("invalid or expired credentials")

    # The token carries the version it was minted against. A password change
    # bumps the stored one, invalidating every token already issued -- including
    # on devices the user no longer controls.
    if int(payload.get("tv", 0)) != user.token_version:
        raise AuthenticationError("invalid or expired credentials")

    return Principal(
        principal_id=user.id,
        tenant_id=user.tenant_id,
        kind=PrincipalKind.USER,
        role=Role(user.role),
        email=user.email,
        name=user.name,
    )


async def _principal_from_api_key(
    raw_key: str, session: AsyncSession, clock: Clock
) -> Principal:
    prefix = parse_api_key(raw_key)
    if prefix is None:
        raise AuthenticationError("invalid or expired credentials")

    record = (
        await session.execute(select(db.ApiKey).where(db.ApiKey.prefix == prefix))
    ).scalar_one_or_none()

    # Same error for unknown prefix, wrong secret and revoked key: a
    # distinguishable response tells an attacker which half to keep guessing.
    if record is None or record.revoked_at is not None:
        raise AuthenticationError("invalid or expired credentials")
    if not verify_api_key(raw_key, record.key_hash):
        raise AuthenticationError("invalid or expired credentials")

    record.last_used_at = clock.now()

    granted = frozenset(Scope(value) for value in (record.scopes or []) if value in set(Scope))
    return Principal(
        principal_id=record.id,
        tenant_id=record.tenant_id,
        kind=PrincipalKind.API_KEY,
        role=Role(record.role),
        name=record.name,
        granted_scopes=granted,
    )


async def principal_dependency(
    request: Request,
    session: AsyncSession = Depends(session_dependency),
    settings: Settings = Depends(settings_dependency),
    clock: Clock = Depends(clock_dependency),
) -> Principal:
    """Resolve the caller, or raise 401.

    Binds the resolved identity into the logging context so every line for the
    rest of the request carries it.
    """
    api_key = request.headers.get("X-API-Key")
    if api_key:
        principal = await _principal_from_api_key(api_key, session, clock)
    else:
        header = request.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise AuthenticationError("invalid or expired credentials")
        principal = await _principal_from_token(token, session, settings)

    bind_context(
        correlation_id=getattr(request.state, "correlation_id", None),
        actor_id=principal.principal_id,
        actor_kind=principal.kind.value,
        tenant_id=principal.tenant_id,
    )
    return principal


def requires(*scopes: Scope):
    """A dependency factory asserting scopes on a route.

    The route declares what it needs and the service re-checks its own. A route
    wired with the wrong dependency is then a bug rather than an escalation.
    """

    async def _check(principal: Principal = Depends(principal_dependency)) -> Principal:
        principal.require(*scopes)
        return principal

    return _check
