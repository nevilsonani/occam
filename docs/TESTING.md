# Testing

**204 tests, 75% statement coverage, ~110 seconds.**

```
unit         147   pure logic: templates, signals, confidence, budgets, credentials
integration   14   both telemetry stores answering identically
api           38   HTTP contract, tenant isolation, injection, leakage
evaluation    19   AI quality measured against known causes
```

```bash
cd backend
pytest -q                                   # everything
pytest -q --cov=occam --cov-report=term-missing
pytest tests/unit -q                        # 0.4s — the development loop
pytest -m evaluation -q                     # AI quality
pytest -m security -q                       # isolation, injection, leakage
```

---

## Principles

**Nothing is mocked except time.** Real database, real template mining, real
agent loop, real HTTP app. The deterministic engine makes "no mocks" free in
reproducibility terms — and a mock of your own repository mostly tests that
your mock matches your belief about your repository.

The one exception is the clock, and only where a test needs to control it.

**Every test names the failure it prevents.** Not `test_budget_works` but
`test_a_tight_budget_stops_the_run_and_says_why`. Where the reasoning is not
obvious from the name, the docstring states the bug or the attack:

```python
def test_the_prefix_round_trips_for_every_generated_key(self):
    """The regression that matters.

    `secrets.token_urlsafe` draws from an alphabet containing `_`, so an
    unbounded `split("_")` finds four or more parts for roughly three keys
    in four and rejects them. The failure is intermittent and depends on
    which random bytes came out, so a single hand-rolled example passes
    happily -- hence the loop.
    """
```

**A failing test is investigated, not adjusted.** Several of these found real
bugs. One found that my *test* was wrong — I had asserted diminishing returns
per order of magnitude where the code correctly gives diminishing returns per
occurrence. The test was corrected to state the real property rather than the
code bent to match a mistaken expectation.

**Function-scoped databases.** Each test gets its own SQLite file. These tests
assert absolute counts, and a shared database makes those depend on execution
order — which is how a suite becomes flaky and then ignored.

**A developer's environment is stripped** in `pytest_configure`. A test that
silently pointed at a production database would be a disaster, and one that
inherited a live API key would make the suite non-deterministic and start
costing money.

---

## What each layer proves

### Unit — 147 tests

The logic that decides what gets investigated and what gets believed.

**Time windows (19).** The half-open convention and the baseline derivation.
Trivial-looking, and not: if the baseline reached even one second into the
incident, the first error of the outage would appear in the baseline, that
template would stop being novel, and the strongest signal available would be
discarded.

**Template mining (26).** Masking of every variable shape; merge and split
behaviour at the similarity threshold; bounded fan-out; and the false-novelty
regression — a variable token early in a line must not manufacture a new error
signature when `job gamma` fails for the first time.

**Signals (27).** Each detector's threshold and each guard: too-few baseline
samples yields nothing, a flat baseline does not divide by zero, rates are
compared rather than counts, low-traffic services are excluded, an undercharge
is not a shift. Plus a parameterised sweep asserting every score stays inside
[0, 1] under extreme input, because a ranking weight above 1 would silently
reorder every hypothesis.

**Investigation (41).** Confidence accumulation: order-independence, bounded
output, refutation outweighing confirmation, correlated evidence decaying.
Budget enforcement per ceiling and at the inclusive boundary. The repeat-call
guard and its reset. Status transitions, including the ones that must be
impossible. And the ADR-004 enforcement: a `Finding` cannot be constructed
without evidence.

**Credentials (20).** Password verification including the missing-hash path;
token-type confusion; uniform failure messages; and the API-key round-trip over
200 generated keys.

### Integration — 14 tests

**Both telemetry stores must answer identically.** This is the test that lets
the evaluation numbers mean anything. The harness runs against the in-memory
store for speed; that is only a statement about the deployed system if the SQL
store agrees. The same telemetry is loaded into both and the same queries are
compared — exactly where they must agree exactly, on sets or with a tolerance
where ordering or floating-point accumulation may differ.

It immediately found a divergence: the memory store listed leaf services as
keys with empty dependency lists, the SQL store omitted them. Functionally
equivalent today, and a trap for any future rule that enumerates services from
the graph's key set. Both were normalised.

### API — 38 tests

The contract a client depends on: status codes, the error envelope, pagination,
security headers, correlation ids.

Plus the security suite, which runs here because these controls only exist over
HTTP:

- **Tenant isolation** with two real workspaces — incidents, telemetry search,
  and a fresh workspace seeing zero rows.
- **SQL metacharacters** in search parameters, asserting the strings are
  searched *for* and the tables are still there afterwards.
- **A bare `%`** not matching everything.
- **Prompt injection** inside log lines, asserting that every finding still
  cites evidence that exists and nothing reaches certainty.
- **Authorisation** per role, per endpoint.
- **Leakage**: no password, no bcrypt hash, no key secret in any response.
- **An oversized body** refused.

### Evaluation — 19 tests

The layer that makes this more than a functional suite. Each runs real
investigations over telemetry whose cause is known by construction and asserts
on what was concluded:

- Root service identified ≥80%; cause class ≥50% against ~11% chance
- Correct answer in the top three ≥65%
- Quiet windows correctly declined ≥95%
- **Hallucination rate exactly zero** — bounded exactly rather than
  thresholded, because a citation that does not reproduce is a correctness bug
- Evidence precision ≥70% against planted decoys
- Necessary tools called ≥85%; triage always first
- Investigations finish on evidence, not budget; no run exceeds its ceiling
- **The same seed produces the same trajectory** — without reproducibility a
  changed score could be a regression or noise, and nobody could tell which
- Log compression above 50:1, since ADR-003's claim should be measured

Thresholds are floors below current performance. A test pinned to today's exact
number turns every improvement into a failing build.

---

## Bugs these tests found

Worth recording, because they are the argument for the suite:

| Found by | Bug |
|---|---|
| `test_variable_shapes_become_wildcards` | The `key=value` number mask fired on the colon in `host:port`, masking only the port and leaving a token the IP pattern could no longer recognise |
| `test_a_strict_threshold_splits_what_a_loose_one_merges` | The parse tree filed `job alpha failed` and `job beta failed` under different branches and never compared them, so a third variant looked like a brand-new error signature |
| The evaluation suite | `_is_decided` short-circuited the loop on a high *prior*, so investigations reported causes they had gathered zero evidence for |
| The evaluation suite | The orchestrator never passed the dependency graph into the reasoning context — `upstream_of()` always returned empty and **every dependency-aware rule was unreachable**, silently |
| The evaluation suite | The falsification probe passed the wrong argument name, asked for a metric that is not stored, and had no assessor branch, so FALSIFY ran on every investigation and could never refute anything |
| The evaluation suite | Triage measured only the services named in the ticket, so a cascade's originating service was never examined |
| The evaluation suite | The loop could exit *before* falsification, letting a coincidental deploy win |
| `test_a_tight_budget_stops_the_run_and_says_why` | A run capped at 3 steps finished at 5 — the mandatory closing phases pushed through the ceiling. "Max 20 steps" was in the config, the docs and an ADR, and was not true |
| `test_a_viewer_cannot_ingest_telemetry` | `secrets.token_urlsafe` emits `_`, so ~74% of generated API keys failed to authenticate — intermittently, depending on the random bytes |
| `test_an_oversized_body_is_refused` | The validation handler serialised Pydantic's raw errors, which carry raw bytes and exception objects. **Any** malformed body became a 500 instead of a 422 |
| `TestAuth::test_registration_returns_usable_tokens` | The body-limit middleware drained the request stream; `BaseHTTPMiddleware` rebuilds the downstream request from the original receive channel, so every POST arrived with no body |
| `test_store_conformance` | The two telemetry stores disagreed on whether leaf services appear as keys in the dependency graph |
| Running `occam demo` | Without ORM relationships SQLAlchemy has no mapper dependency edge, so it inserted an investigation's children before the investigation itself and every save failed on a foreign key |

---

## Continuous integration

`.github/workflows/ci.yml`:

| Job | Asserts |
|---|---|
| **lint** | `ruff check` clean on `src` and `tests` |
| **config** | A placeholder secret in production **fails**; a complete production config passes; the OpenAPI document generates |
| **test** | The full suite against **both SQLite and PostgreSQL**, with `--cov-fail-under=70` |
| **quality** | `occam evaluate --min-accuracy 0.55`; a non-zero hallucination rate fails unconditionally |
| **demo** | Seeds a real incident end to end and greps for `UNCITED CLAIMS: 0` |
| **docker** | The image builds, becomes healthy, and does **not** run as root |

Running against both database backends is not redundant. They differ exactly
where this system is most delicate: insert ordering without ORM relationships,
transaction semantics, and the aggregate queries behind every signal.

The `demo` job earns its place separately from the unit tests: ingest, template
mining, the agent loop and persistence can each pass their own tests while the
wiring between them is broken. That is precisely the foreign-key bug in the
table above.
