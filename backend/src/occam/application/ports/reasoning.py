"""The reasoning port.

Four questions an investigation needs answered, and one interface that answers
them. Which engine answers is a deployment choice (ADR-005); the loop is
written against this and never against a provider.

Every return type is a validated structure, not prose. That is the point:
`propose_hypotheses` returning `list[HypothesisProposal]` means a model that
writes a paragraph instead of an object produces a `MalformedOutputError` at
the boundary rather than a `KeyError` three layers up, and it means the
deterministic engine and a frontier model are genuinely substitutable.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, field_validator

from ...domain.investigation.models import CauseClass, Hypothesis, Polarity
from ...domain.telemetry.models import Deploy, ServiceHealth
from ...domain.telemetry.signals import Signal
from ...domain.telemetry.windows import TimeWindow

# --------------------------------------------------------------------------
# What an engine is given
# --------------------------------------------------------------------------


@dataclass(slots=True)
class IncidentBrief:
    """The question, as stated by whoever opened the incident."""

    incident_id: str
    title: str
    symptom: str
    window: TimeWindow
    affected_services: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ReasoningContext:
    """Everything the engine may look at.

    Deliberately a fixed, typed structure rather than an open bag. An engine
    cannot reach past this into the database, which means the deterministic
    engine and a hosted model see *exactly* the same inputs -- without that,
    the evaluation comparing them would be measuring access, not reasoning.
    """

    brief: IncidentBrief
    signals: list[Signal] = field(default_factory=list)
    health: list[ServiceHealth] = field(default_factory=list)
    deploys: list[Deploy] = field(default_factory=list)
    dependencies: dict[str, list[str]] = field(default_factory=dict)
    hypotheses: list[Hypothesis] = field(default_factory=list)
    observations: list[str] = field(default_factory=list)
    tools_available: list[str] = field(default_factory=list)
    tools_called: list[str] = field(default_factory=list)
    steps_remaining: int = 0

    def upstream_of(self, service: str) -> list[str]:
        """What this service calls. A failure here propagates downstream."""
        return list(self.dependencies.get(service, []))

    def downstream_of(self, service: str) -> list[str]:
        """What calls this service. Used to trace a cascade back to its origin."""
        return [
            caller
            for caller, callees in self.dependencies.items()
            if service in callees
        ]


# --------------------------------------------------------------------------
# What an engine returns
# --------------------------------------------------------------------------


class HypothesisProposal(BaseModel):
    """A candidate cause, before any evidence has been gathered for it."""

    cause_class: CauseClass
    service: str = Field(min_length=1, max_length=200)
    statement: str = Field(min_length=8, max_length=600)
    prior: float = Field(ge=0.01, le=0.99, default=0.2)
    falsification_probe: str = Field(default="", max_length=600)

    @field_validator("statement", "falsification_probe")
    @classmethod
    def _no_control_characters(cls, value: str) -> str:
        """Retrieved log text reaches these fields.

        Control characters in a statement can corrupt a terminal rendering it,
        and are never meaningful in a root-cause claim.
        """
        return "".join(
            character for character in value if character.isprintable() or character == " "
        )


class ToolPlan(BaseModel):
    """The next tool call, and why.

    `rationale` is recorded on the step. Tool-selection accuracy is an
    evaluation metric, and a wrong choice is far more diagnosable when the
    engine had to say what it was trying to learn.
    """

    tool_name: str = Field(min_length=1, max_length=100)
    arguments: dict = Field(default_factory=dict)
    rationale: str = Field(default="", max_length=400)
    targets_hypothesis_id: str | None = None


class EvidenceAssessment(BaseModel):
    """What a tool result means for a hypothesis.

    The engine's job is interpretation: the tool returns facts, this says
    whether those facts help or hurt, and how much.
    """

    hypothesis_id: str
    polarity: Polarity
    weight: float = Field(ge=0.0, le=1.0)
    summary: str = Field(min_length=4, max_length=500)


class FalsificationProbe(BaseModel):
    """A test designed to disprove a hypothesis.

    `expected_if_true` is the useful part: naming what *must* be observable if
    the hypothesis holds turns a vague "look for more evidence" into a check
    whose failure is informative.
    """

    hypothesis_id: str
    question: str = Field(min_length=8, max_length=400)
    tool_name: str = Field(min_length=1, max_length=100)
    arguments: dict = Field(default_factory=dict)
    expected_if_true: str = Field(min_length=4, max_length=400)


class Narrative(BaseModel):
    """The human-readable summary.

    Capped because it is rendered in a console and pasted into an incident
    channel, and because an unbounded generation is an unbounded token bill.
    """

    summary: str = Field(min_length=1, max_length=2000)
    confidence_note: str = Field(default="", max_length=500)


# --------------------------------------------------------------------------
# The port
# --------------------------------------------------------------------------


class ReasoningEngine(ABC):
    """One engine. Implementations live in `infrastructure/reasoning/`."""

    name: str = "abstract"

    @abstractmethod
    async def propose_hypotheses(
        self, context: ReasoningContext, *, limit: int
    ) -> list[HypothesisProposal]:
        """Candidate causes, most plausible first."""

    @abstractmethod
    async def plan_next_action(self, context: ReasoningContext) -> ToolPlan | None:
        """The next tool to call, or None when there is nothing useful left.

        Returning None is how an investigation converges early. An engine that
        can never say "enough" will always spend its full budget.
        """

    @abstractmethod
    async def assess_evidence(
        self, context: ReasoningContext, *, tool_name: str, result: object
    ) -> list[EvidenceAssessment]:
        """Interpret a tool result against the open hypotheses."""

    @abstractmethod
    async def design_falsification(
        self, context: ReasoningContext, *, hypothesis: Hypothesis
    ) -> FalsificationProbe | None:
        """A check that would disprove this hypothesis, if one exists."""

    @abstractmethod
    async def narrate(self, context: ReasoningContext) -> Narrative:
        """Summarise the conclusion for a human."""

    async def health_check(self) -> bool:
        """Whether this engine can currently serve a request.

        Used by the router to skip a dead provider rather than discovering it
        mid-investigation, and by `/ready` to report honestly which engines are
        actually reachable.
        """
        return True
