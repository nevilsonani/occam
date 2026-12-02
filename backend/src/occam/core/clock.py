"""Time, behind an interface.

The one thing this system mocks. Lease expiry, investigation wall-clock
budgets, rate-limit windows and baseline-window arithmetic are all time-
dependent, and a test suite that proves them by sleeping is a test suite that
takes minutes and fails intermittently on a loaded CI runner.

Everything that needs the time takes a `Clock`. Nothing calls
`datetime.now()` directly -- a lint rule would be nice, but the real
enforcement is that the repositories and services have no way to get one.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta


class Clock(ABC):
    @abstractmethod
    def now(self) -> datetime:
        """The current time, always timezone-aware and always UTC."""

    def monotonic_seconds(self) -> float:
        """Elapsed seconds for measuring durations.

        Separate from `now()` because wall-clock time can jump backwards
        across an NTP correction, which would make a duration negative and a
        budget check pass when it should fail.
        """
        raise NotImplementedError


class SystemClock(Clock):
    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic_seconds(self) -> float:
        import time

        return time.monotonic()


class FrozenClock(Clock):
    """A clock tests drive by hand.

    `advance()` moves both the wall clock and the monotonic counter together,
    so code that measures a duration and code that stamps a row stay
    consistent with each other.
    """

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
        if self._now.tzinfo is None:
            raise ValueError("FrozenClock requires a timezone-aware datetime")
        self._monotonic = 0.0

    def now(self) -> datetime:
        return self._now

    def monotonic_seconds(self) -> float:
        return self._monotonic

    def advance(self, seconds: float = 0.0, **kwargs: float) -> datetime:
        delta = timedelta(seconds=seconds, **kwargs)
        self._now = self._now + delta
        self._monotonic += delta.total_seconds()
        return self._now

    def set(self, moment: datetime) -> None:
        if moment.tzinfo is None:
            raise ValueError("FrozenClock requires a timezone-aware datetime")
        self._monotonic += (moment - self._now).total_seconds()
        self._now = moment


_system_clock = SystemClock()


def system_clock() -> Clock:
    return _system_clock


def ensure_utc(moment: datetime) -> datetime:
    """Coerce a datetime to UTC, treating a naive one as already UTC.

    SQLite hands back naive datetimes even for columns written as aware ones.
    Comparing a naive and an aware datetime raises, so the boundary where rows
    become objects normalises instead of scattering `if tzinfo is None` checks
    through the domain.
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)
