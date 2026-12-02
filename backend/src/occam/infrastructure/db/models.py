"""The database schema.

Every tenant-owned table carries `tenant_id` as the first column of its primary
index, because every query in this system is tenant-leading. That is both the
isolation boundary and the access pattern, so making it the index prefix means
the two never disagree.

Two tables have unusual shapes worth explaining up front:

`log_events` is the high-volume table -- millions of rows per tenant per day.
It is indexed for exactly two queries (a service over a window, and a template
over a window) and for nothing else, because every extra index on a table that
size is a write cost paid on every ingest.

`investigation_steps` is an append-only trajectory. Rows are never updated, so
replaying an investigation is an ordered read rather than an event-sourcing
exercise.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Shared declarative base.

    `JSON` rather than `JSONB` in the column types: SQLAlchemy maps it to JSONB
    on PostgreSQL automatically and to TEXT on SQLite, so the same model works
    on both backends (ADR-009) without a dialect branch in every column.
    """

    type_annotation_map = {dict: JSON, list: JSON}


def _ts(**kwargs) -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), **kwargs)


# --------------------------------------------------------------------------
# Identity
# --------------------------------------------------------------------------


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    created_at: Mapped[datetime] = _ts(nullable=False)

    # Per-tenant budget overrides. Null means "use the deployment default", not
    # "unlimited" -- a null that meant unlimited would make a forgotten column
    # into an unbounded spend.
    max_investigation_steps: Mapped[int | None] = mapped_column(Integer)
    daily_token_budget: Mapped[int | None] = mapped_column(Integer)

    users: Mapped[list[User]] = relationship(back_populates="tenant")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        # Email is unique per tenant, not globally: the same person may belong
        # to two workspaces, and a global constraint would leak the existence
        # of an account in another tenant.
        UniqueConstraint("tenant_id", "email", name="uq_user_tenant_email"),
        Index("ix_users_tenant", "tenant_id"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    password_hash: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    # Bumped on password change, which invalidates every token already issued
    # -- including on devices the user no longer has.
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = _ts(nullable=False)

    tenant: Mapped[Tenant] = relationship(back_populates="users")


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (Index("ix_api_keys_prefix", "prefix"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    created_by: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # The prefix is indexed for lookup; only a hash of the whole key is stored,
    # so a database read cannot recover a usable credential.
    prefix: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    key_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    scopes: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    revoked_at: Mapped[datetime | None] = _ts()
    last_used_at: Mapped[datetime | None] = _ts()
    created_at: Mapped[datetime] = _ts(nullable=False)


# --------------------------------------------------------------------------
# Topology
# --------------------------------------------------------------------------


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_service_tenant_name"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    owner_team: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    tier: Mapped[str] = mapped_column(String(40), nullable=False, default="standard")
    created_at: Mapped[datetime] = _ts(nullable=False)


class ServiceDependency(Base):
    """A directed edge: `caller` depends on `callee`.

    Direction is the whole point and is easy to invert. A failure propagates
    from callee to caller, so the callee is the suspect when the caller hurts.
    """

    __tablename__ = "service_dependencies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "caller", "callee", name="uq_dependency_edge"),
        Index("ix_dependency_tenant_caller", "tenant_id", "caller"),
        Index("ix_dependency_tenant_callee", "tenant_id", "callee"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    caller: Mapped[str] = mapped_column(String(200), nullable=False)
    callee: Mapped[str] = mapped_column(String(200), nullable=False)


class Deploy(Base):
    __tablename__ = "deploys"
    __table_args__ = (
        Index("ix_deploys_tenant_time", "tenant_id", "deployed_at"),
        Index("ix_deploys_tenant_service_time", "tenant_id", "service", "deployed_at"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    service: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[str] = mapped_column(String(100), nullable=False)
    deployed_at: Mapped[datetime] = _ts(nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="succeeded")
    author: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    change_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")


# --------------------------------------------------------------------------
# Telemetry
# --------------------------------------------------------------------------


class LogTemplate(Base):
    __tablename__ = "log_templates"
    __table_args__ = (
        UniqueConstraint("tenant_id", "service", "template_key", name="uq_template_identity"),
        Index("ix_templates_tenant_service", "tenant_id", "service"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    service: Mapped[str] = mapped_column(String(200), nullable=False)
    # The miner's own id (`t00042`), stable within a service so that seeding a
    # new ingest batch recognises patterns it has seen before.
    template_key: Mapped[str] = mapped_column(String(40), nullable=False)
    pattern: Mapped[str] = mapped_column(Text, nullable=False)
    example: Mapped[str] = mapped_column(Text, nullable=False, default="")
    severity: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_seen_at: Mapped[datetime] = _ts(nullable=False)
    last_seen_at: Mapped[datetime] = _ts(nullable=False)
    embedding: Mapped[list | None] = mapped_column(JSON)


class LogEvent(Base):
    """The high-volume table.

    Indexed for the two queries that exist and nothing else. Every additional
    index here is a write cost paid on every ingested line, and at this volume
    that dominates.
    """

    __tablename__ = "log_events"
    __table_args__ = (
        Index("ix_log_tenant_service_time", "tenant_id", "service", "timestamp"),
        Index("ix_log_tenant_template_time", "tenant_id", "template_key", "timestamp"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    service: Mapped[str] = mapped_column(String(200), nullable=False)
    timestamp: Mapped[datetime] = _ts(nullable=False)
    severity: Mapped[int] = mapped_column(Integer, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    template_key: Mapped[str | None] = mapped_column(String(40))
    trace_id: Mapped[str | None] = mapped_column(String(64))
    attributes: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)


class MetricSample(Base):
    __tablename__ = "metric_samples"
    __table_args__ = (
        Index("ix_metric_lookup", "tenant_id", "service", "metric", "timestamp"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    service: Mapped[str] = mapped_column(String(200), nullable=False)
    metric: Mapped[str] = mapped_column(String(200), nullable=False)
    timestamp: Mapped[datetime] = _ts(nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="gauge")
    unit: Mapped[str] = mapped_column(String(30), nullable=False, default="")


class TraceSpan(Base):
    __tablename__ = "trace_spans"
    __table_args__ = (
        Index("ix_spans_tenant_time", "tenant_id", "started_at"),
        Index("ix_spans_tenant_trace", "tenant_id", "trace_id"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_span_id: Mapped[str | None] = mapped_column(String(64))
    service: Mapped[str] = mapped_column(String(200), nullable=False)
    operation: Mapped[str] = mapped_column(String(200), nullable=False)
    started_at: Mapped[datetime] = _ts(nullable=False)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ok")
    attributes: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)


# --------------------------------------------------------------------------
# Incidents and investigations
# --------------------------------------------------------------------------


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        Index("ix_incidents_tenant_opened", "tenant_id", "opened_at"),
        Index("ix_incidents_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    symptom: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="open")
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="major")
    window_start: Mapped[datetime] = _ts(nullable=False)
    window_end: Mapped[datetime] = _ts(nullable=False)
    affected_services: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    opened_by: Mapped[str] = mapped_column(String(40), nullable=False)
    opened_at: Mapped[datetime] = _ts(nullable=False)
    resolved_at: Mapped[datetime | None] = _ts()
    # Set when a human confirms or corrects the system's answer. This is the
    # only source of real-world ground truth the deployment ever gets, and it
    # is what makes production accuracy measurable rather than assumed.
    confirmed_cause_class: Mapped[str | None] = mapped_column(String(40))
    confirmed_service: Mapped[str | None] = mapped_column(String(200))
    confirmed_by: Mapped[str | None] = mapped_column(String(40))


class Investigation(Base):
    __tablename__ = "investigations"
    __table_args__ = (
        Index("ix_investigations_tenant_incident", "tenant_id", "incident_id"),
        Index("ix_investigations_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), nullable=False)
    incident_id: Mapped[str] = mapped_column(String(40), ForeignKey("incidents.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    phase: Mapped[str] = mapped_column(String(30), nullable=False, default="triage")
    verdict: Mapped[str | None] = mapped_column(String(30))
    engine_used: Mapped[str] = mapped_column(String(60), nullable=False, default="deterministic")
    narrative: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stopped_because: Mapped[str] = mapped_column(Text, nullable=False, default="")
    budget: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    started_at: Mapped[datetime | None] = _ts()
    finished_at: Mapped[datetime | None] = _ts()
    created_at: Mapped[datetime] = _ts(nullable=False)
    # Optimistic concurrency. Two workers racing on one investigation would
    # otherwise interleave their trajectories into an unreadable mess.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Hypothesis(Base):
    __tablename__ = "hypotheses"
    __table_args__ = (Index("ix_hypotheses_investigation", "investigation_id"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    investigation_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("investigations.id"), nullable=False
    )
    cause_class: Mapped[str] = mapped_column(String(40), nullable=False)
    service: Mapped[str] = mapped_column(String(200), nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    prior: Mapped[float] = mapped_column(Float, nullable=False, default=0.2)
    # Stored as computed at the time of the run. Recomputing on read would give
    # a different answer if the scoring constants ever change, which would make
    # a historical report silently disagree with itself.
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="proposed")
    falsification_probe: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rank: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Evidence(Base):
    __tablename__ = "evidence"
    __table_args__ = (Index("ix_evidence_investigation", "investigation_id"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    investigation_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("investigations.id"), nullable=False
    )
    hypothesis_id: Mapped[str | None] = mapped_column(String(40))
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    arguments: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # The digest is what makes a citation checkable: re-run the call, re-digest,
    # compare. See ADR-004.
    result_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    polarity: Mapped[str] = mapped_column(String(20), nullable=False, default="neutral")
    weight: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    signal_kind: Mapped[str | None] = mapped_column(String(60))
    service: Mapped[str | None] = mapped_column(String(200))


class InvestigationStep(Base):
    """Append-only trajectory. Rows are never updated.

    Replaying an investigation is an ordered read of this table, which is what
    makes trajectory assertions ordinary queries (ADR-001).
    """

    __tablename__ = "investigation_steps"
    __table_args__ = (
        Index("ix_steps_investigation_seq", "investigation_id", "sequence"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    investigation_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("investigations.id"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    phase: Mapped[str] = mapped_column(String(30), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    arguments: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    result_digest: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    repeat: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts(nullable=False)


class Finding(Base):
    __tablename__ = "findings"
    __table_args__ = (Index("ix_findings_investigation", "investigation_id"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    investigation_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("investigations.id"), nullable=False
    )
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_ids: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    rank: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Remediation(Base):
    """A proposed action, and the human decision about it.

    Nothing here executes automatically. An RCA system that could act on its
    own conclusions would turn a wrong diagnosis into an outage of its own.
    """

    __tablename__ = "remediations"
    __table_args__ = (Index("ix_remediations_tenant_status", "tenant_id", "status"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    investigation_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("investigations.id"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    target: Mapped[str] = mapped_column(String(200), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="proposed")
    decided_by: Mapped[str | None] = mapped_column(String(40))
    decided_at: Mapped[datetime | None] = _ts()
    decision_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = _ts(nullable=False)


# --------------------------------------------------------------------------
# Operations
# --------------------------------------------------------------------------


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_tenant_time", "tenant_id", "created_at"),
        Index("ix_audit_tenant_resource", "tenant_id", "resource_id"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(40))
    actor_kind: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    resource_type: Mapped[str | None] = mapped_column(String(40))
    resource_id: Mapped[str | None] = mapped_column(String(40))
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Scrubbed before the row is written, never filtered on read: filtering at
    # read time leaves the secret in the table where a backup will find it.
    detail: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    correlation_id: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = _ts(nullable=False)


class Job(Base):
    """The durable queue.

    Leased rather than locked: a worker claims a job for a bounded period and
    heartbeats to extend it. A worker that dies mid-job loses its lease and the
    work is reclaimed, which a lock held on a connection cannot do.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_claimable", "status", "run_after", "lease_expires_at"),
        UniqueConstraint("idempotency_key", name="uq_job_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_type: Mapped[str] = mapped_column(String(60), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    run_after: Mapped[datetime] = _ts(nullable=False)
    lease_expires_at: Mapped[datetime | None] = _ts()
    leased_by: Mapped[str | None] = mapped_column(String(80))
    last_error: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = _ts(nullable=False)
    updated_at: Mapped[datetime] = _ts(nullable=False)


class EvaluationRun(Base):
    """A recorded evaluation, so quality is tracked over time rather than once.

    Without persistence the harness answers "is it good today"; with it, the
    question becomes "is it getting better", which is the one that matters.
    """

    __tablename__ = "evaluation_runs"
    __table_args__ = (Index("ix_eval_runs_created", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str | None] = mapped_column(String(40))
    engine: Mapped[str] = mapped_column(String(60), nullable=False)
    git_sha: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    seeds: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    metrics: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    case_results: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = _ts(nullable=False)
