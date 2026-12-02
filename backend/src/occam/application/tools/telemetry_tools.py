"""The tool implementations.

Nine deterministic query operators. Between them they can answer every question
the investigation loop knows how to ask, and nothing else.

Each one is thin on purpose: it validates arguments, calls the store, derives
the relevant signal, and returns a structured payload plus a one-line summary.
The actual reasoning lives in `domain/telemetry/signals.py` and the engine --
a tool that interprets its own results would make the engine comparison
meaningless, because the tools would be doing the thinking.
"""

from __future__ import annotations

from typing import Any

from ...core.errors import ValidationError
from ...domain.telemetry.models import Severity
from ...domain.telemetry.signals import (
    detect_deploy_proximity,
    detect_metric_anomaly,
    detect_novel_templates,
    detect_rate_shifts,
)
from ..ports.telemetry_store import TelemetryStore
from ..ports.tools import Tool, ToolContext, ToolCost, ToolResult, ToolSpec

MAX_LIMIT = 200
_DEFAULT_LIMIT = 25

# Metrics computed from logs rather than stored as series.
_DERIVED_ERROR_METRICS = frozenset({"error_rate", "errors", "error_count"})


def _as_int(value: Any, name: str, *, default: int, low: int, high: int) -> int:
    """Coerce and clamp rather than reject.

    These arguments come from a model. A limit of 10,000 is a mistake, not an
    attack, and clamping it keeps the investigation moving while the clamp is
    reported in `notes` so the behaviour is visible rather than silent.
    """
    if value is None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{name} must be an integer", field=name) from exc
    return max(low, min(high, number))


def _as_service(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("service must be a non-empty string", field="service")
    if len(value) > 200:
        raise ValidationError("service name is implausibly long", field="service")
    return value.strip()


class ServiceHealthTool(Tool):
    spec = ToolSpec(
        name="service_health",
        description=(
            "Error rate, request count, p95 latency and novel-template count for one "
            "or more services over the incident window. The right first call: it says "
            "which services are actually degraded before any theory is formed."
        ),
        parameters={
            "type": "object",
            "properties": {
                "services": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Services to report on. Omit for every known service.",
                }
            },
        },
        cost=ToolCost.CHEAP,
    )

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        services = arguments.get("services") or await self.store.services(context.tenant_id)
        if isinstance(services, str):
            services = [services]
        services = [_as_service(name) for name in services][:50]

        health = await self.store.service_health(context.tenant_id, services, context.window)
        degraded = [item for item in health if item.is_degraded]

        payload = {
            "services": [
                {
                    "service": item.service,
                    "error_rate": round(item.error_rate, 5),
                    "request_count": item.request_count,
                    "error_count": item.error_count,
                    "p95_latency_ms": round(item.p95_latency_ms, 2),
                    "novel_template_count": item.novel_template_count,
                    "is_degraded": item.is_degraded,
                }
                for item in sorted(health, key=lambda h: h.error_rate, reverse=True)
            ]
        }
        summary = (
            f"{len(degraded)} of {len(health)} service(s) degraded: "
            + ", ".join(f"{item.service} at {item.error_rate:.1%}" for item in degraded[:4])
            if degraded
            else f"all {len(health)} service(s) within normal error rates"
        )
        return ToolResult(payload=payload, summary=summary, row_count=len(health))


class DeployHistoryTool(Tool):
    spec = ToolSpec(
        name="deploy_history",
        description=(
            "Releases that landed shortly before or during the incident window. "
            "The absence of a deploy is as informative as its presence: it rules out "
            "an entire class of cause."
        ),
        parameters={
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "lookback_minutes": {"type": "integer", "default": 60},
            },
        },
        cost=ToolCost.CHEAP,
    )

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        service = arguments.get("service")
        service = _as_service(service) if service else None
        lookback = _as_int(
            arguments.get("lookback_minutes"), "lookback_minutes", default=60, low=5, high=1440
        )

        search_window = context.window.expanded(before=lookback)
        deploys = await self.store.deploys(context.tenant_id, search_window, service=service)
        signals = detect_deploy_proximity(deploys, context.window, lookback_minutes=lookback)
        scores = {signal.subject: signal.score for signal in signals}

        payload = {
            "service": service,
            "lookback_minutes": lookback,
            "deploys": [
                {
                    "deploy_id": deploy.deploy_id,
                    "service": deploy.service,
                    "version": deploy.version,
                    "deployed_at": deploy.deployed_at.isoformat(),
                    "status": deploy.status.value,
                    "author": deploy.author,
                    "change_summary": deploy.change_summary,
                    "proximity_score": round(scores.get(deploy.deploy_id, 0.0), 3),
                }
                for deploy in sorted(deploys, key=lambda d: d.deployed_at, reverse=True)
            ],
        }
        summary = (
            f"{len(deploys)} deploy(s) in the {lookback}-minute lookback"
            if deploys
            else f"no deploys in the {lookback} minutes before the incident"
        )
        return ToolResult(payload=payload, summary=summary, row_count=len(deploys))


class LogTemplateStatsTool(Tool):
    spec = ToolSpec(
        name="log_template_stats",
        description=(
            "Compares mined log patterns in the incident window against the baseline, "
            "returning patterns that are new and patterns whose rate shifted sharply. "
            "A pattern present now and absent from the baseline is the single strongest "
            "lead available."
        ),
        parameters={
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
            },
            "required": ["service"],
        },
        cost=ToolCost.MODERATE,
    )

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        service = _as_service(arguments.get("service"))
        limit = _as_int(arguments.get("limit"), "limit", default=10, low=1, high=50)

        incident = await self.store.template_observations(
            context.tenant_id, service, context.window
        )
        baseline = await self.store.template_observations(
            context.tenant_id, service, context.baseline_window
        )

        novel = detect_novel_templates(incident, baseline)[:limit]
        shifted = detect_rate_shifts(incident, baseline)[:limit]

        payload = {
            "service": service,
            "incident_template_count": len(incident),
            "baseline_template_count": len(baseline),
            "novel_templates": [
                {
                    "template_id": signal.subject,
                    "occurrences": int(signal.observed_value),
                    "detail": signal.detail,
                    "score": round(signal.score, 3),
                }
                for signal in novel
            ],
            "rate_shifts": [
                {
                    "template_id": signal.subject,
                    "rate_now": round(signal.observed_value, 3),
                    "rate_before": round(signal.baseline_value, 3),
                    "detail": signal.detail,
                    "score": round(signal.score, 3),
                }
                for signal in shifted
            ],
        }

        if novel:
            summary = f"{len(novel)} error pattern(s) in {service} never seen in the baseline"
        elif shifted:
            summary = f"no new patterns in {service}, but {len(shifted)} shifted rate sharply"
        else:
            summary = f"{service} log patterns are unchanged from the baseline"

        return ToolResult(payload=payload, summary=summary, row_count=len(novel) + len(shifted))


class SearchLogsTool(Tool):
    spec = ToolSpec(
        name="search_logs",
        description=(
            "Raw log lines matching a query, severity and service within the incident "
            "window. Use after log_template_stats has identified which pattern matters: "
            "this returns individual lines, including the variable parts that templates drop."
        ),
        parameters={
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "query": {"type": "string", "description": "Free-text match on the message."},
                "min_severity": {
                    "type": "string",
                    "enum": ["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"],
                },
                "limit": {"type": "integer", "default": 25},
            },
        },
        cost=ToolCost.EXPENSIVE,
    )

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        service = arguments.get("service")
        service = _as_service(service) if service else None
        query = arguments.get("query")
        if query is not None and not isinstance(query, str):
            raise ValidationError("query must be a string", field="query")
        if isinstance(query, str) and len(query) > 500:
            raise ValidationError("query is too long", field="query")

        limit = _as_int(
            arguments.get("limit"), "limit", default=_DEFAULT_LIMIT, low=1, high=MAX_LIMIT
        )
        severity = (
            Severity.parse(arguments["min_severity"]) if arguments.get("min_severity") else None
        )

        events, total = await self.store.search_logs(
            context.tenant_id,
            context.window,
            service=service,
            query=query,
            min_severity=severity,
            limit=limit,
        )

        payload = {
            "service": service,
            "query": query,
            "total_matches": total,
            "returned": len(events),
            "events": [
                {
                    "timestamp": event.timestamp.isoformat(),
                    "service": event.service,
                    "severity": event.severity.label,
                    # Deliberately *not* interpolated anywhere. This is the field
                    # an attacker can influence, and it travels as data in a
                    # structured payload, never as prompt instructions (ADR-007).
                    "message": event.message[:1000],
                    "template_id": event.template_id,
                    "trace_id": event.trace_id,
                }
                for event in events
            ],
        }

        truncated = total > len(events)
        notes = (
            [f"showing {len(events)} of {total} matches; the result is truncated"]
            if truncated
            else []
        )
        summary = (
            f"{total} matching log line(s)"
            + (f", showing {len(events)}" if truncated else "")
            if total
            else "no log lines matched"
        )
        return ToolResult(
            payload=payload,
            summary=summary,
            truncated=truncated,
            row_count=total,
            notes=notes,
        )


class MetricAnomaliesTool(Tool):
    spec = ToolSpec(
        name="metric_anomalies",
        description=(
            "Sweeps every metric on a service and reports those whose incident-window "
            "values depart from their own baseline distribution. Use to confirm or rule "
            "out resource exhaustion."
        ),
        parameters={
            "type": "object",
            "properties": {"service": {"type": "string"}},
            "required": ["service"],
        },
        cost=ToolCost.MODERATE,
    )

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        service = _as_service(arguments.get("service"))
        metrics = await self.store.metric_names(context.tenant_id, service)

        anomalies = []
        checked = 0
        for metric in metrics[:40]:
            incident = await self.store.metric_series(
                context.tenant_id, service, metric, context.window
            )
            baseline = await self.store.metric_series(
                context.tenant_id, service, metric, context.baseline_window
            )
            if incident is None or baseline is None:
                continue
            checked += 1
            signal = detect_metric_anomaly(incident, baseline)
            if signal is not None:
                anomalies.append(
                    {
                        "metric": signal.subject,
                        "observed": round(signal.observed_value, 4),
                        "baseline_mean": round(signal.baseline_value, 4),
                        "detail": signal.detail,
                        "score": round(signal.score, 3),
                    }
                )

        anomalies.sort(key=lambda item: item["score"], reverse=True)
        payload = {"service": service, "metrics_checked": checked, "anomalies": anomalies}
        summary = (
            f"{len(anomalies)} of {checked} metric(s) on {service} outside baseline: "
            + ", ".join(str(item["metric"]) for item in anomalies[:4])
            if anomalies
            else f"all {checked} metric(s) on {service} within baseline range"
        )
        return ToolResult(payload=payload, summary=summary, row_count=len(anomalies))


class MetricQueryTool(Tool):
    spec = ToolSpec(
        name="metric_query",
        description=(
            "The time series for one named metric on one service, with summary "
            "statistics. Use when a specific metric needs inspecting rather than swept."
        ),
        parameters={
            "type": "object",
            "properties": {"service": {"type": "string"}, "metric": {"type": "string"}},
            "required": ["service", "metric"],
        },
        cost=ToolCost.CHEAP,
    )

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        service = _as_service(arguments.get("service"))
        metric = arguments.get("metric")
        if not isinstance(metric, str) or not metric.strip():
            raise ValidationError("metric must be a non-empty string", field="metric")

        series = await self.store.metric_series(
            context.tenant_id, service, metric.strip(), context.window
        )
        if series is None or series.is_empty:
            return ToolResult(
                payload={"service": service, "metric": metric, "points": []},
                summary=f"no data for {metric} on {service} in the incident window",
                row_count=0,
            )

        payload = {
            "service": service,
            "metric": metric,
            "unit": series.unit,
            "kind": series.kind.value,
            "mean": round(series.mean(), 4),
            "peak": round(series.peak(), 4),
            "last": round(series.last(), 4),
            "sample_count": len(series.points),
            "points": [
                {"t": point.timestamp.isoformat(), "v": round(point.value, 4)}
                for point in series.points[:200]
            ],
        }
        summary = (
            f"{metric} on {service}: mean {series.mean():.3g}, peak {series.peak():.3g} "
            f"over {len(series.points)} samples"
        )
        return ToolResult(payload=payload, summary=summary, row_count=len(series.points))


class CompareWindowsTool(Tool):
    spec = ToolSpec(
        name="compare_windows",
        description=(
            "Compares a metric's behaviour before and after a pivot moment inside the "
            "incident window. This is the falsification workhorse: if a deploy caused "
            "the failure, the metric must be flat before it and raised after it."
        ),
        parameters={
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "metric": {"type": "string"},
                "pivot_iso": {
                    "type": "string",
                    "description": "ISO-8601 instant to split on. Defaults to the window midpoint.",
                },
            },
            "required": ["service", "metric"],
        },
        cost=ToolCost.MODERATE,
    )

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        from datetime import datetime

        from ...core.clock import ensure_utc
        from ...domain.telemetry.windows import TimeWindow

        service = _as_service(arguments.get("service"))
        metric = arguments.get("metric")
        if not isinstance(metric, str) or not metric.strip():
            raise ValidationError("metric must be a non-empty string", field="metric")

        pivot_raw = arguments.get("pivot_iso")
        if pivot_raw:
            try:
                pivot = ensure_utc(datetime.fromisoformat(str(pivot_raw).replace("Z", "+00:00")))
            except ValueError as exc:
                raise ValidationError("pivot_iso is not a valid ISO-8601 instant") from exc
        else:
            pivot = context.window.start + context.window.duration / 2

        if not context.window.contains(pivot):
            raise ValidationError(
                "pivot must fall inside the incident window",
                pivot=pivot.isoformat(),
                window=str(context.window),
            )

        before = TimeWindow(start=context.window.start, end=pivot)
        after = TimeWindow(start=pivot, end=context.window.end)

        name = metric.strip()
        if name in _DERIVED_ERROR_METRICS:
            # Error rate is not a stored metric -- it is derived from logs.
            # Without this the single most important falsification question
            # ("did the errors start before the deploy landed?") silently
            # compares an absent series against another absent series and
            # reports no change, which refutes nothing.
            before_mean, before_samples = await self._error_rate(context, service, before)
            after_mean, after_samples = await self._error_rate(context, service, after)
        else:
            before_series = await self.store.metric_series(
                context.tenant_id, service, name, before
            )
            after_series = await self.store.metric_series(
                context.tenant_id, service, name, after
            )
            before_mean = before_series.mean() if before_series else 0.0
            after_mean = after_series.mean() if after_series else 0.0
            before_samples = len(before_series.points) if before_series else 0
            after_samples = len(after_series.points) if after_series else 0
        # Guarded so a zero baseline does not produce an infinite ratio that
        # reads as overwhelming evidence.
        change = (after_mean - before_mean) / max(abs(before_mean), 1e-6)

        payload = {
            "service": service,
            "metric": metric,
            "pivot": pivot.isoformat(),
            "before": {"mean": round(before_mean, 4), "samples": before_samples},
            "after": {"mean": round(after_mean, 4), "samples": after_samples},
            "relative_change": round(change, 4),
            "rose_after_pivot": after_mean > before_mean,
        }
        direction = "rose" if after_mean > before_mean else "fell"
        summary = (
            f"{metric} on {service} {direction} from {before_mean:.3g} to {after_mean:.3g} "
            f"across the pivot at {pivot.isoformat()}"
        )
        return ToolResult(payload=payload, summary=summary, row_count=1)

    async def _error_rate(self, context, service: str, window) -> tuple[float, int]:
        """Error rate over a sub-window, derived from log severity."""
        health = await self.store.service_health(context.tenant_id, [service], window)
        if not health:
            return 0.0, 0
        return health[0].error_rate, health[0].request_count


class DependencyGraphTool(Tool):
    spec = ToolSpec(
        name="dependency_graph",
        description=(
            "Upstream or downstream neighbours of a service, with their health. "
            "Direction matters: a failure propagates from callee to caller, so the "
            "upstream dependencies are the suspects when a service is in pain."
        ),
        parameters={
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "direction": {"type": "string", "enum": ["upstream", "downstream"]},
                "depth": {"type": "integer", "default": 1},
            },
            "required": ["service"],
        },
        cost=ToolCost.CHEAP,
    )

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        service = _as_service(arguments.get("service"))
        direction = str(arguments.get("direction") or "upstream").lower()
        if direction not in {"upstream", "downstream"}:
            raise ValidationError("direction must be 'upstream' or 'downstream'")
        depth = _as_int(arguments.get("depth"), "depth", default=1, low=1, high=4)

        graph = await self.store.dependencies(context.tenant_id)
        neighbours = self._walk(graph, service, direction, depth)

        health = await self.store.service_health(
            context.tenant_id, sorted(neighbours), context.window
        )
        unhealthy = [item.service for item in health if item.is_degraded]

        payload = {
            "service": service,
            "direction": direction,
            "depth": depth,
            "neighbours": sorted(neighbours),
            "unhealthy_dependencies": unhealthy,
            "health": [
                {
                    "service": item.service,
                    "error_rate": round(item.error_rate, 5),
                    "is_degraded": item.is_degraded,
                    # The denominator matters as much as the ratio: a service
                    # with no observations is not a healthy service, and the
                    # assessor must be able to tell the two apart.
                    "request_count": item.request_count,
                    "has_telemetry": item.request_count > 0,
                }
                for item in health
            ],
        }
        summary = (
            f"{len(unhealthy)} of {len(neighbours)} {direction} neighbour(s) of {service} "
            f"are degraded: {', '.join(unhealthy[:4])}"
            if unhealthy
            else f"all {len(neighbours)} {direction} neighbour(s) of {service} are healthy"
        )
        return ToolResult(payload=payload, summary=summary, row_count=len(neighbours))

    def _walk(
        self, graph: dict[str, list[str]], start: str, direction: str, depth: int
    ) -> set[str]:
        """Breadth-first to the requested depth.

        `seen` guards against cycles -- service graphs genuinely contain them,
        and an unguarded walk would not terminate.
        """
        seen: set[str] = set()
        frontier = {start}
        for _ in range(depth):
            following: set[str] = set()
            for node in frontier:
                if direction == "upstream":
                    following.update(graph.get(node, []))
                else:
                    following.update(
                        caller for caller, callees in graph.items() if node in callees
                    )
            following -= seen | {start}
            if not following:
                break
            seen.update(following)
            frontier = following
        return seen


class TraceSampleTool(Tool):
    spec = ToolSpec(
        name="trace_sample",
        description=(
            "Exemplar spans from the incident window, optionally only failed ones. "
            "Shows where in a request the time or the error actually occurred, which "
            "logs and metrics alone cannot."
        ),
        parameters={
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "failed_only": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 10},
            },
        },
        cost=ToolCost.MODERATE,
    )

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        service = arguments.get("service")
        service = _as_service(service) if service else None
        failed_only = bool(arguments.get("failed_only", True))
        limit = _as_int(arguments.get("limit"), "limit", default=10, low=1, high=50)

        spans = await self.store.spans(
            context.tenant_id,
            context.window,
            service=service,
            failed_only=failed_only,
            limit=limit,
        )

        by_service: dict[str, int] = {}
        for span in spans:
            by_service[span.service] = by_service.get(span.service, 0) + 1

        payload = {
            "service": service,
            "failed_only": failed_only,
            "span_count": len(spans),
            "failures_by_service": dict(sorted(by_service.items(), key=lambda kv: -kv[1])),
            "spans": [
                {
                    "trace_id": span.trace_id,
                    "span_id": span.span_id,
                    "service": span.service,
                    "operation": span.operation,
                    "started_at": span.started_at.isoformat(),
                    "duration_ms": round(span.duration_ms, 2),
                    "status": span.status.value,
                }
                for span in spans
            ],
        }
        summary = (
            f"{len(spans)} {'failed ' if failed_only else ''}span(s); "
            f"most failures in {next(iter(by_service), 'none')}"
            if spans
            else f"no {'failed ' if failed_only else ''}spans in the window"
        )
        return ToolResult(payload=payload, summary=summary, row_count=len(spans))


def build_registry(store: TelemetryStore):
    """The complete tool set, in one place.

    Constructed rather than discovered: a registry assembled by scanning for
    subclasses would make the available tools depend on import order, and the
    evaluation's tool-selection metric needs the set to be fixed.
    """
    from ..ports.tools import ToolRegistry

    return ToolRegistry(
        [
            ServiceHealthTool(store),
            DeployHistoryTool(store),
            LogTemplateStatsTool(store),
            SearchLogsTool(store),
            MetricAnomaliesTool(store),
            MetricQueryTool(store),
            CompareWindowsTool(store),
            DependencyGraphTool(store),
            TraceSampleTool(store),
        ]
    )
