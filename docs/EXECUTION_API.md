# Execution API v1 over HTTP

`orchidctl serve` exposes the [Execution API v1](../contracts/execution-api.v1.json) (PLATFORM_ROADMAP §3.2 A) on a
loopback address. It is a transport over the same functions `orchidctl` calls (`src/orchidctl/service.py`), so an HTTP
response and the matching `orchidctl … --json` output are the same document; the test-suite checks that.

**The API writes into intake and the supervisor reconciles.** `POST /v1/tasks` persists a `READY` task through
`StateStore`, exactly like `orchidctl submit`; `POST …/actions` goes through the state store's transition table. A
request never claims a task, starts a worker or sets a state itself.

## Running it

```
openssl rand -hex 32 > ~/.orchid-api-token && chmod 600 ~/.orchid-api-token
uv run --frozen orchidctl serve --token-file ~/.orchid-api-token            # 127.0.0.1:8765
curl -H "Authorization: Bearer $(cat ~/.orchid-api-token)" http://127.0.0.1:8765/v1/capacity
```

| Option | Meaning |
| --- | --- |
| `--host` | A loopback address (`127.0.0.0/8`, `::1`, `localhost`). Anything else exits 2 before a socket opens. |
| `--port` | Default 8765; `0` picks a free port (printed on start; one `{"kind":"server","url":…}` line with `--json`). |
| `--token-file` | The token file. Else `$ORCHID_API_TOKEN_FILE`, else `$ORCHID_API_TOKEN`. |
| `--slots` | Worker slots reported by `/v1/capacity` (default 1). |
| `--root`, `--db` | As for every `orchidctl` command. |

### Security

- **Loopback only.** Wildcard (`0.0.0.0`, `::`), private, public and non-IP host names are refused. Requests whose
  `Host` header is not a loopback name get `403 forbidden_host` (DNS-rebinding defence).
- **Bearer token on every request**, including 404s. Tokens are at least 16 characters, printable, without
  whitespace. A token file must be a regular file (no symlink), owned by you, mode `0600` (any group/other bit is
  refused). The comparison is `hmac.compare_digest` over fixed-length SHA-256 digests, so timing reveals neither the
  token nor its length. A missing, malformed or wrong credential gets the same `401` with `WWW-Authenticate: Bearer`.
- **No TLS, no scopes, one token.** Loopback plus one token is the Phase 1–2 model; per-principal scopes and TLS
  belong to the hosted phases.
- Request bodies are limited to 1 MiB and need a `Content-Length` (chunked is refused with 411). Errors never include
  tracebacks, and repository credentials are redacted from messages.

## Endpoints

| Request | Success | Document |
| --- | --- | --- |
| `POST /v1/tasks` | `201` created, `200` replay of an identical submission | `task` (+ `Location`) |
| `GET /v1/tasks/{id}` | `200` | `task` |
| `POST /v1/tasks/{id}/actions` | `200` accepted; `409` refused by the transition table | `action_result` |
| `GET /v1/events?since=<cursor>[&task_id=<id>][&limit=<n>]` | `200` | `event_page` |
| `GET /v1/capacity` | `200` | `capacity` |

Every failure is an `error` document (`{"kind":"error","code":…,"message":…,"details":[…],"status":N}`).

| Status | Codes |
| --- | --- |
| 400 | `invalid_json`, `invalid_submission`, `invalid_action`, `invalid_task_id`, `invalid_cursor`, `invalid_limit`, `invalid_query`, `invalid_request` |
| 401 / 403 | `unauthorized` / `forbidden_host` |
| 404 / 405 | `not_found` / `method_not_allowed` |
| 409 | `idempotency_conflict` (also `409` with an `action_result` body for a refused action) |
| 411 / 413 | `length_required` / `payload_too_large` |
| 422 | `invalid_repo_url`, `base_ref_missing`, `base_sha_missing`, `base_sha_not_reachable` |
| 501 | `not_implemented` |
| 502 | `fetch_failed`, `mirror_failed` |
| 500 | `internal_error`, `state_unusable` and other root failures |

### Submit and idempotency

The idempotency key is `(correlation_id, revision)`, the same rule as `orchidctl submit`: the task id is
`<correlation_id>-r<revision>`. Resubmitting an identical document returns the existing task (`200`, no new events); a
different document under the same pair is `409 idempotency_conflict`; a new `revision` is a new task. Validation order
is the CLI's: JSON Schema (all violations in `details`), then server-side checks, then the repository (mirror fetch and
base verification) before anything is written, so a failed submit leaves no task. Concurrent identical submits create
one task.

### Actions

The request is an `action_request` (`idempotency_key`, `action`, plus `gate`/`decision` for `approve`, `feedback` for
`revise`). It is validated first (`400 invalid_action`), then dispatched:

| Action | Today |
| --- | --- |
| `cancel` | Done. Goes through `StateStore.transition_task`; idempotent by state, so a retried POST applies once. A cancel the table refuses returns `409` with `accepted: false`. |
| `revise {feedback}` | `501 not_implemented`: the `REVISING` state and revise loop do not exist yet. |
| `approve {gate, decision}` | `501`: no human gates (`approval_required` events are not emitted yet). |
| `continue_review` | `501`: not exposed through the API yet (it exists as an internal supervisor operation). |
| `pause`, `resume` | `501` per task. Orchid only has a global control mode: `orchidctl pause`/`resume`. |
| `retry` | `501`: BLOCKED → REVIEW is still illegal. |

A `501` changes nothing. `action_request.idempotency_key` is accepted for every action but only `cancel` is applied,
and it needs no ledger.

### Events

`GET /v1/events?since=<cursor>` is the durable `events` table mapped onto the contract's event types (the table in
[ORCHIDCTL.md](ORCHIDCTL.md#events)), across all tasks, ordered by one global sequence. The cursor is the decimal
sequence and is opaque to clients: pass a page's `next_cursor` back as `since`. `task_id` filters to one task; `limit`
(default 500, max 1000) bounds the raw events scanned per page, and `next_cursor` advances past events that have no
contract form. Only these event types are produced today: `accepted`, `state_changed`, `gate_result` (review), `done`,
`blocked`, `failed`. `approval_required`, `question`, `artifact`, `pr_opened`, `pr_updated` and `cost` are defined by
the schema but not emitted yet.

### Capacity

`workers` reports `--slots` and the number of `RUNNING` tasks. `providers` is the live availability tracker
([PROVIDER_AVAILABILITY.md](PROVIDER_AVAILABILITY.md)) mapped to the seven contract states: `available` → `READY`,
`rate_limit` → `THROTTLED`, `usage_window` → `COOLDOWN`, `credits_exhausted` → `CREDITS_EXHAUSTED`, an `unknown` row
with a probe time → `CIRCUIT_OPEN`. The tracker keys rows by provider and account, so `key.engine` is the fixed value
`tracker`. `budget` is omitted (no spend ledger exists yet).

## Not done yet

SSE and signed webhooks for events; `GET /v1/tasks` (list); per-principal tokens and TLS; an action idempotency
ledger; and every action marked `501` above. The supervisor driver that picks up `READY` tasks is separate from this
server.

## Contract tests

`tests/orchidctl/test_server.py` validates every HTTP response against `contracts/execution-api.v1.json` (with both
`jsonschema` and the stdlib validator in `orchidctl.schema`), compares HTTP documents with `orchidctl --json` output,
and covers auth, loopback binding, token files, idempotent submit, malformed bodies and the `501` actions.
`contracts/validate_examples.py` checks the published examples.
