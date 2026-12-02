"""The HTTP surface.

Grouped by resource. Every route declares the scopes it needs via `requires`,
and the services behind them re-check their own -- a route wired with the wrong
dependency should be a bug, not an escalation.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..application.agent.orchestrator import InvestigationOrchestrator, InvestigationRequest
from ..application.ports.repositories import IncidentRecord
from ..application.tools.telemetry_tools import build_registry
from ..core.clock import Clock
from ..core.config import Settings
from ..core.errors import AuthenticationError, ConflictError, NotFoundError, ValidationError
from ..core.ids import IdPrefix, new_id
from ..domain.identity.models import Principal, Role, Scope, scopes_for
from ..domain.investigation.models import Investigation
from ..domain.telemetry.models import Severity
from ..domain.telemetry.windows import TimeWindow
from ..infrastructure.db import models as db
from ..infrastructure.db.engine import check_connection
from ..infrastructure.reasoning.registry import available_engines, build_engine
from ..infrastructure.security.credentials import (
    TokenType,
    create_token,
    generate_api_key,
    hash_password,
    verify_password,
)
from ..infrastructure.telemetry.ingest import IngestService, LogLine
from . import schemas as s
from .dependencies import (
    Repositories,
    clock_dependency,
    principal_dependency,
    repositories_dependency,
    requires,
    session_dependency,
    settings_dependency,
)

system_router = APIRouter(tags=["system"])
auth_router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
telemetry_router = APIRouter(prefix="/api/v1/telemetry", tags=["telemetry"])
incident_router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])
investigation_router = APIRouter(prefix="/api/v1/investigations", tags=["investigations"])
eval_router = APIRouter(prefix="/api/v1/evaluation", tags=["evaluation"])


# --------------------------------------------------------------------------
# System
# --------------------------------------------------------------------------


@system_router.get("/health", response_model=s.HealthOut)
async def health(settings: Settings = Depends(settings_dependency)):
    """Liveness. Touches no dependency.

    A liveness probe that fails because the database is slow gets the container
    killed when the correct response is to wait.
    """
    return s.HealthOut(status="ok", version=settings.version)


@system_router.get("/ready", response_model=s.ReadinessOut)
async def ready(settings: Settings = Depends(settings_dependency)):
    """Readiness. Checks dependencies and reports configuration problems.

    Reports which reasoning engines are *actually* reachable rather than which
    are configured -- a deployment that silently fell back to the deterministic
    engine should say so.
    """
    database_ok = await check_connection(settings)
    engines = await available_engines(settings)
    problems = settings.production_problems() if settings.is_production else []

    status = "ok" if database_ok and not problems else "degraded"
    return s.ReadinessOut(
        status=status,
        database="ok" if database_ok else "unavailable",
        reasoning_engine=settings.reasoning_provider.value,
        engines_available=engines,
        configuration_problems=problems,
    )


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------


def _issue_tokens(user: db.User, settings: Settings) -> s.TokenResponse:
    common = {
        "subject": user.id,
        "tenant_id": user.tenant_id,
        "role": user.role,
        "secret_key": settings.secret_key,
        "token_version": user.token_version,
    }
    return s.TokenResponse(
        access_token=create_token(
            **common,
            token_type=TokenType.ACCESS,
            expires_in=timedelta(minutes=settings.access_token_minutes),
        ),
        refresh_token=create_token(
            **common,
            token_type=TokenType.REFRESH,
            expires_in=timedelta(days=settings.refresh_token_days),
        ),
        expires_in_seconds=settings.access_token_minutes * 60,
    )


@auth_router.post("/register", response_model=s.TokenResponse, status_code=201)
async def register(
    body: s.RegisterRequest,
    session: AsyncSession = Depends(session_dependency),
    settings: Settings = Depends(settings_dependency),
    clock: Clock = Depends(clock_dependency),
):
    """Create a workspace and its first admin."""
    slug = body.workspace_name.lower().replace(" ", "-")[:80]
    existing = (
        await session.execute(select(db.Tenant.id).where(db.Tenant.slug == slug))
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError("a workspace with that name already exists", slug=slug)

    now = clock.now()
    tenant = db.Tenant(
        id=new_id(IdPrefix.TENANT), name=body.workspace_name, slug=slug, created_at=now
    )
    user = db.User(
        id=new_id(IdPrefix.USER),
        tenant_id=tenant.id,
        email=body.email,
        name=body.name or body.email.split("@")[0],
        password_hash=hash_password(body.password, rounds=settings.bcrypt_rounds),
        role=Role.ADMIN.value,
        created_at=now,
    )
    session.add_all([tenant, user])
    await session.flush()
    return _issue_tokens(user, settings)


@auth_router.post("/login", response_model=s.TokenResponse)
async def login(
    body: s.LoginRequest,
    session: AsyncSession = Depends(session_dependency),
    settings: Settings = Depends(settings_dependency),
):
    user = (
        await session.execute(select(db.User).where(db.User.email == body.email.lower()))
    ).scalars().first()

    # One failure path for unknown user, wrong password and deactivated
    # account. `verify_password` burns a hash even when there is no user, so
    # the timing does not distinguish them either.
    if not verify_password(body.password, user.password_hash if user else None):
        raise AuthenticationError("invalid email or password")
    if user is None or not user.is_active:
        raise AuthenticationError("invalid email or password")
    return _issue_tokens(user, settings)


@auth_router.post("/refresh", response_model=s.TokenResponse)
async def refresh(
    body: s.RefreshRequest,
    session: AsyncSession = Depends(session_dependency),
    settings: Settings = Depends(settings_dependency),
):
    from ..infrastructure.security.credentials import decode_token

    payload = decode_token(
        body.refresh_token, secret_key=settings.secret_key, expected_type=TokenType.REFRESH
    )
    user = (
        await session.execute(select(db.User).where(db.User.id == payload["sub"]))
    ).scalar_one_or_none()
    if user is None or not user.is_active or int(payload.get("tv", 0)) != user.token_version:
        raise AuthenticationError("invalid or expired credentials")
    return _issue_tokens(user, settings)


@auth_router.get("/me", response_model=s.WhoAmI)
async def whoami(principal: Principal = Depends(principal_dependency)):
    """The caller's identity and *effective* scopes.

    Effective, not role-default: an API key's grants narrow its role, and the
    console mirrors this to avoid offering actions the server will refuse.
    """
    return s.WhoAmI(
        principal_id=principal.principal_id,
        tenant_id=principal.tenant_id,
        kind=principal.kind.value,
        role=principal.role.value,
        email=principal.email,
        name=principal.name,
        scopes=sorted(scope.value for scope in principal.effective_scopes),
    )


@auth_router.post("/api-keys", response_model=s.ApiKeyCreated, status_code=201)
async def create_api_key(
    body: s.CreateApiKeyRequest,
    principal: Principal = Depends(requires(Scope.APIKEYS_MANAGE)),
    session: AsyncSession = Depends(session_dependency),
    clock: Clock = Depends(clock_dependency),
):
    try:
        role = Role(body.role)
    except ValueError as exc:
        raise ValidationError(f"unknown role {body.role!r}", field="role") from exc

    # A key can never outrank its minter. Without this, anyone holding
    # `apikeys:manage` could issue themselves an admin credential.
    if not principal.role.outranks_or_equals(role):
        raise ValidationError(
            "an API key cannot be granted a role above your own",
            your_role=principal.role.value,
            requested_role=role.value,
        )

    requested = {Scope(value) for value in body.scopes if value in set(Scope)}
    # Intersect with the role's scopes, never union -- see Principal.effective_scopes.
    granted = sorted((requested & scopes_for(role)) if requested else scopes_for(role))

    full_key, prefix, key_hash = generate_api_key()
    now = clock.now()
    record = db.ApiKey(
        id=new_id(IdPrefix.API_KEY),
        tenant_id=principal.tenant_id,
        created_by=principal.principal_id,
        name=body.name,
        prefix=prefix,
        key_hash=key_hash,
        role=role.value,
        scopes=[scope.value for scope in granted],
        created_at=now,
    )
    session.add(record)
    await session.flush()

    return s.ApiKeyCreated(
        api_key_id=record.id,
        name=record.name,
        role=record.role,
        secret=full_key,
        created_at=now,
    )


# --------------------------------------------------------------------------
# Telemetry ingest
# --------------------------------------------------------------------------


@telemetry_router.post("/logs", response_model=s.IngestResponse, status_code=202)
async def ingest_logs(
    body: s.IngestLogsRequest,
    principal: Principal = Depends(requires(Scope.TELEMETRY_INGEST)),
    session: AsyncSession = Depends(session_dependency),
    clock: Clock = Depends(clock_dependency),
    settings: Settings = Depends(settings_dependency),
):
    service = IngestService(session, clock)
    result = await service.ingest_logs(
        principal.tenant_id,
        [
            LogLine(
                service=line.service,
                timestamp=line.timestamp,
                severity=line.severity,
                message=line.message,
                trace_id=line.trace_id,
                attributes=line.attributes,
            )
            for line in body.lines
        ],
        similarity=settings.log_template_similarity,
    )
    return s.IngestResponse(**asdict(result))


@telemetry_router.post("/metrics", status_code=202)
async def ingest_metrics(
    body: s.IngestMetricsRequest,
    principal: Principal = Depends(requires(Scope.TELEMETRY_INGEST)),
    session: AsyncSession = Depends(session_dependency),
):
    for point in body.points:
        session.add(
            db.MetricSample(
                id=new_id(IdPrefix.METRIC),
                tenant_id=principal.tenant_id,
                service=point.service,
                metric=point.metric,
                timestamp=point.timestamp,
                value=point.value,
                kind=point.kind,
                unit=point.unit,
            )
        )
    await session.flush()
    return {"accepted": len(body.points)}


@telemetry_router.post("/deploys", status_code=202)
async def record_deploy(
    body: s.DeployIn,
    principal: Principal = Depends(requires(Scope.TELEMETRY_INGEST)),
    session: AsyncSession = Depends(session_dependency),
):
    deploy_id = new_id(IdPrefix.DEPLOY)
    session.add(
        db.Deploy(
            id=deploy_id,
            tenant_id=principal.tenant_id,
            service=body.service,
            version=body.version,
            deployed_at=body.deployed_at,
            status=body.status,
            author=body.author,
            change_summary=body.change_summary,
        )
    )
    await session.flush()
    return {"deploy_id": deploy_id}


@telemetry_router.put("/topology", status_code=200)
async def set_topology(
    body: s.TopologyRequest,
    principal: Principal = Depends(requires(Scope.TOPOLOGY_WRITE)),
    session: AsyncSession = Depends(session_dependency),
    clock: Clock = Depends(clock_dependency),
):
    """Replace the dependency graph.

    Replace rather than merge: a graph assembled from partial updates drifts
    from reality, and a stale edge sends an investigation to a service that no
    longer participates.
    """
    existing = (
        await session.execute(
            select(db.ServiceDependency).where(
                db.ServiceDependency.tenant_id == principal.tenant_id
            )
        )
    ).scalars()
    for row in existing:
        await session.delete(row)

    now = clock.now()
    known = set(
        (
            await session.execute(
                select(db.Service.name).where(db.Service.tenant_id == principal.tenant_id)
            )
        ).scalars()
    )

    edges = 0
    for caller, callees in body.dependencies.items():
        for name in {caller, *callees}:
            if name not in known:
                session.add(
                    db.Service(
                        id=new_id(IdPrefix.SERVICE),
                        tenant_id=principal.tenant_id,
                        name=name,
                        created_at=now,
                    )
                )
                known.add(name)
        for callee in callees:
            session.add(
                db.ServiceDependency(
                    id=new_id(IdPrefix.SERVICE),
                    tenant_id=principal.tenant_id,
                    caller=caller,
                    callee=callee,
                )
            )
            edges += 1

    await session.flush()
    return {"services": len(known), "edges": edges}


@telemetry_router.get("/search")
async def search_logs(
    window_start: str,
    window_end: str,
    service: str | None = None,
    query: str | None = None,
    min_severity: str | None = None,
    limit: int = Query(default=25, ge=1, le=200),
    principal: Principal = Depends(requires(Scope.TELEMETRY_READ)),
    repos: Repositories = Depends(repositories_dependency),
):
    window = _parse_window(window_start, window_end)
    events, total = await repos.telemetry.search_logs(
        principal.tenant_id,
        window,
        service=service,
        query=query,
        min_severity=Severity.parse(min_severity) if min_severity else None,
        limit=limit,
    )
    return {
        "total": total,
        "returned": len(events),
        "events": [
            {
                "timestamp": event.timestamp.isoformat(),
                "service": event.service,
                "severity": event.severity.label,
                "message": event.message,
                "template_id": event.template_id,
            }
            for event in events
        ],
    }


# --------------------------------------------------------------------------
# Incidents
# --------------------------------------------------------------------------


def _parse_window(start: str, end: str) -> TimeWindow:
    from datetime import datetime

    try:
        return TimeWindow(
            start=datetime.fromisoformat(start.replace("Z", "+00:00")),
            end=datetime.fromisoformat(end.replace("Z", "+00:00")),
        )
    except ValueError as exc:
        raise ValidationError(f"invalid time window: {exc}") from exc


def _incident_out(record: IncidentRecord) -> s.IncidentOut:
    return s.IncidentOut(
        incident_id=record.incident_id,
        title=record.title,
        symptom=record.symptom,
        status=record.status,
        severity=record.severity,
        window_start=record.window.start,
        window_end=record.window.end,
        affected_services=record.affected_services,
        opened_by=record.opened_by,
        opened_at=record.opened_at,
        resolved_at=record.resolved_at,
        confirmed_cause_class=record.confirmed_cause_class,
        confirmed_service=record.confirmed_service,
        investigation_ids=record.investigation_ids,
    )


def _investigation_out(investigation: Investigation) -> s.InvestigationOut:
    def evidence_out(item) -> s.EvidenceOut:
        return s.EvidenceOut(
            evidence_id=item.evidence_id,
            tool_name=item.tool_name,
            arguments=item.arguments,
            result_digest=item.result_digest,
            summary=item.summary,
            polarity=item.polarity.value,
            weight=item.weight,
            service=item.service,
            citation=item.citation,
        )

    return s.InvestigationOut(
        investigation_id=investigation.investigation_id,
        incident_id=investigation.incident_id,
        status=investigation.status.value,
        phase=investigation.phase.value,
        verdict=investigation.verdict.value if investigation.verdict else None,
        engine_used=investigation.engine_used,
        narrative=investigation.narrative,
        stopped_because=investigation.stopped_because,
        budget=investigation.budget.snapshot(),
        hypotheses=[
            s.HypothesisOut(
                hypothesis_id=h.hypothesis_id,
                cause_class=h.cause_class.value,
                service=h.service,
                statement=h.statement,
                prior=h.prior,
                confidence=h.confidence,
                status=h.status.value,
                falsification_probe=h.falsification_probe,
                evidence=[evidence_out(item) for item in h.evidence],
            )
            for h in investigation.ranked_hypotheses()
        ],
        findings=[
            s.FindingOut(
                finding_id=f.finding_id,
                statement=f.statement,
                evidence_ids=f.evidence_ids,
                confidence=f.confidence,
            )
            for f in investigation.findings
        ],
        trajectory=[
            s.StepOut(
                sequence=index,
                phase=record.phase.value,
                tool_name=record.tool_name,
                arguments=record.arguments,
                result_digest=record.result_digest,
                duration_ms=record.duration_ms,
                repeat=record.repeat,
                error=record.error,
            )
            for index, record in enumerate(investigation.tool_calls)
        ],
        started_at=investigation.started_at,
        finished_at=investigation.finished_at,
    )


@incident_router.post("", response_model=s.IncidentWithInvestigation, status_code=201)
async def open_incident(
    body: s.OpenIncidentRequest,
    principal: Principal = Depends(requires(Scope.INCIDENTS_WRITE)),
    repos: Repositories = Depends(repositories_dependency),
    clock: Clock = Depends(clock_dependency),
    settings: Settings = Depends(settings_dependency),
):
    """Open an incident and, by default, investigate it in the same request.

    The investigation is bounded by three budgets, so an inline run cannot hang
    a request indefinitely -- `OCCAM_MAX_INVESTIGATION_SECONDS` is the ceiling.
    """
    window = TimeWindow(start=body.window_start, end=body.window_end)
    record = await repos.incidents.create(
        IncidentRecord(
            incident_id=new_id(IdPrefix.INCIDENT),
            tenant_id=principal.tenant_id,
            title=body.title,
            symptom=body.symptom,
            status="open",
            severity=body.severity,
            window=window,
            affected_services=body.affected_services,
            opened_by=principal.principal_id,
            opened_at=clock.now(),
        )
    )

    investigation = None
    if body.investigate:
        principal.require(Scope.INVESTIGATIONS_RUN)
        investigation = await _run_investigation(
            record, principal, repos, clock, settings
        )

    return s.IncidentWithInvestigation(
        incident=_incident_out(record),
        investigation=_investigation_out(investigation) if investigation else None,
    )


async def _run_investigation(
    record: IncidentRecord,
    principal: Principal,
    repos: Repositories,
    clock: Clock,
    settings: Settings,
) -> Investigation:
    engine = await build_engine(settings)
    orchestrator = InvestigationOrchestrator(
        engine=engine,
        tools=build_registry(repos.telemetry),
        store=repos.telemetry,
        clock=clock,
        max_steps=settings.max_investigation_steps,
        max_tokens=settings.max_investigation_tokens,
        max_seconds=settings.max_investigation_seconds,
        max_hypotheses=settings.max_hypotheses_per_round,
        min_confidence_to_report=settings.min_confidence_to_report,
    )
    investigation = await orchestrator.run(
        InvestigationRequest(
            tenant_id=record.tenant_id,
            incident_id=record.incident_id,
            title=record.title,
            symptom=record.symptom,
            window=record.window,
            affected_services=record.affected_services,
            baseline_multiplier=settings.baseline_window_multiplier,
            principal_id=principal.principal_id,
        )
    )
    return await repos.investigations.save(investigation)


@incident_router.get("", response_model=s.Page[s.IncidentOut])
async def list_incidents(
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(requires(Scope.INCIDENTS_READ)),
    repos: Repositories = Depends(repositories_dependency),
):
    records, total = await repos.incidents.list(
        principal.tenant_id, status=status, limit=limit, offset=offset
    )
    return s.Page[s.IncidentOut](
        items=[_incident_out(record) for record in records],
        count=total,
        limit=limit,
        offset=offset,
        has_more=offset + len(records) < total,
    )


@incident_router.get("/{incident_id}", response_model=s.IncidentWithInvestigation)
async def get_incident(
    incident_id: str,
    principal: Principal = Depends(requires(Scope.INCIDENTS_READ)),
    repos: Repositories = Depends(repositories_dependency),
):
    record = await repos.incidents.get(principal.tenant_id, incident_id)
    # 404 rather than 403 for another tenant's id: a different error would
    # confirm the id is real.
    if record is None:
        raise NotFoundError("incident not found", incident_id=incident_id)

    investigations = await repos.investigations.list_for_incident(
        principal.tenant_id, incident_id
    )
    return s.IncidentWithInvestigation(
        incident=_incident_out(record),
        investigation=_investigation_out(investigations[0]) if investigations else None,
    )


@incident_router.post("/{incident_id}/investigate", response_model=s.InvestigationOut)
async def investigate(
    incident_id: str,
    principal: Principal = Depends(requires(Scope.INVESTIGATIONS_RUN)),
    repos: Repositories = Depends(repositories_dependency),
    clock: Clock = Depends(clock_dependency),
    settings: Settings = Depends(settings_dependency),
):
    """Re-investigate. Each run is a separate record.

    Runs are never overwritten: comparing what the system concluded before and
    after an engine change is the whole point of keeping them.
    """
    record = await repos.incidents.get(principal.tenant_id, incident_id)
    if record is None:
        raise NotFoundError("incident not found", incident_id=incident_id)
    investigation = await _run_investigation(record, principal, repos, clock, settings)
    return _investigation_out(investigation)


@incident_router.post("/{incident_id}/confirm", response_model=s.IncidentOut)
async def confirm_cause(
    incident_id: str,
    body: s.ConfirmCauseRequest,
    principal: Principal = Depends(requires(Scope.INCIDENTS_WRITE)),
    repos: Repositories = Depends(repositories_dependency),
):
    """Record what a human decided the cause actually was.

    The only real-world ground truth a deployment ever collects. Everything in
    `docs/EVALUATION.md` comes from synthetic cases; this is what lets
    production accuracy be measured rather than assumed.
    """
    record = await repos.incidents.confirm_cause(
        principal.tenant_id,
        incident_id,
        cause_class=body.cause_class,
        service=body.service,
        confirmed_by=principal.principal_id,
    )
    return _incident_out(record)


# --------------------------------------------------------------------------
# Investigations
# --------------------------------------------------------------------------


@investigation_router.get("", response_model=s.Page[s.InvestigationOut])
async def list_investigations(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(requires(Scope.INVESTIGATIONS_READ)),
    repos: Repositories = Depends(repositories_dependency),
):
    records, total = await repos.investigations.recent(
        principal.tenant_id, limit=limit, offset=offset
    )
    return s.Page[s.InvestigationOut](
        items=[_investigation_out(record) for record in records],
        count=total,
        limit=limit,
        offset=offset,
        has_more=offset + len(records) < total,
    )


@investigation_router.get("/{investigation_id}", response_model=s.InvestigationOut)
async def get_investigation(
    investigation_id: str,
    principal: Principal = Depends(requires(Scope.INVESTIGATIONS_READ)),
    repos: Repositories = Depends(repositories_dependency),
):
    investigation = await repos.investigations.get(principal.tenant_id, investigation_id)
    if investigation is None:
        raise NotFoundError("investigation not found", investigation_id=investigation_id)
    return _investigation_out(investigation)


@investigation_router.post("/{investigation_id}/verify")
async def verify_citations(
    investigation_id: str,
    principal: Principal = Depends(requires(Scope.INVESTIGATIONS_READ)),
    repos: Repositories = Depends(repositories_dependency),
):
    """Re-execute every citation and report whether it still reproduces.

    This is ADR-004 made available to a reader: a claim whose cited query no
    longer returns what the claim says is flagged, with no judgement involved.
    A changed digest is not necessarily a fabrication -- telemetry retention
    may have rolled -- but it does mean the claim is no longer evidenced.
    """
    from ..domain.investigation.models import digest_result

    investigation = await repos.investigations.get(principal.tenant_id, investigation_id)
    if investigation is None:
        raise NotFoundError("investigation not found", investigation_id=investigation_id)

    incident = await repos.incidents.get(principal.tenant_id, investigation.incident_id)
    if incident is None:
        raise NotFoundError("incident not found", incident_id=investigation.incident_id)

    from ..application.ports.tools import ToolContext

    tools = build_registry(repos.telemetry)
    context = ToolContext(
        tenant_id=principal.tenant_id,
        window=incident.window,
        baseline_window=incident.window.baseline(),
        principal_id=principal.principal_id,
    )

    checked: list[dict] = []
    for evidence in investigation.evidence:
        tool = tools.get(evidence.tool_name)
        if tool is None:
            checked.append(
                {"evidence_id": evidence.evidence_id, "status": "tool_unavailable"}
            )
            continue
        try:
            result = await tool.execute(context, **evidence.arguments)
            matches = digest_result(result.payload) == evidence.result_digest
        except Exception as exc:  # a failed replay is a failed citation
            checked.append(
                {
                    "evidence_id": evidence.evidence_id,
                    "status": "replay_failed",
                    "detail": str(exc)[:200],
                }
            )
            continue
        checked.append(
            {
                "evidence_id": evidence.evidence_id,
                "tool_name": evidence.tool_name,
                "status": "reproduced" if matches else "diverged",
            }
        )

    reproduced = sum(1 for item in checked if item["status"] == "reproduced")
    return {
        "investigation_id": investigation_id,
        "evidence_checked": len(checked),
        "reproduced": reproduced,
        "all_citations_hold": reproduced == len(checked),
        "results": checked,
    }


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------


@eval_router.post("/run", response_model=s.EvaluationOut)
async def run_evaluation(
    body: s.EvaluationRequest,
    principal: Principal = Depends(requires(Scope.EVALUATION_RUN)),
    settings: Settings = Depends(settings_dependency),
):
    """Run the synthetic suite and report measured quality.

    Runs entirely in memory against generated telemetry, so it touches neither
    the tenant's data nor the database.
    """
    from ..eval.runner import EvaluationRunner, format_report

    engine = await build_engine(settings)
    runner = EvaluationRunner(engine=engine)
    suite = await runner.run_suite(
        seeds=tuple(body.seeds), include_quiet=body.include_quiet
    )
    return s.EvaluationOut(
        engine=suite.engine, metrics=suite.as_dict(), report=format_report(suite)
    )
