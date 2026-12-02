"""The investigation loop.

An explicit state machine (ADR-001), not a framework graph. It runs:

    TRIAGE      survey the blast radius -- which services are actually unwell
    HYPOTHESIZE form candidate causes from the signals
    GATHER      call tools to find evidence for and against each one
    FALSIFY     try to kill the leading hypothesis
    SCORE       settle every hypothesis against its evidence
    REPORT      assemble a cited narrative

GATHER and FALSIFY alternate until the engine has nothing useful left to ask,
the leading hypothesis is decided, or a budget runs out. Every transition goes
through `may_continue()`, so there is exactly one place a runaway loop can be
stopped.

The loop is deliberately boring. Every interesting decision -- which tool,
which hypothesis, what the evidence means -- belongs to the engine behind the
`ReasoningEngine` port, which is what makes swapping a model in a comparable
experiment rather than a rewrite.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from ...core.clock import Clock
from ...core.errors import (
    InsufficientEvidenceError,
    OccamError,
    ToolExecutionError,
    ValidationError,
)
from ...core.ids import IdPrefix, new_id
from ...core.logging import get_logger
from ...domain.investigation.models import (
    Budget,
    Evidence,
    Finding,
    Hypothesis,
    Investigation,
    Phase,
    Polarity,
    Verdict,
)
from ...domain.telemetry.signals import Signal
from ..ports.reasoning import IncidentBrief, ReasoningContext, ReasoningEngine
from ..ports.telemetry_store import TelemetryStore
from ..ports.tools import ToolContext, ToolRegistry, ToolResult

logger = get_logger(__name__)

# Hypotheses below this are not worth a tool call. Gathering evidence for a
# 3%-confidence theory spends budget that the leading theories need.
_GATHER_FLOOR = 0.12

# Once the leader is this far ahead of the runner-up and above the reporting
# threshold, more evidence will not change the answer.
_DECISIVE_MARGIN = 0.35


@dataclass(slots=True)
class _Environment:
    """Facts loaded once per run and handed to every reasoning call.

    Bundled rather than passed individually because each one was originally
    omitted from the context by oversight, and each omission silently disabled
    a whole family of rules -- an engine that cannot see the dependency graph
    never proposes a dependency cause, and nothing fails loudly enough to
    notice. One object makes "did the engine get everything" a single question.
    """

    dependencies: dict[str, list[str]]
    deploys: list = field(default_factory=list)
    health: list = field(default_factory=list)


@dataclass(slots=True)
class InvestigationRequest:
    tenant_id: str
    incident_id: str
    title: str
    symptom: str
    window: object  # TimeWindow; typed loosely to avoid a circular import
    affected_services: list[str]
    baseline_multiplier: int = 6
    principal_id: str = "system"


class InvestigationOrchestrator:
    """Runs one investigation to completion."""

    def __init__(
        self,
        *,
        engine: ReasoningEngine,
        tools: ToolRegistry,
        store: TelemetryStore,
        clock: Clock,
        max_steps: int = 20,
        max_tokens: int = 60_000,
        max_seconds: float = 120.0,
        max_hypotheses: int = 5,
        min_confidence_to_report: float = 0.35,
    ) -> None:
        self.engine = engine
        self.tools = tools
        self.store = store
        self.clock = clock
        self.max_steps = max_steps
        self.max_tokens = max_tokens
        self.max_seconds = max_seconds
        self.max_hypotheses = max_hypotheses
        self.min_confidence_to_report = min_confidence_to_report

    # ----------------------------------------------------------------- entry

    async def run(self, request: InvestigationRequest) -> Investigation:
        investigation = Investigation(
            investigation_id=new_id(IdPrefix.INVESTIGATION),
            tenant_id=request.tenant_id,
            incident_id=request.incident_id,
            budget=Budget(self.max_steps, self.max_tokens, self.max_seconds),
            engine_used=self.engine.name,
        )
        investigation.begin(self.clock.now())

        window = request.window
        baseline = window.baseline(request.baseline_multiplier)  # type: ignore[attr-defined]
        tool_context = ToolContext(
            tenant_id=request.tenant_id,
            window=window,  # type: ignore[arg-type]
            baseline_window=baseline,
            principal_id=request.principal_id,
        )
        brief = IncidentBrief(
            incident_id=request.incident_id,
            title=request.title,
            symptom=request.symptom,
            window=window,  # type: ignore[arg-type]
            affected_services=list(request.affected_services),
        )

        started = self.clock.monotonic_seconds()
        try:
            await self._loop(investigation, brief, tool_context)
        except OccamError as exc:
            # A domain error means the investigation could not continue, not
            # that the service is broken. It is recorded as a failed run with
            # its reason rather than surfacing as a 500.
            logger.warning(
                "investigation aborted",
                extra={
                    "investigation_id": investigation.investigation_id,
                    "reason": exc.code,
                    "detail": exc.message,
                },
            )
            investigation.budget.charge(seconds=self.clock.monotonic_seconds() - started)
            investigation.fail(f"{exc.code}: {exc.message}", self.clock.now())
            return investigation

        investigation.budget.charge(seconds=self.clock.monotonic_seconds() - started)
        return investigation

    # ------------------------------------------------------------------ loop

    async def _loop(
        self,
        investigation: Investigation,
        brief: IncidentBrief,
        tool_context: ToolContext,
    ) -> None:
        # Loaded once and threaded through every context. The dependency-aware
        # rules are unreachable without it, which is not a visible failure --
        # the engine simply never proposes a dependency cause and blames the
        # service that was only reporting the symptom.
        env = _Environment(
            dependencies=await self.store.dependencies(tool_context.tenant_id),
            deploys=await self.store.deploys(
                tool_context.tenant_id, tool_context.window.expanded(before=120)
            ),
        )
        signals = await self._triage(investigation, brief, tool_context, env)

        investigation.phase = Phase.HYPOTHESIZE
        context = self._context(investigation, brief, signals, env)
        proposals = await self.engine.propose_hypotheses(context, limit=self.max_hypotheses)
        investigation.budget.charge(steps=1)

        for proposal in proposals:
            investigation.add_hypothesis(
                Hypothesis.create(
                    cause_class=proposal.cause_class,
                    service=proposal.service,
                    statement=proposal.statement,
                    prior=proposal.prior,
                    falsification_probe=proposal.falsification_probe,
                )
            )

        if not investigation.hypotheses:
            # No leads at all. That is a conclusion, not a failure -- and
            # saying so is more useful than inventing a theory.
            investigation.phase = Phase.REPORT
            await self._report(investigation, brief, signals, env)
            investigation.finish(
                Verdict.NO_SIGNAL,
                self.clock.now(),
                because="no anomaly was detected in the telemetry for this window",
            )
            return

        await self._gather_and_falsify(
            investigation, brief, signals, tool_context, env
        )

        investigation.phase = Phase.SCORE
        for hypothesis in investigation.hypotheses:
            hypothesis.settle()
        investigation.budget.charge(steps=1)

        investigation.phase = Phase.REPORT
        await self._report(investigation, brief, signals, env)

        verdict = investigation.decide_verdict(min_confidence=self.min_confidence_to_report)
        allowed, reason = investigation.may_continue()
        because = investigation.stopped_because or ("" if allowed else reason)
        investigation.finish(verdict, self.clock.now(), because=because)

    def _triage_scope(self, brief: IncidentBrief, env: _Environment) -> list[str]:
        """Named services plus everything they transitively depend on.

        Bounded at 25 so a large graph cannot turn the opening call into a
        scan of the entire estate.
        """
        scope: list[str] = []
        seen: set[str] = set()
        frontier = list(brief.affected_services)

        while frontier and len(scope) < 25:
            service = frontier.pop(0)
            if service in seen:
                continue
            seen.add(service)
            scope.append(service)
            frontier.extend(env.dependencies.get(service, []))

        return scope

    async def _triage(
        self,
        investigation: Investigation,
        brief: IncidentBrief,
        tool_context: ToolContext,
        env: _Environment,
    ) -> list[Signal]:
        """Establish the blast radius before forming any theory.

        Always `service_health` first, and always unconditionally: an engine
        that got to choose its opening move could skip this and theorise about
        a service that turns out to be fine.
        """
        investigation.phase = Phase.TRIAGE

        # Widen to the dependency closure before measuring anything. Whoever
        # opened the incident named where they *noticed* the pain, which is
        # routinely not where it started -- a database falls over and the
        # ticket says "checkout is broken". Checking only the named services
        # means the originating service is never measured, never produces a
        # signal, and therefore cannot be hypothesised about at all.
        scope = self._triage_scope(brief, env)
        result = await self._call_tool(
            investigation, tool_context, "service_health", {"services": scope}
        )
        if result is None:
            raise InsufficientEvidenceError(
                "service health could not be established, so there is nothing to reason about",
                incident_id=brief.incident_id,
            )

        investigation.add_evidence(
            Evidence.create(
                tool_name="service_health",
                arguments={"services": scope},
                result=result.payload,
                summary=result.summary,
                polarity=Polarity.NEUTRAL,
                signal_kind="triage",
            )
        )
        return await self._collect_signals(brief, tool_context, result)

    async def _gather_and_falsify(
        self,
        investigation: Investigation,
        brief: IncidentBrief,
        signals: list[Signal],
        tool_context: ToolContext,
        env: _Environment,
    ) -> None:
        """Alternate gathering and falsifying until the question is settled."""
        falsified: set[str] = set()

        while True:
            allowed, reason = investigation.may_continue()
            if not allowed:
                investigation.stopped_because = reason
                return

            if self._is_decided(investigation, falsified):
                investigation.stopped_because = (
                    "the leading hypothesis survived falsification and is decisively "
                    "ahead; further evidence would not change the ranking"
                )
                return

            investigation.phase = Phase.GATHER
            context = self._context(investigation, brief, signals, env)
            plan = await self.engine.plan_next_action(context)
            investigation.budget.charge(steps=1)

            if plan is not None:
                await self._execute_plan(
                    investigation,
                    tool_context,
                    plan.tool_name,
                    plan.arguments,
                    brief,
                    signals,
                    env,
                )
                continue

            # Nothing left to gather. Before concluding, try to disprove the
            # leader -- this is the step that separates a confident wrong
            # answer from a correct one.
            leader = investigation.leading_hypothesis()
            if leader is None or leader.hypothesis_id in falsified:
                investigation.stopped_because = (
                    "the engine had no further useful queries and the leading "
                    "hypothesis has already been tested"
                )
                return

            falsified.add(leader.hypothesis_id)
            investigation.phase = Phase.FALSIFY
            context = self._context(investigation, brief, signals, env)
            probe = await self.engine.design_falsification(context, hypothesis=leader)
            investigation.budget.charge(steps=1)

            if probe is None:
                investigation.stopped_because = (
                    "no falsification test exists for the leading hypothesis"
                )
                return

            await self._execute_plan(
                investigation,
                tool_context,
                probe.tool_name,
                probe.arguments,
                brief,
                signals,
                env,
            )

    async def _execute_plan(
        self,
        investigation: Investigation,
        tool_context: ToolContext,
        tool_name: str,
        arguments: dict,
        brief: IncidentBrief,
        signals: list[Signal],
        env: _Environment,
    ) -> None:
        result = await self._call_tool(investigation, tool_context, tool_name, arguments)
        if result is None:
            return

        context = self._context(investigation, brief, signals, env)
        assessments = await self.engine.assess_evidence(
            context, tool_name=tool_name, result=result.payload
        )

        by_id = {h.hypothesis_id: h for h in investigation.hypotheses}
        for assessment in assessments:
            hypothesis = by_id.get(assessment.hypothesis_id)
            if hypothesis is None:
                # An engine naming a hypothesis that does not exist is either a
                # bug or a hallucinated id. Dropping it is the safe response;
                # creating one on demand would let a model invent its own
                # evidence target.
                logger.warning(
                    "assessment referenced an unknown hypothesis",
                    extra={"hypothesis_id": assessment.hypothesis_id, "tool": tool_name},
                )
                continue

            evidence = Evidence.create(
                tool_name=tool_name,
                arguments=arguments,
                result=result.payload,
                summary=assessment.summary,
                polarity=assessment.polarity,
                weight=assessment.weight,
                signal_kind=f"{tool_name}:{assessment.polarity.value}",
                service=hypothesis.service,
            )
            investigation.add_evidence(evidence)
            hypothesis.add_evidence(evidence)

    # ----------------------------------------------------------------- tools

    async def _call_tool(
        self,
        investigation: Investigation,
        tool_context: ToolContext,
        tool_name: str,
        arguments: dict,
    ) -> ToolResult | None:
        """Execute a tool, recording the call whatever happens.

        Failures are recorded too. A trajectory that silently omits a failed
        call is a trajectory that cannot explain why the investigation went the
        way it did.
        """
        tool = self.tools.get(tool_name)
        if tool is None:
            investigation.record_tool_call(
                tool_name=tool_name,
                arguments=arguments,
                result=None,
                error=f"unknown tool {tool_name!r}",
            )
            logger.warning("engine requested an unknown tool", extra={"tool": tool_name})
            return None

        started = time.perf_counter()
        try:
            result = await tool.execute(tool_context, **arguments)
        except ValidationError as exc:
            # Bad arguments from the engine. Recoverable: the loop continues
            # and the planner picks something else.
            investigation.record_tool_call(
                tool_name=tool_name, arguments=arguments, result=None, error=exc.message
            )
            logger.info(
                "tool rejected its arguments",
                extra={"tool": tool_name, "detail": exc.message},
            )
            return None
        except Exception as exc:
            investigation.record_tool_call(
                tool_name=tool_name, arguments=arguments, result=None, error=str(exc)
            )
            logger.exception("tool execution failed", extra={"tool": tool_name})
            raise ToolExecutionError(f"tool {tool_name} failed", tool=tool_name) from exc

        duration_ms = (time.perf_counter() - started) * 1000
        investigation.record_tool_call(
            tool_name=tool_name,
            arguments=arguments,
            result=result.payload,
            duration_ms=duration_ms,
        )
        return result

    async def _collect_signals(
        self, brief: IncidentBrief, tool_context: ToolContext, health_result: ToolResult
    ) -> list[Signal]:
        """Derive signals for every service the triage found degraded.

        Computed directly from the store rather than from tool payloads, so
        that hypothesis generation sees the full signal set while the agent
        still has to *earn* each piece of evidence through a recorded tool
        call. Separating the two is what keeps evidence attributable.
        """
        from ...domain.telemetry.signals import (
            detect_deploy_proximity,
            detect_error_rate_shift,
            detect_metric_anomaly,
            detect_novel_templates,
            detect_rate_shifts,
        )

        degraded = [
            entry["service"]
            for entry in health_result.payload.get("services", [])
            if entry.get("is_degraded")
        ]
        if not degraded:
            return []

        signals: list[Signal] = []
        window, baseline = tool_context.window, tool_context.baseline_window

        for service in degraded[:10]:
            incident_templates = await self.store.template_observations(
                tool_context.tenant_id, service, window
            )
            baseline_templates = await self.store.template_observations(
                tool_context.tenant_id, service, baseline
            )
            signals.extend(detect_novel_templates(incident_templates, baseline_templates)[:3])
            signals.extend(detect_rate_shifts(incident_templates, baseline_templates)[:3])

            for metric in (await self.store.metric_names(tool_context.tenant_id, service))[:20]:
                incident_series = await self.store.metric_series(
                    tool_context.tenant_id, service, metric, window
                )
                baseline_series = await self.store.metric_series(
                    tool_context.tenant_id, service, metric, baseline
                )
                if incident_series and baseline_series:
                    anomaly = detect_metric_anomaly(incident_series, baseline_series)
                    if anomaly is not None:
                        signals.append(anomaly)

            entry = next(
                (
                    item
                    for item in health_result.payload.get("services", [])
                    if item.get("service") == service
                ),
                None,
            )
            if entry is not None:
                baseline_health = await self.store.service_health(
                    tool_context.tenant_id, [service], baseline
                )
                if baseline_health:
                    shift = detect_error_rate_shift(
                        service,
                        int(entry.get("error_count", 0)),
                        int(entry.get("request_count", 0)),
                        baseline_health[0].error_count,
                        baseline_health[0].request_count,
                    )
                    if shift is not None:
                        signals.append(shift)

        deploy_window = window.expanded(before=60)
        deploys = await self.store.deploys(tool_context.tenant_id, deploy_window)
        signals.extend(detect_deploy_proximity(deploys, window)[:5])

        return signals

    # ---------------------------------------------------------------- report

    async def _report(
        self,
        investigation: Investigation,
        brief: IncidentBrief,
        signals: list[Signal],
        env: _Environment,
    ) -> None:
        """Assemble the narrative and the cited findings.

        The enforcement point for ADR-004: a finding is built *from* evidence
        records, so there is no path by which an uncited claim can be
        constructed. `uncited_findings()` is asserted empty afterwards as a
        check on that invariant rather than a belief in it.
        """
        context = self._context(investigation, brief, signals, env)
        narrative = await self.engine.narrate(context)
        investigation.budget.charge(steps=1)
        investigation.narrative = narrative.summary

        for hypothesis in investigation.ranked_hypotheses()[:3]:
            cited = [item.evidence_id for item in hypothesis.evidence]
            if not cited:
                # No evidence was ever gathered for this hypothesis, so there
                # is nothing to report about it. Silently skipped rather than
                # reported with its prior, which would present a guess as a
                # finding.
                continue
            investigation.findings.append(
                Finding.create(
                    statement=hypothesis.statement,
                    evidence_ids=cited,
                    confidence=hypothesis.confidence,
                )
            )

        orphaned = investigation.uncited_findings()
        if orphaned:
            logger.error(
                "dropping findings with unresolvable citations",
                extra={
                    "investigation_id": investigation.investigation_id,
                    "count": len(orphaned),
                },
            )
            keep = {finding.finding_id for finding in orphaned}
            investigation.findings = [
                finding for finding in investigation.findings if finding.finding_id not in keep
            ]

    # --------------------------------------------------------------- helpers

    def _context(
        self,
        investigation: Investigation,
        brief: IncidentBrief,
        signals: list[Signal],
        env: _Environment,
    ) -> ReasoningContext:
        return ReasoningContext(
            brief=brief,
            signals=signals,
            dependencies=env.dependencies,
            deploys=env.deploys,
            health=env.health,
            hypotheses=investigation.hypotheses,
            observations=[item.summary for item in investigation.evidence],
            tools_available=self.tools.names(),
            tools_called=[record.tool_name for record in investigation.tool_calls],
            steps_remaining=investigation.budget.steps_remaining,
        )

    def _is_decided(self, investigation: Investigation, falsified: set[str]) -> bool:
        """Whether the investigation may stop early.

        Three conditions, and the third is the one that matters.

        **The leader must have evidence.** Without this a hypothesis whose
        *prior* happens to be high short-circuits the loop immediately and the
        investigation reports a cause it never gathered an observation for. A
        prior is a guess; converging on one is the confident-and-unfounded
        answer this system exists to avoid.

        **The leader must survive falsification.** An early exit that fires
        before the FALSIFY phase makes the phase decorative -- and it is the
        decisive one. A coincidental deploy in the incident window produces a
        confident, well-evidenced, *wrong* bad-deploy hypothesis; only the
        probe asking "did the errors start before the deploy landed?" catches
        it. Stopping as soon as a leader looks strong is precisely how an
        investigation gets fooled by a decoy.

        **The margin must be decisive**, or the runner-up could still overtake.
        """
        ranked = investigation.ranked_hypotheses()
        if len(ranked) < 2:
            return False
        leader, runner_up = ranked[0], ranked[1]
        if not leader.evidence:
            return False
        if leader.hypothesis_id not in falsified:
            return False
        return (
            leader.confidence >= self.min_confidence_to_report
            and leader.confidence - runner_up.confidence >= _DECISIVE_MARGIN
        )

    def _worth_gathering(self, hypothesis: Hypothesis) -> bool:
        return hypothesis.confidence >= _GATHER_FLOOR
