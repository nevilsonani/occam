# Database design

20 tables across five groups. PostgreSQL in production, SQLite for development
and CI, and CI runs the whole suite against both because they differ exactly
where this schema is most delicate.

---

## The organising principle

**Every tenant-owned table carries `tenant_id` as the leading column of its
primary index**, because every query in this system is tenant-leading. The
isolation boundary and the access pattern are the same thing, so making them
the same index means they cannot drift apart — there is no query shape that is
fast but unscoped.

---

## Identity

| Table | Notes |
|---|---|
| `tenants` | Workspace. Carries optional per-tenant budget overrides; `NULL` means "use the deployment default", never "unlimited" — a null that meant unlimited would turn a forgotten column into unbounded spend. |
| `users` | Email is unique **per tenant**, not globally. The same person may belong to two workspaces, and a global constraint would leak the existence of an account in another tenant. `token_version` is bumped on password change, invalidating every token already issued. |
| `api_keys` | `prefix` is indexed for lookup; `key_hash` holds a SHA-256 of the whole key. A database read yields nothing usable. `scopes` is intersected with the role at authentication time. |

---

## Topology

| Table | Notes |
|---|---|
| `services` | Discovered at ingest as well as declared. A service emitting logs exists whether or not anyone configured it, and an investigation that could not see it would be blind for no reason. |
| `service_dependencies` | A directed edge, `caller → callee`. Indexed in **both** directions because the two questions — "what does this call" and "what calls this" — are asked equally often, and the second is how a cascade is traced back to its origin. |
| `deploys` | Indexed on `(tenant, service, deployed_at)` and `(tenant, deployed_at)`. `change_summary` is load-bearing: it is how a configuration flip is told apart from a code release, which look identical in the telemetry. |

Direction is the thing that is easy to invert. Failure propagates from callee
to caller, so the **callee** is the suspect when the caller is in pain.

---

## Telemetry

This is where the volume is.

### `log_events`

The high-volume table — millions of rows per tenant per day.

```sql
INDEX ix_log_tenant_service_time  (tenant_id, service, timestamp)
INDEX ix_log_tenant_template_time (tenant_id, template_key, timestamp)
```

Two indexes, for the two queries that exist, and nothing else. Every additional
index on a table this size is a write cost paid on **every ingested line**. The
temptation is to index severity; the severity filter is applied after the
window narrows the set, and the window is always narrow.

### `log_templates`

The mined patterns. `(tenant_id, service, template_key)` is unique, which is
what lets an ingest batch seed its miner from what the service already knows —
without that, every batch mints fresh ids for existing patterns and every
template looks novel.

`pattern` is written back on change, because a template widens as it absorbs
variation.

An `embedding` column exists and is unused. It is the seam for semantic
template search; leaving it declared and empty is more honest than pretending
the feature is there.

### `metric_samples`

One index, `(tenant_id, service, metric, timestamp)`, which is the only shape
any query uses. Reads are capped at 5,000 points so one query cannot pull an
unbounded series into memory.

### `trace_spans`

Indexed by time and by `trace_id`, for "what failed in this window" and "show
me this whole request".

---

## Incidents and investigations

| Table | Notes |
|---|---|
| `incidents` | The unit of work. `confirmed_cause_class` / `confirmed_service` record what a human decided — the only real-world ground truth a deployment ever collects, and what makes production accuracy measurable rather than assumed. |
| `investigations` | One per attempt. Never overwritten: comparing what the system concluded before and after an engine change is the point of keeping them. `version` supports optimistic concurrency so two workers cannot interleave trajectories. |
| `hypotheses` | `confidence` is stored **as computed at the time of the run**. Recomputing on read would give a different answer if the scoring constants ever changed, making a historical report silently disagree with itself. |
| `evidence` | `result_digest` is what makes a citation checkable: re-run the call, re-digest, compare. |
| `investigation_steps` | **Append-only.** Rows are never updated, so replaying an investigation is an ordered read rather than an event-sourcing exercise — which is what makes trajectory assertions ordinary queries. |
| `findings` | `evidence_ids` is never empty; the domain object refuses construction without one. |
| `remediations` | Proposal and human decision. Nothing executes. |

### Why confidence is denormalised

It could be derived from the evidence rows. Storing it is a deliberate
exception to "never store what you can compute", because the computation
depends on constants (`REFUTATION_MULTIPLIER`, `CORRELATION_DECAY`) that are
tuning parameters. A report read six months later must say what it said when it
was written.

---

## Operations

| Table | Notes |
|---|---|
| `audit_events` | `detail` is scrubbed **on write**, never filtered on read. Filtering at read time leaves the secret in the table where a backup, a replica or a direct query will find it. |
| `jobs` | A lease-based durable queue. Leased rather than locked: a worker claims for a bounded period and heartbeats; a worker that dies loses its lease and the work is reclaimed, which a lock held on a connection cannot do. Indexed on `(status, run_after, lease_expires_at)` — the claim query's exact shape. |
| `evaluation_runs` | Persisted metrics per run, so quality is tracked over time. Without it the harness answers "is it good today"; with it, "is it getting better", which is the question that matters. |

---

## Migrations

Alembic, with the URL resolved from `OCCAM_DATABASE_URL` in `env.py` rather
than configured in `alembic.ini`. Two places to configure one database is how a
migration gets applied to staging while the service talks to production.

```bash
cd backend
alembic upgrade head
alembic downgrade base    # round-trips; CI asserts it
```

`render_as_batch=True` is set because SQLite cannot `ALTER` most things in
place and needs the table rewritten. Harmless on PostgreSQL, essential on
SQLite.

The initial revision is verified to produce exactly the tables `create_all`
produces — a migration that has drifted from the models is worse than no
migration, because it fails in production rather than in development.

---

## A trap worth documenting

These tables are joined by **raw foreign keys without ORM relationships**, a
deliberate choice: relationships invite lazy loads on hot read paths, and
`log_events` is not a table you want to accidentally lazy-load.

The cost is that SQLAlchemy's unit of work derives insert ordering from mapper
*relationships*, not from `ForeignKey` columns. With none declared, it has no
dependency edge and will happily insert an investigation's evidence before the
investigation — every save failing on a foreign-key violation.

The repository flushes the parent before adding children. It is one line, and
it is commented in place, because the next person to write a repository here
will hit exactly the same thing.

---

## Query patterns

Every signal reduces to one of four shapes, and each hits an index head-on:

```sql
-- Template counts for a window. Aggregated in the database: grouping here
-- rather than fetching rows is the difference between transferring a handful
-- and transferring a hundred thousand, on a path that runs twice per
-- comparison.
SELECT template_key, COUNT(*), MAX(severity)
  FROM log_events
 WHERE tenant_id = ? AND service = ? AND timestamp >= ? AND timestamp < ?
 GROUP BY template_key;

-- Error counts for health.
SELECT service, COUNT(*) FROM log_events
 WHERE tenant_id = ? AND service IN (?) AND timestamp >= ? AND timestamp < ?
   AND severity >= 50
 GROUP BY service;

-- A metric series.
SELECT timestamp, value FROM metric_samples
 WHERE tenant_id = ? AND service = ? AND metric = ?
   AND timestamp >= ? AND timestamp < ?
 ORDER BY timestamp LIMIT 5000;

-- Deploy proximity.
SELECT * FROM deploys
 WHERE tenant_id = ? AND deployed_at >= ? AND deployed_at < ?
 ORDER BY deployed_at DESC;
```

An investigation makes 7–9 of these. At realistic volumes that is the dominant
cost, and the reason the indexes are shaped around them rather than around what
seemed likely in advance.
