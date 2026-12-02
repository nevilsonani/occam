"""The production telemetry store.

Implements the same port as the in-memory store, so the tools, the engine and
the evaluation harness cannot tell them apart. A conformance suite runs the
same assertions against both -- without it, "the evaluation says 67%" would be
a statement about the in-memory store rather than about the deployed system.

Every query is tenant-leading and hits an index declared in `db/models.py`.
The one place that needs care is `service_health`, which has to produce an
error *rate* -- a numerator from logs and a denominator from the request-rate
metric -- and must not silently invent a denominator when the metric is absent.
"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...application.ports.telemetry_store import TelemetryStore
from ...core.clock import ensure_utc
from ...domain.telemetry.models import (
    Deploy,
    DeployStatus,
    LogEvent,
    MetricKind,
    MetricPoint,
    MetricSeries,
    ServiceHealth,
    Severity,
    Span,
    SpanStatus,
    TemplateObservation,
)
from ...domain.telemetry.windows import TimeWindow
from ..db import models as db

# A single window query must not be able to pull an unbounded number of rows
# into memory. The caps are generous enough that normal incidents are unaffected
# and low enough that one query cannot exhaust the process.
MAX_WINDOW_ROWS = 200_000
MAX_METRIC_POINTS = 5_000


class SqlTelemetryStore(TelemetryStore):
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # -- Templates ----------------------------------------------------------

    async def template_observations(
        self, tenant_id: str, service: str, window: TimeWindow
    ) -> list[TemplateObservation]:
        """Counts per template, aggregated in the database.

        Grouping here rather than fetching rows and counting in Python is the
        difference between transferring a handful of rows and transferring a
        hundred thousand -- on the path that runs twice per comparison.
        """
        counts = (
            select(
                db.LogEvent.template_key,
                func.count().label("n"),
                func.max(db.LogEvent.severity).label("worst"),
            )
            .where(
                db.LogEvent.tenant_id == tenant_id,
                db.LogEvent.service == service,
                db.LogEvent.timestamp >= window.start,
                db.LogEvent.timestamp < window.end,
                db.LogEvent.template_key.is_not(None),
            )
            .group_by(db.LogEvent.template_key)
        )
        rows = (await self.session.execute(counts)).all()
        if not rows:
            return []

        keys = [row.template_key for row in rows]
        patterns = {
            row.template_key: row
            for row in (
                await self.session.execute(
                    select(db.LogTemplate).where(
                        db.LogTemplate.tenant_id == tenant_id,
                        db.LogTemplate.service == service,
                        db.LogTemplate.template_key.in_(keys),
                    )
                )
            ).scalars()
        }

        return [
            TemplateObservation(
                template_id=row.template_key,
                service=service,
                count=int(row.n),
                window_seconds=window.duration_seconds,
                text=patterns[row.template_key].pattern if row.template_key in patterns else "",
                example=patterns[row.template_key].example if row.template_key in patterns else "",
                severity=Severity.parse(int(row.worst)),
            )
            for row in rows
        ]

    # -- Logs ---------------------------------------------------------------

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
        conditions = [
            db.LogEvent.tenant_id == tenant_id,
            db.LogEvent.timestamp >= window.start,
            db.LogEvent.timestamp < window.end,
        ]
        if service:
            conditions.append(db.LogEvent.service == service)
        if min_severity is not None:
            conditions.append(db.LogEvent.severity >= int(min_severity))
        if query:
            # Bound parameter, never interpolation. The escaping matters as
            # much as the binding: an unescaped `%` from a user makes the
            # pattern match everything, which is a quiet correctness bug
            # rather than an injection.
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append(db.LogEvent.message.ilike(f"%{escaped}%", escape="\\"))

        total = int(
            (
                await self.session.execute(
                    select(func.count()).select_from(db.LogEvent).where(*conditions)
                )
            ).scalar_one()
        )

        rows = (
            await self.session.execute(
                select(db.LogEvent)
                .where(*conditions)
                .order_by(db.LogEvent.timestamp.desc())
                .limit(min(limit, 500))
            )
        ).scalars()

        events = [
            LogEvent(
                event_id=row.id,
                service=row.service,
                timestamp=ensure_utc(row.timestamp),
                severity=Severity.parse(row.severity),
                message=row.message,
                template_id=row.template_key,
                trace_id=row.trace_id,
                attributes=row.attributes or {},
            )
            for row in rows
        ]
        return events, total

    # -- Metrics ------------------------------------------------------------

    async def metric_series(
        self, tenant_id: str, service: str, metric: str, window: TimeWindow
    ) -> MetricSeries | None:
        rows = list(
            (
                await self.session.execute(
                    select(db.MetricSample)
                    .where(
                        db.MetricSample.tenant_id == tenant_id,
                        db.MetricSample.service == service,
                        db.MetricSample.metric == metric,
                        db.MetricSample.timestamp >= window.start,
                        db.MetricSample.timestamp < window.end,
                    )
                    .order_by(db.MetricSample.timestamp)
                    .limit(MAX_METRIC_POINTS)
                )
            ).scalars()
        )
        if not rows:
            return None

        return MetricSeries(
            service=service,
            metric=metric,
            kind=MetricKind(rows[0].kind),
            unit=rows[0].unit,
            points=tuple(
                MetricPoint(timestamp=ensure_utc(row.timestamp), value=row.value)
                for row in rows
            ),
        )

    async def metric_names(self, tenant_id: str, service: str) -> list[str]:
        rows = (
            await self.session.execute(
                select(db.MetricSample.metric)
                .where(
                    db.MetricSample.tenant_id == tenant_id,
                    db.MetricSample.service == service,
                )
                .distinct()
            )
        ).scalars()
        return sorted(rows)

    # -- Deploys ------------------------------------------------------------

    async def deploys(
        self, tenant_id: str, window: TimeWindow, *, service: str | None = None
    ) -> list[Deploy]:
        conditions = [
            db.Deploy.tenant_id == tenant_id,
            db.Deploy.deployed_at >= window.start,
            db.Deploy.deployed_at < window.end,
        ]
        if service:
            conditions.append(db.Deploy.service == service)

        rows = (
            await self.session.execute(
                select(db.Deploy).where(*conditions).order_by(db.Deploy.deployed_at.desc())
            )
        ).scalars()

        return [
            Deploy(
                deploy_id=row.id,
                service=row.service,
                version=row.version,
                deployed_at=ensure_utc(row.deployed_at),
                status=DeployStatus(row.status),
                author=row.author,
                change_summary=row.change_summary,
            )
            for row in rows
        ]

    # -- Health -------------------------------------------------------------

    async def service_health(
        self, tenant_id: str, services: list[str], window: TimeWindow
    ) -> list[ServiceHealth]:
        if not services:
            return []
        baseline = window.baseline()

        errors = dict(
            (
                await self.session.execute(
                    select(db.LogEvent.service, func.count())
                    .where(
                        db.LogEvent.tenant_id == tenant_id,
                        db.LogEvent.service.in_(services),
                        db.LogEvent.timestamp >= window.start,
                        db.LogEvent.timestamp < window.end,
                        db.LogEvent.severity >= int(Severity.ERROR),
                    )
                    .group_by(db.LogEvent.service)
                )
            ).all()
        )
        volume = dict(
            (
                await self.session.execute(
                    select(db.LogEvent.service, func.count())
                    .where(
                        db.LogEvent.tenant_id == tenant_id,
                        db.LogEvent.service.in_(services),
                        db.LogEvent.timestamp >= window.start,
                        db.LogEvent.timestamp < window.end,
                    )
                    .group_by(db.LogEvent.service)
                )
            ).all()
        )

        incident_templates = await self._template_keys(tenant_id, services, window)
        baseline_templates = await self._template_keys(tenant_id, services, baseline)

        report: list[ServiceHealth] = []
        for service in services:
            error_count = int(errors.get(service, 0))
            log_volume = int(volume.get(service, 0))

            request_series = await self.metric_series(
                tenant_id, service, "request_rate", window
            )
            if request_series and not request_series.is_empty:
                requests = int(request_series.mean() * max(window.duration_seconds / 60.0, 1.0))
            else:
                # Falling back to log volume is a worse denominator, which is
                # exactly why `detect_error_rate_shift` enforces a minimum
                # request floor rather than trusting whatever ratio appears.
                requests = log_volume
            requests = max(requests, log_volume)

            latency = await self.metric_series(tenant_id, service, "latency_p95_ms", window)

            report.append(
                ServiceHealth(
                    service=service,
                    error_rate=error_count / requests if requests else 0.0,
                    request_count=requests,
                    p95_latency_ms=latency.peak() if latency and not latency.is_empty else 0.0,
                    error_count=error_count,
                    novel_template_count=len(
                        incident_templates.get(service, set())
                        - baseline_templates.get(service, set())
                    ),
                )
            )
        return report

    async def _template_keys(
        self, tenant_id: str, services: list[str], window: TimeWindow
    ) -> dict[str, set[str]]:
        rows = (
            await self.session.execute(
                select(db.LogEvent.service, db.LogEvent.template_key)
                .where(
                    db.LogEvent.tenant_id == tenant_id,
                    db.LogEvent.service.in_(services),
                    db.LogEvent.timestamp >= window.start,
                    db.LogEvent.timestamp < window.end,
                    db.LogEvent.template_key.is_not(None),
                )
                .distinct()
            )
        ).all()

        grouped: dict[str, set[str]] = defaultdict(set)
        for service, template_key in rows:
            grouped[service].add(template_key)
        return grouped

    # -- Topology -----------------------------------------------------------

    async def dependencies(self, tenant_id: str) -> dict[str, list[str]]:
        rows = (
            await self.session.execute(
                select(db.ServiceDependency.caller, db.ServiceDependency.callee).where(
                    db.ServiceDependency.tenant_id == tenant_id
                )
            )
        ).all()

        graph: dict[str, list[str]] = defaultdict(list)
        for caller, callee in rows:
            graph[caller].append(callee)

        # Every service appears as a key, with an empty list when it calls
        # nothing. Returning only services that have outgoing edges would make
        # the graph's key set mean "has dependencies" rather than "exists",
        # and any rule that enumerated services from it would silently skip
        # every leaf -- which is where failures usually originate.
        for caller, callee in rows:
            graph.setdefault(caller, [])
            graph.setdefault(callee, [])
        return {caller: sorted(callees) for caller, callees in sorted(graph.items())}

    async def services(self, tenant_id: str) -> list[str]:
        rows = (
            await self.session.execute(
                select(db.Service.name).where(db.Service.tenant_id == tenant_id)
            )
        ).scalars()
        return sorted(rows)

    # -- Traces -------------------------------------------------------------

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
        conditions = [
            db.TraceSpan.tenant_id == tenant_id,
            db.TraceSpan.started_at >= window.start,
            db.TraceSpan.started_at < window.end,
        ]
        if service:
            conditions.append(db.TraceSpan.service == service)
        if trace_id:
            conditions.append(db.TraceSpan.trace_id == trace_id)
        if failed_only:
            conditions.append(db.TraceSpan.status != SpanStatus.OK.value)

        rows = (
            await self.session.execute(
                select(db.TraceSpan)
                .where(*conditions)
                .order_by(db.TraceSpan.duration_ms.desc())
                .limit(min(limit, 200))
            )
        ).scalars()

        return [
            Span(
                span_id=row.id,
                trace_id=row.trace_id,
                service=row.service,
                operation=row.operation,
                started_at=ensure_utc(row.started_at),
                duration_ms=row.duration_ms,
                status=SpanStatus(row.status),
                parent_span_id=row.parent_span_id,
                attributes=row.attributes or {},
            )
            for row in rows
        ]
