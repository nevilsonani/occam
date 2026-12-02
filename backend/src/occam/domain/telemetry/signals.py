"""Signal detection: turning telemetry into leads.

Everything here is a pure function from observations to a scored signal. No IO,
no model, no randomness -- which means these are exhaustively testable, and
means the deterministic engine built on them is a genuine baseline rather than
a stub that always loses.

Four signal families, in roughly descending order of how often they identify
the actual cause:

1. **Template novelty.** An error shape present in the incident and absent from
   the baseline. Almost always worth looking at.
2. **Rate shift.** A known template whose frequency moved sharply against its
   own history.
3. **Metric anomaly.** A series that departed from its baseline distribution.
4. **Deploy proximity.** A release that landed just before the symptom.

Each produces a score in [0, 1]. The scores are deliberately *not* calibrated
probabilities -- they are ranking weights, and `docs/EVALUATION.md` measures
whether the ranking is any good rather than asserting that it is.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from .models import Deploy, DeployStatus, MetricSeries, TemplateObservation
from .windows import TimeWindow

# Below this many baseline samples, "this is unusual" is not a claim anyone
# should make. Returning no signal is better than a confident one from n=3.
MIN_BASELINE_SAMPLES = 8

# A template seen fewer times than this in the incident is noise, however novel.
MIN_NOVEL_OCCURRENCES = 3


class SignalKind(StrEnum):
    TEMPLATE_NOVELTY = "template_novelty"
    TEMPLATE_RATE_SHIFT = "template_rate_shift"
    METRIC_ANOMALY = "metric_anomaly"
    DEPLOY_PROXIMITY = "deploy_proximity"
    ERROR_RATE_SHIFT = "error_rate_shift"


@dataclass(frozen=True, slots=True)
class Signal:
    """One scored lead, carrying enough detail to cite it.

    `subject` is what the signal is about (a template id, a metric name, a
    deploy id) and `detail` is the human-readable "why". Both end up in the
    evidence record, so a reader can check the reasoning without re-running
    anything.
    """

    kind: SignalKind
    service: str
    subject: str
    score: float
    detail: str
    observed_value: float = 0.0
    baseline_value: float = 0.0

    def __post_init__(self) -> None:
        if not 0.0 <= self.score <= 1.0:
            raise ValueError(f"signal score {self.score} outside [0, 1]")


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


# --------------------------------------------------------------------------
# Template novelty
# --------------------------------------------------------------------------


def detect_novel_templates(
    incident: list[TemplateObservation],
    baseline: list[TemplateObservation],
    *,
    min_occurrences: int = MIN_NOVEL_OCCURRENCES,
) -> list[Signal]:
    """Templates that fired during the incident and never before.

    Scored by how much they fired and how severe they are, because a novel
    FATAL that appeared 400 times is a different proposition from a novel INFO
    that appeared four.

    The `min_occurrences` floor exists because a single new log line is almost
    always a one-off -- an unusual code path, a retry that logged differently
    -- and surfacing those buries the real signal.
    """
    seen = {observation.template_id for observation in baseline}
    signals: list[Signal] = []

    for observation in incident:
        if observation.template_id in seen or observation.count < min_occurrences:
            continue

        # Saturating in log space: 10 occurrences is clearly interesting, 1000
        # is not 100x more interesting. Linear scaling would let one chatty
        # template dominate every ranking.
        volume = _clamp(math.log10(observation.count) / 3.0)
        severity_weight = 1.0 if observation.severity.is_problem else 0.55
        score = _clamp(0.45 + 0.4 * volume * severity_weight + 0.15 * severity_weight)

        signals.append(
            Signal(
                kind=SignalKind.TEMPLATE_NOVELTY,
                service=observation.service,
                subject=observation.template_id,
                score=score,
                detail=(
                    f"log pattern {observation.text or observation.template_id!r} "
                    f"appeared {observation.count} times during the incident "
                    f"and never in the baseline window"
                ),
                observed_value=float(observation.count),
                baseline_value=0.0,
            )
        )

    return sorted(signals, key=lambda signal: signal.score, reverse=True)


# --------------------------------------------------------------------------
# Rate shift
# --------------------------------------------------------------------------


def detect_rate_shifts(
    incident: list[TemplateObservation],
    baseline: list[TemplateObservation],
    *,
    min_ratio: float = 3.0,
) -> list[Signal]:
    """Known templates whose rate moved sharply against their own baseline.

    Compares rates per minute, not raw counts: the baseline window is several
    times longer than the incident, so raw counts would make everything look
    like a collapse.

    Only increases are reported. A template that *stopped* firing can matter --
    a heartbeat going silent is a real signal -- but it is far more often an
    artefact of traffic shifting, and the false-positive cost is high enough
    that it is better handled by an explicit heartbeat check than by this.
    """
    baseline_rates = {
        observation.template_id: observation.rate_per_minute for observation in baseline
    }
    signals: list[Signal] = []

    for observation in incident:
        before = baseline_rates.get(observation.template_id)
        if before is None or before <= 0:
            continue  # novelty, not a rate shift; handled above

        now = observation.rate_per_minute
        ratio = now / before
        if ratio < min_ratio:
            continue

        # log2 of the ratio, saturating around a 64x increase.
        magnitude = _clamp(math.log2(ratio) / 6.0)
        severity_weight = 1.0 if observation.severity.is_problem else 0.6
        score = _clamp(0.3 + 0.6 * magnitude * severity_weight)

        signals.append(
            Signal(
                kind=SignalKind.TEMPLATE_RATE_SHIFT,
                service=observation.service,
                subject=observation.template_id,
                score=score,
                detail=(
                    f"log pattern {observation.text or observation.template_id!r} "
                    f"rose from {before:.2f} to {now:.2f} per minute "
                    f"({ratio:.1f}x its baseline)"
                ),
                observed_value=now,
                baseline_value=before,
            )
        )

    return sorted(signals, key=lambda signal: signal.score, reverse=True)


# --------------------------------------------------------------------------
# Metric anomaly
# --------------------------------------------------------------------------


def _mean_and_stdev(values: list[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    mean = sum(values) / len(values)
    if len(values) < 2:
        return mean, 0.0
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
    return mean, math.sqrt(variance)


def detect_metric_anomaly(
    incident: MetricSeries,
    baseline: MetricSeries,
    *,
    min_samples: int = MIN_BASELINE_SAMPLES,
    z_threshold: float = 3.0,
) -> Signal | None:
    """How far the incident window departs from the baseline distribution.

    A robust-ish z-score on the incident's peak. The peak rather than the mean
    because a metric that spiked for ninety seconds inside a thirty-minute
    window is exactly the kind of thing that causes an outage and exactly the
    kind of thing a mean hides.

    Two guards that matter more than the arithmetic:

    - **Too few baseline samples and we return nothing.** A z-score from n=3 is
      a number, not evidence.
    - **A flat baseline is handled explicitly.** Zero variance makes the z-score
      infinite, so any movement at all would read as maximally anomalous. A
      metric pinned at a constant that then moves is genuinely interesting, but
      it is scored on relative change instead of on a divide-by-zero.
    """
    if baseline.is_empty or incident.is_empty:
        return None
    baseline_values = baseline.values
    if len(baseline_values) < min_samples:
        return None

    mean, stdev = _mean_and_stdev(baseline_values)
    observed = incident.peak()

    if stdev <= 1e-9:
        if abs(observed - mean) <= max(1e-9, abs(mean) * 0.1):
            return None
        relative = abs(observed - mean) / max(abs(mean), 1.0)
        score = _clamp(0.4 + 0.3 * _clamp(relative))
        detail = (
            f"{incident.metric} was flat at {mean:.3g} across the baseline "
            f"and reached {observed:.3g} during the incident"
        )
        return Signal(
            kind=SignalKind.METRIC_ANOMALY,
            service=incident.service,
            subject=incident.metric,
            score=score,
            detail=detail,
            observed_value=observed,
            baseline_value=mean,
        )

    z_score = (observed - mean) / stdev
    if abs(z_score) < z_threshold:
        return None

    score = _clamp(0.35 + 0.1 * (abs(z_score) - z_threshold))
    direction = "rose to" if z_score > 0 else "fell to"
    return Signal(
        kind=SignalKind.METRIC_ANOMALY,
        service=incident.service,
        subject=incident.metric,
        score=score,
        detail=(
            f"{incident.metric} {direction} {observed:.3g}{incident.unit} "
            f"against a baseline mean of {mean:.3g} "
            f"(z={z_score:.1f} over {len(baseline_values)} samples)"
        ),
        observed_value=observed,
        baseline_value=mean,
    )


# --------------------------------------------------------------------------
# Deploy proximity
# --------------------------------------------------------------------------


def detect_deploy_proximity(
    deploys: list[Deploy],
    window: TimeWindow,
    *,
    lookback_minutes: float = 60.0,
) -> list[Signal]:
    """Releases close enough in time to be suspects.

    Scored by closeness to the symptom onset, decaying smoothly. A deploy that
    landed two minutes before everything broke is a strong lead; one from
    fifty-five minutes earlier is weak but not nothing.

    This is the signal most prone to coincidence -- in a busy organisation
    something is always deploying -- which is why it is scored lower than
    novelty at equivalent strength and why the falsification phase exists.
    """
    cutoff_start = window.start.timestamp() - lookback_minutes * 60
    signals: list[Signal] = []

    for deploy in deploys:
        moment = deploy.deployed_at.timestamp()
        if moment < cutoff_start or moment > window.end.timestamp():
            continue

        minutes_before = (window.start.timestamp() - moment) / 60.0
        if minutes_before < 0:
            # Landed during the incident, not before it. Still a suspect --
            # rollbacks and hotfixes happen mid-incident -- but it cannot have
            # caused a symptom that predates it, so it is scored low.
            proximity = 0.25
            relation = "during the incident window"
        else:
            # Exponential decay with a ~20 minute half-life.
            proximity = math.exp(-minutes_before / 20.0)
            relation = f"{minutes_before:.0f} minutes before the incident"

        failed_weight = 1.0 if deploy.status is DeployStatus.FAILED else 0.85
        score = _clamp(0.25 + 0.6 * proximity * failed_weight)

        signals.append(
            Signal(
                kind=SignalKind.DEPLOY_PROXIMITY,
                service=deploy.service,
                subject=deploy.deploy_id,
                score=score,
                detail=(
                    f"{deploy.service} version {deploy.version} was deployed "
                    f"{relation} (status {deploy.status.value})"
                ),
                observed_value=max(minutes_before, 0.0),
            )
        )

    return sorted(signals, key=lambda signal: signal.score, reverse=True)


# --------------------------------------------------------------------------
# Error rate
# --------------------------------------------------------------------------


def detect_error_rate_shift(
    service: str,
    incident_errors: int,
    incident_total: int,
    baseline_errors: int,
    baseline_total: int,
    *,
    min_requests: int = 20,
) -> Signal | None:
    """A service's error ratio against its own baseline.

    The `min_requests` floor is doing real work. Over five requests, one
    failure is a 20% error rate, which looks catastrophic and means nothing.
    Low-traffic services would otherwise dominate every ranking during a quiet
    period, which is exactly when incidents are hardest to read.
    """
    if incident_total < min_requests or baseline_total < min_requests:
        return None

    now = incident_errors / incident_total
    before = baseline_errors / baseline_total
    if now <= before or now < 0.01:
        return None

    delta = now - before
    score = _clamp(0.3 + 0.7 * _clamp(delta / 0.25))

    return Signal(
        kind=SignalKind.ERROR_RATE_SHIFT,
        service=service,
        subject=f"{service}:error_rate",
        score=score,
        detail=(
            f"{service} error rate rose from {before:.1%} to {now:.1%} "
            f"({incident_errors} of {incident_total} requests failed)"
        ),
        observed_value=now,
        baseline_value=before,
    )
