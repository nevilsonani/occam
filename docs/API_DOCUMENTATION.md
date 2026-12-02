# API documentation

Base URL `/api/v1`. Interactive docs at `/docs`; the OpenAPI document is at
`/openapi.json` or `occam openapi --out openapi.json`.

20 paths, 21 operations.

---

## Authentication

Two credentials, both resolving to the same `Principal`, so every downstream
check — scope, tenant, role rank — applies identically regardless of how the
caller arrived.

**Bearer token**, for people:
```http
Authorization: Bearer eyJhbGciOiJIUzI1NiIs…
```
From `POST /auth/login`. 30-minute access tokens; rotate with `/auth/refresh`.
The token *type* is inside the signed payload, so a refresh token is rejected
where an access token belongs — otherwise a stolen refresh, which lives for
weeks, becomes a long-lived session.

**API key**, for services:
```http
X-API-Key: ock_a1b2c3d4_<secret>
```
From `POST /auth/api-keys`. Returned exactly once; only a hash is stored.

### Roles and scopes

| Role | Can |
|---|---|
| `viewer` | Read incidents, investigations, telemetry, evaluation |
| `responder` | …plus open incidents, run investigations, propose remediations |
| `sre` | …plus **approve** remediations, ingest telemetry, edit topology, read audit |
| `admin` | Everything, including users and API keys |

The separation that matters is `remediations:propose` versus
`remediations:approve`. An on-call responder under pressure should not be able
to act on a diagnosis nobody else has looked at.

**Grants narrow, never widen.** A credential's effective scopes are
`role_scopes ∩ granted_scopes`. If this were a union, minting an API key would
be a privilege-escalation primitive. A key also cannot be given a role above
its minter's.

---

## Conventions

### Errors

One envelope, always:

```json
{
  "error": {
    "code": "permission_denied",
    "message": "missing required permission",
    "details": { "required": ["telemetry:ingest"], "role": "viewer" },
    "correlation_id": "corr_01M8R…"
  }
}
```

`code` is stable and safe to branch on. `correlation_id` is also returned in
`X-Correlation-ID` and appears on every related log line.

| Status | Codes |
|---|---|
| 401 | `unauthenticated` |
| 402 | `budget_exceeded` |
| 403 | `permission_denied`, `tenant_isolation_violation`, `approval_required` |
| 404 | `not_found` |
| 409 | `conflict`, `duplicate`, `optimistic_concurrency`, `illegal_state_transition` |
| 413 | `payload_too_large` |
| 422 | `validation_error`, `insufficient_evidence` |
| 429 | `rate_limited` (carries `Retry-After`) |
| 502/503/504 | `engine_unavailable`, `malformed_output`, `circuit_open`, `engine_timeout` |

A cross-tenant read returns **404, not 403** — a different error for "exists
but is not yours" confirms which ids are real.

Validation errors report `type`, `field` and `message` only. The raw input is
never echoed back: it may be megabytes, it may be bytes that do not serialise,
and it may contain the secret the client mistyped into the wrong field.

### Request bodies

`extra="forbid"` on every input model. A client typo is a 422, not a silently
ignored field — a dropped value the caller believes was applied is worse than
an error, especially when it is a time window.

Bodies are capped twice: a declared `Content-Length` over the limit is refused
up front, and the stream is counted while reading so a chunked body that lies
about its length is still cut off.

### Rate limits

| Bucket | Default | Keyed by |
|---|---|---|
| General | 600/min, burst 120 | A SHA-256 digest of the credential, never the raw token |
| Auth | 12/min | Client IP |

The auth bucket is far tighter because that is where password guessing happens
and a human logs in a handful of times a day. Counters are in-process, so
these are per-replica numbers — no shared limiter is implemented.

---

## Endpoints

### System

| | |
|---|---|
| `GET /health` | Liveness. Touches no dependency, so a slow database makes the container wait rather than get killed. |
| `GET /ready` | Readiness. Database, **which reasoning engines actually answer**, and configuration problems. |

`engines_available` reports what is reachable, not what is configured — a
deployment that silently fell back to the deterministic engine says so.

### Auth — `/api/v1/auth`

| | |
|---|---|
| `POST /register` | Create a workspace and its first admin. Returns tokens. |
| `POST /login` | Exchange credentials for tokens. |
| `POST /refresh` | Rotate an access token. |
| `GET /me` | Identity and **effective** scopes. |
| `POST /api-keys` | Mint a key. Secret returned once. |

Wrong password, unknown user and deactivated account all return the same 401
with the same message, and `verify_password` burns a hash even when there is no
user so the timing does not distinguish them either.

### Telemetry — `/api/v1/telemetry`

| | |
|---|---|
| `POST /logs` | Ingest log lines. Mined into templates on the way in. ≤5000 per batch. |
| `POST /metrics` | Ingest metric samples. |
| `POST /deploys` | Record a release. `change_summary` distinguishes a config flip from a code change. |
| `PUT /topology` | Replace the dependency graph. **caller → [callees]**; failure propagates callee → caller. |
| `GET /search` | Search raw log lines within a window. |

Topology is replaced rather than merged: a graph assembled from partial updates
drifts from reality, and a stale edge sends an investigation to a service that
no longer participates.

### Incidents — `/api/v1/incidents`

| | |
|---|---|
| `POST ""` | **The front door.** Open an incident and get the investigation back in the same response. |
| `GET ""` | List. Paginated, filterable by status. |
| `GET /{id}` | Incident plus its most recent investigation. |
| `POST /{id}/investigate` | Re-investigate. Each run is a separate record. |
| `POST /{id}/confirm` | Record what a human decided the cause actually was. |

Runs are never overwritten. Comparing what the system concluded before and
after an engine change is the point of keeping them.

`confirm` is the only real-world ground truth a deployment collects. Everything
in [EVALUATION.md](EVALUATION.md) is synthetic; this is what makes production
accuracy measurable rather than assumed.

### Investigations — `/api/v1/investigations`

| | |
|---|---|
| `GET ""` · `GET /{id}` | Read investigations with full trajectory and evidence. |
| `POST /{id}/verify` | **Re-execute every citation** and report whether it still holds. |

### Evaluation — `/api/v1/evaluation`

| | |
|---|---|
| `POST /run` | Run the synthetic suite and report measured quality. Touches neither tenant data nor the database. |

---

## Worked example

```bash
API=http://localhost:8000

TOKEN=$(curl -s -X POST $API/api/v1/auth/register -H 'Content-Type: application/json' \
  -d '{"workspace_name":"Acme","email":"sre@acme.example","password":"a-long-enough-passphrase"}' \
  | jq -r .access_token)
```

**1 — Describe the topology.** Direction matters.

```bash
curl -s -X PUT $API/api/v1/telemetry/topology \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"dependencies":{"checkout-svc":["ledger-db","pricing-svc"],"ledger-db":[],"pricing-svc":[]}}'
```

**2 — Ship telemetry.** Logs, metrics and deploys.

```bash
curl -s -X POST $API/api/v1/telemetry/deploys \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"service":"checkout-svc","version":"v4.1.0",
       "deployed_at":"2026-05-14T14:03:00Z",
       "change_summary":"rewrite the order serializer"}'
```

**3 — Open an incident.** The investigation runs inline.

```bash
curl -s -X POST $API/api/v1/incidents \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"title":"checkout failing","symptom":"customers see 500s at checkout",
       "window_start":"2026-05-14T14:00:00Z","window_end":"2026-05-14T14:30:00Z",
       "affected_services":["checkout-svc"]}' \
  | jq '{verdict: .investigation.verdict,
         stopped: .investigation.stopped_because,
         tools: [.investigation.trajectory[].tool_name],
         leader: .investigation.hypotheses[0] | {cause_class, service, confidence}}'
```

```json
{
  "verdict": "explained",
  "stopped": "the leading hypothesis survived falsification and is decisively ahead",
  "tools": ["service_health","deploy_history","log_template_stats",
            "metric_anomalies","dependency_graph","search_logs","compare_windows"],
  "leader": { "cause_class": "bad_deploy", "service": "checkout-svc", "confidence": 0.99 }
}
```

**4 — Check the work.** Every citation, re-executed.

```bash
curl -s -X POST $API/api/v1/investigations/inv_01M8R…/verify \
  -H "Authorization: Bearer $TOKEN" | jq '{evidence_checked, reproduced, all_citations_hold}'
```

```json
{ "evidence_checked": 7, "reproduced": 7, "all_citations_hold": true }
```

**5 — Record the real cause** once a human knows it.

```bash
curl -s -X POST $API/api/v1/incidents/inc_01M8R…/confirm \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"cause_class":"bad_deploy","service":"checkout-svc"}'
```

---

## What a refusal looks like

A viewer trying to ingest:

```json
{ "error": { "code": "permission_denied", "message": "missing required permission",
             "details": { "required": ["telemetry:ingest"], "role": "viewer" } } }
```

An inverted window:

```json
{ "error": { "code": "validation_error",
             "details": { "errors": [
               { "type": "value_error", "field": "body",
                 "message": "Value error, window_end must be after window_start" }]}}}
```

An investigation that could not decide — note that this is a **200**, not an
error. Declining is a result:

```json
{ "verdict": "inconclusive",
  "stopped_because": "the engine had no further useful queries and the leading hypothesis has already been tested",
  "narrative": "No anomaly was found in the telemetry for this window…" }
```
