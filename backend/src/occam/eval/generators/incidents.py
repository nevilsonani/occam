"""Synthetic incident generation.

This is what makes the evaluation honest. Every case is built by generating
plausible baseline telemetry for a service topology and then *injecting a fault
whose cause is known by construction*. Because the answer is known, the metrics
in `docs/EVALUATION.md` -- root-cause accuracy, evidence precision, tool-
selection accuracy, hallucination rate -- are measured rather than asserted.

Three properties the generator must have, and a note on why each is harder than
it sounds:

**Reproducibility.** Everything derives from a seed. The same seed produces
byte-identical telemetry, so a regression in retrieval shows up as a changed
score rather than as noise. That rules out `random.random()` anywhere in the
scoring path and is why the embedder is deterministic too (ADR-006).

**Decoys.** A generator that injects one anomaly into otherwise silent
telemetry measures nothing: any system that finds *the* anomaly scores 100%.
Real incident windows contain unrelated deploys, unrelated metric excursions
and services that are noisy all the time. Every case here plants them
deliberately, and the ground truth records which signals are causal and which
are noise -- so evidence *precision* is computable, not just recall.

**Plausible baselines.** The baseline window needs the same log patterns at
roughly the same rates, or novelty detection becomes trivial. Generating a
quiet baseline would make every template novel and flatter the system
enormously.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ...core.ids import IdPrefix, new_id
from ...domain.investigation.models import CauseClass
from ...domain.telemetry.models import (
    Deploy,
    DeployStatus,
    LogEvent,
    MetricKind,
    MetricPoint,
    Severity,
    Span,
    SpanStatus,
)
from ...domain.telemetry.templates import TemplateMiner
from ...domain.telemetry.windows import TimeWindow
from ...infrastructure.telemetry.memory_store import InMemoryTelemetryStore

ANCHOR = datetime(2026, 5, 14, 14, 0, 0, tzinfo=UTC)

# A small e-commerce topology: caller -> callees. Deep enough that a cascade has
# somewhere to propagate, small enough that a case is readable when it fails.
DEFAULT_TOPOLOGY: dict[str, list[str]] = {
    "edge-gateway": ["checkout-svc", "catalog-svc", "account-svc"],
    "checkout-svc": ["payment-svc", "inventory-svc", "pricing-svc"],
    "catalog-svc": ["search-svc", "pricing-svc"],
    "account-svc": ["session-store"],
    "payment-svc": ["ledger-db"],
    "inventory-svc": ["ledger-db"],
    "pricing-svc": [],
    "search-svc": [],
    "session-store": [],
    "ledger-db": [],
}

# Ordinary traffic. Present in both baseline and incident windows at similar
# rates, so they are correctly *not* novel.
_ROUTINE_LINES = (
    "GET /api/v1/{} 200 in {}ms",
    "cache hit for key {}:{}",
    "request {} completed in {}ms",
    "background sweep processed {} records",
    "connection to {} established in {}ms",
)

# Low-rate warnings that exist in the baseline too. Without these every WARN in
# the incident window would be novel, which real systems never look like.
_ROUTINE_WARNINGS = (
    "retrying {} after transient failure (attempt {})",
    "slow query on {} took {}ms",
)

_FAULT_LINES: dict[CauseClass, tuple[str, ...]] = {
    CauseClass.BAD_DEPLOY: (
        "NullPointerException in OrderSerializer.serialize line {}",
        "failed to serialize order {}: unexpected field 'discount_tier'",
    ),
    CauseClass.DEPENDENCY_FAILURE: (
        "upstream {} returned 503 after {}ms",
        "circuit breaker opened for {} after {} consecutive failures",
    ),
    CauseClass.RESOURCE_SATURATION: (
        "ConnectionPoolTimeout: no connection available after {}ms",
        "rejecting request {}: worker pool exhausted",
    ),
    CauseClass.CONFIG_CHANGE: (
        "feature flag {} evaluated to unexpected value {}",
        "configuration key {} missing, falling back to default",
    ),
    CauseClass.TRAFFIC_SPIKE: (
        "request {} shed due to load, queue depth {}",
        "admission control rejected {} requests in window {}",
    ),
    CauseClass.EXTERNAL_PROVIDER: (
        "provider {} returned error code {}",
        "external call to {} timed out after {}ms",
    ),
    CauseClass.CASCADING_FAILURE: (
        "dependency {} unavailable, failing request {}",
        "deadline exceeded propagating from {} after {}ms",
    ),
}

_SATURATION_METRIC = {
    CauseClass.RESOURCE_SATURATION: "connection_pool_in_use",
    CauseClass.TRAFFIC_SPIKE: "request_rate",
}


@dataclass(slots=True)
class GroundTruth:
    """What actually happened, known by construction.

    `causal_services` is a set rather than a single name because a dependency
    failure has a legitimate answer at the upstream *and* an understandable
    near-miss at the service where the pain was noticed. Scoring treats naming
    the upstream as correct and naming the symptom service as a near-miss,
    which is how a human reviewer would grade it.

    `decoy_services` and `decoy_deploy_ids` are what make evidence *precision*
    meaningful: an investigation that cites them is wrong even when it reaches
    the right conclusion.
    """

    case_id: str
    cause_class: CauseClass
    root_service: str
    causal_services: set[str]
    incident_window: TimeWindow
    symptom: str
    title: str
    affected_services: list[str]
    causal_deploy_id: str | None = None
    decoy_services: set[str] = field(default_factory=set)
    decoy_deploy_ids: set[str] = field(default_factory=set)
    expected_tools: set[str] = field(default_factory=set)
    is_no_signal_case: bool = False

    @property
    def symptom_service(self) -> str:
        """Where an operator would first notice the problem."""
        return self.affected_services[0] if self.affected_services else self.root_service


@dataclass(slots=True)
class GeneratedCase:
    ground_truth: GroundTruth
    store: InMemoryTelemetryStore
    tenant_id: str
    log_line_count: int
    template_count: int


class IncidentGenerator:
    """Builds reproducible incidents with known causes.

    One generator instance per case. The RNG is seeded from the case seed, so
    two runs of the same seed produce identical telemetry down to the
    millisecond.
    """

    def __init__(
        self,
        *,
        seed: int,
        topology: dict[str, list[str]] | None = None,
        incident_minutes: int = 30,
        baseline_multiplier: int = 6,
        anchor: datetime = ANCHOR,
    ) -> None:
        self.seed = seed
        self.rng = random.Random(seed)
        self.topology = topology or DEFAULT_TOPOLOGY
        self.incident_minutes = incident_minutes
        self.baseline_multiplier = baseline_multiplier
        self.anchor = anchor
        self._miners: dict[str, TemplateMiner] = {}

    # -- Public -------------------------------------------------------------

    def generate(self, cause_class: CauseClass, *, tenant_id: str = "ten_eval") -> GeneratedCase:
        store = InMemoryTelemetryStore()
        store.set_dependencies(tenant_id, self.topology)

        incident = TimeWindow.of_length(
            self.anchor + timedelta(minutes=self.incident_minutes),
            minutes=self.incident_minutes,
        )
        baseline = incident.baseline(self.baseline_multiplier)
        full = TimeWindow(start=baseline.start, end=incident.end)

        root, affected = self._choose_services(cause_class)

        # Baseline first, across the whole span, so the incident window also
        # carries normal traffic. An incident window containing only errors is
        # not something that happens.
        line_count = 0
        for service in self.topology:
            line_count += self._emit_routine(store, tenant_id, service, full)
            self._emit_metrics(store, tenant_id, service, full, incident, cause_class, root)

        line_count += self._emit_fault(store, tenant_id, cause_class, root, affected, incident)

        causal_deploy = self._emit_causal_deploy(store, tenant_id, cause_class, root, incident)
        decoy_deploys = self._emit_decoy_deploys(store, tenant_id, root, incident)
        decoy_services = self._emit_decoy_anomalies(store, tenant_id, root, affected, full)

        self._emit_spans(store, tenant_id, cause_class, root, affected, incident)

        for service, miner in self._miners.items():
            for template in miner.templates:
                store.register_template(tenant_id, service, template)

        truth = GroundTruth(
            case_id=f"{cause_class.value}-{self.seed}",
            cause_class=cause_class,
            root_service=root,
            causal_services=self._causal_services(cause_class, root, affected),
            incident_window=incident,
            symptom=self._symptom_text(cause_class, affected),
            title=self._title(cause_class, affected),
            affected_services=affected,
            causal_deploy_id=causal_deploy,
            decoy_services=decoy_services,
            decoy_deploy_ids=decoy_deploys,
            expected_tools=self._expected_tools(cause_class),
        )

        return GeneratedCase(
            ground_truth=truth,
            store=store,
            tenant_id=tenant_id,
            log_line_count=line_count,
            template_count=sum(len(miner.templates) for miner in self._miners.values()),
        )

    def generate_quiet(self, *, tenant_id: str = "ten_eval") -> GeneratedCase:
        """A window with nothing wrong in it.

        The abstention case, and the one most systems fail. An RCA agent
        pointed at healthy telemetry must answer `NO_SIGNAL`, not manufacture a
        cause from ordinary variation. Without cases like this, "accuracy"
        rewards a system that always guesses.
        """
        store = InMemoryTelemetryStore()
        store.set_dependencies(tenant_id, self.topology)

        incident = TimeWindow.of_length(
            self.anchor + timedelta(minutes=self.incident_minutes),
            minutes=self.incident_minutes,
        )
        full = TimeWindow(start=incident.baseline(self.baseline_multiplier).start, end=incident.end)

        line_count = 0
        for service in self.topology:
            line_count += self._emit_routine(store, tenant_id, service, full)
            self._emit_metrics(
                store, tenant_id, service, full, incident, CauseClass.UNKNOWN, root=""
            )

        for service, miner in self._miners.items():
            for template in miner.templates:
                store.register_template(tenant_id, service, template)

        truth = GroundTruth(
            case_id=f"quiet-{self.seed}",
            cause_class=CauseClass.UNKNOWN,
            root_service="",
            causal_services=set(),
            incident_window=incident,
            symptom="a customer reported intermittent slowness",
            title="Unconfirmed slowness report",
            affected_services=["checkout-svc"],
            is_no_signal_case=True,
            expected_tools={"service_health"},
        )
        return GeneratedCase(
            ground_truth=truth,
            store=store,
            tenant_id=tenant_id,
            log_line_count=line_count,
            template_count=sum(len(miner.templates) for miner in self._miners.values()),
        )

    # -- Telemetry ----------------------------------------------------------

    def _miner(self, service: str) -> TemplateMiner:
        if service not in self._miners:
            self._miners[service] = TemplateMiner()
        return self._miners[service]

    def _log(
        self,
        store: InMemoryTelemetryStore,
        tenant_id: str,
        service: str,
        moment: datetime,
        severity: Severity,
        message: str,
        trace_id: str | None = None,
    ) -> None:
        template = self._miner(service).add(message)
        store.add_log(
            tenant_id,
            LogEvent(
                event_id=new_id(IdPrefix.LOG_EVENT),
                service=service,
                timestamp=moment,
                severity=severity,
                message=message,
                template_id=template.template_id,
                trace_id=trace_id,
            ),
        )

    def _emit_routine(
        self,
        store: InMemoryTelemetryStore,
        tenant_id: str,
        service: str,
        window: TimeWindow,
    ) -> int:
        """Normal traffic across the whole span, at a steady rate.

        Rate is per minute and uniform, so the same templates appear in both
        windows at comparable rates -- which is what makes the rate-shift
        detector's job non-trivial.
        """
        per_minute = self.rng.randint(6, 14)
        minutes = int(window.duration_seconds // 60)
        emitted = 0

        for minute in range(minutes):
            base = window.start + timedelta(minutes=minute)
            for _ in range(per_minute):
                offset = self.rng.uniform(0, 60)
                moment = base + timedelta(seconds=offset)
                pattern = self.rng.choice(_ROUTINE_LINES)
                message = pattern.format(
                    self.rng.choice(("orders", "items", "sessions", "prices")),
                    self.rng.randint(5, 400),
                )
                self._log(store, tenant_id, service, moment, Severity.INFO, message)
                emitted += 1

            # A low baseline rate of warnings, ~1 every 4 minutes.
            if self.rng.random() < 0.25:
                pattern = self.rng.choice(_ROUTINE_WARNINGS)
                message = pattern.format(
                    self.rng.choice(("ledger-db", "session-store", "search-svc")),
                    self.rng.randint(2, 900),
                )
                self._log(
                    store,
                    tenant_id,
                    service,
                    base + timedelta(seconds=self.rng.uniform(0, 60)),
                    Severity.WARN,
                    message,
                )
                emitted += 1

        return emitted

    def _emit_fault(
        self,
        store: InMemoryTelemetryStore,
        tenant_id: str,
        cause_class: CauseClass,
        root: str,
        affected: list[str],
        incident: TimeWindow,
    ) -> int:
        """The injected failure.

        Errors start partway into the window, not at its edge: an onset that
        coincides exactly with the window boundary makes `compare_windows`
        trivially right and would flatter the falsification step.
        """
        patterns = _FAULT_LINES.get(cause_class, _FAULT_LINES[CauseClass.BAD_DEPLOY])
        onset = incident.start + incident.duration * 0.25
        emitted = 0

        emitters = [root]
        if cause_class in (CauseClass.DEPENDENCY_FAILURE, CauseClass.CASCADING_FAILURE):
            # The upstream emits too, at a lower rate than its callers.
            #
            # An earlier version had the caller alone emit "upstream X returned
            # 503" while X itself logged thousands of clean requests. That is
            # not a world that can exist: a dependency cannot be simultaneously
            # serving everything perfectly and failing its callers. The engine
            # correctly refuted the right answer, and the fault was in the
            # fixture rather than the reasoning -- so the generator is what
            # changed, not the engine's scepticism.
            emitters = [root, *affected]

        for service in emitters:
            severity = Severity.ERROR
            count = (
                self.rng.randint(12, 25)
                if service == root and cause_class is CauseClass.DEPENDENCY_FAILURE
                else self.rng.randint(40, 90)
            )
            for _ in range(count):
                moment = onset + timedelta(
                    seconds=self.rng.uniform(0, (incident.end - onset).total_seconds())
                )
                pattern = self.rng.choice(patterns)
                message = pattern.format(
                    root if "{}" in pattern else self.rng.randint(1, 999),
                    self.rng.randint(10, 9999),
                )
                self._log(store, tenant_id, service, moment, severity, message)
                emitted += 1

        return emitted

    def _emit_metrics(
        self,
        store: InMemoryTelemetryStore,
        tenant_id: str,
        service: str,
        full: TimeWindow,
        incident: TimeWindow,
        cause_class: CauseClass,
        root: str,
    ) -> None:
        """Per-minute metric samples with realistic noise.

        The saturation metric for the injected cause climbs during the incident
        on the root service only. Everything else stays in its baseline band,
        including on the root -- a service where *every* metric moves would let
        a detector find the cause without discriminating.
        """
        saturating = _SATURATION_METRIC.get(cause_class) if service == root else None
        minutes = int(full.duration_seconds // 60)

        specs = (
            ("request_rate", 120.0, 12.0, MetricKind.GAUGE, "rps"),
            ("latency_p95_ms", 180.0, 25.0, MetricKind.GAUGE, "ms"),
            ("cpu_utilisation", 0.42, 0.06, MetricKind.GAUGE, ""),
            ("connection_pool_in_use", 18.0, 3.0, MetricKind.GAUGE, ""),
            ("memory_resident_mb", 740.0, 40.0, MetricKind.GAUGE, "MB"),
        )

        for metric, mean, spread, kind, unit in specs:
            for minute in range(minutes):
                moment = full.start + timedelta(minutes=minute)
                value = self.rng.gauss(mean, spread)

                if incident.contains(moment):
                    progress = (moment - incident.start).total_seconds() / incident.duration_seconds
                    if metric == saturating:
                        # Saturation ramps rather than steps, and ramps *ahead*
                        # of the errors -- which is exactly what the
                        # falsification probe for RESOURCE_SATURATION checks.
                        value = mean + spread * (2.0 + 9.0 * min(progress * 1.6, 1.0))
                    elif metric == "latency_p95_ms" and service == root:
                        value = mean + spread * (1.0 + 5.0 * progress)

                store.add_metric_point(
                    tenant_id,
                    service,
                    metric,
                    MetricPoint(timestamp=moment, value=max(value, 0.0)),
                    kind=kind,
                    unit=unit,
                )

    def _emit_causal_deploy(
        self,
        store: InMemoryTelemetryStore,
        tenant_id: str,
        cause_class: CauseClass,
        root: str,
        incident: TimeWindow,
    ) -> str | None:
        """The release that caused it, for the cause classes that have one."""
        if cause_class not in (CauseClass.BAD_DEPLOY, CauseClass.CONFIG_CHANGE):
            return None

        deploy_id = new_id(IdPrefix.DEPLOY)
        store.add_deploy(
            tenant_id,
            Deploy(
                deploy_id=deploy_id,
                service=root,
                version=f"v2.{self.rng.randint(10, 60)}.0",
                deployed_at=incident.start + timedelta(minutes=self.rng.randint(2, 8)),
                status=DeployStatus.SUCCEEDED,
                author="release-bot",
                change_summary=(
                    "add discount tier to order serializer"
                    if cause_class is CauseClass.BAD_DEPLOY
                    else "enable tiered-pricing feature flag"
                ),
            ),
        )
        return deploy_id

    def _emit_decoy_deploys(
        self,
        store: InMemoryTelemetryStore,
        tenant_id: str,
        root: str,
        incident: TimeWindow,
    ) -> set[str]:
        """Unrelated releases in the same window.

        In any organisation of size, something is always deploying. A system
        that blames whichever deploy is nearest will cite one of these, and
        evidence precision will catch it.
        """
        others = [service for service in self.topology if service != root]
        self.rng.shuffle(others)
        decoys: set[str] = set()

        for service in others[: self.rng.randint(1, 3)]:
            deploy_id = new_id(IdPrefix.DEPLOY)
            store.add_deploy(
                tenant_id,
                Deploy(
                    deploy_id=deploy_id,
                    service=service,
                    version=f"v1.{self.rng.randint(1, 40)}.{self.rng.randint(0, 9)}",
                    deployed_at=incident.start - timedelta(minutes=self.rng.randint(3, 45)),
                    status=DeployStatus.SUCCEEDED,
                    author="release-bot",
                    change_summary="routine dependency bump",
                ),
            )
            decoys.add(deploy_id)
        return decoys

    def _emit_decoy_anomalies(
        self,
        store: InMemoryTelemetryStore,
        tenant_id: str,
        root: str,
        affected: list[str],
        full: TimeWindow,
    ) -> set[str]:
        """A service that is noisy for reasons unrelated to the incident.

        Emits warnings in *both* windows at a raised rate, so it looks
        unhealthy on a naive error-count ranking but is correctly not novel and
        shows no rate shift. Distinguishing "always noisy" from "newly broken"
        is a large part of what real triage is.
        """
        candidates = [
            service
            for service in self.topology
            if service != root and service not in affected
        ]
        if not candidates:
            return set()

        noisy = self.rng.choice(candidates)
        minutes = int(full.duration_seconds // 60)
        for minute in range(minutes):
            if self.rng.random() < 0.55:
                moment = full.start + timedelta(
                    minutes=minute, seconds=self.rng.uniform(0, 60)
                )
                self._log(
                    store,
                    tenant_id,
                    noisy,
                    moment,
                    Severity.WARN,
                    f"slow query on shard {self.rng.randint(1, 8)} took "
                    f"{self.rng.randint(900, 2400)}ms",
                )
        return {noisy}

    def _emit_spans(
        self,
        store: InMemoryTelemetryStore,
        tenant_id: str,
        cause_class: CauseClass,
        root: str,
        affected: list[str],
        incident: TimeWindow,
    ) -> None:
        onset = incident.start + incident.duration * 0.25
        for _ in range(self.rng.randint(20, 40)):
            trace_id = new_id(IdPrefix.TRACE)
            moment = onset + timedelta(
                seconds=self.rng.uniform(0, (incident.end - onset).total_seconds())
            )
            store.add_span(
                tenant_id,
                Span(
                    span_id=new_id(IdPrefix.SPAN),
                    trace_id=trace_id,
                    service=root,
                    operation="handle_request",
                    started_at=moment,
                    duration_ms=self.rng.uniform(800, 4000),
                    status=(
                        SpanStatus.TIMEOUT
                        if cause_class is CauseClass.RESOURCE_SATURATION
                        else SpanStatus.ERROR
                    ),
                ),
            )

    # -- Case shape ---------------------------------------------------------

    def _choose_services(self, cause_class: CauseClass) -> tuple[str, list[str]]:
        """Pick a root and the services where the symptom is visible.

        For a dependency failure the root is deliberately *not* where the pain
        shows: an operator reports that checkout is broken, and the correct
        answer names the upstream. Getting that right is the difference between
        naming a cause and naming a symptom.
        """
        if cause_class is CauseClass.DEPENDENCY_FAILURE:
            callers = [name for name, callees in self.topology.items() if callees]
            caller = self.rng.choice(callers)
            return self.rng.choice(self.topology[caller]), [caller]

        if cause_class is CauseClass.CASCADING_FAILURE:
            leaves = [name for name, callees in self.topology.items() if not callees]
            root = self.rng.choice(leaves)
            dependents = [
                name for name, callees in self.topology.items() if root in callees
            ]
            second = [
                name
                for name, callees in self.topology.items()
                if any(dependent in callees for dependent in dependents)
            ]
            return root, dependents + second

        candidates = [name for name in self.topology if self.topology[name]]
        service = self.rng.choice(candidates or list(self.topology))
        return service, [service]

    def _causal_services(
        self, cause_class: CauseClass, root: str, affected: list[str]
    ) -> set[str]:
        if cause_class is CauseClass.CASCADING_FAILURE:
            return {root}
        return {root}

    def _expected_tools(self, cause_class: CauseClass) -> set[str]:
        """Tools a competent investigation of this cause class must call.

        Used for tool-selection recall. Deliberately the *necessary* set rather
        than a full trajectory -- there are several reasonable orders, and
        scoring against one prescribed sequence would punish good alternatives.
        """
        common = {"service_health"}
        specific: dict[CauseClass, set[str]] = {
            CauseClass.BAD_DEPLOY: {"deploy_history", "log_template_stats"},
            CauseClass.CONFIG_CHANGE: {"deploy_history", "log_template_stats"},
            CauseClass.DEPENDENCY_FAILURE: {"dependency_graph"},
            CauseClass.RESOURCE_SATURATION: {"metric_anomalies"},
            CauseClass.TRAFFIC_SPIKE: {"metric_anomalies"},
            CauseClass.CASCADING_FAILURE: {"dependency_graph"},
            CauseClass.EXTERNAL_PROVIDER: {"log_template_stats"},
        }
        return common | specific.get(cause_class, set())

    def _symptom_text(self, cause_class: CauseClass, affected: list[str]) -> str:
        where = affected[0] if affected else "the platform"
        return {
            CauseClass.BAD_DEPLOY: f"{where} started returning 500s to customers",
            CauseClass.DEPENDENCY_FAILURE: f"{where} requests are timing out",
            CauseClass.RESOURCE_SATURATION: f"{where} latency climbed and requests began failing",
            CauseClass.CONFIG_CHANGE: f"{where} is returning incorrect prices and some errors",
            CauseClass.TRAFFIC_SPIKE: f"{where} is shedding load",
            CauseClass.EXTERNAL_PROVIDER: f"{where} cannot reach an external provider",
            CauseClass.CASCADING_FAILURE: "multiple services degraded within a few minutes",
        }.get(cause_class, f"{where} is behaving unexpectedly")

    def _title(self, cause_class: CauseClass, affected: list[str]) -> str:
        where = affected[0] if affected else "platform"
        return f"{where} degradation ({cause_class.value.replace('_', ' ')})"


def standard_suite(*, seeds: tuple[int, ...] = (11, 23, 37)) -> list[tuple[CauseClass, int]]:
    """The reproducible evaluation set.

    Every cause class across several seeds, so a score is an average over
    topology placements rather than a single lucky arrangement.
    """
    classes = [
        CauseClass.BAD_DEPLOY,
        CauseClass.DEPENDENCY_FAILURE,
        CauseClass.RESOURCE_SATURATION,
        CauseClass.CONFIG_CHANGE,
        CauseClass.TRAFFIC_SPIKE,
        CauseClass.CASCADING_FAILURE,
    ]
    return [(cause, seed) for seed in seeds for cause in classes]
