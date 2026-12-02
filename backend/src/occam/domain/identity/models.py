"""Identity and authorisation.

Four roles and a scope set each. The separation that matters is between
*reading* an investigation and *acting* on one: an RCA system proposes
remediations, and the ability to approve one -- restarting a service, rolling
back a release -- is a materially different power from reading a report.

Scopes on a credential intersect with the role's scopes; they never union.
A union would make minting an API key a privilege-escalation primitive, since
anyone able to create a key could grant themselves anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from ...core.errors import PermissionDeniedError


class Role(StrEnum):
    """Ordered by authority, which `rank` exposes for comparison."""

    VIEWER = "viewer"
    RESPONDER = "responder"
    SRE = "sre"
    ADMIN = "admin"

    @property
    def rank(self) -> int:
        return {
            Role.VIEWER: 1,
            Role.RESPONDER: 2,
            Role.SRE: 3,
            Role.ADMIN: 4,
        }[self]

    def outranks_or_equals(self, other: Role) -> bool:
        return self.rank >= other.rank


class Scope(StrEnum):
    INCIDENTS_READ = "incidents:read"
    INCIDENTS_WRITE = "incidents:write"
    INVESTIGATIONS_READ = "investigations:read"
    INVESTIGATIONS_RUN = "investigations:run"
    REMEDIATIONS_PROPOSE = "remediations:propose"
    REMEDIATIONS_APPROVE = "remediations:approve"
    TELEMETRY_READ = "telemetry:read"
    TELEMETRY_INGEST = "telemetry:ingest"
    TOPOLOGY_WRITE = "topology:write"
    EVALUATION_READ = "evaluation:read"
    EVALUATION_RUN = "evaluation:run"
    AUDIT_READ = "audit:read"
    USERS_MANAGE = "users:manage"
    APIKEYS_MANAGE = "apikeys:manage"
    ORG_WRITE = "org:write"


_ROLE_SCOPES: dict[Role, frozenset[Scope]] = {
    Role.VIEWER: frozenset(
        {
            Scope.INCIDENTS_READ,
            Scope.INVESTIGATIONS_READ,
            Scope.TELEMETRY_READ,
            Scope.EVALUATION_READ,
        }
    ),
    Role.RESPONDER: frozenset(
        {
            Scope.INCIDENTS_READ,
            Scope.INCIDENTS_WRITE,
            Scope.INVESTIGATIONS_READ,
            Scope.INVESTIGATIONS_RUN,
            Scope.REMEDIATIONS_PROPOSE,
            Scope.TELEMETRY_READ,
            Scope.EVALUATION_READ,
        }
    ),
    # The only role that can approve a remediation. Proposing and approving
    # are deliberately separate: an on-call responder under pressure should
    # not be able to act on a diagnosis nobody else has looked at.
    Role.SRE: frozenset(
        {
            Scope.INCIDENTS_READ,
            Scope.INCIDENTS_WRITE,
            Scope.INVESTIGATIONS_READ,
            Scope.INVESTIGATIONS_RUN,
            Scope.REMEDIATIONS_PROPOSE,
            Scope.REMEDIATIONS_APPROVE,
            Scope.TELEMETRY_READ,
            Scope.TELEMETRY_INGEST,
            Scope.TOPOLOGY_WRITE,
            Scope.EVALUATION_READ,
            Scope.EVALUATION_RUN,
            Scope.AUDIT_READ,
        }
    ),
    Role.ADMIN: frozenset(Scope),
}


def scopes_for(role: Role) -> frozenset[Scope]:
    return _ROLE_SCOPES[role]


class PrincipalKind(StrEnum):
    USER = "user"
    API_KEY = "api_key"
    SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class Principal:
    """Whoever is making this request.

    A user token and an API key both resolve to one of these, so every
    downstream check -- scope, tenant, role rank -- applies identically
    regardless of how the caller arrived.
    """

    principal_id: str
    tenant_id: str
    kind: PrincipalKind
    role: Role
    email: str = ""
    name: str = ""
    granted_scopes: frozenset[Scope] = field(default_factory=frozenset)

    @property
    def effective_scopes(self) -> frozenset[Scope]:
        """Role scopes intersected with whatever the credential was granted.

        Intersection, never union. A union would let anyone holding
        `apikeys:manage` mint themselves `remediations:approve`, which is the
        one permission the whole role separation exists to protect.
        """
        role_scopes = scopes_for(self.role)
        if not self.granted_scopes:
            return role_scopes
        return role_scopes & self.granted_scopes

    def has(self, *required: Scope) -> bool:
        return set(required).issubset(self.effective_scopes)

    def require(self, *required: Scope) -> None:
        missing = sorted(set(required) - self.effective_scopes)
        if missing:
            raise PermissionDeniedError(
                "missing required permission",
                required=[scope.value for scope in missing],
                role=self.role.value,
            )

    def require_tenant(self, tenant_id: str) -> None:
        """Defence in depth only.

        Queries are tenant-leading, so reaching this means an earlier layer
        failed to filter. It raises rather than returning empty precisely so
        that the bug is loud.
        """
        if tenant_id != self.tenant_id:
            from ...core.errors import TenantIsolationError

            raise TenantIsolationError(
                "request would cross a tenant boundary",
                principal_tenant=self.tenant_id,
                requested_tenant=tenant_id,
            )

    @classmethod
    def system(cls, tenant_id: str) -> Principal:
        """For background workers acting on a tenant's behalf.

        Given ADMIN because a worker running a queued investigation needs the
        same reach as the person who queued it; it has no interactive surface
        of its own, so it cannot be used to escalate.
        """
        return cls(
            principal_id="system",
            tenant_id=tenant_id,
            kind=PrincipalKind.SYSTEM,
            role=Role.ADMIN,
            name="system",
        )
