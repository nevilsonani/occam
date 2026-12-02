"""Both telemetry stores must answer identically.

This is the test that lets the evaluation numbers mean anything. The harness
runs against the in-memory store because that keeps a full suite fast enough to
execute on every build -- but a measurement of the in-memory store is only a
measurement of the *deployed* system if the two agree.

So the same telemetry is loaded into both, the same queries are run against
both, and the answers are compared. Where they must differ (ordering of equal
values, floating-point accumulation) the comparison is on sets or with a
tolerance; where they must agree exactly, it is exact.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from occam.core.clock import system_clock
from occam.domain.telemetry.models import (
    Deploy,
    DeployStatus,
    LogEvent,
    MetricPoint,
    Severity,
    Span,
    SpanStatus,
)
from occam.domain.telemetry.templates import TemplateMiner
from occam.domain.telemetry.windows import TimeWindow
from occam.infrastructure.db import models as db
from occam.infrastructure.db.engine import create_all, dispose_engine, session_scope
from occam.infrastructure.telemetry.memory_store import InMemoryTelemetryStore
from occam.infrastructure.telemetry.sql_store import SqlTelemetryStore

ANCHOR = datetime(2026, 5, 14, 14, 0, tzinfo=UTC)
WINDOW = TimeWindow(start=ANCHOR, end=ANCHOR + timedelta(minutes=30))
BASELINE = WINDOW.baseline()
TENANT = "ten_conformance"

TOPOLOGY = {"checkout-svc": ["ledger-db", "pricing-svc"], "ledger-db": [], "pricing-svc": []}


def build_fixture() -> tuple[list[LogEvent], list[Deploy], list[Span], dict]:
    """One body of telemetry, shared by both stores."""
    miner = TemplateMiner()
    events: list[LogEvent] = []

    def emit(service: str, moment: datetime, severity: Severity, message: str) -> None:
        template = miner.add(message)
        events.append(
            LogEvent(
                event_id=f"log_{len(events):06d}",
                service=service,
                timestamp=moment,
                severity=severity,
                message=message,
                template_id=template.template_id,
            )
        )

    # Baseline traffic, then the same traffic plus a novel error.
    for minute in range(180):
        moment = BASELINE.start + timedelta(minutes=minute)
        for index in range(4):
            emit(
                "checkout-svc",
                moment + timedelta(seconds=index * 10),
                Severity.INFO,
                f"GET /api/orders 200 in {30 + index}ms",
            )
    for minute in range(30):
        moment = ANCHOR + timedelta(minutes=minute)
        for index in range(4):
            emit(
                "checkout-svc",
                moment + timedelta(seconds=index * 10),
                Severity.INFO,
                f"GET /api/orders 200 in {30 + index}ms",
            )
        if minute >= 5:
            for index in range(3):
                emit(
                    "checkout-svc",
                    moment + timedelta(seconds=index * 15),
                    Severity.ERROR,
                    f"ConnectionPoolTimeout after {5000 + index}ms",
                )

    deploys = [
        Deploy(
            deploy_id="dep_conformance_1",
            service="checkout-svc",
            version="v9.0.1",
            deployed_at=ANCHOR + timedelta(minutes=4),
            status=DeployStatus.SUCCEEDED,
            author="release-bot",
            change_summary="pool tuning",
        )
    ]
    spans = [
        Span(
            span_id=f"spn_{index:04d}",
            trace_id=f"trc_{index:04d}",
            service="checkout-svc",
            operation="handle_request",
            started_at=ANCHOR + timedelta(minutes=10, seconds=index),
            duration_ms=1000.0 + index,
            status=SpanStatus.ERROR,
        )
        for index in range(5)
    ]

    metrics: dict[tuple[str, str], list[MetricPoint]] = {}
    for metric, base in (("request_rate", 120.0), ("latency_p95_ms", 180.0)):
        points = []
        total_minutes = int((WINDOW.end - BASELINE.start).total_seconds() // 60)
        for minute in range(total_minutes):
            moment = BASELINE.start + timedelta(minutes=minute)
            points.append(MetricPoint(timestamp=moment, value=base + (minute % 7)))
        metrics[("checkout-svc", metric)] = points

    return events, deploys, spans, {"metrics": metrics, "templates": miner.templates}


@pytest.fixture
async def stores(tmp_path, monkeypatch):
    """The same telemetry, loaded into both implementations."""
    monkeypatch.setenv("OCCAM_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'conf.db'}")
    from occam.core.config import get_settings, reset_settings_cache

    reset_settings_cache()
    await dispose_engine()
    await create_all(get_settings())

    events, deploys, spans, extra = build_fixture()

    memory = InMemoryTelemetryStore()
    memory.set_dependencies(TENANT, TOPOLOGY)
    memory.add_logs(TENANT, events)
    for template in extra["templates"]:
        memory.register_template(TENANT, "checkout-svc", template)
    for deploy in deploys:
        memory.add_deploy(TENANT, deploy)
    for span in spans:
        memory.add_span(TENANT, span)
    for (service, metric), points in extra["metrics"].items():
        for point in points:
            memory.add_metric_point(TENANT, service, metric, point)

    async with session_scope(get_settings()) as session:
        now = system_clock().now()
        session.add(db.Tenant(id=TENANT, name="Conformance", slug="conf", created_at=now))
        # Parent before children: these tables are joined by raw foreign keys
        # without ORM relationships, so SQLAlchemy has no dependency edge to
        # order the inserts by.
        await session.flush()
        for name in TOPOLOGY:
            session.add(
                db.Service(id=f"svc_{name}", tenant_id=TENANT, name=name, created_at=now)
            )
        for caller, callees in TOPOLOGY.items():
            for callee in callees:
                session.add(
                    db.ServiceDependency(
                        id=f"dep_{caller}_{callee}",
                        tenant_id=TENANT,
                        caller=caller,
                        callee=callee,
                    )
                )
        await session.flush()
        for template in extra["templates"]:
            session.add(
                db.LogTemplate(
                    id=f"tpl_{template.template_id}",
                    tenant_id=TENANT,
                    service="checkout-svc",
                    template_key=template.template_id,
                    pattern=template.text,
                    example=template.example,
                    total_count=template.count,
                    first_seen_at=now,
                    last_seen_at=now,
                )
            )
        for event in events:
            session.add(
                db.LogEvent(
                    id=event.event_id,
                    tenant_id=TENANT,
                    service=event.service,
                    timestamp=event.timestamp,
                    severity=int(event.severity),
                    message=event.message,
                    template_key=event.template_id,
                )
            )
        for deploy in deploys:
            session.add(
                db.Deploy(
                    id=deploy.deploy_id,
                    tenant_id=TENANT,
                    service=deploy.service,
                    version=deploy.version,
                    deployed_at=deploy.deployed_at,
                    status=deploy.status.value,
                    author=deploy.author,
                    change_summary=deploy.change_summary,
                )
            )
        for span in spans:
            session.add(
                db.TraceSpan(
                    id=span.span_id,
                    tenant_id=TENANT,
                    trace_id=span.trace_id,
                    service=span.service,
                    operation=span.operation,
                    started_at=span.started_at,
                    duration_ms=span.duration_ms,
                    status=span.status.value,
                )
            )
        for (service, metric), points in extra["metrics"].items():
            for index, point in enumerate(points):
                session.add(
                    db.MetricSample(
                        id=f"met_{service}_{metric}_{index:05d}",
                        tenant_id=TENANT,
                        service=service,
                        metric=metric,
                        timestamp=point.timestamp,
                        value=point.value,
                    )
                )

    async with session_scope(get_settings()) as session:
        yield memory, SqlTelemetryStore(session)

    await dispose_engine()
    reset_settings_cache()


class TestConformance:
    async def test_template_counts_agree_exactly(self, stores):
        """Novelty and rate shift are both computed from these numbers.

        A discrepancy here makes every evaluation figure a statement about the
        wrong store.
        """
        memory, sql = stores
        a = {
            (item.template_id, item.count)
            for item in await memory.template_observations(TENANT, "checkout-svc", WINDOW)
        }
        b = {
            (item.template_id, item.count)
            for item in await sql.template_observations(TENANT, "checkout-svc", WINDOW)
        }
        assert a == b

    async def test_baseline_template_counts_agree(self, stores):
        memory, sql = stores
        a = {
            (item.template_id, item.count)
            for item in await memory.template_observations(TENANT, "checkout-svc", BASELINE)
        }
        b = {
            (item.template_id, item.count)
            for item in await sql.template_observations(TENANT, "checkout-svc", BASELINE)
        }
        assert a == b

    async def test_the_same_templates_are_novel_in_both(self, stores):
        """The decisive property, stated directly."""
        memory, sql = stores

        async def novel(store):
            incident = await store.template_observations(TENANT, "checkout-svc", WINDOW)
            baseline = await store.template_observations(TENANT, "checkout-svc", BASELINE)
            seen = {item.template_id for item in baseline}
            return {item.template_id for item in incident} - seen

        assert await novel(memory) == await novel(sql)
        assert await novel(memory), "the fixture must contain a novel template"

    async def test_log_search_totals_agree(self, stores):
        memory, sql = stores
        _, memory_total = await memory.search_logs(
            TENANT, WINDOW, service="checkout-svc", query="ConnectionPoolTimeout", limit=10
        )
        _, sql_total = await sql.search_logs(
            TENANT, WINDOW, service="checkout-svc", query="ConnectionPoolTimeout", limit=10
        )
        assert memory_total == sql_total > 0

    async def test_severity_filtering_agrees(self, stores):
        memory, sql = stores
        _, memory_total = await memory.search_logs(
            TENANT, WINDOW, min_severity=Severity.ERROR, limit=5
        )
        _, sql_total = await sql.search_logs(TENANT, WINDOW, min_severity=Severity.ERROR, limit=5)
        assert memory_total == sql_total > 0

    async def test_a_query_matching_nothing_agrees(self, stores):
        memory, sql = stores
        _, memory_total = await memory.search_logs(TENANT, WINDOW, query="zzz-no-such-text")
        _, sql_total = await sql.search_logs(TENANT, WINDOW, query="zzz-no-such-text")
        assert memory_total == sql_total == 0

    async def test_metric_series_agree(self, stores):
        memory, sql = stores
        a = await memory.metric_series(TENANT, "checkout-svc", "request_rate", WINDOW)
        b = await sql.metric_series(TENANT, "checkout-svc", "request_rate", WINDOW)
        assert a is not None and b is not None
        assert len(a.points) == len(b.points)
        assert a.mean() == pytest.approx(b.mean())
        assert a.peak() == pytest.approx(b.peak())

    async def test_metric_names_agree(self, stores):
        memory, sql = stores
        assert await memory.metric_names(TENANT, "checkout-svc") == await sql.metric_names(
            TENANT, "checkout-svc"
        )

    async def test_deploy_lookup_agrees(self, stores):
        memory, sql = stores
        a = [d.deploy_id for d in await memory.deploys(TENANT, WINDOW)]
        b = [d.deploy_id for d in await sql.deploys(TENANT, WINDOW)]
        assert sorted(a) == sorted(b) == ["dep_conformance_1"]

    async def test_service_health_agrees(self, stores):
        """Error rate drives triage, which decides what is even investigated."""
        memory, sql = stores
        a = {
            item.service: (item.error_count, item.request_count, item.novel_template_count)
            for item in await memory.service_health(TENANT, ["checkout-svc"], WINDOW)
        }
        b = {
            item.service: (item.error_count, item.request_count, item.novel_template_count)
            for item in await sql.service_health(TENANT, ["checkout-svc"], WINDOW)
        }
        assert a == b

    async def test_dependency_graphs_agree(self, stores):
        memory, sql = stores
        assert await memory.dependencies(TENANT) == await sql.dependencies(TENANT)

    async def test_service_lists_agree(self, stores):
        memory, sql = stores
        assert await memory.services(TENANT) == await sql.services(TENANT)

    async def test_failed_span_lookup_agrees(self, stores):
        memory, sql = stores
        a = {s.span_id for s in await memory.spans(TENANT, WINDOW, failed_only=True)}
        b = {s.span_id for s in await sql.spans(TENANT, WINDOW, failed_only=True)}
        assert a == b and a


class TestIsolationInBothStores:
    async def test_neither_store_returns_another_tenant_s_data(self, stores):
        memory, sql = stores
        for store in (memory, sql):
            observations = await store.template_observations(
                "ten_someone_else", "checkout-svc", WINDOW
            )
            assert observations == []
            _, total = await store.search_logs("ten_someone_else", WINDOW)
            assert total == 0
            assert await store.dependencies("ten_someone_else") == {}
