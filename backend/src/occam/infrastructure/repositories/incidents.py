"""SQL repositories for incidents and investigations.

The investigation repository persists a whole trajectory: the aggregate, its
hypotheses, every piece of evidence, every step and every finding. It is
written as a single flush so that a crash cannot leave an investigation whose
narrative claims findings its evidence table does not contain -- which is the
one inconsistency that would make a report untrustworthy.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...application.ports.repositories import (
    IncidentRecord,
    IncidentRepository,
    InvestigationRepository,
)
from ...core.clock import Clock, ensure_utc
from ...core.errors import NotFoundError
from ...core.ids import IdPrefix, new_id
from ...domain.investigation.models import (
    Budget,
    CauseClass,
    Evidence,
    Finding,
    Hypothesis,
    HypothesisStatus,
    Investigation,
    InvestigationStatus,
    Phase,
    Polarity,
    ToolCallRecord,
    Verdict,
)
from ...domain.telemetry.windows import TimeWindow
from ..db import models as db


def _to_record(row: db.Incident, investigation_ids: list[str]) -> IncidentRecord:
    return IncidentRecord(
        incident_id=row.id,
        tenant_id=row.tenant_id,
        title=row.title,
        symptom=row.symptom,
        status=row.status,
        severity=row.severity,
        window=TimeWindow(
            start=ensure_utc(row.window_start), end=ensure_utc(row.window_end)
        ),
        affected_services=list(row.affected_services or []),
        opened_by=row.opened_by,
        opened_at=ensure_utc(row.opened_at),
        resolved_at=ensure_utc(row.resolved_at) if row.resolved_at else None,
        confirmed_cause_class=row.confirmed_cause_class,
        confirmed_service=row.confirmed_service,
        confirmed_by=row.confirmed_by,
        investigation_ids=investigation_ids,
    )


class SqlIncidentRepository(IncidentRepository):
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.session = session
        self.clock = clock

    async def create(self, record: IncidentRecord) -> IncidentRecord:
        row = db.Incident(
            id=record.incident_id,
            tenant_id=record.tenant_id,
            title=record.title,
            symptom=record.symptom,
            status=record.status,
            severity=record.severity,
            window_start=record.window.start,
            window_end=record.window.end,
            affected_services=record.affected_services,
            opened_by=record.opened_by,
            opened_at=record.opened_at,
        )
        self.session.add(row)
        await self.session.flush()
        return record

    async def get(self, tenant_id: str, incident_id: str) -> IncidentRecord | None:
        row = (
            await self.session.execute(
                select(db.Incident).where(
                    db.Incident.tenant_id == tenant_id, db.Incident.id == incident_id
                )
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return _to_record(row, await self._investigation_ids(tenant_id, incident_id))

    async def list(
        self, tenant_id: str, *, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[list[IncidentRecord], int]:
        conditions = [db.Incident.tenant_id == tenant_id]
        if status:
            conditions.append(db.Incident.status == status)

        total = int(
            (
                await self.session.execute(
                    select(func.count()).select_from(db.Incident).where(*conditions)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(db.Incident)
                .where(*conditions)
                .order_by(db.Incident.opened_at.desc())
                .limit(min(limit, 200))
                .offset(offset)
            )
        ).scalars()

        return [_to_record(row, []) for row in rows], total

    async def confirm_cause(
        self,
        tenant_id: str,
        incident_id: str,
        *,
        cause_class: str,
        service: str,
        confirmed_by: str,
    ) -> IncidentRecord:
        row = (
            await self.session.execute(
                select(db.Incident).where(
                    db.Incident.tenant_id == tenant_id, db.Incident.id == incident_id
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("incident not found", incident_id=incident_id)

        row.confirmed_cause_class = cause_class
        row.confirmed_service = service
        row.confirmed_by = confirmed_by
        row.status = "resolved"
        row.resolved_at = self.clock.now()
        await self.session.flush()
        return _to_record(row, await self._investigation_ids(tenant_id, incident_id))

    async def _investigation_ids(self, tenant_id: str, incident_id: str) -> list[str]:
        rows = (
            await self.session.execute(
                select(db.Investigation.id)
                .where(
                    db.Investigation.tenant_id == tenant_id,
                    db.Investigation.incident_id == incident_id,
                )
                .order_by(db.Investigation.created_at.desc())
            )
        ).scalars()
        return list(rows)


class SqlInvestigationRepository(InvestigationRepository):
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.session = session
        self.clock = clock

    async def save(self, investigation: Investigation) -> Investigation:
        now = self.clock.now()
        self.session.add(
            db.Investigation(
                id=investigation.investigation_id,
                tenant_id=investigation.tenant_id,
                incident_id=investigation.incident_id,
                status=investigation.status.value,
                phase=investigation.phase.value,
                verdict=investigation.verdict.value if investigation.verdict else None,
                engine_used=investigation.engine_used,
                narrative=investigation.narrative,
                stopped_because=investigation.stopped_because,
                budget=investigation.budget.snapshot(),
                started_at=investigation.started_at,
                finished_at=investigation.finished_at,
                created_at=now,
                version=investigation.version,
            )
        )
        # Flush the parent before its children. SQLAlchemy derives insert
        # ordering from mapper *relationships*, and these tables are joined by
        # raw foreign keys without one -- so without this the children can be
        # written first and the whole save fails on a foreign-key violation.
        # Declaring relationships would also fix it, at the cost of lazy-load
        # surprises on a hot read path.
        await self.session.flush()

        for rank, hypothesis in enumerate(investigation.ranked_hypotheses()):
            self.session.add(
                db.Hypothesis(
                    id=hypothesis.hypothesis_id,
                    tenant_id=investigation.tenant_id,
                    investigation_id=investigation.investigation_id,
                    cause_class=hypothesis.cause_class.value,
                    service=hypothesis.service,
                    statement=hypothesis.statement,
                    prior=hypothesis.prior,
                    # Stored as computed. Recomputing on read would give a
                    # different answer if the scoring constants ever change,
                    # making a historical report disagree with itself.
                    confidence=hypothesis.confidence,
                    status=hypothesis.status.value,
                    falsification_probe=hypothesis.falsification_probe,
                    rank=rank,
                )
            )

        owner = {
            evidence.evidence_id: hypothesis.hypothesis_id
            for hypothesis in investigation.hypotheses
            for evidence in hypothesis.evidence
        }
        for evidence in investigation.evidence:
            self.session.add(
                db.Evidence(
                    id=evidence.evidence_id,
                    tenant_id=investigation.tenant_id,
                    investigation_id=investigation.investigation_id,
                    hypothesis_id=owner.get(evidence.evidence_id),
                    tool_name=evidence.tool_name,
                    arguments=evidence.arguments,
                    result_digest=evidence.result_digest,
                    summary=evidence.summary,
                    polarity=evidence.polarity.value,
                    weight=evidence.weight,
                    signal_kind=evidence.signal_kind,
                    service=evidence.service,
                )
            )

        for sequence, record in enumerate(investigation.tool_calls):
            self.session.add(
                db.InvestigationStep(
                    id=new_id(IdPrefix.STEP),
                    tenant_id=investigation.tenant_id,
                    investigation_id=investigation.investigation_id,
                    sequence=sequence,
                    phase=record.phase.value,
                    tool_name=record.tool_name,
                    arguments=record.arguments,
                    result_digest=record.result_digest,
                    duration_ms=record.duration_ms,
                    repeat=record.repeat,
                    error=record.error,
                    created_at=now,
                )
            )

        for rank, finding in enumerate(investigation.findings):
            self.session.add(
                db.Finding(
                    id=finding.finding_id,
                    tenant_id=investigation.tenant_id,
                    investigation_id=investigation.investigation_id,
                    statement=finding.statement,
                    evidence_ids=finding.evidence_ids,
                    confidence=finding.confidence,
                    rank=rank,
                )
            )

        # One flush for the whole trajectory. A partial write would leave an
        # investigation whose narrative cites findings its evidence table does
        # not contain -- the one inconsistency that makes a report untrustworthy.
        await self.session.flush()
        return investigation

    async def get(self, tenant_id: str, investigation_id: str) -> Investigation | None:
        row = (
            await self.session.execute(
                select(db.Investigation).where(
                    db.Investigation.tenant_id == tenant_id,
                    db.Investigation.id == investigation_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return await self._hydrate(row)

    async def list_for_incident(
        self, tenant_id: str, incident_id: str
    ) -> list[Investigation]:
        rows = (
            await self.session.execute(
                select(db.Investigation)
                .where(
                    db.Investigation.tenant_id == tenant_id,
                    db.Investigation.incident_id == incident_id,
                )
                .order_by(db.Investigation.created_at.desc())
            )
        ).scalars()
        return [await self._hydrate(row) for row in rows]

    async def recent(
        self, tenant_id: str, *, limit: int = 20, offset: int = 0
    ) -> tuple[list[Investigation], int]:
        total = int(
            (
                await self.session.execute(
                    select(func.count())
                    .select_from(db.Investigation)
                    .where(db.Investigation.tenant_id == tenant_id)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(db.Investigation)
                .where(db.Investigation.tenant_id == tenant_id)
                .order_by(db.Investigation.created_at.desc())
                .limit(min(limit, 100))
                .offset(offset)
            )
        ).scalars()
        return [await self._hydrate(row) for row in rows], total

    async def _hydrate(self, row: db.Investigation) -> Investigation:
        """Rebuild the aggregate, including the evidence attached per hypothesis.

        Confidence is *not* recomputed from the rehydrated evidence -- the
        stored value is authoritative, for the reason noted in `save`.
        """
        budget_data = row.budget or {}
        investigation = Investigation(
            investigation_id=row.id,
            tenant_id=row.tenant_id,
            incident_id=row.incident_id,
            status=InvestigationStatus(row.status),
            phase=Phase(row.phase),
            verdict=Verdict(row.verdict) if row.verdict else None,
            budget=Budget(
                max_steps=int(budget_data.get("steps_max", 20)),
                max_tokens=int(budget_data.get("tokens_max", 60_000)),
                max_seconds=float(budget_data.get("seconds_max", 120.0)),
                steps_used=int(budget_data.get("steps_used", 0)),
                tokens_used=int(budget_data.get("tokens_used", 0)),
                seconds_used=float(budget_data.get("seconds_used", 0.0)),
            ),
            engine_used=row.engine_used,
            narrative=row.narrative,
            stopped_because=row.stopped_because,
            started_at=ensure_utc(row.started_at) if row.started_at else None,
            finished_at=ensure_utc(row.finished_at) if row.finished_at else None,
            version=row.version,
        )

        evidence_rows = list(
            (
                await self.session.execute(
                    select(db.Evidence).where(db.Evidence.investigation_id == row.id)
                )
            ).scalars()
        )
        by_id: dict[str, Evidence] = {}
        by_hypothesis: dict[str, list[Evidence]] = {}

        for item in evidence_rows:
            evidence = Evidence(
                evidence_id=item.id,
                tool_name=item.tool_name,
                arguments=item.arguments or {},
                result_digest=item.result_digest,
                summary=item.summary,
                polarity=Polarity(item.polarity),
                weight=item.weight,
                signal_kind=item.signal_kind,
                service=item.service,
            )
            by_id[item.id] = evidence
            investigation.add_evidence(evidence)
            if item.hypothesis_id:
                by_hypothesis.setdefault(item.hypothesis_id, []).append(evidence)

        hypothesis_rows = (
            await self.session.execute(
                select(db.Hypothesis)
                .where(db.Hypothesis.investigation_id == row.id)
                .order_by(db.Hypothesis.rank)
            )
        ).scalars()
        for item in hypothesis_rows:
            hypothesis = Hypothesis(
                hypothesis_id=item.id,
                cause_class=CauseClass(item.cause_class),
                service=item.service,
                statement=item.statement,
                prior=item.prior,
                status=HypothesisStatus(item.status),
                falsification_probe=item.falsification_probe,
                evidence=by_hypothesis.get(item.id, []),
            )
            investigation.add_hypothesis(hypothesis)

        step_rows = (
            await self.session.execute(
                select(db.InvestigationStep)
                .where(db.InvestigationStep.investigation_id == row.id)
                .order_by(db.InvestigationStep.sequence)
            )
        ).scalars()
        investigation.tool_calls = [
            ToolCallRecord(
                step=item.sequence,
                phase=Phase(item.phase),
                tool_name=item.tool_name,
                arguments=item.arguments or {},
                result_digest=item.result_digest,
                duration_ms=item.duration_ms,
                repeat=item.repeat,
                error=item.error,
            )
            for item in step_rows
        ]

        finding_rows = (
            await self.session.execute(
                select(db.Finding)
                .where(db.Finding.investigation_id == row.id)
                .order_by(db.Finding.rank)
            )
        ).scalars()
        investigation.findings = [
            Finding(
                finding_id=item.id,
                statement=item.statement,
                evidence_ids=list(item.evidence_ids or []),
                confidence=item.confidence,
            )
            for item in finding_rows
        ]

        return investigation
