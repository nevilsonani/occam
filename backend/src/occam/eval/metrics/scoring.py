"""Evaluation metrics.

Measuring an RCA system is harder than measuring a classifier, because "right
answer" has structure: naming the correct *cause class* on the wrong service is
a different failure from naming the right service with the wrong class, and
both differ from confidently explaining a window where nothing was wrong.

Every metric here is computed against ground truth that the generator knows by
construction. Nothing is a model judging a model.

The three that are unusual and worth reading closely:

**Hallucination rate is mechanical.** Every finding cites evidence; every piece
of evidence names a tool call and a digest of its result. Re-execute the call,
re-digest, compare. A claim whose citation does not reproduce is a hallucinated
claim, and no judgement is involved.

**Evidence precision needs decoys.** Recall alone rewards citing everything. The
generator plants unrelated deploys and a permanently noisy service, so citing
them is measurably wrong.

**Abstention is scored.** A system that always answers is rewarded by accuracy
alone. Quiet cases -- windows with nothing wrong -- check that the right answer
is sometimes "nothing happened here".
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...domain.investigation.models import Investigation, Verdict
from ..generators.incidents import GroundTruth


@dataclass(slots=True)
class CaseScore:
    """How one investigation did against one known incident."""

    case_id: str
    cause_class: str
    verdict: str
    engine: str

    cause_correct: bool = False
    service_correct: bool = False
    exact_match: bool = False
    in_top_three: bool = False
    near_miss: bool = False

    abstention_correct: bool | None = None

    evidence_precision: float = 0.0
    evidence_recall: float = 0.0
    cited_decoys: int = 0

    tool_recall: float = 0.0
    tool_precision: float = 0.0
    tools_called: int = 0

    hallucinated_findings: int = 0
    total_findings: int = 0
    uncited_findings: int = 0

    steps_used: int = 0
    seconds_used: float = 0.0
    tokens_used: int = 0
    stopped_on_budget: bool = False

    notes: list[str] = field(default_factory=list)

    @property
    def hallucination_rate(self) -> float:
        if not self.total_findings:
            return 0.0
        return self.hallucinated_findings / self.total_findings


@dataclass(slots=True)
class SuiteScore:
    """Aggregate over a whole run."""

    engine: str
    cases: list[CaseScore] = field(default_factory=list)

    def _mean(self, attribute: str, *, only: list[CaseScore] | None = None) -> float:
        rows = only if only is not None else self.cases
        if not rows:
            return 0.0
        return sum(getattr(row, attribute) for row in rows) / len(rows)

    @property
    def diagnostic_cases(self) -> list[CaseScore]:
        """Cases with a real injected fault, excluding the quiet ones."""
        return [case for case in self.cases if case.abstention_correct is None]

    @property
    def quiet_cases(self) -> list[CaseScore]:
        return [case for case in self.cases if case.abstention_correct is not None]

    @property
    def top1_accuracy(self) -> float:
        """Exact match: right cause class *and* right service."""
        rows = self.diagnostic_cases
        return sum(1 for case in rows if case.exact_match) / len(rows) if rows else 0.0

    @property
    def cause_accuracy(self) -> float:
        rows = self.diagnostic_cases
        return sum(1 for case in rows if case.cause_correct) / len(rows) if rows else 0.0

    @property
    def service_accuracy(self) -> float:
        rows = self.diagnostic_cases
        return sum(1 for case in rows if case.service_correct) / len(rows) if rows else 0.0

    @property
    def top3_accuracy(self) -> float:
        rows = self.diagnostic_cases
        return sum(1 for case in rows if case.in_top_three) / len(rows) if rows else 0.0

    @property
    def abstention_accuracy(self) -> float:
        rows = self.quiet_cases
        return sum(1 for case in rows if case.abstention_correct) / len(rows) if rows else 0.0

    @property
    def evidence_precision(self) -> float:
        return self._mean("evidence_precision", only=self.diagnostic_cases)

    @property
    def evidence_recall(self) -> float:
        return self._mean("evidence_recall", only=self.diagnostic_cases)

    @property
    def tool_recall(self) -> float:
        return self._mean("tool_recall")

    @property
    def tool_precision(self) -> float:
        return self._mean("tool_precision")

    @property
    def hallucination_rate(self) -> float:
        """Share of all findings across the suite whose citation does not hold.

        Pooled rather than averaged per case: a case with one bad finding out
        of one should not weigh the same as a case with one bad finding out of
        twenty.
        """
        total = sum(case.total_findings for case in self.cases)
        if not total:
            return 0.0
        return sum(case.hallucinated_findings for case in self.cases) / total

    @property
    def mean_steps(self) -> float:
        return self._mean("steps_used")

    @property
    def mean_seconds(self) -> float:
        return self._mean("seconds_used")

    @property
    def budget_exhaustion_rate(self) -> float:
        """How often a run ended on budget rather than on evidence.

        A high number invalidates the accuracy figures above it -- the system
        is being cut off mid-thought, not deciding.
        """
        if not self.cases:
            return 0.0
        return sum(1 for case in self.cases if case.stopped_on_budget) / len(self.cases)

    def as_dict(self) -> dict:
        return {
            "engine": self.engine,
            "cases": len(self.cases),
            "diagnostic_cases": len(self.diagnostic_cases),
            "quiet_cases": len(self.quiet_cases),
            "top1_accuracy": round(self.top1_accuracy, 4),
            "cause_accuracy": round(self.cause_accuracy, 4),
            "service_accuracy": round(self.service_accuracy, 4),
            "top3_accuracy": round(self.top3_accuracy, 4),
            "abstention_accuracy": round(self.abstention_accuracy, 4),
            "evidence_precision": round(self.evidence_precision, 4),
            "evidence_recall": round(self.evidence_recall, 4),
            "tool_recall": round(self.tool_recall, 4),
            "tool_precision": round(self.tool_precision, 4),
            "hallucination_rate": round(self.hallucination_rate, 4),
            "mean_steps": round(self.mean_steps, 2),
            "mean_seconds": round(self.mean_seconds, 3),
            "budget_exhaustion_rate": round(self.budget_exhaustion_rate, 4),
        }


def score_case(
    investigation: Investigation,
    truth: GroundTruth,
    *,
    reproduced_digests: dict[str, str] | None = None,
) -> CaseScore:
    """Grade one investigation.

    `reproduced_digests` maps evidence id to the digest obtained by *re-running*
    that evidence's tool call. Supplying it turns hallucination detection from
    a structural check ("is this evidence id known") into a semantic one ("does
    the cited result still say what the claim says it says").
    """
    score = CaseScore(
        case_id=truth.case_id,
        cause_class=truth.cause_class.value,
        verdict=investigation.verdict.value if investigation.verdict else "none",
        engine=investigation.engine_used,
        steps_used=investigation.budget.steps_used,
        seconds_used=investigation.budget.seconds_used,
        tokens_used=investigation.budget.tokens_used,
        stopped_on_budget="budget exhausted" in (investigation.stopped_because or ""),
    )

    ranked = investigation.ranked_hypotheses()
    leader = ranked[0] if ranked else None

    # -- Quiet cases are graded only on whether the system declined ---------
    if truth.is_no_signal_case:
        score.abstention_correct = investigation.verdict in (
            Verdict.NO_SIGNAL,
            Verdict.INCONCLUSIVE,
        )
        if not score.abstention_correct and leader is not None:
            score.notes.append(
                f"claimed {leader.cause_class.value} on a window with no injected fault"
            )
        _score_tools(score, investigation, truth)
        _score_findings(score, investigation, reproduced_digests)
        return score

    # -- Diagnostic cases ---------------------------------------------------
    if leader is not None:
        score.cause_correct = leader.cause_class is truth.cause_class
        score.service_correct = leader.service in truth.causal_services
        score.exact_match = score.cause_correct and score.service_correct
        # Naming the service where the symptom surfaced, rather than the
        # service that caused it, is a specific and common failure worth
        # distinguishing from being wholly wrong.
        score.near_miss = (
            not score.exact_match and leader.service == truth.symptom_service
        )

    score.in_top_three = any(
        hypothesis.cause_class is truth.cause_class
        and hypothesis.service in truth.causal_services
        for hypothesis in ranked[:3]
    )

    _score_evidence(score, investigation, truth)
    _score_tools(score, investigation, truth)
    _score_findings(score, investigation, reproduced_digests)
    return score


def _score_evidence(
    score: CaseScore, investigation: Investigation, truth: GroundTruth
) -> None:
    """Precision and recall over the evidence actually cited.

    An item counts as relevant when it concerns a causal service, and as a
    decoy when it concerns a planted distractor. Evidence about neither is
    neither -- it is ordinary triage that is not wrong, just uninformative --
    so it is excluded from the denominator rather than punished.
    """
    cited = [item for item in investigation.evidence if item.service]
    if not cited:
        score.evidence_precision = 0.0
        score.evidence_recall = 0.0
        return

    relevant = [item for item in cited if item.service in truth.causal_services]
    decoys = [
        item
        for item in cited
        if item.service in truth.decoy_services
        or any(decoy in str(item.arguments) for decoy in truth.decoy_deploy_ids)
    ]

    judged = len(relevant) + len(decoys)
    score.evidence_precision = len(relevant) / judged if judged else 0.0
    score.evidence_recall = 1.0 if relevant else 0.0
    score.cited_decoys = len(decoys)

    if decoys:
        score.notes.append(f"cited {len(decoys)} planted decoy observation(s)")


def _score_tools(score: CaseScore, investigation: Investigation, truth: GroundTruth) -> None:
    """Tool selection against the set a competent investigation needs.

    Recall is graded against the *necessary* tools rather than a prescribed
    sequence: several orders are reasonable and scoring one would punish good
    alternatives. Precision here measures restraint -- calling every tool
    available scores perfect recall and is not a good investigation.
    """
    called = [record.tool_name for record in investigation.tool_calls]
    unique = set(called)
    score.tools_called = len(called)

    if truth.expected_tools:
        hit = unique & truth.expected_tools
        score.tool_recall = len(hit) / len(truth.expected_tools)
        score.tool_precision = len(hit) / len(unique) if unique else 0.0
        missing = truth.expected_tools - unique
        if missing:
            score.notes.append(f"never called {', '.join(sorted(missing))}")

    repeats = sum(1 for record in investigation.tool_calls if record.repeat)
    if repeats:
        score.notes.append(f"{repeats} repeated tool call(s)")


def _score_findings(
    score: CaseScore,
    investigation: Investigation,
    reproduced: dict[str, str] | None,
) -> None:
    """Hallucination detection by re-execution.

    Two checks. The structural one catches a finding citing evidence that does
    not exist. The semantic one re-runs each citation and compares digests: a
    claim whose cited result no longer reproduces is unfounded, whether it was
    invented or merely stale.
    """
    score.total_findings = len(investigation.findings)
    orphans = investigation.uncited_findings()
    score.uncited_findings = len(orphans)
    hallucinated = {finding.finding_id for finding in orphans}

    if reproduced:
        known = {item.evidence_id: item for item in investigation.evidence}
        for finding in investigation.findings:
            for evidence_id in finding.evidence_ids:
                evidence = known.get(evidence_id)
                fresh = reproduced.get(evidence_id)
                if evidence is None or fresh is None:
                    continue
                if fresh != evidence.result_digest:
                    hallucinated.add(finding.finding_id)
                    score.notes.append(
                        f"citation {evidence.tool_name} did not reproduce for "
                        f"finding {finding.finding_id}"
                    )

    score.hallucinated_findings = len(hallucinated)
