"""Log template mining.

The mining quality decides whether the novelty signal works at all. Under-merge
and every line is its own template, so nothing is ever "seen before". Over-merge
and everything collapses into `<*> <*> <*>`, so nothing is ever novel. Both
failures are silent at the API level, which is why they are pinned here.
"""

from __future__ import annotations

import pytest

from occam.domain.telemetry.templates import (
    WILDCARD,
    Template,
    TemplateMiner,
    compression_ratio,
    tokenise,
)


class TestTokenMasking:
    @pytest.mark.parametrize(
        "line,expected_wildcards",
        [
            ("user 12345 logged in", 1),
            ("latency 350ms exceeded budget 200ms", 2),
            ("connection from 10.0.1.17:5432 refused", 1),
            ("trace 7f3a9b2c-1d4e-4a5b-8c6d-9e0f1a2b3c4d failed", 1),
            ("read /var/log/app/checkout.log", 1),
            ("allocated 0xdeadbeef bytes", 1),
            ("cpu at 97% of limit", 1),
            ("payload 4.5MB over limit", 1),
        ],
    )
    def test_variable_shapes_become_wildcards(self, line, expected_wildcards):
        assert tokenise(line).count(WILDCARD) == expected_wildcards

    def test_the_stable_words_survive(self):
        """Masking must not eat the part that identifies the error.

        A template of pure wildcards matches everything and distinguishes
        nothing.
        """
        tokens = tokenise("ConnectionPoolTimeout after 30s on checkout-svc")
        assert "ConnectionPoolTimeout" in tokens
        assert "checkout-svc" in tokens

    def test_quoted_strings_are_masked_whole(self):
        """They contain spaces, so masking per-token would split them."""
        tokens = tokenise('rejected query "SELECT * FROM orders WHERE id = 7"')
        assert tokens.count(WILDCARD) == 1
        assert "rejected" in tokens

    def test_a_pathological_line_is_truncated(self):
        """Log lines are attacker-influenced input on the ingest path.

        Mining cost must not scale with the length of a line someone else
        chose.
        """
        assert len(tokenise("tok " * 5000)) <= 128

    def test_an_empty_line_yields_no_tokens(self):
        assert tokenise("   ") == []


class TestMerging:
    def test_lines_differing_only_in_variables_share_one_template(self):
        miner = TemplateMiner()
        first = miner.add("user 12345 timed out after 30s")
        second = miner.add("user 98211 timed out after 45s")
        assert first.template_id == second.template_id
        assert second.count == 2

    def test_genuinely_different_messages_stay_apart(self):
        miner = TemplateMiner()
        a = miner.add("failed to connect to database")
        b = miner.add("request completed successfully")
        assert a.template_id != b.template_id

    def test_different_lengths_are_never_merged(self):
        """Length bucketing happens before similarity.

        Two lines of different token counts cannot be positionally compared,
        and merging them would require an alignment the algorithm does not do.
        """
        miner = TemplateMiner()
        a = miner.add("cache miss for key")
        b = miner.add("cache miss for key in shard seven")
        assert a.template_id != b.template_id

    def test_merging_widens_the_differing_position_only(self):
        miner = TemplateMiner()
        miner.add("upstream checkout-svc returned 500")
        template = miner.add("upstream checkout-svc returned 503")
        assert template.tokens[:3] == ["upstream", "checkout-svc", "returned"]

    def test_merge_reports_whether_the_pattern_actually_changed(self):
        """Callers persist on change, so a false positive writes on every line."""
        template = Template(template_id="t1", tokens=["a", "b", "c"])
        assert template.merge(["a", "b", "c"]) is False
        assert template.merge(["a", "z", "c"]) is True
        assert template.tokens == ["a", WILDCARD, "c"]

    def test_a_wildcard_position_matches_anything_afterwards(self):
        """Once a position has absorbed variation it must stop being a mismatch.

        Otherwise the template that just widened would never match again, and
        every subsequent line would mint a new one.
        """
        template = Template(template_id="t1", tokens=["a", WILDCARD, "c"])
        assert template.similarity(["a", "anything", "c"]) == 1.0


class TestSimilarityThreshold:
    def test_a_strict_threshold_splits_what_a_loose_one_merges(self):
        strict = TemplateMiner(similarity_threshold=1.0)
        loose = TemplateMiner(similarity_threshold=0.5)
        lines = ["job alpha failed on worker", "job beta failed on worker"]

        for line in lines:
            strict.add(line)
            loose.add(line)

        assert len(strict.templates) == 2
        assert len(loose.templates) == 1

    @pytest.mark.parametrize("threshold", [0.0, 1.5, -0.2])
    def test_an_out_of_range_threshold_is_refused(self, threshold):
        with pytest.raises(ValueError, match="similarity threshold"):
            TemplateMiner(similarity_threshold=threshold)


class TestNoveltyPrerequisites:
    def test_seeding_stops_known_patterns_being_reported_as_new(self):
        """The property the entire novelty signal rests on.

        Each ingest batch constructs a fresh miner. Without seeding it from the
        service's known templates, every batch would mint new ids for patterns
        that already exist and every template would look novel -- which would
        make the strongest signal in the system pure noise.
        """
        first = TemplateMiner()
        known = first.add("checkout failed for order 1001")

        second = TemplateMiner()
        second.seed(first.templates)
        again = second.add("checkout failed for order 2002")

        assert again.template_id == known.template_id

    def test_seeding_does_not_reuse_ids_for_genuinely_new_patterns(self):
        first = TemplateMiner()
        first.add("checkout failed for order 1001")

        second = TemplateMiner()
        second.seed(first.templates)
        novel = second.add("payment gateway unreachable")

        known_ids = {template.template_id for template in first.templates}
        assert novel.template_id not in known_ids

    def test_match_does_not_create_a_template(self):
        """Query paths must not mutate the template set.

        A search for an error never seen before should return nothing, not
        invent a zero-count template that then appears in novelty reports.
        """
        miner = TemplateMiner()
        miner.add("disk usage high on node")
        before = len(miner.templates)

        assert miner.match("completely unrelated message here") is None
        assert len(miner.templates) == before

    def test_match_finds_an_existing_template(self):
        miner = TemplateMiner()
        miner.add("disk usage 91% high on node-3")
        found = miner.match("disk usage 44% high on node-9")
        assert found is not None


class TestDegenerateCases:
    def test_fan_out_is_bounded(self):
        """A service logging a distinct second token per request.

        Without a cap the tree grows a branch per request and the search
        degenerates to a linear scan on the ingest hot path.
        """
        miner = TemplateMiner(max_children=10)
        for index in range(200):
            miner.add(f"request handler_{index} started processing now")
        assert len(miner.templates) < 200

    def test_an_over_merged_template_is_visible_as_a_ratio(self):
        """Over-merging is a real failure, so it is measurable rather than hidden."""
        template = Template(template_id="t1", tokens=[WILDCARD, WILDCARD, "ok"])
        assert template.wildcard_ratio == pytest.approx(2 / 3)

    def test_an_empty_line_still_yields_a_template(self):
        """Ingest must not drop a line it cannot tokenise.

        A blank line at a suspicious time is still evidence that something
        emitted it.
        """
        miner = TemplateMiner()
        assert miner.add("   ") is not None

    def test_compression_ratio_handles_an_empty_corpus(self):
        assert compression_ratio(0, 0) == 0.0
        assert compression_ratio(1000, 25) == 40.0


class TestRealisticCorpus:
    LINES = [
        "GET /api/checkout 200 in 42ms",
        "GET /api/checkout 200 in 51ms",
        "GET /api/cart 200 in 12ms",
        "ConnectionPoolTimeout: no connection available after 30s",
        "ConnectionPoolTimeout: no connection available after 30s",
        "user 4471 added item to cart",
        "user 9912 added item to cart",
    ]

    def test_a_small_corpus_collapses_to_its_distinct_shapes(self):
        miner = TemplateMiner()
        for line in self.LINES:
            miner.add(line)

        assert 3 <= len(miner.templates) <= 5
        assert compression_ratio(len(self.LINES), len(miner.templates)) > 1.0

    def test_counts_are_preserved_across_the_corpus(self):
        """Rate comparison is downstream of these counts.

        If they do not sum to the line count, every rate-shift signal is wrong
        by exactly the amount that was lost.
        """
        miner = TemplateMiner()
        for line in self.LINES:
            miner.add(line)
        assert sum(template.count for template in miner.templates) == len(self.LINES)


class TestFalseNoveltyRegression:
    """A variable token early in the line must not manufacture a new signature.

    The parse tree keys on leading tokens, so `job alpha failed` and
    `job beta failed` land under different branches and are never compared.
    Plain Drain accepts that. Here it is harmful: when `job gamma` fails for
    the first time, a template nobody has seen before appears and the system
    reports a brand-new error signature when nothing new has happened.
    """

    def test_an_early_variable_token_does_not_split_the_template(self):
        miner = TemplateMiner()
        first = miner.add("job alpha failed on worker")
        second = miner.add("job beta failed on worker")
        assert first.template_id == second.template_id

    def test_a_third_variant_is_not_reported_as_novel(self):
        miner = TemplateMiner()
        miner.add("job alpha failed on worker")
        miner.add("job beta failed on worker")
        known = {template.template_id for template in miner.templates}

        gamma = miner.add("job gamma failed on worker")

        assert gamma.template_id in known, "a seen error shape must not look new"

    def test_a_genuinely_new_signature_is_still_novel(self):
        """The fallback must not merge everything into one bucket.

        If it did, novelty detection would never fire at all -- the opposite
        failure, and just as bad.
        """
        miner = TemplateMiner()
        miner.add("job alpha failed on worker")
        known = {template.template_id for template in miner.templates}

        novel = miner.add("disk quota exceeded immediately now")

        assert novel.template_id not in known

    def test_the_fallback_scan_is_bounded(self):
        """It runs on the ingest path, so it cannot be unbounded.

        With the scan disabled the miner falls back to plain tree behaviour,
        which proves the scan -- not something else -- is doing the merging.
        """
        unbounded = TemplateMiner()
        capped = TemplateMiner(fallback_scan=0)
        for name in ("alpha", "beta", "gamma"):
            unbounded.add(f"job {name} failed on worker")
            capped.add(f"job {name} failed on worker")

        assert len(unbounded.templates) == 1
        assert len(capped.templates) == 3
