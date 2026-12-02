# Deployment

## What you are deploying

One stateless process and one database.

```
  log shippers ───┐
  metric agents ──┼──▶  ┌──────────────┐
  CI/CD hooks ────┘     │     api      │  FastAPI. Stateless. Scale by replicas.
                        └──────┬───────┘
  on-call ──▶ console ──▶      │         Next.js, static except two dynamic routes
                        ┌──────┴───────┐
                        │  PostgreSQL  │  the only stateful dependency
                        └──────────────┘
```

No cache tier, and nothing to add one to: rate-limit counters are in-process
by design (see **Scaling**), so there is no Redis in this diagram and none in
`docker-compose.yml`.

`NEXT_PUBLIC_API_BASE_URL` is **inlined into the client bundle at build time**,
so it must be the URL the *browser* can reach — not an internal container
hostname — and changing it requires a rebuild, not a restart. It must also
appear in `OCCAM_CORS_ORIGINS` exactly: origins match scheme and host, so
`https://occam.example.com` does not cover `https://www.occam.example.com`, and
`localhost` does not cover `127.0.0.1`.

No message broker, no vector database, no separate worker tier. Investigations
run inline and are bounded by three budgets, so a request cannot hang
indefinitely. A deployment with enough incident volume to need queued
investigations would add a worker against the existing `jobs` table; that is
the seam, and it is not needed yet.

---

## Quick start

```bash
# Local, SQLite, nothing else required
cd backend
pip install -e .
occam init-db
occam demo          # seeds a real incident and investigates it
occam serve         # http://localhost:8000/docs
```

```bash
# Full stack
docker compose up --build
docker compose run --rm api occam demo
```

Compose brings up PostgreSQL, a one-shot migration service and the API.
Migrations run as their own service that must exit successfully before the API
starts — applying DDL from application startup means N replicas racing to run
the same migration.

---

## Configuration

Everything is `OCCAM_`-prefixed. [.env.example](../.env.example) documents every
value. Nothing is required: the defaults run the whole system on SQLite with the
deterministic engine and no API key.

### Must be set in production

```bash
OCCAM_ENVIRONMENT=production
OCCAM_SECRET_KEY=<32+ random characters>
OCCAM_DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/occam
OCCAM_CORS_ORIGINS=https://occam.example.com
OCCAM_TRUSTED_HOSTS=occam.example.com
```

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

`occam check-config` **exits non-zero** if any of this is wrong. Run it in your
deploy pipeline — CI already asserts that a placeholder secret fails.

```
$ occam check-config
occam 1.0.0
  environment      : production
  database         : postgresql+asyncpg://occam:***@db.internal:5432/occam
  reasoning        : deterministic
  fallback chain   : deterministic
  step budget      : 20
  token budget     : 60,000
  wall-clock budget: 120.0s
  rate limits      : in-process (per replica)
configuration OK
```

### Managed PostgreSQL

Paste the provider's connection string unchanged. `postgres://` and
`postgresql://` are both rewritten to the async driver, and libpq-only query
parameters (`sslmode`, `channel_binding`) are stripped — TLS is applied through
connect args instead. Neon, Supabase and RDS URLs work as given.

For a connection pooler in transaction mode (which is what Neon's pooled
endpoint is), the engine sets `statement_cache_size=0`. Without it, asyncpg's
prepared statements collide across pooled connections.

### Choosing a reasoning engine

| | Needs | When |
|---|---|---|
| `deterministic` | nothing | **Default.** Also the evaluation baseline. |
| `local` | Ollama running, model pulled | Free, private, slower |
| `anthropic` / `openai` | an API key | Best quality, costs money |

The chain always terminates in `deterministic`, so a model timing out degrades
rather than fails. `/ready` reports which engines **actually answer**, not
which are configured — a deployment that silently fell back says so.

Naming a hosted provider without its key fails `check-config` rather than
quietly serving deterministic results under a model's name.

### Tuning that matters

| Setting | Effect of raising it |
|---|---|
| `MAX_INVESTIGATION_STEPS` | More thorough, slower, more expensive. Two steps are reserved for the mandatory closing phases. |
| `MIN_CONFIDENCE_TO_REPORT` | Fewer causes named, more `inconclusive`. Trades recall for precision. |
| `BASELINE_WINDOW_MULTIPLIER` | More history to compare against; novelty gets stricter and more reliable. |
| `LOG_TEMPLATE_SIMILARITY` | Higher splits templates more. Both extremes break novelty detection — see ADR-003. |

---

## Migrations

```bash
cd backend
alembic upgrade head
```

Run as a separate step before new code serves traffic, never from application
startup. `alembic downgrade -1` works and is exercised, because a migration you
cannot roll back is one you discover during an incident.

---

## Scaling

| Component | How | Notes |
|---|---|---|
| **API** | Replicas behind a load balancer | Stateless. Gate traffic on `/ready`, not `/health`. |
| **Database** | Vertical, then read replicas | Every query is tenant-leading and indexed. |
| **Ingest** | Batch up to 5,000 lines per request | Template mining is O(1) per line in the template count. |
| **Rate limits** | Not solved — see below | In-process counters mean each replica enforces its own share. |

**Rate limiting does not survive horizontal scaling, and no setting changes
that.** The counters are a dict in each process, so running N replicas makes
the effective limit N times the configured one. There is no shared limiter to
switch on. Until one exists, either run a single API replica or enforce the
real ceiling at the load balancer. Adding one means replacing the dict in
`RateLimitMiddleware` with a store every replica can reach; nothing else in
the request path changes.

The first thing to watch as volume grows is `log_events`. It is the only table
that grows without bound, and it needs a retention policy — which this project
does not implement. Partitioning by month and dropping old partitions is the
usual answer on PostgreSQL.

### Probes

```yaml
livenessProbe:
  httpGet: { path: /health, port: 8000 }
  periodSeconds: 30
readinessProbe:
  httpGet: { path: /ready, port: 8000 }
  periodSeconds: 10
```

`/health` deliberately touches no dependency. A liveness probe that fails
because the database is slow gets the container killed when the correct
response is to wait.

---

## Free-tier deployment

The whole platform runs on free tiers, since nothing needs a paid API:

| Component | Where | Notes |
|---|---|---|
| Database | **Neon** free tier | Paste the pooled connection string as-is |
| API | **Render** free web service | `occam serve`, with `OCCAM_HOST=0.0.0.0` |
| Console | **Vercel** | Set `NEXT_PUBLIC_API_BASE_URL` to the Render URL, and add that Vercel URL to `OCCAM_CORS_ORIGINS` |

Two caveats specific to free tiers: a sleeping instance makes the first request
slow, and the free Postgres tiers have modest row limits that `log_events` will
reach quickly at real ingest volumes. For a demonstration deployment, seed with
`occam demo` rather than shipping live telemetry.

---

## Observability

**Logs** are one JSON object per line on stdout, with redaction applied in the
formatter. Set `OCCAM_LOG_FORMAT=console` for readable local output.

```json
{"ts":"2026-12-02T06:27:25.802Z","level":"INFO","logger":"occam.access",
 "msg":"request","service":"occam-api","env":"production",
 "correlation_id":"corr_01M8R…","actor_id":"usr_01M8R…","tenant_id":"ten_01M8R…",
 "route":"POST /api/v1/incidents","status":201,"duration_ms":312.7}
```

**What to alert on:**

| Signal | Why |
|---|---|
| `budget_exhaustion_rate` rising | Investigations are being cut off mid-thought, so every verdict is suspect |
| `all_citations_hold: false` from `verify` | Either retention rolled past a window, or something is wrong with evidence recording |
| Verdict mix shifting toward `inconclusive` | Telemetry quality degraded, or a dependency the signals rely on stopped arriving |
| `engines_available` missing a configured engine | A provider is down and the deployment is silently on the baseline |
| 5xx rate | — |
| p99 on `POST /api/v1/incidents` | The investigation runs inline, so this is user-visible |

That second one is the metric this system has and most do not: a scheduled job
calling `verify` on recent investigations turns "are the conclusions still
evidenced" into a monitorable number.

---

## Pre-flight checklist

- [ ] `occam check-config` exits 0 with `ENVIRONMENT=production`
- [ ] `SECRET_KEY` is 32+ characters and not the placeholder
- [ ] `CORS_ORIGINS` lists real origins exactly; no `*`
- [ ] `TRUSTED_HOSTS` lists real hostnames; no `*`
- [ ] `DATABASE_URL` points at PostgreSQL, over TLS
- [ ] `alembic upgrade head` has run against that database
- [ ] TLS terminates in front of the API
- [ ] Database backups configured **and a restore tested**
- [ ] `/ready` gates load-balancer traffic; `/health` gates restarts
- [ ] Log shipping in place and a correlation id traceable end to end
- [ ] A retention policy exists for `log_events`
- [ ] `occam evaluate` has been run against this build and the numbers recorded
- [ ] If a model provider is configured, `/ready` confirms it actually answers

The last two are the ones specific to this system. Deploying an AI component
without recording what it scored means the first production disagreement has
nothing to compare against.
