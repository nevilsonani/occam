"""The telemetry value objects.

These are the facts an investigation reasons over: log events, the templates
they collapse into, metric samples, trace spans and deploys. They are plain and
immutable on purpose -- the interesting logic lives in `signals.py`, which
derives evidence from them, and keeping the data dumb means that logic is
testable without a database.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum, StrEnum
from typing import Any

from ...core.clock import ensure_utc


class Severity(IntEnum):
    """Ordered so that `>= Severity.ERROR` is a meaningful filter.

    An `IntEnum` rather than a `StrEnum` precisely because severity comparisons
    are the most common filter in the system, and string comparison would order
    them alphabetically -- putting DEBUG above INFO and WARN below TRACE.
    """

    TRACE = 10
    DEBUG = 20
    INFO = 30
    WARN = 40
    ERROR = 50
    FATAL = 60

    @classmethod
    def parse(cls, value: str | int | None) -> Severity:
        """Map whatever a log shipper calls it onto our scale.

        Unknown values become INFO rather than raising: dropping a log line
        because its severity label was unfamiliar loses evidence, and the
        message text is usually more informative than the label anyway.
        """
        if isinstance(value, Severity):
            return value
        if isinstance(value, int):
            return min(cls, key=lambda level: abs(level.value - value))
        if not value:
            return cls.INFO
        key = str(value).strip().upper()
        aliases = {
            "TRACE": cls.TRACE, "VERBOSE": cls.TRACE,
            "DEBUG": cls.DEBUG, "FINE": cls.DEBUG,
            "INFO": cls.INFO, "INFORMATION": cls.INFO, "NOTICE": cls.INFO,
            "WARN": cls.WARN, "WARNING": cls.WARN,
            "ERROR": cls.ERROR, "ERR": cls.ERROR, "SEVERE": cls.ERROR,
            "FATAL": cls.FATAL, "CRITICAL": cls.FATAL, "CRIT": cls.FATAL,
            "EMERGENCY": cls.FATAL, "PANIC": cls.FATAL,
        }
        return aliases.get(key, cls.INFO)

    @property
    def label(self) -> str:
        return self.name

    @property
    def is_problem(self) -> bool:
        return self >= Severity.ERROR


class DeployStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"
    IN_PROGRESS = "in_progress"


class SpanStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    TIMEOUT = "timeout"


class MetricKind(StrEnum):
    """What a metric measures, which decides how it may be aggregated.

    Summing a gauge is meaningless; averaging a counter is worse. Carrying the
    kind on the series means the aggregation layer can refuse rather than
    silently produce a number.
    """

    COUNTER = "counter"
    GAUGE = "gauge"
    HISTOGRAM = "histogram"


@dataclass(frozen=True, slots=True)
class LogEvent:
    event_id: str
    service: str
    timestamp: datetime
    severity: Severity
    message: str
    template_id: str | None = None
    trace_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))


@dataclass(frozen=True, slots=True)
class TemplateObservation:
    """How often one template fired in one window, for one service.

    The unit of rate comparison. Keeping the window on the observation rather
    than implied by context is what stops a baseline count being compared
    against an incident count of a different duration.
    """

    template_id: str
    service: str
    count: int
    window_seconds: float
    text: str = ""
    example: str = ""
    severity: Severity = Severity.INFO

    @property
    def rate_per_minute(self) -> float:
        """Normalised so windows of different lengths are comparable.

        Comparing raw counts across a 30-minute incident and a 3-hour baseline
        makes every template look like it collapsed.
        """
        if self.window_seconds <= 0:
            return 0.0
        return self.count * 60.0 / self.window_seconds


@dataclass(frozen=True, slots=True)
class MetricPoint:
    timestamp: datetime
    value: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))


@dataclass(frozen=True, slots=True)
class MetricSeries:
    service: str
    metric: str
    kind: MetricKind
    points: tuple[MetricPoint, ...] = ()
    unit: str = ""

    @property
    def values(self) -> list[float]:
        return [point.value for point in self.points]

    @property
    def is_empty(self) -> bool:
        return not self.points

    def mean(self) -> float:
        values = self.values
        return sum(values) / len(values) if values else 0.0

    def peak(self) -> float:
        values = self.values
        return max(values) if values else 0.0

    def last(self) -> float:
        return self.points[-1].value if self.points else 0.0


@dataclass(frozen=True, slots=True)
class Deploy:
    deploy_id: str
    service: str
    version: str
    deployed_at: datetime
    status: DeployStatus = DeployStatus.SUCCEEDED
    author: str = ""
    change_summary: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "deployed_at", ensure_utc(self.deployed_at))


@dataclass(frozen=True, slots=True)
class Span:
    span_id: str
    trace_id: str
    service: str
    operation: str
    started_at: datetime
    duration_ms: float
    status: SpanStatus = SpanStatus.OK
    parent_span_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "started_at", ensure_utc(self.started_at))


@dataclass(frozen=True, slots=True)
class ServiceHealth:
    """A service's condition over a window, as five numbers.

    This is the shape the triage phase works in: enough to rank services by how
    badly they are behaving, small enough that a dozen of them fit in a prompt
    without crowding out the actual evidence.
    """

    service: str
    error_rate: float
    request_count: int
    p95_latency_ms: float
    error_count: int
    novel_template_count: int = 0

    @property
    def is_degraded(self) -> bool:
        return self.error_rate > 0.01 or self.novel_template_count > 0
