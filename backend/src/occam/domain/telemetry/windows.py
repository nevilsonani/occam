"""Time windows.

Every question this system asks is scoped to an interval: "what was failing
between 14:02 and 14:31", "how does that compare with the six hours before it".
Making the interval a value object rather than a pair of loose datetimes means
the comparison arithmetic is written once, and an inverted window is impossible
to construct rather than something each caller remembers to check.

Windows are half-open: `[start, end)`. Two adjacent windows therefore tile
without overlapping, so a log line at exactly the boundary is counted once --
in the later window. Closed intervals double-count the boundary, which is how a
baseline comparison quietly inherits the first event of the incident it is
supposed to be a baseline for.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ...core.clock import ensure_utc


@dataclass(frozen=True, slots=True)
class TimeWindow:
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        start = ensure_utc(self.start)
        end = ensure_utc(self.end)
        if end <= start:
            raise ValueError(
                f"window end {end.isoformat()} must be after start {start.isoformat()}"
            )
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)

    # -- Construction -------------------------------------------------------

    @classmethod
    def of_length(cls, end: datetime, *, minutes: float = 0, hours: float = 0) -> TimeWindow:
        duration = timedelta(minutes=minutes, hours=hours)
        if duration <= timedelta(0):
            raise ValueError("window length must be positive")
        return cls(start=end - duration, end=end)

    @classmethod
    def around(cls, moment: datetime, *, minutes: float) -> TimeWindow:
        half = timedelta(minutes=minutes / 2)
        return cls(start=moment - half, end=moment + half)

    # -- Properties ---------------------------------------------------------

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    @property
    def duration_seconds(self) -> float:
        return self.duration.total_seconds()

    def contains(self, moment: datetime) -> bool:
        """Half-open: the start instant is inside, the end instant is not."""
        moment = ensure_utc(moment)
        return self.start <= moment < self.end

    def overlaps(self, other: TimeWindow) -> bool:
        return self.start < other.end and other.start < self.end

    def intersection(self, other: TimeWindow) -> TimeWindow | None:
        if not self.overlaps(other):
            return None
        return TimeWindow(start=max(self.start, other.start), end=min(self.end, other.end))

    # -- Derived windows ----------------------------------------------------

    def baseline(self, multiplier: int = 6) -> TimeWindow:
        """The comparison window immediately before this one.

        A longer baseline than the incident window is deliberate: rate
        comparison needs enough history that a normally-rare template is not
        declared "novel" merely because the preceding few minutes happened not
        to contain it. The multiplier is configurable; six is a default that
        covers a typical deploy cadence without reaching back into the previous
        working day's traffic shape.

        The baseline ends exactly where this window starts, so the two tile and
        the baseline cannot contain any of the incident.
        """
        if multiplier < 1:
            raise ValueError("baseline multiplier must be at least 1")
        return TimeWindow(start=self.start - self.duration * multiplier, end=self.start)

    def expanded(self, *, before: float = 0.0, after: float = 0.0) -> TimeWindow:
        """Widen the window by some minutes on either side.

        Used when the reported symptom time is approximate -- a human saying
        "around two o'clock" is not a half-open interval.
        """
        return TimeWindow(
            start=self.start - timedelta(minutes=before),
            end=self.end + timedelta(minutes=after),
        )

    def bucket_edges(self, bucket_seconds: float) -> list[datetime]:
        """Left edges of fixed-width buckets covering the window.

        Used for rate series. The final bucket may be partial; callers that
        compare rates must divide by the actual elapsed time rather than the
        bucket width, or the last point reads as a dip that is an artefact of
        where the window happened to end.
        """
        if bucket_seconds <= 0:
            raise ValueError("bucket size must be positive")
        edges: list[datetime] = []
        step = timedelta(seconds=bucket_seconds)
        cursor = self.start
        while cursor < self.end:
            edges.append(cursor)
            cursor += step
        return edges

    def __str__(self) -> str:
        return f"[{self.start.isoformat()} .. {self.end.isoformat()})"
