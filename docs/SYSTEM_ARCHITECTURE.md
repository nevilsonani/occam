# System architecture

## The shape

```
                         ┌──────────────────────────────┐
  log shippers  ────────▶│  POST /telemetry/logs        │
  metric agents ────────▶│  POST /telemetry/metrics     │──┐
  CI/CD         ────────▶│  POST /telemetry/deploys     │  │
                         └──────────────────────────────┘  │
                                                           ▼
                                              ┌─────────────────────────┐
                                              │  ingest                 │
                                              │  · mine templates       │
                                              │  · discover services    │
                                              └───────────┬─────────────┘
                                                          ▼
  on-call ───▶ POST /incidents ──▶  ┌──────────────────────────────────┐
                                    │   INVESTIGATION LOOP             │
                                    │                                  │
                                    │  TRIAGE ──▶ HYPOTHESIZE          │
                                    │                 │                │
                                    │     ┌───────────▼──────────┐     │
                                    │     │ GATHER ──▶ FALSIFY   │◀─┐  │
                                    │     └───────────┬──────────┘  │  │
                                    │                 └─────────────┘  │
                                    │                 ▼                │
                                    │           SCORE ──▶ REPORT       │
                                    └───────────────┬──────────────────┘
                                                    ▼
                                      cited report + ranked causes
                                                    │
                                      POST /investigations/{id}/verify
                                      re-executes every citation
```

---

## Layers

```
api/              HTTP, auth, middleware, the composition root
application/      use cases, ports, the agent loop, the tools
domain/           pure logic — no IO, no framework, no database
infrastructure/   SQLAlchemy, reasoning engines, telemetry stores
eval/             generators, metrics, the evaluation runner
```

The dependency rule points inward and is enforced by what each layer imports.
`domain/` imports nothing outside itself, which is why the template miner, the
signal detectors, the confidence arithmetic and the budget guard are all
testable in 0.4 seconds with no fixtures.

`application/ports/` declares four interfaces — `ReasoningEngine`,
`TelemetryStore`, `Tool`, and the repositories. `infrastructure/` implements
them. `api/app.py` is the only module that knows which implementation backs
which port.

---

## The write path

```
POST /telemetry/logs
  → validate (Pydantic, extra="forbid", ≤5000 lines)
  → per service: seed a TemplateMiner from that service's stored templates
  → mine each line into a template
  → write log_events rows + updated log_templates rows
  → register any service not seen before
```

**Seeding the miner is load-bearing.** It is constructed per batch; without
seeding it from what the service already knows, every batch mints fresh ids for
patterns that already exist, every template looks novel, and the strongest
signal in the system becomes pure noise.

**Mining happens on the way in.** An incident window holds up to a million
lines; mining them at query time would put that cost on the path an on-call
engineer is waiting on.

Templates are lossy — the variable parts are dropped — so the raw lines are
retained too. It is a two-tier store rather than a lossy one, at the price of
storing both.

---

## The read path: signals

Four pure functions turn telemetry into scored leads, in roughly descending
order of how often they identify the actual cause.

| Signal | Computed from | Why it matters |
|---|---|---|
| **Template novelty** | Templates in the incident window, absent from the baseline | A newly-appearing error signature is the single highest-value lead. Invisible if you sample raw lines. |
| **Rate shift** | Per-minute rate vs. the same template's baseline rate | Rates, not counts: the baseline window is 6× longer, so raw counts make everything look like a collapse. |
| **Metric anomaly** | Incident *peak* vs. baseline distribution | The peak, not the mean — a 90-second spike inside a 30-minute window causes outages and a mean hides it. |
| **Deploy proximity** | Time from release to symptom onset, decaying | The signal most prone to coincidence, so scored lower at equivalent strength. |

Two guards do more work than the arithmetic:

- **Below 8 baseline samples, no metric signal is emitted.** A z-score from
  n=3 is a number, not evidence.
- **A flat baseline is handled explicitly.** Zero variance makes a z-score
  infinite, so any movement would read as maximally anomalous.

Similarly, error-rate shift enforces a minimum request count. Over five
requests one failure is a 20% error rate and means nothing; without the floor,
low-traffic services dominate every ranking during exactly the quiet periods
when incidents are hardest to read.

---

## The investigation loop

An explicit state machine over a persisted aggregate
([ADR-001](ARCHITECTURE_DECISIONS.md)), not a framework graph.

### TRIAGE

Always `service_health` first, unconditionally. An engine free to choose its
opening move could theorise about a service that turns out to be fine.

The scope is **the named services plus their transitive dependencies**. Whoever
opened the incident named where they *noticed* the pain, which is routinely not
where it started — a database falls over and the ticket says "checkout is
broken". Checking only the named services means the originating service is
never measured, never produces a signal, and cannot be hypothesised about at
all. (This was a real bug; see [EVALUATION.md](EVALUATION.md).)

### HYPOTHESIZE

The engine proposes candidate causes from the signal set. Each carries a cause
class, a service, a prior, and a **falsification probe** — what to check in
order to disprove it.

Cause classes are a closed set, because the evaluation measures whether the
right class was chosen and an open-ended free-text cause cannot be scored.

### GATHER / FALSIFY

Alternating. The engine picks the next tool call; the result is assessed
against every open hypothesis and becomes evidence with a polarity and a
weight.

When nothing useful is left to gather, the loop tries to **kill the leader**.
This is the phase that separates a confident wrong answer from a correct one.
Probes are timing and absence questions — "did the errors start before the
deploy landed?" — because those discriminate, while "is there a deploy?" merely
confirms.

An early exit requires the leader to have **evidence**, to have **survived
falsification**, and to be decisively ahead. Dropping the middle condition made
the FALSIFY phase decorative and let a coincidental deploy win.

### SCORE

Each hypothesis settles into supported / refuted / inconclusive against its
accumulated confidence. The band between the thresholds is deliberately wide:
forcing a binary verdict means reporting causes on evidence that does not
decide the question.

### REPORT

Findings are constructed *from* evidence records, so an uncited claim cannot be
built. `uncited_findings()` is then asserted empty as a check on the invariant
rather than a belief in it.

---

## Confidence arithmetic

Belief accumulates in log-odds:

```
log_odds = ln(prior / (1 - prior))
  for each piece of evidence:
      contribution = weight × SCALE × DECAY^(occurrences of this kind)
      supports → log_odds += contribution
      refutes  → log_odds -= contribution × 1.6
confidence = sigmoid(log_odds)
```

Three properties fall out:

**Order-independence.** Addition commutes, so the order evidence arrives in —
an artefact of tool scheduling — cannot change the answer.

**Refutation outweighs confirmation**, by 1.6×. You can confirm a wrong
hypothesis by coincidence; a clean disproof is far harder to produce by
accident.

**Correlated evidence decays.** Three novel templates in one service are close
to one observation. Treating them as three independent confirmations is how a
single anomaly becomes false certainty.

---

## Tools

Nine deterministic query operators. Read-only, no code execution, no dynamic
construction — a model that invents a tool name gets an error, not execution.

| Tool | Cost | Answers |
|---|---|---|
| `service_health` | cheap | Which services are actually degraded |
| `deploy_history` | cheap | What shipped, and — as informatively — what did not |
| `log_template_stats` | moderate | Which error patterns are new or spiking |
| `search_logs` | expensive | The raw lines behind a pattern |
| `metric_anomalies` | moderate | Which metrics left their baseline |
| `metric_query` | cheap | One named series |
| `compare_windows` | moderate | Did the symptom start at this pivot? |
| `dependency_graph` | cheap | Upstream/downstream neighbours and their health |
| `trace_sample` | moderate | Where in a request the time or error went |

Results are **structured objects**, never strings spliced into a prompt. That
is the ADR-007 control: an attacker who can influence a log line controls data
the agent sees, never instructions it follows.

`compare_windows` is the falsification workhorse, and it derives `error_rate`
from logs rather than requiring a stored metric — without that, the single most
important probe silently compared an absent series against another absent
series and refuted nothing.

---

## Reasoning engines

One port, three implementations, chained with fallback
([ADR-005](ARCHITECTURE_DECISIONS.md)).

```
configured engine → … → deterministic   (always last; cannot fail for lack of network)
```

A model engine adds, around the transport:

- **Structured output or nothing** — replies are parsed into the same Pydantic
  models the deterministic engine returns.
- **One repair attempt** — a malformed reply is sent back with the error
  attached, then the request falls through.
- **A circuit breaker** on consecutive failures, so a dead provider stops
  costing a timeout per call.
- **Token accounting** against the investigation's budget, including for local
  models — a local model is cheap, not free.

The engine that actually served each request is recorded on the investigation.

---

## Persistence

20 tables. Every tenant-owned table carries `tenant_id` as the leading column
of its index, because every query is tenant-leading — the isolation boundary
and the access pattern are the same thing, so they cannot disagree.

Two tables have unusual shapes:

**`log_events`** is the high-volume table. It carries exactly two indexes, for
the two queries that exist. Every additional index is a write cost paid on
every ingested line.

**`investigation_steps`** is append-only. Replaying an investigation is an
ordered read rather than an event-sourcing exercise, which is what makes
trajectory assertions ordinary database queries.

See [DATABASE_DESIGN.md](DATABASE_DESIGN.md).

---

## Failure handling

| Failure | Response |
|---|---|
| Model timeout / unreachable | Fall through the chain; terminate in deterministic |
| Malformed model output | Schema validation → one repair → fall through |
| Hallucinated tool name | Refused at planning, before it consumes a step |
| Hallucinated hypothesis id | Assessment dropped; a model cannot invent its own evidence target |
| Agent loop | Repeat-call detection; two consecutive repeats end the run |
| Runaway cost | Three budgets in one guard, with headroom reserved for the mandatory closing phases |
| Empty retrieval | `NO_SIGNAL` verdict — a conclusion, not a failure |
| Ambiguous evidence | `INCONCLUSIVE` — a first-class outcome, scored by the harness |
| Context overflow | Template compression (~494:1) plus bounded result sets |
| Prompt injection | Tool results are structured data; findings must bind to recorded calls |
| Cross-tenant read | Tenant-leading queries; 404 not 403 |
| Tool exception | Recorded on the trajectory, investigation continues |
| Oversized request | Capped twice — declared length and streamed count |
| Database unreachable | `/ready` degrades; `/health` stays up so the container is not killed |

The pattern throughout: **every failure has a named outcome that reaches the
response**, rather than a silent degradation. `stopped_because` is part of the
investigation payload precisely so that a run which ended on budget cannot read
like a conclusion.
