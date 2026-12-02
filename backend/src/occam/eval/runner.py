"""The evaluation runner.

Generates the standard suite, investigates every case with a given engine, and
scores the result against ground truth. Pure in the sense that matters: no
database, no network, deterministic seeds -- so `occam evaluate` produces the
same numbers on a laptop and on a CI runner.

Citations are re-executed rather than trusted. After an investigation finishes,
every piece of evidence it cited is run again through the same tool with the
same arguments and the result re-digested. That is what makes the hallucination
rate a measurement instead of an assertion, and it is why this runner is worth
more than the accuracy column alone.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..application.agent.orchestrator import InvestigationOrchestrator, InvestigationRequest
from ..application.ports.reasoning import ReasoningEngine
from ..application.ports.tools import ToolContext
from ..application.tools.telemetry_tools import build_registry
from ..core.clock import Clock, SystemClock
from ..core.logging import get_logger
from ..domain.investigation.models import CauseClass, Investigation, digest_result
from .generators.incidents import GeneratedCase, GroundTruth, IncidentGenerator, standard_suite
from .metrics.scoring import CaseScore, SuiteScore, score_case

logger = get_logger(__name__)


@dataclass(slots=True)
class CaseOutcome:
    case: GeneratedCase
    investigation: Investigation
    score: CaseScore


class EvaluationRunner:
    """Runs the suite against one engine."""

    def __init__(
        self,
        *,
        engine: ReasoningEngine,
        clock: Clock | None = None,
        max_steps: int = 20,
        max_seconds: float = 120.0,
        verify_citations: bool = True,
    ) -> None:
        self.engine = engine
        self.clock = clock or SystemClock()
        self.max_steps = max_steps
        self.max_seconds = max_seconds
        self.verify_citations = verify_citations

    async def run_case(self, case: GeneratedCase) -> CaseOutcome:
        truth = case.ground_truth
        tools = build_registry(case.store)

        orchestrator = InvestigationOrchestrator(
            engine=self.engine,
            tools=tools,
            store=case.store,
            clock=self.clock,
            max_steps=self.max_steps,
            max_seconds=self.max_seconds,
        )
        investigation = await orchestrator.run(
            InvestigationRequest(
                tenant_id=case.tenant_id,
                incident_id=truth.case_id,
                title=truth.title,
                symptom=truth.symptom,
                window=truth.incident_window,
                affected_services=truth.affected_services,
            )
        )

        reproduced = (
            await self._reproduce_citations(case, investigation)
            if self.verify_citations
            else None
        )
        score = score_case(investigation, truth, reproduced_digests=reproduced)
        return CaseOutcome(case=case, investigation=investigation, score=score)

    async def run_suite(
        self,
        *,
        seeds: tuple[int, ...] = (11, 23, 37),
        include_quiet: bool = True,
    ) -> SuiteScore:
        suite = SuiteScore(engine=self.engine.name)

        for cause_class, seed in standard_suite(seeds=seeds):
            case = IncidentGenerator(seed=seed).generate(cause_class)
            outcome = await self.run_case(case)
            suite.cases.append(outcome.score)

        if include_quiet:
            # Without these the suite rewards a system that always answers.
            for seed in seeds:
                case = IncidentGenerator(seed=seed).generate_quiet()
                outcome = await self.run_case(case)
                suite.cases.append(outcome.score)

        return suite

    async def _reproduce_citations(
        self, case: GeneratedCase, investigation: Investigation
    ) -> dict[str, str]:
        """Re-run every cited tool call and re-digest the result.

        A citation that no longer reproduces means the claim resting on it is
        unfounded. Running the tools a second time -- rather than comparing
        against a cached result -- is the whole point: a cache would reproduce
        a fabricated digest just as faithfully as a real one.
        """
        truth = case.ground_truth
        tools = build_registry(case.store)
        tool_context = ToolContext(
            tenant_id=case.tenant_id,
            window=truth.incident_window,
            baseline_window=truth.incident_window.baseline(6),
        )

        digests: dict[str, str] = {}
        for evidence in investigation.evidence:
            tool = tools.get(evidence.tool_name)
            if tool is None:
                continue
            try:
                result = await tool.execute(tool_context, **evidence.arguments)
            except Exception as exc:  # a failed replay is a failed citation
                logger.info(
                    "citation did not replay",
                    extra={"tool": evidence.tool_name, "detail": str(exc)},
                )
                digests[evidence.evidence_id] = "<replay-failed>"
                continue
            digests[evidence.evidence_id] = digest_result(result.payload)
        return digests


def format_report(suite: SuiteScore, *, baseline: SuiteScore | None = None) -> str:
    """A console report, optionally against a baseline.

    The comparison column is the point of the whole harness: a number with
    nothing to compare it against says very little.
    """
    data = suite.as_dict()
    lines = [
        f"engine: {suite.engine}    cases: {data['cases']} "
        f"({data['diagnostic_cases']} diagnostic, {data['quiet_cases']} quiet)",
        "",
    ]

    rows = [
        ("Root cause, exact (class + service)", "top1_accuracy", True),
        ("Cause class correct", "cause_accuracy", True),
        ("Root service correct", "service_accuracy", True),
        ("Correct answer in top 3", "top3_accuracy", True),
        ("Correctly declined on quiet windows", "abstention_accuracy", True),
        ("Evidence precision (decoys penalised)", "evidence_precision", True),
        ("Evidence recall", "evidence_recall", True),
        ("Tool recall (necessary tools called)", "tool_recall", True),
        ("Tool precision (restraint)", "tool_precision", True),
        ("Hallucination rate (lower is better)", "hallucination_rate", True),
        ("Mean steps per investigation", "mean_steps", False),
        ("Mean seconds per investigation", "mean_seconds", False),
        ("Ended on budget, not evidence", "budget_exhaustion_rate", True),
    ]

    width = max(len(label) for label, _, _ in rows)
    for label, key, as_percent in rows:
        value = data[key]
        rendered = f"{value:>7.1%}" if as_percent else f"{value:>7.2f}"
        line = f"  {label:<{width}}  {rendered}"
        if baseline is not None:
            other = baseline.as_dict()[key]
            delta = value - other
            sign = "+" if delta >= 0 else ""
            comparison = (
                f"{sign}{delta:.1%}" if as_percent else f"{sign}{delta:.2f}"
            )
            line += f"   (baseline {other:.3g}, {comparison})"
        lines.append(line)

    failures = [
        case
        for case in suite.cases
        if not case.exact_match and not case.abstention_correct
    ]
    if failures:
        lines.extend(["", "  Cases that did not land exactly:"])
        for case in failures[:10]:
            note = f" -- {case.notes[0]}" if case.notes else ""
            lines.append(f"    {case.case_id:<28} verdict={case.verdict}{note}")

    return "\n".join(lines)


def all_cause_classes() -> list[CauseClass]:
    return [cause for cause, _ in standard_suite(seeds=(0,))]


def ground_truth_for(cause_class: CauseClass, seed: int) -> GroundTruth:
    return IncidentGenerator(seed=seed).generate(cause_class).ground_truth
