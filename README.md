# Occam

**Evidence-grounded incident root-cause analysis.**

When a production service degrades, an on-call engineer has minutes to answer
"what changed and why is it broken?" They have logs, metrics, traces, deploy
history and a dependency graph. The work is forming hypotheses, gathering
evidence, discarding what does not fit, and converging on a cause.

Occam automates that loop — and, unusually, **measures whether it is any good**.

```
  ingest telemetry  →  mine log templates  →  investigate  →  cited report
                                                  │
                            hypothesise → gather → falsify → score
```

Two properties make it different from an LLM pointed at a log file:

**Every claim carries a re-executable query.** A finding is a statement *plus*
the tool call that produced it and a digest of that call's result. `POST
/investigations/{id}/verify` runs them all again and reports whether they still
hold. That turns "did it hallucinate?" from a judgement into a decidable check
— and therefore into a metric.

**The answer is known, so accuracy is measured.** A synthetic incident
generator injects a fault whose cause is known by construction, complete with
decoys: unrelated deploys, a permanently noisy service. The harness scores
root-cause accuracy, evidence precision, tool selection and hallucination rate
against that ground truth, with a deterministic engine as the baseline to beat.

---

## Try it in thirty seconds

No API key, no external service, no Docker required.

```bash
cd backend
python -m venv .venv && .venv/bin/pip install -e ".[dev]"   # Windows: .venv\Scripts\pip
.venv/bin/occam demo
```

This generates ~27,000 log lines of realistic telemetry with a known injected
fault, loads them into a database, investigates, and prints the report next to
the right answer:

```
INCIDENT  account-svc degradation (bad deploy)
Symptom   account-svc started returning 500s to customers
Window    [2026-05-14T14:30:00+00:00 .. 2026-05-14T15:00:00+00:00)
--------------------------------------------------------------------------
Verdict   explained
Engine    deterministic
Budget    9/20 steps, 0.31s

TOOL TRAJECTORY
   1. [triage     ] service_health
   2. [gather     ] deploy_history
   3. [gather     ] log_template_stats
   4. [gather     ] metric_anomalies
   5. [gather     ] dependency_graph
   6. [gather     ] search_logs
   7. [falsify    ] compare_windows

RANKED CAUSES
    99%  bad_deploy           @ account-svc
          + 1 deploy(s) to account-svc landed in the lookback window
          + 1 error pattern(s) in account-svc appeared during the incident and never in the baseline
          + account-svc error rate went from 0.0% to 2.7% across the pivot
    92%  resource_saturation  @ account-svc
     6%  bad_deploy           @ inventory-svc
          - no deploy to inventory-svc in the lookback window, so a release cannot be the cause

--------------------------------------------------------------------------
GROUND TRUTH (known by construction): bad_deploy @ account-svc
SYSTEM SAID: bad_deploy @ account-svc  -> CORRECT
UNCITED CLAIMS: 0 (must be 0)
```

Then measure it across the whole suite, or open the console:

```bash
.venv/bin/occam evaluate     # 21 incidents, scored against known causes
.venv/bin/occam serve        # API at http://localhost:8000/docs

cd ../frontend && npm install && npm run dev    # console at http://localhost:3000
```

---

## Measured quality

21 incidents (18 with an injected fault, 3 deliberately quiet), 6 cause classes
× 3 topology seeds. Reproduce with `occam evaluate`.

| Metric | Deterministic engine |
|---|---|
| Root cause exact (class **and** service) | **66.7%** |
| Cause class correct | 66.7% |
| Root **service** correct | **94.4%** |
| Correct answer in top 3 | 77.8% |
| Correctly declined on quiet windows | **100%** |
| Evidence precision (decoys penalised) | 86.0% |
| Evidence recall | 100% |
| Tool recall (necessary tools called) | 95.2% |
| **Hallucination rate** | **0.0%** |
| Mean steps per investigation | 9.0 of 20 |
| Ended on budget rather than evidence | 0% |

These are the honest numbers, including the weak ones. Cause-class accuracy
trails service accuracy by 28 points because distinguishing a cascade from the
dependency failure at its root is genuinely hard, and tool precision is 44%
because the planner is thorough rather than frugal. [docs/EVALUATION.md](docs/EVALUATION.md)
breaks down every failing case and says why.

---

## How it works

### 1. Log volume is collapsed before anything reasons over it

An incident window holds 10⁵–10⁶ log lines. Sampling them misses the one error
that mattered. So every line is mined into a **template** at ingest — a parse
tree that replaces variable tokens with wildcards:

```
"user 12345 timed out after 30s connecting to db-7"
"user 98211 timed out after 45s connecting to db-2"
                        ↓
"user <*> timed out after <*>s connecting to <*>"   ×2
```

26,668 lines → 54 templates in the demo: ~494:1. Compression is a side effect.
The real win is that templates make **novelty** computable — a pattern present
in the incident and absent from the baseline is the single highest-value lead in
root-cause analysis, and it is invisible if you are sampling raw lines.

### 2. The agent is a state machine, not a prompt

```
TRIAGE      → survey the blast radius (always first, never the engine's choice)
HYPOTHESIZE → form candidate causes from the signals
GATHER      → call deterministic query tools for evidence
FALSIFY     → try to kill the leading hypothesis
SCORE       → settle each hypothesis against its evidence
REPORT      → assemble a cited narrative
```

Nine tools, all read-only query operators over telemetry. No code execution, no
dynamic tool construction. Three independent budgets — steps, tokens,
wall-clock — checked in one guard, plus a repeat-call detector that ends a run
going in circles.

**Falsification has teeth.** Early in development the loop would converge on a
confident `bad_deploy` the moment a deploy appeared in the window — including
when the deploy was a planted decoy and the real cause was an upstream
dependency. The fix was to require the leading hypothesis to *survive a
falsification probe* before the investigation may stop. A disproof also
outweighs a confirmation in the scoring, because you can confirm a wrong
hypothesis by coincidence but rarely disprove a right one by accident.

### 3. Confidence accumulates in log-odds

Evidence adds or subtracts belief rather than overwriting it, so the order
evidence arrives in cannot change the answer. Two corrections on the naive sum:
refutations weigh ~1.6× confirmations, and repeated evidence of the same kind
decays geometrically — three novel templates in one service are close to one
observation, and counting them as three independent confirmations is how a
single anomaly becomes false certainty.

### 4. It runs with no API key

The default reasoning engine is **deterministic**: explicit rules over the
statistical signals, encoding how an experienced on-call engineer triages. It
is not a stub — it is also the baseline the evaluation measures every other
engine against, so building it was necessary anyway.

| Engine | Needs | Role |
|---|---|---|
| `deterministic` | nothing | Default, and the baseline |
| `local` | Ollama running | Narration and hypothesis generation, free |
| `anthropic` / `openai` | an API key | Same, hosted. Never required. |

The chain falls through on timeout, malformed output or an open circuit, and
always terminates in `deterministic`. The engine that *actually served* each
request is recorded, so a report never implies a capability that was not used.

---

## The console

An eight-screen Next.js operator console sits on the same API. The screen that
matters is the investigation view, which is built around one idea: **nothing is
asserted without showing the reader how to check it.**

- Each hypothesis shows its evidence split into what **supports** and what
  **refutes** it, because a conclusion drawn only from confirmations is the
  failure mode this project is designed against.
- Every piece of evidence expands to its **citation** — the literal tool call —
  so it can be re-run by hand.
- `stopped_because` is given the same prominence as the verdict. A run that
  ended on budget must not read like a conclusion.
- A **Verify citations** button re-executes every cited query and reports what
  still holds.
- The evaluation page runs the quality suite live and renders the weak numbers
  as prominently as the strong ones.

The console mirrors the server's authorisation model rather than inventing its
own: it asks `/auth/me` for *effective* scopes and hides what the caller cannot
do. That is purely so the UI does not offer dead ends — the server re-checks
every scope, so a hidden button is a courtesy, never a control.

```
app/(app)/
  page.tsx              overview: what is open, and whether the system is trustworthy
  incidents/            list, open-an-incident form, and the full investigation view
  investigations/       every run, kept rather than overwritten
  telemetry/            log search and ingest
  topology/             the dependency graph, with direction spelled out
  evaluation/           measured quality, run on demand
  settings/             effective scopes, deployment state, API keys
```

---

## Architecture

```
frontend/         Next.js console                ─┐
api/              HTTP, auth, middleware         ─┤
application/      use cases, ports, the agent    │  dependencies point inward
domain/           pure logic, no IO              │  only
infrastructure/   DB, engines, stores           ─┘
eval/             generators, metrics, runner
```

`domain/` imports nothing outside itself — the matching rules, signal
detection, template mining and confidence arithmetic are all testable without a
database or a network. `application/ports/` declares the interfaces;
`infrastructure/` implements them; `api/app.py` is the only place that knows
which implementation is which.

**11 architecture decision records** are in
[docs/ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md) — each states
the forces, the decision, and what it costs.

**Stack:** Python 3.11 · FastAPI · SQLAlchemy 2 · PostgreSQL (SQLite for dev
and CI) · Alembic · Next.js 16 · Tailwind · Docker. Deliberately small: no
vector database, no agent framework, no message broker, no component library. Each would have to earn its place, and
[ADR-001](docs/ARCHITECTURE_DECISIONS.md) and
[ADR-002](docs/ARCHITECTURE_DECISIONS.md) explain why these did not.

---

## Testing

**218 tests, 76% coverage, ~40 seconds.**

```
unit         147   pure logic: templates, signals, confidence, budgets, crypto
integration   14   both telemetry stores answering identically
api           38   HTTP contract, tenant isolation, injection, leakage
evaluation    19   AI quality measured against known causes
```

The evaluation layer is the unusual one. It does not check that an endpoint
returns 200 — it runs real investigations over telemetry whose cause is known
and asserts on accuracy, evidence precision, tool selection, abstention and
hallucination rate. Thresholds are floors below current performance, so a
regression fails the build while an improvement does not.

The integration layer earns its place too: the evaluation runs against the
in-memory store for speed, which only says something about production if both
stores agree. A conformance suite runs the *same* assertions against both.

```bash
cd backend
pytest -q                      # everything
pytest tests/unit -q           # 0.4s, the development loop
pytest -m evaluation -q        # AI quality
pytest -m security -q          # isolation, injection, leakage
```

See [docs/TESTING.md](docs/TESTING.md), including a table of the real bugs these
tests caught.

---

## Running it

```bash
# Local, SQLite, no dependencies
cd backend && occam init-db && occam serve

# Full stack
docker compose up --build
docker compose run --rm api occam demo
```

Configuration is `OCCAM_`-prefixed and documented in
[.env.example](.env.example). `occam check-config` prints what is in effect and
**exits non-zero** if it is unsafe for production — CI asserts that a
placeholder secret fails the pipeline.

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## Documentation

| | |
|---|---|
| [SYSTEM_ARCHITECTURE.md](docs/SYSTEM_ARCHITECTURE.md) | Components, data flow, the investigation loop in detail |
| [ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md) | 11 ADRs, each with its cost stated |
| [EVALUATION.md](docs/EVALUATION.md) | How quality is measured, every metric, every failing case |
| [API_DOCUMENTATION.md](docs/API_DOCUMENTATION.md) | 20 endpoints, auth, scopes, error envelope |
| [DATABASE_DESIGN.md](docs/DATABASE_DESIGN.md) | 20 tables, indexing strategy, the two unusual shapes |
| [SECURITY.md](docs/SECURITY.md) | Threat model, controls, and what is *not* covered |
| [TESTING.md](docs/TESTING.md) | Strategy per layer, and bugs the suite caught |
| [DEPLOYMENT.md](docs/DEPLOYMENT.md) | Configuration, migrations, scaling, observability |

---

## What this is not

Stated plainly, because an unqualified claim is worse than a gap.

- **Remediations are proposed, never executed.** The schema models approval,
  and nothing acts automatically. A system that could act on its own diagnosis
  would turn a wrong one into an outage of its own.
- **The evaluation is synthetic.** The generator plants decoys and realistic
  baselines, but real telemetry is messier. The `confirm` endpoint collects
  human-verified causes so production accuracy becomes measurable rather than
  assumed — that data does not exist yet.
- **No hosted model has been benchmarked.** The engine and the harness are
  built and tested; running them requires a key this project does not use. The
  comparison column exists (`occam evaluate --against-baseline`) and is empty.
- **Rate limiting is per-process.** Correct for one instance; behind N replicas
  each enforces its own share, making the effective limit N times the
  configured one. No shared limiter is implemented and no setting enables one.
- **The console has no automated tests.** It is lint-, type- and build-checked
  in CI and was verified by hand against a live API, but there is no Playwright
  suite. The backend carries the test weight.
- **No SSO, no MFA.** Local accounts and API keys.
- **Not penetration tested.** The security tests assert the controls the design
  intends; that is not an adversarial review.
