"""The telemetry query port.

Eight queries. Everything the tools can ask, and therefore everything an
investigation can ever learn.

Keeping this deliberately narrow is a design choice, not an omission. A wide
port would let a tool reach for data the evaluation harness cannot reproduce,
and an investigation that depends on an unreproducible query is one whose
citations cannot be re-executed.

Every method takes `tenant_id` first. Not because it is convenient, but because
a signature that makes it impossible to forget is a better control than a
convention that says not to.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ...domain.telemetry.models import (
    Deploy,
    LogEvent,
    MetricSeries,
    ServiceHealth,
    Severity,
    Span,
    TemplateObservation,
)
from ...domain.telemetry.windows import TimeWindow


class TelemetryStore(ABC):
    """Read-only access to a tenant's telemetry."""

    @abstractmethod
    async def template_observations(
        self, tenant_id: str, service: str, window: TimeWindow
    ) -> list[TemplateObservation]:
        """Per-template counts for a service over a window.

        The unit of both novelty and rate-shift detection. Called twice per
        comparison -- once for the incident, once for the baseline.
        """

    @abstractmethod
    async def search_logs(
        self,
        tenant_id: str,
        window: TimeWindow,
        *,
        service: str | None = None,
        query: str | None = None,
        min_severity: Severity | None = None,
        limit: int = 50,
    ) -> tuple[list[LogEvent], int]:
        """Matching log lines, and the total that matched.

        Returns the total separately from the page so a truncated result can
        say so. An agent that sees 20 rows and does not know 20,000 matched
        will conclude the wrong thing about scale.
        """

    @abstractmethod
    async def metric_series(
        self, tenant_id: str, service: str, metric: str, window: TimeWindow
    ) -> MetricSeries | None:
        ...

    @abstractmethod
    async def metric_names(self, tenant_id: str, service: str) -> list[str]:
        """Which metrics exist for a service.

        Needed so the anomaly sweep can check everything rather than only the
        metrics someone remembered to hard-code.
        """

    @abstractmethod
    async def deploys(
        self, tenant_id: str, window: TimeWindow, *, service: str | None = None
    ) -> list[Deploy]:
        ...

    @abstractmethod
    async def service_health(
        self, tenant_id: str, services: list[str], window: TimeWindow
    ) -> list[ServiceHealth]:
        ...

    @abstractmethod
    async def dependencies(self, tenant_id: str) -> dict[str, list[str]]:
        """The service graph as `caller -> [callees]`.

        Direction matters and is easy to get backwards: a failure propagates
        from callee to caller, so the *callee* is the suspect when the caller
        is in pain.
        """

    @abstractmethod
    async def spans(
        self,
        tenant_id: str,
        window: TimeWindow,
        *,
        service: str | None = None,
        trace_id: str | None = None,
        failed_only: bool = False,
        limit: int = 50,
    ) -> list[Span]:
        ...

    async def services(self, tenant_id: str) -> list[str]:
        """Every service known to this tenant.

        Defaulted from the dependency graph so an implementation only has to
        override it when it has a cheaper source.
        """
        graph = await self.dependencies(tenant_id)
        known = set(graph)
        for callees in graph.values():
            known.update(callees)
        return sorted(known)
