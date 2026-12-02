"""Telemetry ingest.

The write path. Everything the investigation layer later reads has to arrive
here first, and two properties of this code decide whether the novelty signal
works at all:

**Templates are seeded from what the service already knows.** The miner is
constructed per batch. Without seeding it from the templates already stored for
that service, every batch mints fresh ids for patterns that already exist and
every template looks new -- turning the strongest signal in the system into
pure noise.

**Mining happens on the way in, not on the way out.** An incident window can
hold a million lines; mining them at query time would put that cost on the
path an engineer is waiting on.

This lives in `infrastructure` rather than `application` because it is a write
adapter: its job is turning validated input into rows. The reasoning it relies
on -- the miner itself -- is in `domain/telemetry/templates.py`, which is what
keeps the interesting logic testable without a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.clock import Clock, ensure_utc
from ...core.errors import ValidationError
from ...core.ids import IdPrefix, new_id
from ...core.logging import get_logger
from ...domain.telemetry.models import Severity
from ...domain.telemetry.templates import Template, TemplateMiner
from ..db import models as db

logger = get_logger(__name__)

MAX_BATCH = 5_000
MAX_MESSAGE_LENGTH = 8_000


@dataclass(slots=True)
class LogLine:
    service: str
    timestamp: datetime
    severity: str
    message: str
    trace_id: str | None = None
    attributes: dict | None = None


@dataclass(slots=True)
class IngestResult:
    accepted: int
    rejected: int
    new_templates: int
    services: list[str]
    notes: list[str]


class IngestService:
    """Writes telemetry and keeps the template index current."""

    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.session = session
        self.clock = clock

    async def ingest_logs(
        self, tenant_id: str, lines: list[LogLine], *, similarity: float = 0.5
    ) -> IngestResult:

        if len(lines) > MAX_BATCH:
            raise ValidationError(
                f"batch of {len(lines)} exceeds the {MAX_BATCH}-line limit",
                limit=MAX_BATCH,
            )

        by_service: dict[str, list[LogLine]] = {}
        rejected = 0
        notes: list[str] = []

        for line in lines:
            if not line.service or not line.message:
                rejected += 1
                continue
            if len(line.message) > MAX_MESSAGE_LENGTH:
                # Truncate rather than drop. A pathological line is still
                # evidence that something emitted it, and the leading
                # characters are where the identifying text lives.
                line.message = line.message[:MAX_MESSAGE_LENGTH]
                notes.append("one or more messages were truncated")
            by_service.setdefault(line.service, []).append(line)

        total_new = 0
        now = self.clock.now()

        for service, service_lines in by_service.items():
            miner, known_keys = await self._seeded_miner(tenant_id, service, similarity)
            await self._ensure_service(tenant_id, service, now)

            for line in service_lines:
                template = miner.add(line.message)
                self.session.add(
                    db.LogEvent(
                        id=new_id(IdPrefix.LOG_EVENT),
                        tenant_id=tenant_id,
                        service=service,
                        timestamp=ensure_utc(line.timestamp),
                        severity=int(Severity.parse(line.severity)),
                        message=line.message,
                        template_key=template.template_id,
                        trace_id=line.trace_id,
                        attributes=line.attributes or {},
                    )
                )

            total_new += await self._persist_templates(
                tenant_id, service, miner.templates, known_keys, now
            )

        await self.session.flush()
        return IngestResult(
            accepted=sum(len(group) for group in by_service.values()),
            rejected=rejected,
            new_templates=total_new,
            services=sorted(by_service),
            notes=sorted(set(notes)),
        )

    async def _seeded_miner(
        self, tenant_id: str, service: str, similarity: float
    ) -> tuple[TemplateMiner, set[str]]:
        rows = list(
            (
                await self.session.execute(
                    select(db.LogTemplate).where(
                        db.LogTemplate.tenant_id == tenant_id,
                        db.LogTemplate.service == service,
                    )
                )
            ).scalars()
        )

        miner = TemplateMiner(similarity_threshold=similarity)
        miner.seed(
            [
                Template(
                    template_id=row.template_key,
                    tokens=row.pattern.split(" "),
                    count=row.total_count,
                    example=row.example,
                )
                for row in rows
            ]
        )
        return miner, {row.template_key for row in rows}

    async def _persist_templates(
        self,
        tenant_id: str,
        service: str,
        templates: list[Template],
        known_keys: set[str],
        now: datetime,
    ) -> int:
        new_count = 0
        existing = {
            row.template_key: row
            for row in (
                await self.session.execute(
                    select(db.LogTemplate).where(
                        db.LogTemplate.tenant_id == tenant_id,
                        db.LogTemplate.service == service,
                    )
                )
            ).scalars()
        }

        for template in templates:
            row = existing.get(template.template_id)
            if row is None:
                self.session.add(
                    db.LogTemplate(
                        id=new_id(IdPrefix.TEMPLATE),
                        tenant_id=tenant_id,
                        service=service,
                        template_key=template.template_id,
                        pattern=template.text,
                        example=template.example,
                        total_count=template.count,
                        first_seen_at=now,
                        last_seen_at=now,
                    )
                )
                if template.template_id not in known_keys:
                    new_count += 1
            else:
                # The pattern can widen as it absorbs variation, so it is
                # written back rather than assumed stable.
                row.pattern = template.text
                row.total_count = template.count
                row.last_seen_at = now
        return new_count

    async def _ensure_service(self, tenant_id: str, service: str, now: datetime) -> None:
        """Register a service the first time telemetry mentions it.

        Discovery rather than configuration: a service that is emitting logs
        exists, whether or not anyone declared it, and an investigation that
        could not see it would be blind for no good reason.
        """
        found = (
            await self.session.execute(
                select(db.Service.id).where(
                    db.Service.tenant_id == tenant_id, db.Service.name == service
                )
            )
        ).scalar_one_or_none()
        if found is None:
            self.session.add(
                db.Service(
                    id=new_id(IdPrefix.SERVICE),
                    tenant_id=tenant_id,
                    name=service,
                    created_at=now,
                )
            )
