"""Time window arithmetic.

These look trivial. They are not: the half-open convention and the baseline
derivation are what keep an incident's own events out of the baseline it is
compared against, and getting that wrong makes every novelty signal weaker in a
way no integration test would notice.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from occam.domain.telemetry.windows import TimeWindow

NOON = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)


class TestConstruction:
    def test_a_window_must_move_forwards(self):
        with pytest.raises(ValueError, match="must be after"):
            TimeWindow(start=NOON, end=NOON - timedelta(minutes=1))

    def test_a_zero_length_window_is_refused(self):
        """An empty window silently returns no evidence.

        That reads as "nothing was wrong" rather than "you asked about no
        time at all", which is the sort of error that wastes an on-call hour.
        """
        with pytest.raises(ValueError, match="must be after"):
            TimeWindow(start=NOON, end=NOON)

    def test_a_naive_datetime_is_treated_as_utc(self):
        window = TimeWindow(start=datetime(2026, 6, 1, 12, 0), end=datetime(2026, 6, 1, 13, 0))
        assert window.start.tzinfo is not None
        assert window.start == NOON

    def test_of_length_measures_backwards_from_the_end(self):
        window = TimeWindow.of_length(NOON, minutes=30)
        assert window.end == NOON
        assert window.start == NOON - timedelta(minutes=30)

    def test_around_centres_on_the_moment(self):
        window = TimeWindow.around(NOON, minutes=10)
        assert window.start == NOON - timedelta(minutes=5)
        assert window.end == NOON + timedelta(minutes=5)


class TestContainment:
    def test_the_start_instant_is_inside(self):
        window = TimeWindow(start=NOON, end=NOON + timedelta(hours=1))
        assert window.contains(NOON)

    def test_the_end_instant_is_outside(self):
        """Half-open, so adjacent windows tile without double-counting.

        A log line at exactly the boundary belongs to the later window and is
        counted once.
        """
        window = TimeWindow(start=NOON, end=NOON + timedelta(hours=1))
        assert not window.contains(NOON + timedelta(hours=1))

    def test_adjacent_windows_partition_the_boundary_instant(self):
        first = TimeWindow(start=NOON, end=NOON + timedelta(hours=1))
        second = TimeWindow(start=NOON + timedelta(hours=1), end=NOON + timedelta(hours=2))
        boundary = NOON + timedelta(hours=1)
        assert [first.contains(boundary), second.contains(boundary)] == [False, True]

    def test_touching_windows_do_not_overlap(self):
        first = TimeWindow(start=NOON, end=NOON + timedelta(hours=1))
        second = TimeWindow(start=NOON + timedelta(hours=1), end=NOON + timedelta(hours=2))
        assert not first.overlaps(second)
        assert first.intersection(second) is None

    def test_intersection_returns_the_shared_span(self):
        first = TimeWindow(start=NOON, end=NOON + timedelta(hours=2))
        second = TimeWindow(start=NOON + timedelta(hours=1), end=NOON + timedelta(hours=3))
        shared = first.intersection(second)
        assert shared == TimeWindow(start=NOON + timedelta(hours=1), end=NOON + timedelta(hours=2))


class TestBaseline:
    def test_the_baseline_ends_where_the_incident_starts(self):
        """The decisive property.

        If the baseline reached even one second into the incident, the first
        error of the outage would appear in the baseline and that template
        would no longer be novel -- discarding the strongest lead available.
        """
        incident = TimeWindow(start=NOON, end=NOON + timedelta(minutes=30))
        baseline = incident.baseline()
        assert baseline.end == incident.start
        assert not baseline.overlaps(incident)

    def test_the_baseline_is_a_multiple_of_the_incident_length(self):
        incident = TimeWindow(start=NOON, end=NOON + timedelta(minutes=30))
        assert incident.baseline(multiplier=6).duration == timedelta(hours=3)
        assert incident.baseline(multiplier=1).duration == timedelta(minutes=30)

    def test_a_zero_multiplier_is_refused(self):
        """It would produce an empty baseline, making every template novel."""
        incident = TimeWindow(start=NOON, end=NOON + timedelta(minutes=30))
        with pytest.raises(ValueError, match="at least 1"):
            incident.baseline(multiplier=0)


class TestBuckets:
    def test_edges_cover_the_window_without_passing_its_end(self):
        window = TimeWindow(start=NOON, end=NOON + timedelta(minutes=10))
        edges = window.bucket_edges(60)
        assert len(edges) == 10
        assert edges[0] == NOON
        assert all(window.contains(edge) for edge in edges)

    def test_a_partial_final_bucket_still_gets_an_edge(self):
        """Dropping it would silently discard the most recent data.

        That is exactly the data an on-call engineer is looking at.
        """
        window = TimeWindow(start=NOON, end=NOON + timedelta(seconds=150))
        edges = window.bucket_edges(60)
        assert len(edges) == 3

    def test_a_non_positive_bucket_is_refused(self):
        window = TimeWindow(start=NOON, end=NOON + timedelta(minutes=10))
        with pytest.raises(ValueError, match="must be positive"):
            window.bucket_edges(0)


class TestExpansion:
    def test_expanding_widens_both_edges_independently(self):
        window = TimeWindow(start=NOON, end=NOON + timedelta(minutes=10))
        wider = window.expanded(before=5, after=2)
        assert wider.start == NOON - timedelta(minutes=5)
        assert wider.end == NOON + timedelta(minutes=12)

    def test_expansion_does_not_mutate_the_original(self):
        window = TimeWindow(start=NOON, end=NOON + timedelta(minutes=10))
        window.expanded(before=60, after=60)
        assert window.duration == timedelta(minutes=10)
