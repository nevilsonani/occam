"""An in-memory telemetry store.

Not a test double. This is the store the evaluation harness runs against: a
synthetic incident is generated into memory, investigated, and scored, with no
database in the loop. That keeps an evaluation run fast enough to execute on
every CI build rather than nightly, and it keeps the measured numbers free of
whatever the database happened to have in it.

The production SQL store implements the same port, and a conformance suite runs
the *same* assertions against both. Without that, "works in memory" and "works
in Postgres" drift until an evaluation result no longer says anything about the
deployed system.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict

from ...application.ports.telemetry_store import TelemetryStore
from ...domain.telemetry.models import (
    Deploy,
    LogEvent,
    MetricKind,
    MetricPoint,
    MetricSeries,
    ServiceHealth,
    Severity,
    Span,
    TemplateObservation,
)
from ...domain.telemetry.templates import Template
from ...domain.telemetry.windows import TimeWindow


class _ServiceLogs:
    """Log events for one service, kept sorted by timestamp.

    Sorted once at seal time rather than on every insert, because ingest is
    bulk and queries are many. The sort is what lets a window query binary-
    search its bounds instead of scanning every event -- which is the
    difference between the performance tests passing and the whole suite
    crawling on a 50,000-event incident.
    """

    __slots__ = ("_sealed", "_timestamps", "events")

    def __init__(self) -> None:
        self.events: list[LogEvent] = []
        self._timestamps: list[float] = []
        self._sealed = False

    def add(self, event: LogEvent) -> None:
        self.events.append(event)
        self._sealed = False

    def seal(self) -> None:
        if self._sealed:
            return
        self.events.sort(key=lambda event: event.timestamp)
        self._timestamps = [event.timestamp.timestamp() for event in self.events]
        self._sealed = True

    def in_window(self, window: TimeWindow) -> list[LogEvent]:
        self.seal()
        low = bisect_left(self._timestamps, window.start.timestamp())
        high = bisect_left(self._timestamps, window.end.timestamp())
        return self.events[low:high]


class InMemoryTelemetryStore(TelemetryStore):
    """Everything a tenant knows, in dictionaries."""

    def __init__(self) -> None:
        self._logs: dict[tuple[str, str], _ServiceLogs] = defaultdict(_ServiceLogs)
        self._templates: dict[tuple[str, str], dict[str, Template]] = defaultdict(dict)
        self._metrics: dict[tuple[str, str, str], list[MetricPoint]] = defaultdict(list)
        self._metric_meta: dict[tuple[str, str, str], tuple[MetricKind, str]] = {}
        self._deploys: dict[str, list[Deploy]] = defaultdict(list)
        self._spans: dict[str, list[Span]] = defaultdict(list)
        self._dependencies: dict[str, dict[str, list[str]]] = defaultdict(dict)
        self._services: dict[str, set[str]] = defaultdict(set)

    # -- Ingest -------------------------------------------------------------

    def add_log(self, tenant_id: str, event: LogEvent) -> None:
        self._logs[(tenant_id, event.service)].add(event)
        self._services[tenant_id].add(event.service)

    def add_logs(self, tenant_id: str, events: list[LogEvent]) -> None:
        for event in events:
            self.add_log(tenant_id, event)

    def register_template(self, tenant_id: str, service: str, template: Template) -> None:
        self._templates[(tenant_id, service)][template.template_id] = template

    def add_metric_point(
        self,
        tenant_id: str,
        service: str,
        metric: str,
        point: MetricPoint,
        *,
        kind: MetricKind = MetricKind.GAUGE,
        unit: str = "",
    ) -> None:
        key = (tenant_id, service, metric)
        self._metrics[key].append(point)
        self._metric_meta.setdefault(key, (kind, unit))
        self._services[tenant_id].add(service)

    def add_deploy(self, tenant_id: str, deploy: Deploy) -> None:
        self._deploys[tenant_id].append(deploy)
        self._services[tenant_id].add(deploy.service)

    def add_span(self, tenant_id: str, span: Span) -> None:
        self._spans[tenant_id].append(span)
        self._services[tenant_id].add(span.service)

    def set_dependencies(self, tenant_id: str, graph: dict[str, list[str]]) -> None:
        normalised: dict[str, list[str]] = {k: list(v) for k, v in graph.items()}
        # A service named only as a callee still exists. See the matching note
        # in the SQL store: the key set means "exists", not "has dependencies".
        for callees in graph.values():
            for callee in callees:
                normalised.setdefault(callee, [])
        self._dependencies[tenant_id] = normalised
        self._services[tenant_id].update(normalised)

    # -- Queries ------------------------------------------------------------

    async def template_observations(
        self, tenant_id: str, service: str, window: TimeWindow
    ) -> list[TemplateObservation]:
        """Counts per template, computed over the window rather than stored.

        Stored lifetime counts would be useless here: the whole comparison
        depends on counting the *same* template over two different windows.
        """
        events = self._logs[(tenant_id, service)].in_window(window)
        known = self._templates[(tenant_id, service)]

        counts: dict[str, int] = defaultdict(int)
        worst: dict[str, Severity] = {}
        examples: dict[str, str] = {}
        for event in events:
            template_id = event.template_id
            if template_id is None:
                continue
            counts[template_id] += 1
            if event.severity > worst.get(template_id, Severity.TRACE):
                worst[template_id] = event.severity
            examples.setdefault(template_id, event.message)

        return [
            TemplateObservation(
                template_id=template_id,
                service=service,
                count=count,
                window_seconds=window.duration_seconds,
                text=known[template_id].text if template_id in known else "",
                example=examples.get(template_id, ""),
                severity=worst.get(template_id, Severity.INFO),
            )
            for template_id, count in counts.items()
        ]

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
        services = [service] if service else sorted(self._services[tenant_id])
        needle = query.lower() if query else None

        matches: list[LogEvent] = []
        for name in services:
            for event in self._logs[(tenant_id, name)].in_window(window):
                if min_severity is not None and event.severity < min_severity:
                    continue
                if needle is not None and needle not in event.message.lower():
                    continue
                matches.append(event)

        matches.sort(key=lambda event: event.timestamp, reverse=True)
        return matches[:limit], len(matches)

    async def metric_series(
        self, tenant_id: str, service: str, metric: str, window: TimeWindow
    ) -> MetricSeries | None:
        key = (tenant_id, service, metric)
        points = self._metrics.get(key)
        if not points:
            return None

        points = sorted(points, key=lambda point: point.timestamp)
        stamps = [point.timestamp.timestamp() for point in points]
        low = bisect_left(stamps, window.start.timestamp())
        high = bisect_right(stamps, window.end.timestamp() - 1e-9)
        selected = tuple(points[low:high])

        kind, unit = self._metric_meta.get(key, (MetricKind.GAUGE, ""))
        return MetricSeries(
            service=service, metric=metric, kind=kind, points=selected, unit=unit
        )

    async def metric_names(self, tenant_id: str, service: str) -> list[str]:
        return sorted(
            metric
            for (owner, name, metric) in self._metrics
            if owner == tenant_id and name == service
        )

    async def deploys(
        self, tenant_id: str, window: TimeWindow, *, service: str | None = None
    ) -> list[Deploy]:
        return [
            deploy
            for deploy in self._deploys[tenant_id]
            if window.contains(deploy.deployed_at)
            and (service is None or deploy.service == service)
        ]

    async def service_health(
        self, tenant_id: str, services: list[str], window: TimeWindow
    ) -> list[ServiceHealth]:
        """Health derived from logs and the request-rate metric.

        Error *rate* needs a denominator. Logs give the numerator; the request
        count comes from the service's request metric where one exists, and
        falls back to the log volume where it does not. The fallback is a worse
        denominator, which is why `detect_error_rate_shift` has a minimum
        request floor rather than trusting whatever ratio comes out.
        """
        baseline = window.baseline()
        report: list[ServiceHealth] = []

        for service in services:
            events = self._logs[(tenant_id, service)].in_window(window)
            errors = [event for event in events if event.severity.is_problem]

            request_series = await self.metric_series(
                tenant_id, service, "request_rate", window
            )
            if request_series and not request_series.is_empty:
                requests = int(
                    request_series.mean() * max(window.duration_seconds / 60.0, 1.0)
                )
            else:
                requests = len(events)
            requests = max(requests, len(events))

            latency = await self.metric_series(tenant_id, service, "latency_p95_ms", window)
            p95 = latency.peak() if latency and not latency.is_empty else 0.0

            incident_templates = {
                observation.template_id
                for observation in await self.template_observations(tenant_id, service, window)
            }
            baseline_templates = {
                observation.template_id
                for observation in await self.template_observations(
                    tenant_id, service, baseline
                )
            }

            report.append(
                ServiceHealth(
                    service=service,
                    error_rate=len(errors) / requests if requests else 0.0,
                    request_count=requests,
                    p95_latency_ms=p95,
                    error_count=len(errors),
                    novel_template_count=len(incident_templates - baseline_templates),
                )
            )
        return report

    async def dependencies(self, tenant_id: str) -> dict[str, list[str]]:
        return {k: list(v) for k, v in self._dependencies[tenant_id].items()}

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
        from ...domain.telemetry.models import SpanStatus

        matches = [
            span
            for span in self._spans[tenant_id]
            if window.contains(span.started_at)
            and (service is None or span.service == service)
            and (trace_id is None or span.trace_id == trace_id)
            and (not failed_only or span.status is not SpanStatus.OK)
        ]
        matches.sort(key=lambda span: span.duration_ms, reverse=True)
        return matches[:limit]

    async def services(self, tenant_id: str) -> list[str]:
        return sorted(self._services[tenant_id])

    # -- Export -------------------------------------------------------------
    #
    # A generated case has to be loadable into a real database -- that is what
    # `occam demo` does. Exposing it properly keeps callers out of the private
    # dictionaries above, which would otherwise make every internal change a
    # breaking one.

    def export_logs(self, tenant_id: str, service: str) -> list[LogEvent]:
        store = self._logs[(tenant_id, service)]
        store.seal()
        return list(store.events)

    def export_metrics(
        self, tenant_id: str, service: str, metric: str
    ) -> list[MetricPoint]:
        return list(self._metrics.get((tenant_id, service, metric), []))

    def export_deploys(self, tenant_id: str) -> list[Deploy]:
        return list(self._deploys[tenant_id])

    def export_dependencies(self, tenant_id: str) -> dict[str, list[str]]:
        return {k: list(v) for k, v in self._dependencies[tenant_id].items()}
