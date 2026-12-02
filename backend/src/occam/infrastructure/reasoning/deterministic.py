"""The deterministic reasoning engine.

This is the default (ADR-005) and the baseline the evaluation harness measures
every other engine against. It is not a stub. It encodes how an experienced
on-call engineer actually triages, as explicit rules over the signals in
`domain/telemetry/signals.py`:

- A novel error signature in a service that also just shipped is a bad deploy
  until proven otherwise.
- Errors in a service whose *upstream* is also erroring is a dependency
  failure, and the hypothesis belongs on the upstream, not where the pain was
  first noticed.
- A saturation metric climbing ahead of the latency it explains is resource
  exhaustion.
- Errors with no local novelty, no deploy and no saturation, in a service with
  a sharp traffic rise, is load.

Having this as the default has a useful consequence beyond removing the API key
from the critical path: because it is pure and deterministic, the same incident
always produces the same investigation, so a regression in retrieval or tool
behaviour shows up as a changed trajectory rather than being masked by sampling
noise.

What it cannot do is reason about a failure mode nobody encoded. That is the
honest limit, and `docs/EVALUATION.md` reports where a model beats it.
"""

from __future__ import annotations

from ...application.ports.reasoning import (
    EvidenceAssessment,
    FalsificationProbe,
    HypothesisProposal,
    Narrative,
    ReasoningContext,
    ReasoningEngine,
    ToolPlan,
)
from ...domain.investigation.models import CauseClass, Hypothesis, Polarity
from ...domain.telemetry.signals import Signal, SignalKind

# Metrics whose rise explains a latency rise, rather than merely accompanying it.
_SATURATION_METRICS = (
    "cpu", "memory", "heap", "connection_pool", "queue_depth",
    "thread_pool", "disk", "file_descriptors", "gc_pause",
)

_TRAFFIC_METRICS = ("request_rate", "rps", "qps", "throughput", "requests")


def _is_saturation(metric: str) -> bool:
    lowered = metric.lower()
    return any(needle in lowered for needle in _SATURATION_METRICS)


def _is_traffic(metric: str) -> bool:
    lowered = metric.lower()
    return any(needle in lowered for needle in _TRAFFIC_METRICS)


def _by_service(signals: list[Signal]) -> dict[str, list[Signal]]:
    grouped: dict[str, list[Signal]] = {}
    for signal in signals:
        grouped.setdefault(signal.service, []).append(signal)
    return grouped


def _strongest(signals: list[Signal], kind: SignalKind) -> Signal | None:
    matching = [signal for signal in signals if signal.kind is kind]
    return max(matching, key=lambda signal: signal.score) if matching else None


class DeterministicEngine(ReasoningEngine):
    """Rule-based reasoning over signals. No network, no key, no randomness."""

    name = "deterministic"

    def __init__(self, *, min_prior: float = 0.08) -> None:
        self.min_prior = min_prior

    # ---------------------------------------------------------------- hypotheses

    async def propose_hypotheses(
        self, context: ReasoningContext, *, limit: int
    ) -> list[HypothesisProposal]:
        grouped = _by_service(context.signals)
        proposals: list[HypothesisProposal] = []

        for service, signals in grouped.items():
            proposals.extend(self._propose_for_service(service, signals, context))

        # A cascade hypothesis is about the system, not one service, so it is
        # derived from the shape of the whole signal set.
        cascade = self._propose_cascade(grouped, context)
        if cascade is not None:
            proposals.append(cascade)

        deduplicated = self._deduplicate(proposals)
        ranked = sorted(deduplicated, key=lambda item: item.prior, reverse=True)
        return [item for item in ranked if item.prior >= self.min_prior][:limit]

    def _propose_for_service(
        self, service: str, signals: list[Signal], context: ReasoningContext
    ) -> list[HypothesisProposal]:
        proposals: list[HypothesisProposal] = []

        novelty = _strongest(signals, SignalKind.TEMPLATE_NOVELTY)
        rate_shift = _strongest(signals, SignalKind.TEMPLATE_RATE_SHIFT)
        deploy = _strongest(signals, SignalKind.DEPLOY_PROXIMITY)
        error_rate = _strongest(signals, SignalKind.ERROR_RATE_SHIFT)
        metric_signals = [s for s in signals if s.kind is SignalKind.METRIC_ANOMALY]
        saturation = next((s for s in metric_signals if _is_saturation(s.subject)), None)
        traffic = next((s for s in metric_signals if _is_traffic(s.subject)), None)

        error_evidence = novelty or rate_shift or error_rate

        # --- Deploy-shaped causes. A code release and a configuration flip
        #     look identical in the shape of the telemetry -- something
        #     shipped, then new errors -- and are told apart only by what the
        #     change and the errors actually *say*. Collapsing them into
        #     "bad deploy" sends the wrong team to the wrong remediation: one
        #     needs a rollback, the other needs a flag reverted.
        if deploy is not None:
            config_change = self._looks_like_configuration(
                service, deploy.subject, novelty, rate_shift, context
            )
            prior = 0.3 + 0.25 * deploy.score
            if novelty is not None:
                # The strongest pairing in the whole rule set. A release landed
                # and an error nobody has seen before started appearing.
                prior += 0.25 * novelty.score
            elif error_evidence is not None:
                prior += 0.12 * error_evidence.score
            proposals.append(
                HypothesisProposal(
                    cause_class=(
                        CauseClass.CONFIG_CHANGE if config_change else CauseClass.BAD_DEPLOY
                    ),
                    service=service,
                    statement=(
                        f"a recent {'configuration change' if config_change else 'deploy'} "
                        f"to {service} introduced the failure: "
                        f"{deploy.detail}"
                        + (f"; {novelty.detail}" if novelty else "")
                    ),
                    prior=min(prior, 0.9),
                    falsification_probe=(
                        f"if the deploy caused this, errors in {service} should start "
                        f"at the deploy time and not before"
                    ),
                )
            )

        # --- Dependency failure. Two routes to the same conclusion, because a
        #     failing upstream announces itself in two different ways.
        upstreams = context.upstream_of(service)

        # Route one: the upstream is visibly unwell in its own right.
        unhealthy_upstreams = [
            name for name in upstreams if any(s.service == name for s in context.signals)
        ]

        # Route two: the *error text* names the upstream. A datastore that is
        # merely slow often logs nothing at all, while its caller logs
        # "upstream session-store returned 503" -- so the only evidence that
        # exists lives in the caller's message, which is exactly where a human
        # reads it. Ignoring it means the common silent-dependency failure is
        # unsolvable, and the investigation blames the service that was only
        # reporting the symptom.
        named_upstreams = [
            name
            for name in upstreams
            if name not in unhealthy_upstreams
            and any(
                name in signal.detail
                for signal in signals
                if signal.kind
                in (SignalKind.TEMPLATE_NOVELTY, SignalKind.TEMPLATE_RATE_SHIFT)
            )
        ]

        if error_evidence is not None and (unhealthy_upstreams or named_upstreams):
            # A directly observed sick upstream is stronger evidence than a
            # mention in a log line, so it is preferred and scored higher.
            if unhealthy_upstreams:
                culprit, confirmation, weight = (
                    unhealthy_upstreams[0],
                    "is itself showing anomalies",
                    0.3,
                )
            else:
                culprit, confirmation, weight = (
                    named_upstreams[0],
                    f"is named in the new error pattern emitted by {service}",
                    0.25,
                )
            proposals.append(
                HypothesisProposal(
                    cause_class=CauseClass.DEPENDENCY_FAILURE,
                    service=culprit,
                    statement=(
                        f"{service} is failing because its dependency {culprit} is "
                        f"degraded; {culprit} {confirmation}, so the errors in "
                        f"{service} are a symptom rather than the cause"
                    ),
                    prior=min(0.3 + weight * error_evidence.score, 0.85),
                    falsification_probe=(
                        f"if {culprit} is the cause, its degradation should begin at or "
                        f"before the first errors in {service}"
                    ),
                )
            )

        # --- Resource saturation: a saturation metric departed from baseline.
        if saturation is not None:
            proposals.append(
                HypothesisProposal(
                    cause_class=CauseClass.RESOURCE_SATURATION,
                    service=service,
                    statement=(
                        f"{service} exhausted a resource: {saturation.detail}"
                    ),
                    prior=min(0.25 + 0.5 * saturation.score, 0.85),
                    falsification_probe=(
                        f"if saturation caused this, {saturation.subject} should rise "
                        f"before the errors rather than after them"
                    ),
                )
            )

        # --- Traffic spike: load rose and nothing else explains it.
        if traffic is not None and saturation is None and deploy is None:
            proposals.append(
                HypothesisProposal(
                    cause_class=CauseClass.TRAFFIC_SPIKE,
                    service=service,
                    statement=(
                        f"{service} was overwhelmed by a rise in load: {traffic.detail}"
                    ),
                    prior=min(0.2 + 0.4 * traffic.score, 0.75),
                    falsification_probe=(
                        "if load caused this, the error rate should track request rate "
                        "rather than moving independently of it"
                    ),
                )
            )

        # --- Unexplained errors. Deliberately proposed rather than suppressed:
        #     a low-prior "something is wrong here and nothing explains it" is
        #     more useful than silence, and the gather phase may resolve it.
        if error_evidence is not None and not proposals:
            proposals.append(
                HypothesisProposal(
                    cause_class=CauseClass.UNKNOWN,
                    service=service,
                    statement=(
                        f"{service} began failing with no deploy, dependency or "
                        f"saturation signal to explain it: {error_evidence.detail}"
                    ),
                    prior=min(0.1 + 0.25 * error_evidence.score, 0.45),
                    falsification_probe=(
                        f"check whether an external provider or configuration change "
                        f"coincides with the first errors in {service}"
                    ),
                )
            )

        return proposals

    def _looks_like_configuration(
        self,
        service: str,
        deploy_id: str,
        novelty: Signal | None,
        rate_shift: Signal | None,
        context: ReasoningContext,
    ) -> bool:
        """Whether the change that shipped was configuration rather than code.

        Two independent tells, either of which suffices: what the release
        described itself as, and what the new errors complain about. A flag
        flip that produces "feature flag X evaluated to unexpected value" is
        not a null dereference, and the remediation differs completely.
        """
        vocabulary = (
            "feature flag",
            "flag",
            "config",
            "configuration",
            "setting",
            "toggle",
            "parameter",
            "env var",
        )

        summary = next(
            (
                deploy.change_summary.lower()
                for deploy in context.deploys
                if deploy.deploy_id == deploy_id or deploy.service == service
            ),
            "",
        )
        if any(word in summary for word in vocabulary):
            return True

        for signal in (novelty, rate_shift):
            if signal is not None and any(word in signal.detail.lower() for word in vocabulary):
                return True
        return False

    def _propose_cascade(
        self, grouped: dict[str, list[Signal]], context: ReasoningContext
    ) -> HypothesisProposal | None:
        """Several services failing together, in dependency order.

        Only proposed when at least three services show signals and one of them
        is upstream of the others, because "lots of things are broken" without
        a dependency relationship is usually several incidents, not a cascade.
        """
        affected = set(grouped)
        if len(affected) < 3:
            return None

        origins = [
            service
            for service in affected
            if not any(dependency in affected for dependency in context.upstream_of(service))
        ]
        if len(origins) != 1:
            return None

        origin = origins[0]
        downstream = [service for service in affected if service != origin]
        strength = max(signal.score for signal in grouped[origin])

        # Breadth is the whole distinction. One sick dependency with one sick
        # caller is a dependency failure; the same root dragging four services
        # down in dependency order is a cascade, and the prior has to reflect
        # that or the narrower hypothesis wins on identical evidence.
        breadth = min(len(downstream) / 4.0, 1.0)

        return HypothesisProposal(
            cause_class=CauseClass.CASCADING_FAILURE,
            service=origin,
            statement=(
                f"a failure originating in {origin} propagated to "
                f"{', '.join(sorted(downstream))}; {origin} is the only affected "
                f"service with no affected dependency of its own"
            ),
            prior=min(0.3 + 0.35 * strength + 0.2 * breadth, 0.88),
            falsification_probe=(
                f"if {origin} is the origin, its errors should begin before those in "
                f"every downstream service"
            ),
        )

    def _deduplicate(self, proposals: list[HypothesisProposal]) -> list[HypothesisProposal]:
        """Keep the highest-prior proposal per (cause class, service).

        Two rules can reach the same conclusion from different signals. Keeping
        both would double-count the same idea in the ranking.
        """
        best: dict[tuple[str, str], HypothesisProposal] = {}
        for proposal in proposals:
            key = (proposal.cause_class.value, proposal.service)
            existing = best.get(key)
            if existing is None or proposal.prior > existing.prior:
                best[key] = proposal
        return list(best.values())

    # ------------------------------------------------------------------ planning

    async def plan_next_action(self, context: ReasoningContext) -> ToolPlan | None:
        """Pick the cheapest call that would most change the current ranking.

        The ordering is the triage order an engineer uses: establish the shape
        of the problem, then check the usual suspect (a deploy), then look at
        the actual errors, then widen to dependencies.

        Returns None when every useful call has been made, which lets an
        investigation finish in four steps instead of spending all twenty.
        """
        called = set(context.tools_called)
        available = set(context.tools_available)

        def pick(tool: str, arguments: dict, rationale: str) -> ToolPlan | None:
            if tool in available and tool not in called:
                return ToolPlan(tool_name=tool, arguments=arguments, rationale=rationale)
            return None

        brief = context.brief
        focus = self._focus_service(context)

        plan = pick(
            "service_health",
            {"services": brief.affected_services or [focus], "window": "incident"},
            "establish which services are actually degraded before forming a theory",
        )
        if plan:
            return plan

        plan = pick(
            "deploy_history",
            {"service": focus, "lookback_minutes": 60},
            "a release just before the symptom is the most common cause",
        )
        if plan:
            return plan

        plan = pick(
            "log_template_stats",
            {"service": focus, "compare_to_baseline": True},
            "a novel error signature would identify the failure mode directly",
        )
        if plan:
            return plan

        plan = pick(
            "metric_anomalies",
            {"service": focus},
            "rule out resource exhaustion before blaming code",
        )
        if plan:
            return plan

        upstreams = context.upstream_of(focus)
        if upstreams:
            plan = pick(
                "dependency_graph",
                {"service": focus, "direction": "upstream", "depth": 2},
                "check whether the failure actually originates in a dependency",
            )
            if plan:
                return plan

        leader = self._leading(context)
        if leader is not None and leader.falsification_probe:
            plan = pick(
                "search_logs",
                {"service": leader.service, "query": "error", "limit": 20},
                f"test the leading hypothesis: {leader.falsification_probe}",
            )
            if plan:
                return plan

        return None

    def _focus_service(self, context: ReasoningContext) -> str:
        """The service most worth looking at next."""
        if context.signals:
            return max(context.signals, key=lambda signal: signal.score).service
        if context.brief.affected_services:
            return context.brief.affected_services[0]
        if context.health:
            return max(context.health, key=lambda item: item.error_rate).service
        return "unknown"

    def _leading(self, context: ReasoningContext) -> Hypothesis | None:
        if not context.hypotheses:
            return None
        return max(context.hypotheses, key=lambda item: item.confidence)

    # ---------------------------------------------------------------- assessment

    async def assess_evidence(
        self, context: ReasoningContext, *, tool_name: str, result: object
    ) -> list[EvidenceAssessment]:
        """Score a tool result against every open hypothesis.

        Each rule answers one question: does this observation make this
        particular kind of cause more or less likely? A result that bears on
        nothing produces no assessment at all, rather than a neutral one --
        neutral evidence still costs context to carry around.
        """
        assessments: list[EvidenceAssessment] = []
        payload = result if isinstance(result, dict) else {}

        for hypothesis in context.hypotheses:
            assessment = self._assess_one(hypothesis, tool_name, payload, context)
            if assessment is not None:
                assessments.append(assessment)
        return assessments

    def _assess_one(
        self,
        hypothesis: Hypothesis,
        tool_name: str,
        payload: dict,
        context: ReasoningContext,
    ) -> EvidenceAssessment | None:
        service_matches = payload.get("service") == hypothesis.service

        if tool_name == "deploy_history":
            deploys = payload.get("deploys", [])
            relevant = [d for d in deploys if d.get("service") == hypothesis.service]
            if hypothesis.cause_class is CauseClass.BAD_DEPLOY:
                if relevant:
                    return EvidenceAssessment(
                        hypothesis_id=hypothesis.hypothesis_id,
                        polarity=Polarity.SUPPORTS,
                        weight=0.75,
                        summary=(
                            f"{len(relevant)} deploy(s) to {hypothesis.service} "
                            f"landed in the lookback window"
                        ),
                    )
                # The decisive refutation: no release, so no release caused it.
                return EvidenceAssessment(
                    hypothesis_id=hypothesis.hypothesis_id,
                    polarity=Polarity.REFUTES,
                    weight=0.9,
                    summary=(
                        f"no deploy to {hypothesis.service} in the lookback window, "
                        f"so a release cannot be the cause"
                    ),
                )

        if tool_name == "log_template_stats" and service_matches:
            novel = payload.get("novel_templates", [])

            # What the new error patterns *say* matters as much as that they
            # exist. A service whose fresh errors read "upstream payment-svc
            # returned 503" is reporting someone else's failure, and that
            # argues against its own code having changed -- the same reasoning
            # a human applies on sight. Without this, a release that merely
            # coincided with the incident collects the novel-template evidence
            # that actually belongs to the dependency, and the investigation
            # confidently blames the wrong team.
            if novel and hypothesis.cause_class in (
                CauseClass.BAD_DEPLOY,
                CauseClass.CONFIG_CHANGE,
            ):
                blamed = [
                    upstream
                    for upstream in context.upstream_of(hypothesis.service)
                    if any(
                        upstream in str(entry.get("detail", "")) for entry in novel
                    )
                ]
                if blamed:
                    return EvidenceAssessment(
                        hypothesis_id=hypothesis.hypothesis_id,
                        polarity=Polarity.REFUTES,
                        weight=0.7,
                        summary=(
                            f"the new error patterns in {hypothesis.service} name its "
                            f"upstream {blamed[0]}, which points away from a change in "
                            f"{hypothesis.service} itself"
                        ),
                    )

            if novel:
                return EvidenceAssessment(
                    hypothesis_id=hypothesis.hypothesis_id,
                    polarity=Polarity.SUPPORTS,
                    weight=0.7,
                    summary=(
                        f"{len(novel)} error pattern(s) in {hypothesis.service} "
                        f"appeared during the incident and never in the baseline"
                    ),
                )
            if hypothesis.cause_class in (CauseClass.BAD_DEPLOY, CauseClass.CONFIG_CHANGE):
                return EvidenceAssessment(
                    hypothesis_id=hypothesis.hypothesis_id,
                    polarity=Polarity.REFUTES,
                    weight=0.45,
                    summary=(
                        f"no new error signature in {hypothesis.service}; a code or "
                        f"config change usually produces one"
                    ),
                )

        if tool_name == "metric_anomalies" and service_matches:
            anomalies = payload.get("anomalies", [])
            saturated = [a for a in anomalies if _is_saturation(str(a.get("metric", "")))]
            if hypothesis.cause_class is CauseClass.RESOURCE_SATURATION:
                if saturated:
                    return EvidenceAssessment(
                        hypothesis_id=hypothesis.hypothesis_id,
                        polarity=Polarity.SUPPORTS,
                        weight=0.8,
                        summary=(
                            f"saturation metric(s) "
                            f"{', '.join(str(a.get('metric')) for a in saturated)} "
                            f"departed from baseline"
                        ),
                    )
                return EvidenceAssessment(
                    hypothesis_id=hypothesis.hypothesis_id,
                    polarity=Polarity.REFUTES,
                    weight=0.8,
                    summary=(
                        f"no saturation metric on {hypothesis.service} left its "
                        f"baseline range"
                    ),
                )

        if tool_name == "service_health":
            services = {item.get("service"): item for item in payload.get("services", [])}
            mine = services.get(hypothesis.service)
            if mine is not None:
                degraded = bool(mine.get("is_degraded"))
                return EvidenceAssessment(
                    hypothesis_id=hypothesis.hypothesis_id,
                    polarity=Polarity.SUPPORTS if degraded else Polarity.REFUTES,
                    weight=0.5 if degraded else 0.85,
                    summary=(
                        f"{hypothesis.service} error rate "
                        f"{float(mine.get('error_rate', 0.0)):.1%} over "
                        f"{int(mine.get('request_count', 0))} requests"
                        + ("" if degraded else " -- within normal range")
                    ),
                )

        if tool_name == "compare_windows" and service_matches:
            # The falsification workhorse. A cause that genuinely explains the
            # incident must show the symptom *starting* at its pivot. Errors
            # already running at full rate beforehand mean the pivot event
            # arrived too late to have caused them -- which is exactly how a
            # coincidental deploy inside the incident window is caught.
            before = float(payload.get("before", {}).get("mean", 0.0))
            after = float(payload.get("after", {}).get("mean", 0.0))
            if hypothesis.cause_class in (
                CauseClass.BAD_DEPLOY,
                CauseClass.CONFIG_CHANGE,
                CauseClass.DEPENDENCY_FAILURE,
                CauseClass.CASCADING_FAILURE,
            ):
                if before > 0 and after <= before * 1.2:
                    return EvidenceAssessment(
                        hypothesis_id=hypothesis.hypothesis_id,
                        polarity=Polarity.REFUTES,
                        weight=0.85,
                        summary=(
                            f"{hypothesis.service} was already failing at "
                            f"{before:.1%} before the pivot and {after:.1%} after, so "
                            f"the pivot event did not start the failure"
                        ),
                    )
                if after > max(before, 0.0) * 2.0:
                    return EvidenceAssessment(
                        hypothesis_id=hypothesis.hypothesis_id,
                        polarity=Polarity.SUPPORTS,
                        weight=0.8,
                        summary=(
                            f"{hypothesis.service} error rate went from {before:.1%} "
                            f"to {after:.1%} across the pivot, consistent with the "
                            f"pivot event starting the failure"
                        ),
                    )

        if tool_name == "dependency_graph":
            unhealthy = payload.get("unhealthy_dependencies", [])
            if hypothesis.cause_class in (
                CauseClass.DEPENDENCY_FAILURE,
                CauseClass.CASCADING_FAILURE,
            ):
                if hypothesis.service in unhealthy:
                    return EvidenceAssessment(
                        hypothesis_id=hypothesis.hypothesis_id,
                        polarity=Polarity.SUPPORTS,
                        weight=0.75,
                        summary=f"{hypothesis.service} is a degraded upstream dependency",
                    )

                # Absence of evidence is not evidence of absence. A datastore
                # that is merely slow, or one that is down hard enough to stop
                # emitting, produces no telemetry of its own -- and its silence
                # is precisely what its callers are complaining about. Treating
                # "no observations" as "healthy" refutes the correct hypothesis
                # in exactly the case the system most needs to get right.
                entry = next(
                    (
                        item
                        for item in payload.get("health", [])
                        if item.get("service") == hypothesis.service
                    ),
                    None,
                )
                if entry is not None and not entry.get("has_telemetry", True):
                    return EvidenceAssessment(
                        hypothesis_id=hypothesis.hypothesis_id,
                        polarity=Polarity.NEUTRAL,
                        weight=0.0,
                        summary=(
                            f"{hypothesis.service} emits no telemetry of its own, so "
                            f"its health can neither be confirmed nor ruled out from here"
                        ),
                    )

                return EvidenceAssessment(
                    hypothesis_id=hypothesis.hypothesis_id,
                    polarity=Polarity.REFUTES,
                    weight=0.7,
                    summary=(
                        f"{hypothesis.service} is reporting normally, so it is "
                        f"unlikely to be dragging its dependents down"
                    ),
                )

        return None

    # ------------------------------------------------------------- falsification

    async def design_falsification(
        self, context: ReasoningContext, *, hypothesis: Hypothesis
    ) -> FalsificationProbe | None:
        """The check most likely to disprove this hypothesis.

        Every probe is a *timing* or *absence* question, because those are the
        ones that actually discriminate. "Is there a deploy" confirms; "do the
        errors start before the deploy" refutes.
        """
        # The pivot has to be the actual deploy instant. Passing a label the
        # tool does not understand makes it fall back to the window midpoint,
        # and the probe then asks a question whose answer means nothing.
        deploy_at = next(
            (
                deploy.deployed_at.isoformat()
                for deploy in context.deploys
                if deploy.service == hypothesis.service
            ),
            None,
        )

        probes: dict[CauseClass, tuple[str, str, dict, str]] = {
            CauseClass.BAD_DEPLOY: (
                f"did errors in {hypothesis.service} begin before the deploy landed?",
                "compare_windows",
                {
                    "service": hypothesis.service,
                    "metric": "error_rate",
                    **({"pivot_iso": deploy_at} if deploy_at else {}),
                },
                "the error rate should be near zero before the deploy and raised after it",
            ),
            CauseClass.DEPENDENCY_FAILURE: (
                f"did {hypothesis.service} degrade before its dependents did?",
                "compare_windows",
                {"service": hypothesis.service, "metric": "error_rate"},
                "the upstream should fail at or before the first downstream error",
            ),
            CauseClass.RESOURCE_SATURATION: (
                f"did saturation on {hypothesis.service} precede the latency rise?",
                "metric_anomalies",
                {"service": hypothesis.service, "ordered": True},
                "the saturation metric should move before latency, not with it",
            ),
            CauseClass.TRAFFIC_SPIKE: (
                f"did the error rate on {hypothesis.service} track request rate?",
                "metric_query",
                {"service": hypothesis.service, "metric": "request_rate"},
                "errors should rise and fall with load rather than independently",
            ),
            CauseClass.CASCADING_FAILURE: (
                f"is {hypothesis.service} genuinely the earliest service to fail?",
                "service_health",
                {"services": [hypothesis.service], "ordered_by": "first_error"},
                f"{hypothesis.service} should show the earliest first-error timestamp",
            ),
        }

        probe = probes.get(hypothesis.cause_class)
        if probe is None:
            return None

        question, tool_name, arguments, expected = probe
        return FalsificationProbe(
            hypothesis_id=hypothesis.hypothesis_id,
            question=question,
            tool_name=tool_name,
            arguments=arguments,
            expected_if_true=expected,
        )

    # ----------------------------------------------------------------- narrative

    async def narrate(self, context: ReasoningContext) -> Narrative:
        """Assemble the summary from the evidence, not from a generation.

        Every sentence here is a restatement of something already recorded, so
        the narrative cannot assert anything the evidence does not contain --
        the strongest possible form of the ADR-004 guarantee.
        """
        if not context.hypotheses:
            return Narrative(
                summary=(
                    f"No anomaly was found in the telemetry for "
                    f"{context.brief.window}. The reported symptom "
                    f"({context.brief.symptom}) may not be visible in the signals "
                    f"collected for the affected services."
                ),
                confidence_note="no hypotheses were formed, so nothing is being claimed",
            )

        leader = max(context.hypotheses, key=lambda item: item.confidence)
        supporting = leader.supporting
        refuting = leader.refuting

        parts = [
            f"Most likely cause: {leader.statement}.",
            f"Confidence {leader.confidence:.0%}, from {len(supporting)} supporting "
            f"and {len(refuting)} refuting observation(s).",
        ]
        if supporting:
            parts.append("Supporting: " + "; ".join(item.summary for item in supporting[:3]) + ".")
        if refuting:
            parts.append(
                "Against: " + "; ".join(item.summary for item in refuting[:2]) + "."
            )

        runners_up = [
            item
            for item in sorted(context.hypotheses, key=lambda h: h.confidence, reverse=True)[1:3]
            if item.confidence > 0.15
        ]
        if runners_up:
            parts.append(
                "Also considered: "
                + "; ".join(f"{item.statement} ({item.confidence:.0%})" for item in runners_up)
                + "."
            )

        note = (
            "every statement above is derived from a recorded tool result; "
            "nothing is inferred beyond the evidence"
        )
        return Narrative(summary=" ".join(parts), confidence_note=note)

    async def health_check(self) -> bool:
        """Always reachable. That is the point of having it last in the chain."""
        return True
