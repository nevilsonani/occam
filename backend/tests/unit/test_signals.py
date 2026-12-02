"""Signal detection.

These functions decide what an investigation even considers. A detector that
fires on noise buries the real lead; one that stays silent on a genuine
anomaly makes the whole system blind. Both failures are invisible from the API,
so the thresholds and the guards are pinned here.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from occam.domain.telemetry.models import (
    Deploy,
    DeployStatus,
    MetricKind,
    MetricPoint,
    MetricSeries,
    Severity,
    TemplateObservation,
)
from occam.domain.telemetry.signals import (
    SignalKind,
    detect_deploy_proximity,
    detect_error_rate_shift,
    detect_metric_anomaly,
    detect_novel_templates,
    detect_rate_shifts,
)
from occam.domain.telemetry.windows import TimeWindow

NOON = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
INCIDENT = TimeWindow(start=NOON, end=NOON + timedelta(minutes=30))


def observation(
    template_id: str,
    count: int,
    *,
    window_seconds: float = 1800,
    severity: Severity = Severity.ERROR,
    service: str = "checkout-svc",
) -> TemplateObservation:
    return TemplateObservation(
        template_id=template_id,
        service=service,
        count=count,
        window_seconds=window_seconds,
        text=f"pattern {template_id}",
        severity=severity,
    )


def series(values: list[float], *, metric: str = "cpu", unit: str = "") -> MetricSeries:
    return MetricSeries(
        service="checkout-svc",
        metric=metric,
        kind=MetricKind.GAUGE,
        unit=unit,
        points=tuple(
            MetricPoint(timestamp=NOON + timedelta(minutes=index), value=value)
            for index, value in enumerate(values)
        ),
    )


class TestNovelty:
    def test_a_pattern_absent_from_the_baseline_is_novel(self):
        signals = detect_novel_templates([observation("t1", 50)], [observation("t2", 10)])
        assert len(signals) == 1
        assert signals[0].kind is SignalKind.TEMPLATE_NOVELTY

    def test_a_pattern_present_in_the_baseline_is_not_novel(self):
        signals = detect_novel_templates([observation("t1", 50)], [observation("t1", 10)])
        assert signals == []

    def test_a_handful_of_occurrences_is_noise_not_a_signal(self):
        """One new log line is almost always a one-off code path.

        Surfacing those buries the lead that matters.
        """
        assert detect_novel_templates([observation("t1", 2)], []) == []
        assert detect_novel_templates([observation("t1", 3)], []) != []

    def test_volume_scales_logarithmically_and_saturates(self):
        """A chatty template must not dominate purely by being chatty.

        The scaling is logarithmic, so each *order of magnitude* adds a
        constant amount -- which means each additional occurrence adds less
        than the one before it, and the score reaches a ceiling instead of
        growing without bound. Under linear scaling one template firing a
        million times would outrank every other signal in the system
        regardless of what it said.
        """
        low = detect_novel_templates([observation("t1", 10)], [])[0].score
        mid = detect_novel_templates([observation("t1", 100)], [])[0].score
        high = detect_novel_templates([observation("t1", 1000)], [])[0].score
        assert low < mid < high

        # Equal log steps, equal score steps.
        assert (mid - low) == pytest.approx(high - mid)

        # And it saturates rather than running away.
        extreme = detect_novel_templates([observation("t1", 10**6)], [])[0].score
        assert extreme == pytest.approx(high)

    def test_an_error_outranks_an_informational_pattern_of_equal_volume(self):
        error = detect_novel_templates([observation("t1", 50, severity=Severity.ERROR)], [])
        info = detect_novel_templates([observation("t2", 50, severity=Severity.INFO)], [])
        assert error[0].score > info[0].score

    def test_signals_arrive_ranked(self):
        signals = detect_novel_templates(
            [observation("weak", 5), observation("strong", 500)], []
        )
        assert [signal.subject for signal in signals] == ["strong", "weak"]


class TestRateShift:
    def test_rates_are_compared_not_raw_counts(self):
        """The baseline window is several times longer than the incident.

        Comparing raw counts would make every template look like a collapse.
        """
        incident = observation("t1", 60, window_seconds=1800)  # 2/min
        baseline = observation("t1", 120, window_seconds=10800)  # 0.67/min
        signals = detect_rate_shifts([incident], [baseline])
        assert len(signals) == 1
        assert signals[0].observed_value == pytest.approx(2.0)
        assert signals[0].baseline_value == pytest.approx(0.667, abs=0.01)

    def test_a_modest_rise_is_not_reported(self):
        incident = observation("t1", 36, window_seconds=1800)  # 1.2/min
        baseline = observation("t1", 180, window_seconds=10800)  # 1.0/min
        assert detect_rate_shifts([incident], [baseline]) == []

    def test_a_novel_template_is_not_also_a_rate_shift(self):
        """It has no baseline rate, so the ratio is undefined.

        Reporting both would double-count one observation.
        """
        assert detect_rate_shifts([observation("t1", 100)], []) == []

    def test_a_fall_in_rate_is_not_reported(self):
        incident = observation("t1", 6, window_seconds=1800)
        baseline = observation("t1", 600, window_seconds=10800)
        assert detect_rate_shifts([incident], [baseline]) == []


class TestMetricAnomaly:
    def test_a_clear_excursion_is_detected(self):
        baseline = series([10.0, 10.5, 9.8, 10.2, 10.1, 9.9, 10.3, 10.0, 10.1, 9.7])
        incident = series([48.0, 51.0, 49.5])
        signal = detect_metric_anomaly(incident, baseline)
        assert signal is not None
        assert signal.kind is SignalKind.METRIC_ANOMALY

    def test_ordinary_variation_is_not_an_anomaly(self):
        baseline = series([10.0, 10.5, 9.8, 10.2, 10.1, 9.9, 10.3, 10.0, 10.1, 9.7])
        assert detect_metric_anomaly(series([10.1, 10.4, 9.9]), baseline) is None

    def test_too_few_baseline_samples_yields_nothing(self):
        """A z-score from n=3 is a number, not evidence."""
        assert detect_metric_anomaly(series([99.0]), series([10.0, 10.2, 9.8])) is None

    def test_a_flat_baseline_does_not_divide_by_zero(self):
        """Zero variance makes the z-score infinite.

        Any movement at all would then read as maximally anomalous, so a
        constant metric is scored on relative change instead.
        """
        flat = series([5.0] * 12)
        signal = detect_metric_anomaly(series([42.0]), flat)
        assert signal is not None
        assert 0.0 <= signal.score <= 1.0

    def test_a_flat_baseline_with_no_movement_is_still_quiet(self):
        flat = series([5.0] * 12)
        assert detect_metric_anomaly(series([5.0, 5.0]), flat) is None

    def test_the_peak_is_used_rather_than_the_mean(self):
        """A ninety-second spike inside a thirty-minute window causes outages.

        A mean hides exactly that.
        """
        baseline = series([10.0] * 10 + [10.4, 9.6])
        spiky = series([10.0, 10.0, 10.0, 95.0, 10.0, 10.0])
        assert detect_metric_anomaly(spiky, baseline) is not None

    def test_an_empty_series_yields_nothing(self):
        assert detect_metric_anomaly(series([]), series([10.0] * 12)) is None


class TestDeployProximity:
    def make_deploy(self, minutes_before: float, *, status=DeployStatus.SUCCEEDED) -> Deploy:
        return Deploy(
            deploy_id=f"dep_{minutes_before}",
            service="checkout-svc",
            version="v1.2.3",
            deployed_at=INCIDENT.start - timedelta(minutes=minutes_before),
            status=status,
        )

    def test_closeness_to_onset_raises_the_score(self):
        near = detect_deploy_proximity([self.make_deploy(2)], INCIDENT)[0]
        far = detect_deploy_proximity([self.make_deploy(50)], INCIDENT)[0]
        assert near.score > far.score

    def test_a_deploy_outside_the_lookback_is_ignored(self):
        assert detect_deploy_proximity([self.make_deploy(200)], INCIDENT) == []

    def test_a_deploy_during_the_incident_scores_low(self):
        """It cannot have caused a symptom that predates it.

        Still a suspect -- hotfixes and rollbacks land mid-incident -- but not
        a strong one.
        """
        during = Deploy(
            deploy_id="dep_mid",
            service="checkout-svc",
            version="v1.2.4",
            deployed_at=INCIDENT.start + timedelta(minutes=15),
            status=DeployStatus.SUCCEEDED,
        )
        signal = detect_deploy_proximity([during], INCIDENT)[0]
        assert signal.score < detect_deploy_proximity([self.make_deploy(2)], INCIDENT)[0].score

    def test_a_failed_deploy_outranks_a_successful_one(self):
        failed = detect_deploy_proximity(
            [self.make_deploy(5, status=DeployStatus.FAILED)], INCIDENT
        )[0]
        ok = detect_deploy_proximity([self.make_deploy(5)], INCIDENT)[0]
        assert failed.score > ok.score


class TestErrorRateShift:
    def test_a_clear_rise_is_detected(self):
        signal = detect_error_rate_shift("checkout-svc", 120, 1000, 5, 1000)
        assert signal is not None
        assert signal.observed_value == pytest.approx(0.12)

    def test_low_traffic_services_are_not_reported(self):
        """Over five requests, one failure is a 20% error rate and means nothing.

        Without the floor, quiet services dominate every ranking during the
        quiet periods when incidents are hardest to read.
        """
        assert detect_error_rate_shift("checkout-svc", 1, 5, 0, 5) is None

    def test_a_falling_error_rate_is_not_a_signal(self):
        assert detect_error_rate_shift("checkout-svc", 5, 1000, 120, 1000) is None

    def test_a_negligible_error_rate_is_not_a_signal(self):
        assert detect_error_rate_shift("checkout-svc", 2, 1000, 0, 1000) is None


class TestScoreBounds:
    @pytest.mark.parametrize(
        "factory",
        [
            lambda: detect_novel_templates([observation("t1", 10**6)], []),
            lambda: detect_rate_shifts(
                [observation("t1", 10**6, window_seconds=60)],
                [observation("t1", 1, window_seconds=10800)],
            ),
            lambda: detect_deploy_proximity(
                [
                    Deploy(
                        deploy_id="d",
                        service="s",
                        version="v",
                        deployed_at=INCIDENT.start,
                        status=DeployStatus.FAILED,
                    )
                ],
                INCIDENT,
            ),
        ],
    )
    def test_extreme_inputs_stay_inside_the_unit_interval(self, factory):
        """Signal construction asserts the bound, so an escape raises here.

        Ranking weights that exceed 1 would silently reorder every hypothesis.
        """
        for signal in factory():
            assert 0.0 <= signal.score <= 1.0
