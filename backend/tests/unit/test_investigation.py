"""The investigation aggregate.

These tests pin the behaviour that decides whether the system is trustworthy:
how belief accumulates, whether a refutation can actually kill a hypothesis,
whether the loop can be made to run forever, and whether an uncited claim can
reach a report.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from occam.core.errors import IllegalStateTransitionError
from occam.domain.investigation.models import (
    Budget,
    BudgetKind,
    CauseClass,
    Evidence,
    Finding,
    Hypothesis,
    HypothesisStatus,
    Investigation,
    InvestigationStatus,
    Polarity,
    Verdict,
    digest_result,
)

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def make_evidence(
    polarity: Polarity = Polarity.SUPPORTS,
    weight: float = 0.8,
    *,
    kind: str = "template_novelty",
    tool: str = "log_template_stats",
) -> Evidence:
    return Evidence.create(
        tool_name=tool,
        arguments={"service": "checkout", "window": "incident"},
        result={"count": 42},
        summary="a novel error template appeared 42 times",
        polarity=polarity,
        weight=weight,
        signal_kind=kind,
    )


def make_hypothesis(prior: float = 0.2) -> Hypothesis:
    return Hypothesis.create(
        cause_class=CauseClass.BAD_DEPLOY,
        service="checkout",
        statement="the 14:02 release of checkout introduced a null dereference",
        prior=prior,
    )


def make_investigation(**kwargs) -> Investigation:
    return Investigation(
        investigation_id="inv_test",
        tenant_id="ten_test",
        incident_id="inc_test",
        **kwargs,
    )


class TestConfidenceAccumulation:
    def test_a_bare_hypothesis_sits_at_its_prior(self):
        assert make_hypothesis(prior=0.2).confidence == pytest.approx(0.2, abs=1e-9)

    def test_supporting_evidence_raises_confidence(self):
        hypothesis = make_hypothesis()
        before = hypothesis.confidence
        hypothesis.add_evidence(make_evidence(Polarity.SUPPORTS))
        assert hypothesis.confidence > before

    def test_refuting_evidence_lowers_confidence(self):
        hypothesis = make_hypothesis(prior=0.6)
        before = hypothesis.confidence
        hypothesis.add_evidence(make_evidence(Polarity.REFUTES))
        assert hypothesis.confidence < before

    def test_neutral_evidence_moves_nothing(self):
        """Gathered context that bears on nothing must not become belief."""
        hypothesis = make_hypothesis()
        before = hypothesis.confidence
        hypothesis.add_evidence(make_evidence(Polarity.NEUTRAL))
        assert hypothesis.confidence == pytest.approx(before)

    def test_confidence_is_independent_of_evidence_order(self):
        """The order evidence arrives in is an artefact of tool scheduling.

        If it changed the answer, re-running the same investigation with a
        different tool order would reach a different conclusion from identical
        data.
        """
        forwards = make_hypothesis()
        backwards = make_hypothesis()

        items = [
            make_evidence(Polarity.SUPPORTS, 0.9, kind="a"),
            make_evidence(Polarity.REFUTES, 0.4, kind="b"),
            make_evidence(Polarity.SUPPORTS, 0.6, kind="c"),
        ]
        for item in items:
            forwards.add_evidence(item)
        for item in reversed(items):
            backwards.add_evidence(item)

        assert forwards.confidence == pytest.approx(backwards.confidence)

    def test_confidence_stays_inside_the_unit_interval(self):
        """Ten maximal confirmations must not produce a probability above 1."""
        hypothesis = make_hypothesis(prior=0.9)
        for index in range(10):
            hypothesis.add_evidence(make_evidence(Polarity.SUPPORTS, 1.0, kind=f"k{index}"))
        assert 0.0 < hypothesis.confidence < 1.0

    def test_overwhelming_refutation_cannot_drive_confidence_negative(self):
        hypothesis = make_hypothesis(prior=0.1)
        for index in range(10):
            hypothesis.add_evidence(make_evidence(Polarity.REFUTES, 1.0, kind=f"k{index}"))
        assert 0.0 < hypothesis.confidence < 0.01


class TestRefutationAsymmetry:
    def test_a_refutation_outweighs_an_equal_confirmation(self):
        """Falsification is the point of the FALSIFY phase.

        You can confirm a wrong hypothesis by coincidence -- an unrelated
        deploy in the same window. A clean disproof is much harder to produce
        by accident, so it must move belief further.
        """
        confirmed = make_hypothesis(prior=0.5)
        confirmed.add_evidence(make_evidence(Polarity.SUPPORTS, 0.8, kind="x"))

        refuted = make_hypothesis(prior=0.5)
        refuted.add_evidence(make_evidence(Polarity.REFUTES, 0.8, kind="x"))

        gained = confirmed.confidence - 0.5
        lost = 0.5 - refuted.confidence
        assert lost > gained

    def test_one_strong_refutation_can_kill_a_well_supported_hypothesis(self):
        """The property that makes the falsifier agent worth having."""
        hypothesis = make_hypothesis(prior=0.5)
        hypothesis.add_evidence(make_evidence(Polarity.SUPPORTS, 0.7, kind="a"))
        hypothesis.add_evidence(make_evidence(Polarity.SUPPORTS, 0.6, kind="b"))
        assert hypothesis.confidence > 0.6

        hypothesis.add_evidence(make_evidence(Polarity.REFUTES, 1.0, kind="c"))
        hypothesis.add_evidence(make_evidence(Polarity.REFUTES, 1.0, kind="d"))
        assert hypothesis.settle() is HypothesisStatus.REFUTED


class TestCorrelatedEvidence:
    def test_repeated_evidence_of_one_kind_has_diminishing_effect(self):
        """Three novel templates in one service are close to one observation.

        Counting them as three independent confirmations is how a single
        anomaly becomes false certainty.
        """
        hypothesis = make_hypothesis()
        gains = []
        previous = hypothesis.confidence
        for _ in range(3):
            hypothesis.add_evidence(make_evidence(Polarity.SUPPORTS, 0.8, kind="same"))
            gains.append(hypothesis.confidence - previous)
            previous = hypothesis.confidence

        assert gains[0] > gains[1] > gains[2]

    def test_evidence_of_different_kinds_is_counted_independently(self):
        """Independent corroboration is genuinely stronger than repetition."""
        varied = make_hypothesis()
        for kind in ("novelty", "deploy", "metric"):
            varied.add_evidence(make_evidence(Polarity.SUPPORTS, 0.8, kind=kind))

        repeated = make_hypothesis()
        for _ in range(3):
            repeated.add_evidence(make_evidence(Polarity.SUPPORTS, 0.8, kind="novelty"))

        assert varied.confidence > repeated.confidence


class TestSettling:
    def test_the_middle_band_settles_as_inconclusive(self):
        """Forcing a binary verdict means reporting causes on weak evidence."""
        hypothesis = make_hypothesis(prior=0.4)
        assert hypothesis.settle(supported_at=0.6, refuted_at=0.25) is (
            HypothesisStatus.INCONCLUSIVE
        )

    def test_clearing_the_bar_settles_as_supported(self):
        hypothesis = make_hypothesis(prior=0.5)
        hypothesis.add_evidence(make_evidence(Polarity.SUPPORTS, 1.0, kind="a"))
        assert hypothesis.settle() is HypothesisStatus.SUPPORTED


class TestEvidenceIntegrity:
    def test_evidence_must_carry_a_summary(self):
        """An evidence record nobody can read is not evidence."""
        with pytest.raises(ValueError, match="summary"):
            Evidence(
                evidence_id="evd_1",
                tool_name="search_logs",
                arguments={},
                result_digest="abc",
                summary="   ",
            )

    @pytest.mark.parametrize("weight", [-0.1, 1.5])
    def test_weight_outside_the_unit_interval_is_refused(self, weight):
        with pytest.raises(ValueError, match="weight"):
            make_evidence(weight=weight)

    def test_the_digest_is_stable_across_key_ordering(self):
        """Re-executing a citation must not 'fail' because a dict reordered."""
        assert digest_result({"a": 1, "b": 2}) == digest_result({"b": 2, "a": 1})

    def test_the_digest_changes_when_the_result_changes(self):
        assert digest_result({"count": 42}) != digest_result({"count": 43})

    def test_the_citation_renders_the_call_that_produced_it(self):
        evidence = make_evidence()
        assert evidence.citation.startswith("log_template_stats(")
        assert "service='checkout'" in evidence.citation


class TestFindings:
    def test_a_finding_without_evidence_cannot_be_constructed(self):
        """The enforcement point for ADR-004.

        A fluent, confident, uncited claim is the failure mode that makes an
        RCA assistant worse than useless.
        """
        with pytest.raises(ValueError, match="at least one piece of evidence"):
            Finding.create("the database ran out of connections", [], 0.9)

    def test_findings_citing_unknown_evidence_are_reported(self):
        investigation = make_investigation()
        real = investigation.add_evidence(make_evidence())
        investigation.findings.append(Finding.create("grounded claim", [real.evidence_id], 0.8))
        investigation.findings.append(Finding.create("invented claim", ["evd_nonexistent"], 0.9))

        uncited = investigation.uncited_findings()
        assert [finding.statement for finding in uncited] == ["invented claim"]

    def test_a_fully_grounded_report_has_no_uncited_findings(self):
        investigation = make_investigation()
        evidence = investigation.add_evidence(make_evidence())
        investigation.findings.append(Finding.create("grounded", [evidence.evidence_id], 0.8))
        assert investigation.uncited_findings() == []


class TestBudget:
    def test_an_unspent_budget_is_not_exhausted(self):
        assert Budget(20, 60_000, 120.0).exhausted() is None

    @pytest.mark.parametrize(
        "charge,expected",
        [
            ({"steps": 20}, BudgetKind.STEPS),
            ({"tokens": 60_000}, BudgetKind.TOKENS),
            ({"seconds": 120.0}, BudgetKind.SECONDS),
        ],
    )
    def test_each_ceiling_is_enforced_independently(self, charge, expected):
        """Three budgets, because they fail for different reasons.

        A cheap investigation can still loop forever; an expensive one can
        finish in two steps.
        """
        budget = Budget(20, 60_000, 120.0)
        budget.charge(**charge)
        assert budget.exhausted() is expected

    def test_the_ceiling_is_inclusive(self):
        """Spending exactly the budget means it is spent, not nearly spent."""
        budget = Budget(max_steps=5, max_tokens=100, max_seconds=10.0)
        budget.charge(steps=5)
        assert budget.exhausted() is BudgetKind.STEPS

    def test_a_negative_charge_is_refused(self):
        """Otherwise a buggy caller could refund its way past the ceiling."""
        with pytest.raises(ValueError, match="non-negative"):
            Budget(20, 60_000, 120.0).charge(tokens=-500)


class TestLoopGuard:
    def test_a_running_investigation_within_budget_may_continue(self):
        investigation = make_investigation()
        investigation.begin(NOW)
        assert investigation.may_continue() == (True, "")

    def test_budget_exhaustion_stops_the_loop_and_says_so(self):
        """A run that stopped on budget must not read like a conclusion."""
        investigation = make_investigation(budget=Budget(2, 60_000, 120.0))
        investigation.begin(NOW)
        investigation.budget.charge(steps=2)

        allowed, reason = investigation.may_continue()
        assert allowed is False
        assert "steps budget exhausted" in reason

    def test_a_queued_investigation_may_not_continue(self):
        assert make_investigation().may_continue()[0] is False

    def test_two_consecutive_repeats_end_the_run(self):
        """The characteristic agent failure: re-asking an answered question."""
        investigation = make_investigation()
        investigation.begin(NOW)
        call = {"tool_name": "search_logs", "arguments": {"service": "checkout"}, "result": {}}

        investigation.record_tool_call(**call)
        assert investigation.may_continue()[0] is True
        investigation.record_tool_call(**call)
        investigation.record_tool_call(**call)

        allowed, reason = investigation.may_continue()
        assert allowed is False
        assert "repeated the same tool call" in reason

    def test_an_intervening_different_call_resets_the_repeat_counter(self):
        """Progress between repeats means the agent is not actually stuck."""
        investigation = make_investigation()
        investigation.begin(NOW)
        first = {"tool_name": "search_logs", "arguments": {"service": "a"}, "result": {}}
        second = {"tool_name": "deploy_history", "arguments": {"service": "b"}, "result": {}}

        investigation.record_tool_call(**first)
        investigation.record_tool_call(**first)
        investigation.record_tool_call(**second)
        investigation.record_tool_call(**first)

        assert investigation.may_continue()[0] is True


class TestToolCallRecording:
    def test_a_repeated_call_is_flagged(self):
        investigation = make_investigation()
        call = {"tool_name": "search_logs", "arguments": {"service": "checkout"}, "result": {}}
        assert investigation.record_tool_call(**call).repeat is False
        assert investigation.record_tool_call(**call).repeat is True

    def test_argument_order_does_not_make_a_call_look_new(self):
        """Otherwise the repeat guard is trivially defeated by a dict reorder."""
        investigation = make_investigation()
        investigation.record_tool_call(
            tool_name="search_logs", arguments={"a": 1, "b": 2}, result={}
        )
        second = investigation.record_tool_call(
            tool_name="search_logs", arguments={"b": 2, "a": 1}, result={}
        )
        assert second.repeat is True

    def test_a_failed_call_is_not_offered_as_a_cached_result(self):
        """Replaying an error as though it were data would poison the evidence."""
        investigation = make_investigation()
        investigation.record_tool_call(
            tool_name="metric_query", arguments={"m": "cpu"}, result=None, error="upstream timeout"
        )
        assert investigation.cached_result_digest("metric_query", {"m": "cpu"}) is None


class TestStatusTransitions:
    def test_the_normal_path_runs_queued_to_running_to_completed(self):
        investigation = make_investigation()
        investigation.begin(NOW)
        investigation.finish(Verdict.EXPLAINED, NOW)
        assert investigation.status is InvestigationStatus.COMPLETED
        assert investigation.verdict is Verdict.EXPLAINED

    def test_a_queued_investigation_cannot_jump_to_completed(self):
        """Skipping RUNNING would mean a verdict reached without any work."""
        with pytest.raises(IllegalStateTransitionError):
            make_investigation().finish(Verdict.EXPLAINED, NOW)

    def test_a_completed_investigation_is_terminal(self):
        investigation = make_investigation()
        investigation.begin(NOW)
        investigation.finish(Verdict.EXPLAINED, NOW)
        with pytest.raises(IllegalStateTransitionError):
            investigation.fail("second thoughts", NOW)

    def test_failing_records_the_reason_and_aborts_the_verdict(self):
        investigation = make_investigation()
        investigation.begin(NOW)
        investigation.fail("database unreachable", NOW)
        assert investigation.verdict is Verdict.ABORTED
        assert investigation.stopped_because == "database unreachable"


class TestVerdict:
    def test_no_hypotheses_means_no_signal_not_inconclusive(self):
        """Distinct outcomes.

        "the telemetry showed nothing anomalous" is a different and more useful
        statement than "we looked and could not decide".
        """
        assert make_investigation().decide_verdict(min_confidence=0.35) is Verdict.NO_SIGNAL

    def test_weak_leading_confidence_is_inconclusive(self):
        investigation = make_investigation()
        investigation.add_hypothesis(make_hypothesis(prior=0.2))
        assert investigation.decide_verdict(min_confidence=0.5) is Verdict.INCONCLUSIVE

    def test_a_confident_surviving_hypothesis_is_explained(self):
        investigation = make_investigation()
        hypothesis = make_hypothesis(prior=0.5)
        hypothesis.add_evidence(make_evidence(Polarity.SUPPORTS, 1.0, kind="a"))
        hypothesis.settle()
        investigation.add_hypothesis(hypothesis)
        assert investigation.decide_verdict(min_confidence=0.35) is Verdict.EXPLAINED

    def test_a_refuted_leader_is_inconclusive_however_confident(self):
        """Guards against reporting a cause the falsifier already disproved."""
        investigation = make_investigation()
        hypothesis = make_hypothesis(prior=0.9)
        hypothesis.status = HypothesisStatus.REFUTED
        investigation.add_hypothesis(hypothesis)
        assert investigation.decide_verdict(min_confidence=0.35) is Verdict.INCONCLUSIVE

    def test_hypotheses_rank_by_confidence(self):
        investigation = make_investigation()
        weak = make_hypothesis(prior=0.15)
        strong = make_hypothesis(prior=0.5)
        strong.add_evidence(make_evidence(Polarity.SUPPORTS, 0.9, kind="a"))
        investigation.add_hypothesis(weak)
        investigation.add_hypothesis(strong)

        assert investigation.leading_hypothesis() is strong
