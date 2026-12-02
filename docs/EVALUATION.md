# Evaluation

Most AI systems are evaluated by whether they return HTTP 200. This one is
evaluated against incidents whose cause is **known by construction**, which
makes accuracy, evidence quality and hallucination rate measurements rather
than claims.

Everything here is reproducible:

```bash
cd backend
occam evaluate                       # the table below
occam evaluate --json --out eval.json
occam evaluate --against-baseline    # compare an engine to the deterministic one
```

---

## Why ground truth is constructible here

The hard part of evaluating an RCA system is that nobody knows the right
answer. Production postmortems are sparse, inconsistent and arrive weeks late.

So the harness builds the incident. A generator produces a realistic service
topology, generates plausible baseline telemetry, then **injects a fault of a
known class into a known service**. Because the generator chose the cause, the
scorer can grade the answer.

The difficulty is entirely in making the synthetic data non-trivial.

### What the generator does to avoid flattering the system

**Decoys.** A generator that injects one anomaly into otherwise silent
telemetry measures nothing — any system that finds *the* anomaly scores 100%.
Every case plants:

- **Unrelated deploys** on other services, inside the lookback window. In any
  organisation of size something is always deploying, and a system that blames
  whichever release is nearest will cite one of these.
- **A permanently noisy service** emitting warnings at a raised rate in *both*
  windows. It looks unhealthy on a naive error-count ranking, but is correctly
  not novel and shows no rate shift. Distinguishing "always noisy" from "newly
  broken" is a large part of real triage.

The ground truth records which services and deploys are causal and which are
noise, which is what makes evidence **precision** computable rather than only
recall.

**Realistic baselines.** The baseline window carries the same log patterns at
similar rates. A quiet baseline would make every template novel and inflate the
novelty signal enormously.

**Onset offset from the window edge.** Errors start 25% into the incident
window, not at its boundary. An onset coinciding exactly with the edge would
make the `compare_windows` falsification probe trivially right.

**Quiet cases.** Three windows per suite contain nothing wrong at all. Without
them, accuracy rewards a system that always answers — and in production most
windows an operator checks turn out to be fine.

**Reproducibility.** Everything derives from a seed. The same seed produces
byte-identical telemetry, so a changed score is a regression rather than noise.
That rules out randomness anywhere in the scoring path, and is why the embedder
is deterministic too ([ADR-006](ARCHITECTURE_DECISIONS.md)).

### What it does not do

The generator writes the fault patterns, so the system is being graded on
failure modes someone anticipated. It cannot measure performance on a novel
failure nobody encoded. That is the honest limit of synthetic evaluation, and
it is why `POST /incidents/{id}/confirm` exists: it records what a human decided
the cause actually was, which is the only real-world ground truth a deployment
ever collects.

---

## The metrics

| Metric | What it measures | Why it is separate |
|---|---|---|
| **Root cause exact** | Right cause class *and* right service | The headline. Both halves have to be right to be useful. |
| **Cause class correct** | Right class, any service | Distinguishes "wrong kind of failure" from "right kind, wrong place". |
| **Root service correct** | Right service, any class | Naming *where* is the first thing on-call needs, and the easier half. |
| **Top-3** | Correct answer anywhere in the ranked list | What a human actually consumes. |
| **Abstention accuracy** | Correctly declining on quiet windows | Guards against a system that always answers. |
| **Evidence precision** | Cited evidence that is causal, not decoy | Recall alone rewards citing everything. |
| **Evidence recall** | Did it gather evidence about the causal service at all | |
| **Tool recall** | Necessary tools called | Graded against the *necessary set*, not one prescribed sequence — several orders are reasonable. |
| **Tool precision** | Restraint | Calling every tool scores perfect recall and is not a good investigation. |
| **Hallucination rate** | Findings whose citation does not reproduce | Mechanical, not a judgement. See below. |
| **Budget exhaustion** | Runs that ended on budget rather than evidence | A high value invalidates every accuracy figure above it. |

### Hallucination rate is computed by re-execution

This is the metric worth dwelling on, because it is usually a human judgement
or a model grading a model.

Every finding cites evidence. Every piece of evidence records the tool name,
the exact arguments, and a SHA-256 digest of the result. After an investigation
finishes, the harness **runs every cited call again** and re-digests the
result. A claim whose citation no longer reproduces is unfounded.

Running the tools a second time rather than comparing against a cached result
is the whole point — a cache would reproduce a fabricated digest just as
faithfully as a real one.

The same check is exposed at runtime:

```bash
curl -X POST $API/api/v1/investigations/{id}/verify -H "Authorization: Bearer $TOKEN"
```

```json
{ "evidence_checked": 7, "reproduced": 7, "all_citations_hold": true, "results": [...] }
```

A divergence is not necessarily fabrication — telemetry retention may have
rolled past the window — but it does mean the claim is no longer evidenced, and
that is the thing a reader needs to know.

---

## Current results

Deterministic engine. 21 cases: 6 cause classes × 3 seeds, plus 3 quiet
windows. Generated 2026-12-02.

```
  Root cause, exact (class + service)      66.7%
  Cause class correct                      66.7%
  Root service correct                     94.4%
  Correct answer in top 3                  77.8%
  Correctly declined on quiet windows     100.0%
  Evidence precision (decoys penalised)    86.0%
  Evidence recall                         100.0%
  Tool recall (necessary tools called)     95.2%
  Tool precision (restraint)               44.0%
  Hallucination rate (lower is better)      0.0%
  Mean steps per investigation              9.00
  Mean seconds per investigation            0.02
  Ended on budget, not evidence             0.0%
```

### Reading these honestly

**94.4% service, 66.7% class.** The system is markedly better at *where* than
at *what*. That gap is real and is concentrated in one confusion, below.

**0% hallucination is a structural property, not a score.** Findings are
constructed *from* evidence records, so there is no code path by which an
uncited claim can be built. `uncited_findings()` is asserted empty rather than
assumed, because a silent enforcement nobody checks is one that can quietly
stop working.

**100% abstention, n=3.** Correct, but three quiet cases is a small sample. It
says the system does not manufacture causes from ordinary variation; it does
not say much more than that.

**Tool precision 44%** is the weakest number and is a deliberate trade. The
planner works through a fixed triage order rather than reasoning about which
single call would be most informative, so it calls 7–9 tools where 3–4 would
often do. Every tool is cheap and local; on a deployment where a query costs
real money this would need to change.

---

## Every case that did not land exactly

| Case | What it said | Why |
|---|---|---|
| `cascading_failure` × 3 seeds | `dependency_failure` @ the correct root service | A cascade *is* a dependency failure that propagated. The root service is right; the class is arguably a near-miss rather than an error. The generator requires ≥3 affected services in dependency order; the engine's cascade rule needs a single unambiguous origin and loses to the narrower hypothesis when evidence is identical. |
| `config_change-11` | `bad_deploy` @ the correct service | A flag flip and a code release look identical in telemetry. The engine distinguishes them from the change summary and the error vocabulary; on this seed the generated summary did not contain configuration wording. Two of three seeds are correct. |
| `traffic_spike-11` | A different class @ the correct service | Load-induced failure and saturation are separated only by whether the saturation metric moves *before* the errors. The ordering check is implemented but is not decisive at this seed's noise level. |
| `dependency_failure-23` | Correct service, lower-ranked class | The upstream's own telemetry was thin enough that the evidence was mostly circumstantial. |

Four of the six are the same underlying problem: **neighbouring cause classes
that share evidence**. Separating them needs finer temporal reasoning —
precisely the kind of thing a language model might do better, which is why
[ADR-005](ARCHITECTURE_DECISIONS.md) keeps the engine pluggable and the baseline
measurable.

---

## Bugs this harness found

The evaluation was not a report card added at the end. It found defects that
every unit test passed straight over:

| Found by | Bug |
|---|---|
| `resource_saturation` scoring "explained" with 0 evidence | `_is_decided` short-circuited the loop whenever a *prior* was high enough, so the system reported causes it had gathered no observations for. A prior is a guess. |
| `dependency_failure` blaming the symptom service | The orchestrator never passed the dependency graph into the reasoning context, so `upstream_of()` always returned empty and **every dependency-aware rule was unreachable**. Nothing failed loudly; the engine simply never proposed a dependency cause. |
| The same case, after that fix | The falsification probe passed `pivot` where the tool expects `pivot_iso`, asked for an `error_rate` metric that is not stored, and had no assessor branch at all — so FALSIFY ran on every investigation and could never refute anything. |
| `cascading_failure` never finding its origin | Triage only measured the services named in the ticket. The originating service was never measured, never produced a signal, and therefore could not be hypothesised about. Triage now widens to the dependency closure. |
| A decoy deploy winning | The loop could converge *before* the falsification phase ran, making the phase decorative. The leading hypothesis must now survive a probe before an early exit is allowed. |
| `dependency_failure` with an impossible fixture | The generator had the caller logging "upstream X returned 503" while X logged thousands of clean requests. The engine correctly refuted the right answer; the fixture was wrong, so the generator changed rather than the engine's scepticism. |
| `test_a_tight_budget_stops_the_run` | A run capped at 3 steps finished at 5 — the mandatory scoring and reporting phases pushed straight through the ceiling. The budget now reserves headroom for them. |

The last one is the clearest argument for the whole approach. "Max 20 steps"
was in the configuration, the documentation and the ADR, and was not true.

---

## Running against a model

```bash
export OCCAM_REASONING_PROVIDER=local        # or anthropic / openai
export OCCAM_OLLAMA_MODEL=llama3.1:8b
occam evaluate --against-baseline
```

The report then carries a comparison column against the deterministic engine.
Both engines see **exactly the same `ReasoningContext`** — a fixed, typed
structure that no engine can reach past — so the comparison measures reasoning
rather than access.

Sampling is pinned to temperature 0 for both local and hosted transports: a
reasoning step that returns a different answer each run makes the evaluation
unrepeatable and a regression indistinguishable from noise.

**No hosted model has been benchmarked here.** The engine, the transports, the
schema validation, the repair path and the comparison are all built and tested;
running them needs a key this project deliberately does not require. The column
exists and is empty, and saying so is better than a number nobody produced.

---

## Continuous integration

The `quality` job fails the build on a regression:

```bash
occam evaluate --min-accuracy 0.55 --out eval.json
```

Two gates. Exact accuracy below the floor fails. A **non-zero hallucination
rate fails unconditionally** — a citation that does not reproduce is not a
quality regression, it is a correctness bug.

Thresholds in `tests/evaluation/` are set below current performance on purpose.
A test pinned to today's exact number turns every improvement into a failing
build; a floor catches regressions and leaves room to get better.
