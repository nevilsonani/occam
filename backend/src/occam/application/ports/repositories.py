"""Repository ports.

Narrow on purpose. The application layer needs to open an incident, persist a
finished investigation and read both back; anything wider would let a service
reach for data the evaluation harness cannot reproduce.

Each method takes `tenant_id` explicitly. A reader that cannot be called
without naming the tenant is a better isolation control than a convention that
says to remember it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

from ...domain.investigation.models import Investigation
from ...domain.telemetry.windows import TimeWindow


@dataclass(slots=True)
class IncidentRecord:
    incident_id: str
    tenant_id: str
    title: str
    symptom: str
    status: str
    severity: str
    window: TimeWindow
    affected_services: list[str]
    opened_by: str
    opened_at: datetime
    resolved_at: datetime | None = None
    confirmed_cause_class: str | None = None
    confirmed_service: str | None = None
    confirmed_by: str | None = None
    investigation_ids: list[str] = field(default_factory=list)


class IncidentRepository(ABC):
    @abstractmethod
    async def create(self, record: IncidentRecord) -> IncidentRecord: ...

    @abstractmethod
    async def get(self, tenant_id: str, incident_id: str) -> IncidentRecord | None:
        """Returns None for another tenant's id.

        None rather than raising, so the API layer turns it into a 404 -- a
        403 would confirm the id exists and hand an attacker an inventory.
        """

    @abstractmethod
    async def list(
        self, tenant_id: str, *, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[list[IncidentRecord], int]: ...

    @abstractmethod
    async def confirm_cause(
        self,
        tenant_id: str,
        incident_id: str,
        *,
        cause_class: str,
        service: str,
        confirmed_by: str,
    ) -> IncidentRecord:
        """Record what a human decided the cause actually was.

        The only real-world ground truth a deployment ever gets. Without it,
        production accuracy is unmeasurable and the only numbers available are
        from synthetic cases.
        """


class InvestigationRepository(ABC):
    @abstractmethod
    async def save(self, investigation: Investigation) -> Investigation:
        """Persist a finished investigation and its whole trajectory."""

    @abstractmethod
    async def get(self, tenant_id: str, investigation_id: str) -> Investigation | None: ...

    @abstractmethod
    async def list_for_incident(
        self, tenant_id: str, incident_id: str
    ) -> list[Investigation]: ...

    @abstractmethod
    async def recent(
        self, tenant_id: str, *, limit: int = 20, offset: int = 0
    ) -> tuple[list[Investigation], int]: ...
