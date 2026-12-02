"""The investigation aggregate.

An investigation is a bounded, replayable search for the cause of an incident.
Everything the agent does lands here as state: the hypotheses it formed, the
evidence it gathered, the tool calls it made, and what it spent doing so.

Two ideas carry most of the weight.

**Evidence is a citation, not a sentence.** Every piece of evidence names the
tool call that produced it and carries a digest of that call's result. A claim
that cannot point at one is removed before a human sees it (ADR-004), which is
what turns "did the model hallucinate" from a judgement into a re-execution.

**Confidence is accumulated in log-odds.** Evidence adds or subtracts belief
rather than overwriting it, which makes the order evidence arrives in
irrelevant -- a property worth having, because the order is an artefact of
which tool happened to be called first.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from ...core.errors import IllegalStateTransitionError
from ...core.ids import IdPrefix, new_id

# A clean disproof outweighs a confirmation. You can confirm a wrong hypothesis
# by coincidence -- a deploy that happened to land nearby, an unrelated anomaly
# in the same window -- but "if this were the cause we would also see X, and X
# is absent" is far harder to produce by accident. This asymmetry is what gives
# the falsification phase teeth.
REFUTATION_MULTIPLIER = 1.6

# How much a single maximum-weight piece of evidence moves the log-odds.
EVIDENCE_SCALE = 1.8

# Correlated evidence must not be counted as independent. Three novel templates
# from one service are mostly one observation, so repeated evidence of the same
# kind decays geometrically.
CORRELATION_DECAY = 0.55

_MIN_PRIOR = 0.01
_MAX_PRIOR = 0.99


class CauseClass(StrEnum):
    """The families of root cause this system can name.

    A closed set on purpose: the evaluation harness measures whether the right
    class was chosen, which requires the classes to be the same ones the
    synthetic generator injects. An open-ended free-text cause cannot be scored.
    """

    BAD_DEPLOY = "bad_deploy"
    DEPENDENCY_FAILURE = "dependency_failure"
    RESOURCE_SATURATION = "resource_saturation"
    CONFIG_CHANGE = "config_change"
    TRAFFIC_SPIKE = "traffic_spike"
    EXTERNAL_PROVIDER = "external_provider"
    DATA_ISSUE = "data_issue"
    CASCADING_FAILURE = "cascading_failure"
    UNKNOWN = "unknown"


class Phase(StrEnum):
    """Where an investigation is in its loop.

    Ordered as the loop runs them. GATHER and FALSIFY can repeat; the others
    happen once per round.
    """

    TRIAGE = "triage"
    HYPOTHESIZE = "hypothesize"
    GATHER = "gather"
    FALSIFY = "falsify"
    SCORE = "score"
    REPORT = "report"


class Polarity(StrEnum):
    SUPPORTS = "supports"
    REFUTES = "refutes"
    NEUTRAL = "neutral"


class HypothesisStatus(StrEnum):
    PROPOSED = "proposed"
    SUPPORTED = "supported"
    REFUTED = "refuted"
    INCONCLUSIVE = "inconclusive"


class InvestigationStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class Verdict(StrEnum):
    """How an investigation ended.

    `INCONCLUSIVE` is a first-class, respectable outcome. A system that always
    produces an answer produces wrong answers, and the evaluation scores
    abstention correctness precisely so that declining on genuinely ambiguous
    evidence is rewarded rather than punished (ADR-008).
    """

    EXPLAINED = "explained"
    INCONCLUSIVE = "inconclusive"
    NO_SIGNAL = "no_signal"
    ABORTED = "aborted"


class BudgetKind(StrEnum):
    STEPS = "steps"
    TOKENS = "tokens"
    SECONDS = "seconds"


def digest_result(payload: object) -> str:
    """A stable digest of a tool result.

    Sorted keys and compact separators so the same logical result always
    digests identically regardless of dict ordering -- otherwise re-executing a
    citation would "fail" because Python iterated a dict differently.
    """
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def call_signature(tool_name: str, arguments: dict) -> str:
    """Identity of a tool call, for repeat detection."""
    return f"{tool_name}:{digest_result(arguments)}"


@dataclass(slots=True)
class Budget:
    """Three independent ceilings, checked in one place.

    One guard rather than three scattered checks, because the failure mode is a
    code path that forgot one of them and burned a tenant's monthly token
    allowance on a single runaway investigation.
    """

    max_steps: int
    max_tokens: int
    max_seconds: float
    steps_used: int = 0
    tokens_used: int = 0
    seconds_used: float = 0.0

    # Scoring and reporting happen exactly once and are not optional, so the
    # search has to stop short of the ceiling or they push straight through it.
    # Without this reserve `max_steps` is an aspiration rather than a limit --
    # a run capped at 3 steps was observed finishing at 5.
    terminal_reserve: int = 2

    def charge(self, *, steps: int = 0, tokens: int = 0, seconds: float = 0.0) -> None:
        if steps < 0 or tokens < 0 or seconds < 0:
            raise ValueError("budget charges must be non-negative")
        self.steps_used += steps
        self.tokens_used += tokens
        self.seconds_used += seconds

    def exhausted(self) -> BudgetKind | None:
        """Which budget ran out, or None. Checked before every transition.

        The step check leaves `terminal_reserve` unspent so the mandatory
        closing phases fit inside the declared ceiling.
        """
        if self.steps_used >= max(self.max_steps - self.terminal_reserve, 1):
            return BudgetKind.STEPS
        if self.tokens_used >= self.max_tokens:
            return BudgetKind.TOKENS
        if self.seconds_used >= self.max_seconds:
            return BudgetKind.SECONDS
        return None

    @property
    def steps_remaining(self) -> int:
        """Search steps left, excluding the reserve."""
        return max(0, self.max_steps - self.terminal_reserve - self.steps_used)

    @property
    def over_ceiling(self) -> bool:
        """True if total spend passed the declared ceiling. Always False."""
        return self.steps_used > self.max_steps

    def snapshot(self) -> dict[str, float]:
        return {
            "steps_used": self.steps_used,
            "steps_max": self.max_steps,
            "tokens_used": self.tokens_used,
            "tokens_max": self.max_tokens,
            "seconds_used": round(self.seconds_used, 3),
            "seconds_max": self.max_seconds,
        }


@dataclass(slots=True)
class Evidence:
    """One observation, bound to the tool call that produced it.

    `result_digest` is what makes a citation checkable: re-run the call, digest
    the result, compare. A claim whose evidence no longer reproduces is either
    stale or invented, and both should be removed from a report.
    """

    evidence_id: str
    tool_name: str
    arguments: dict
    result_digest: str
    summary: str
    polarity: Polarity = Polarity.NEUTRAL
    weight: float = 0.5
    signal_kind: str | None = None
    service: str | None = None

    def __post_init__(self) -> None:
        if not 0.0 <= self.weight <= 1.0:
            raise ValueError(f"evidence weight {self.weight} outside [0, 1]")
        if not self.summary.strip():
            raise ValueError("evidence must carry a human-readable summary")

    @classmethod
    def create(
        cls,
        *,
        tool_name: str,
        arguments: dict,
        result: object,
        summary: str,
        polarity: Polarity = Polarity.NEUTRAL,
        weight: float = 0.5,
        signal_kind: str | None = None,
        service: str | None = None,
    ) -> Evidence:
        return cls(
            evidence_id=new_id(IdPrefix.EVIDENCE),
            tool_name=tool_name,
            arguments=arguments,
            result_digest=digest_result(result),
            summary=summary,
            polarity=polarity,
            weight=weight,
            signal_kind=signal_kind,
            service=service,
        )

    @property
    def citation(self) -> str:
        """How the evidence is rendered in a report, so a reader can re-run it."""
        rendered = ", ".join(f"{key}={value!r}" for key, value in sorted(self.arguments.items()))
        return f"{self.tool_name}({rendered})"


@dataclass(slots=True)
class Hypothesis:
    """A candidate cause and the evidence for and against it."""

    hypothesis_id: str
    cause_class: CauseClass
    service: str
    statement: str
    prior: float = 0.2
    evidence: list[Evidence] = field(default_factory=list)
    status: HypothesisStatus = HypothesisStatus.PROPOSED
    falsification_probe: str = ""

    def __post_init__(self) -> None:
        if not _MIN_PRIOR <= self.prior <= _MAX_PRIOR:
            raise ValueError(f"prior {self.prior} outside [{_MIN_PRIOR}, {_MAX_PRIOR}]")
        if not self.statement.strip():
            raise ValueError("a hypothesis must state something")

    @classmethod
    def create(
        cls,
        *,
        cause_class: CauseClass,
        service: str,
        statement: str,
        prior: float = 0.2,
        falsification_probe: str = "",
    ) -> Hypothesis:
        return cls(
            hypothesis_id=new_id(IdPrefix.HYPOTHESIS),
            cause_class=cause_class,
            service=service,
            statement=statement,
            prior=min(max(prior, _MIN_PRIOR), _MAX_PRIOR),
            falsification_probe=falsification_probe,
        )

    def add_evidence(self, evidence: Evidence) -> None:
        self.evidence.append(evidence)

    @property
    def supporting(self) -> list[Evidence]:
        return [item for item in self.evidence if item.polarity is Polarity.SUPPORTS]

    @property
    def refuting(self) -> list[Evidence]:
        return [item for item in self.evidence if item.polarity is Polarity.REFUTES]

    @property
    def confidence(self) -> float:
        """Belief in this hypothesis, in [0, 1].

        Accumulated in log-odds so that evidence combines additively and the
        result does not depend on the order it arrived in. Two corrections on
        top of the naive sum:

        - **Refutation outweighs support**, by `REFUTATION_MULTIPLIER`.
        - **Evidence of the same kind decays geometrically.** Three novel
          templates from one service are close to one observation, not three;
          treating them as independent is how a single anomaly gets
          triple-counted into false certainty.
        """
        log_odds = math.log(self.prior / (1.0 - self.prior))
        seen_kinds: dict[str, int] = {}

        for item in self.evidence:
            if item.polarity is Polarity.NEUTRAL:
                continue
            kind = item.signal_kind or item.tool_name
            occurrence = seen_kinds.get(kind, 0)
            seen_kinds[kind] = occurrence + 1

            contribution = item.weight * EVIDENCE_SCALE * (CORRELATION_DECAY**occurrence)
            if item.polarity is Polarity.REFUTES:
                log_odds -= contribution * REFUTATION_MULTIPLIER
            else:
                log_odds += contribution

        return 1.0 / (1.0 + math.exp(-log_odds))

    def settle(self, *, supported_at: float = 0.6, refuted_at: float = 0.25) -> HypothesisStatus:
        """Classify the hypothesis from its current confidence.

        The band between the two thresholds is deliberately wide. Forcing every
        hypothesis into supported-or-refuted would mean reporting a cause on
        evidence that genuinely does not decide the question.
        """
        score = self.confidence
        if score >= supported_at:
            self.status = HypothesisStatus.SUPPORTED
        elif score <= refuted_at:
            self.status = HypothesisStatus.REFUTED
        else:
            self.status = HypothesisStatus.INCONCLUSIVE
        return self.status


@dataclass(slots=True)
class ToolCallRecord:
    """One tool invocation, kept so the trajectory can be replayed and scored."""

    step: int
    phase: Phase
    tool_name: str
    arguments: dict
    result_digest: str
    duration_ms: float = 0.0
    repeat: bool = False
    error: str | None = None

    @property
    def signature(self) -> str:
        return call_signature(self.tool_name, self.arguments)


@dataclass(slots=True)
class Finding:
    """A claim in the final report, bound to the evidence that supports it.

    `evidence_ids` is never empty. The report assembler drops any finding that
    arrives without one, which is the enforcement point for ADR-004.
    """

    finding_id: str
    statement: str
    evidence_ids: list[str]
    confidence: float

    def __post_init__(self) -> None:
        if not self.evidence_ids:
            raise ValueError("a finding must cite at least one piece of evidence")

    @classmethod
    def create(cls, statement: str, evidence_ids: list[str], confidence: float) -> Finding:
        return cls(
            finding_id=new_id(IdPrefix.FINDING),
            statement=statement,
            evidence_ids=list(evidence_ids),
            confidence=confidence,
        )


_ALLOWED_STATUS_TRANSITIONS: dict[InvestigationStatus, frozenset[InvestigationStatus]] = {
    InvestigationStatus.QUEUED: frozenset(
        {InvestigationStatus.RUNNING, InvestigationStatus.FAILED}
    ),
    InvestigationStatus.RUNNING: frozenset(
        {InvestigationStatus.COMPLETED, InvestigationStatus.FAILED}
    ),
    InvestigationStatus.COMPLETED: frozenset(),
    InvestigationStatus.FAILED: frozenset(),
}


@dataclass(slots=True)
class Investigation:
    """The aggregate. One per attempt to explain one incident."""

    investigation_id: str
    tenant_id: str
    incident_id: str
    status: InvestigationStatus = InvestigationStatus.QUEUED
    phase: Phase = Phase.TRIAGE
    verdict: Verdict | None = None
    budget: Budget = field(default_factory=lambda: Budget(20, 60_000, 120.0))
    hypotheses: list[Hypothesis] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    engine_used: str = "deterministic"
    narrative: str = ""
    stopped_because: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    version: int = 0

    _consecutive_repeats: int = field(default=0, repr=False)

    # -- Lifecycle ----------------------------------------------------------

    def transition_to(self, status: InvestigationStatus) -> None:
        allowed = _ALLOWED_STATUS_TRANSITIONS[self.status]
        if status not in allowed:
            raise IllegalStateTransitionError(
                f"an investigation cannot go from {self.status.value} to {status.value}",
                investigation_id=self.investigation_id,
                current=self.status.value,
                requested=status.value,
            )
        self.status = status

    def begin(self, now: datetime) -> None:
        self.transition_to(InvestigationStatus.RUNNING)
        self.started_at = now

    def finish(self, verdict: Verdict, now: datetime, *, because: str = "") -> None:
        self.transition_to(InvestigationStatus.COMPLETED)
        self.verdict = verdict
        self.finished_at = now
        if because:
            self.stopped_because = because

    def fail(self, reason: str, now: datetime) -> None:
        self.transition_to(InvestigationStatus.FAILED)
        self.verdict = Verdict.ABORTED
        self.stopped_because = reason
        self.finished_at = now

    # -- The loop guard -----------------------------------------------------

    def may_continue(self) -> tuple[bool, str]:
        """The single gate every transition passes through.

        Returns whether to proceed and, if not, why -- which becomes
        `stopped_because` on the investigation, so a run that ended on budget
        rather than on evidence says so in the report instead of looking like a
        confident conclusion.
        """
        if self.status is not InvestigationStatus.RUNNING:
            return False, f"investigation is {self.status.value}"
        exhausted = self.budget.exhausted()
        if exhausted is not None:
            return False, f"{exhausted.value} budget exhausted"
        if self._consecutive_repeats >= 2:
            return False, "the agent repeated the same tool call without making progress"
        return True, ""

    # -- Recording ----------------------------------------------------------

    def record_tool_call(
        self,
        *,
        tool_name: str,
        arguments: dict,
        result: object,
        duration_ms: float = 0.0,
        error: str | None = None,
    ) -> ToolCallRecord:
        """Append a tool call, flagging it when it repeats an earlier one.

        A repeat is not refused -- the result is still correct, and a second
        look at the same data is sometimes legitimate. It is *counted*, and two
        consecutive repeats end the run, because an agent re-asking a question
        it already has the answer to has stopped making progress (ADR-008).
        """
        signature = call_signature(tool_name, arguments)
        is_repeat = any(record.signature == signature for record in self.tool_calls)
        self._consecutive_repeats = self._consecutive_repeats + 1 if is_repeat else 0

        record = ToolCallRecord(
            step=self.budget.steps_used,
            phase=self.phase,
            tool_name=tool_name,
            arguments=arguments,
            result_digest=digest_result(result),
            duration_ms=duration_ms,
            repeat=is_repeat,
            error=error,
        )
        self.tool_calls.append(record)
        return record

    def cached_result_digest(self, tool_name: str, arguments: dict) -> str | None:
        signature = call_signature(tool_name, arguments)
        for record in self.tool_calls:
            if record.signature == signature and record.error is None:
                return record.result_digest
        return None

    def add_evidence(self, evidence: Evidence) -> Evidence:
        self.evidence.append(evidence)
        return evidence

    def add_hypothesis(self, hypothesis: Hypothesis) -> Hypothesis:
        self.hypotheses.append(hypothesis)
        return hypothesis

    def evidence_by_id(self, evidence_id: str) -> Evidence | None:
        return next((item for item in self.evidence if item.evidence_id == evidence_id), None)

    # -- Results ------------------------------------------------------------

    def ranked_hypotheses(self) -> list[Hypothesis]:
        return sorted(self.hypotheses, key=lambda item: item.confidence, reverse=True)

    def leading_hypothesis(self) -> Hypothesis | None:
        ranked = self.ranked_hypotheses()
        return ranked[0] if ranked else None

    def decide_verdict(self, *, min_confidence: float) -> Verdict:
        """What this investigation concluded, from the evidence it gathered.

        Three distinct outcomes, which a single "did we find it" boolean would
        conflate:

        - `NO_SIGNAL`: nothing anomalous was found at all. Often correct -- the
          reported symptom may not be in this telemetry.
        - `INCONCLUSIVE`: leads existed but none survived scrutiny.
        - `EXPLAINED`: one hypothesis cleared the bar.
        """
        if not self.hypotheses:
            return Verdict.NO_SIGNAL
        leader = self.leading_hypothesis()
        if leader is None or leader.confidence < min_confidence:
            return Verdict.INCONCLUSIVE
        if leader.status is HypothesisStatus.REFUTED:
            return Verdict.INCONCLUSIVE
        if not leader.evidence:
            # Confidence derived purely from a prior is a guess dressed as a
            # conclusion. Nothing was observed, so nothing is explained.
            return Verdict.INCONCLUSIVE
        return Verdict.EXPLAINED

    def uncited_findings(self) -> list[Finding]:
        """Findings whose evidence is not in this investigation.

        Should always be empty. It is computed rather than assumed because the
        report assembler drops whatever it returns, and a silent enforcement
        that is never checked is an enforcement that can quietly stop working.
        """
        known = {item.evidence_id for item in self.evidence}
        return [
            finding
            for finding in self.findings
            if not set(finding.evidence_ids).issubset(known)
        ]
