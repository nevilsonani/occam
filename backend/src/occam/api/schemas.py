"""Request and response models.

`extra="forbid"` everywhere on input. A client typo becomes a 422 rather than
a silently ignored field -- a dropped value the caller believes was applied is
worse than an error, especially when the dropped field is a time window.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

T = TypeVar("T")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Page(BaseModel, Generic[T]):
    items: list[T]
    count: int
    limit: int
    offset: int
    has_more: bool


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------


class RegisterRequest(Strict):
    workspace_name: str = Field(min_length=2, max_length=200)
    email: str = Field(min_length=5, max_length=320)
    password: str = Field(min_length=10, max_length=72)
    name: str = Field(default="", max_length=200)

    @field_validator("email")
    @classmethod
    def _looks_like_email(cls, value: str) -> str:
        if "@" not in value or value.startswith("@") or value.endswith("@"):
            raise ValueError("not a valid email address")
        return value.lower()


class LoginRequest(Strict):
    email: str = Field(min_length=5, max_length=320)
    password: str = Field(min_length=1, max_length=72)


class RefreshRequest(Strict):
    refresh_token: str = Field(min_length=10)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in_seconds: int


class WhoAmI(BaseModel):
    principal_id: str
    tenant_id: str
    kind: str
    role: str
    email: str
    name: str
    scopes: list[str]


class CreateApiKeyRequest(Strict):
    name: str = Field(min_length=1, max_length=200)
    role: str = Field(default="viewer")
    scopes: list[str] = Field(default_factory=list, max_length=40)


class ApiKeyCreated(BaseModel):
    api_key_id: str
    name: str
    role: str
    # Returned exactly once. There is no endpoint that re-serves it, because
    # only a hash is stored.
    secret: str
    created_at: datetime


# --------------------------------------------------------------------------
# Telemetry
# --------------------------------------------------------------------------


class LogLineIn(Strict):
    service: str = Field(min_length=1, max_length=200)
    timestamp: datetime
    severity: str = Field(default="INFO", max_length=20)
    message: str = Field(min_length=1, max_length=8000)
    trace_id: str | None = Field(default=None, max_length=64)
    attributes: dict[str, Any] = Field(default_factory=dict)


class IngestLogsRequest(Strict):
    lines: list[LogLineIn] = Field(min_length=1, max_length=5000)


class MetricPointIn(Strict):
    service: str = Field(min_length=1, max_length=200)
    metric: str = Field(min_length=1, max_length=200)
    timestamp: datetime
    value: float
    kind: str = Field(default="gauge", max_length=20)
    unit: str = Field(default="", max_length=30)


class IngestMetricsRequest(Strict):
    points: list[MetricPointIn] = Field(min_length=1, max_length=20000)


class DeployIn(Strict):
    service: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=100)
    deployed_at: datetime
    status: str = Field(default="succeeded", max_length=30)
    author: str = Field(default="", max_length=200)
    change_summary: str = Field(default="", max_length=2000)


class TopologyRequest(Strict):
    dependencies: dict[str, list[str]] = Field(
        description="caller -> [callees]. Direction matters: failure flows callee to caller."
    )


class IngestResponse(BaseModel):
    accepted: int
    rejected: int
    new_templates: int
    services: list[str]
    notes: list[str]


# --------------------------------------------------------------------------
# Incidents and investigations
# --------------------------------------------------------------------------


class OpenIncidentRequest(Strict):
    title: str = Field(min_length=3, max_length=300)
    symptom: str = Field(min_length=3, max_length=4000)
    window_start: datetime
    window_end: datetime
    affected_services: list[str] = Field(default_factory=list, max_length=50)
    severity: str = Field(default="major", max_length=20)
    # Run the investigation inline and return it with the incident. Convenient
    # for a demo and for small deployments; a busy one queues instead.
    investigate: bool = True

    @model_validator(mode="after")
    def _window_moves_forwards(self) -> OpenIncidentRequest:
        """Reject an inverted window here rather than in the value object.

        `TimeWindow` raises a plain `ValueError`, which would surface as a 500
        -- an operator who typed the dates the wrong way round deserves a 422
        telling them so.
        """
        if self.window_end <= self.window_start:
            raise ValueError("window_end must be after window_start")
        return self


class ConfirmCauseRequest(Strict):
    cause_class: str = Field(min_length=2, max_length=40)
    service: str = Field(min_length=1, max_length=200)


class EvidenceOut(BaseModel):
    evidence_id: str
    tool_name: str
    arguments: dict[str, Any]
    result_digest: str
    summary: str
    polarity: str
    weight: float
    service: str | None
    citation: str


class HypothesisOut(BaseModel):
    hypothesis_id: str
    cause_class: str
    service: str
    statement: str
    prior: float
    confidence: float
    status: str
    falsification_probe: str
    evidence: list[EvidenceOut]


class StepOut(BaseModel):
    sequence: int
    phase: str
    tool_name: str
    arguments: dict[str, Any]
    result_digest: str
    duration_ms: float
    repeat: bool
    error: str | None


class FindingOut(BaseModel):
    finding_id: str
    statement: str
    evidence_ids: list[str]
    confidence: float


class InvestigationOut(BaseModel):
    investigation_id: str
    incident_id: str
    status: str
    phase: str
    verdict: str | None
    engine_used: str
    narrative: str
    # Why the run ended. A run that stopped on budget must not read like a
    # conclusion, so this is part of the response rather than a log line.
    stopped_because: str
    budget: dict[str, float]
    hypotheses: list[HypothesisOut]
    findings: list[FindingOut]
    trajectory: list[StepOut]
    started_at: datetime | None
    finished_at: datetime | None


class IncidentOut(BaseModel):
    incident_id: str
    title: str
    symptom: str
    status: str
    severity: str
    window_start: datetime
    window_end: datetime
    affected_services: list[str]
    opened_by: str
    opened_at: datetime
    resolved_at: datetime | None
    confirmed_cause_class: str | None
    confirmed_service: str | None
    investigation_ids: list[str]


class IncidentWithInvestigation(BaseModel):
    incident: IncidentOut
    investigation: InvestigationOut | None


# --------------------------------------------------------------------------
# Evaluation and system
# --------------------------------------------------------------------------


class EvaluationRequest(Strict):
    seeds: list[int] = Field(default_factory=lambda: [11, 23, 37], max_length=10)
    include_quiet: bool = True


class EvaluationOut(BaseModel):
    engine: str
    metrics: dict[str, Any]
    report: str


class HealthOut(BaseModel):
    status: str
    version: str


class ReadinessOut(BaseModel):
    status: str
    database: str
    reasoning_engine: str
    engines_available: list[str]
    configuration_problems: list[str]
