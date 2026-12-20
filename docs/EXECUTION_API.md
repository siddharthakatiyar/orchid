# Execution API v1 over HTTP

`orchidctl serve` exposes the [Execution API v1](../contracts/execution-api.v1.json) (PLATFORM_ROADMAP §3.2 A) on a
loopback address. It is a transport over the same functions `orchidctl` calls (`src/orchidctl/service.py`), so an HTTP
response and the matching `orchidctl … --json` output are the same document; the test-suite checks that.

**The API writes into intake and the supervisor reconciles.** `POST /v1/tasks` persists a `DRAFT` task through
`StateStore`, exactly like `orchidctl submit` (see [Accept](#accept)); `POST …/actions` records an intake row
(cancellation, revision, hold) and an event. A request never claims a task, starts a worker or sets a task state itself: `cancel` included, which the
supervisor applies or refuses.

## Running it

```
(umask 077 && openssl rand -hex 32 > ~/.orchid-api-token)   # created private; never 0644, not even briefly
uv run --frozen orchidctl serve --token-file ~/.orchid-api-token            # 127.0.0.1:8765
curl -H "Authorization: Bearer $(cat ~/.orchid-api-token)" http://127.0.0.1:8765/v1/capacity
```

| Option | Meaning |
| --- | --- |
| `--host` | A loopback address (`127.0.0.0/8`, `::1`, `localhost`). Anything else exits 2 before a socket opens. |
| `--port` | Default 8765; `0` picks a free port (printed on start; one `{"kind":"server","url":…}` line with `--json`). |
| `--token-file` | The token file. Else `$ORCHID_API_TOKEN_FILE`, else `$ORCHID_API_TOKEN`. |
| `--slots` | Worker slots reported by `/v1/capacity` (default 1). |
| `--loop`, `--loop-plan`, `--t3-config`, `--loop-interval`, `--loop-grace` | Opt-in supervisor reconcile loop (off by default): [SUPERVISOR_LOOP.md](SUPERVISOR_LOOP.md); `--t3-config` selects the T3 Code engine ([T3_ENGINE.md](T3_ENGINE.md)). |
| `--root`, `--db` | As for every `orchidctl` command. |

### Security

- **Loopback only.** Wildcard (`0.0.0.0`, `::`), private, public and non-IP host names are refused. Requests whose
  `Host` header is not a loopback name get `403 forbidden_host` (DNS-rebinding defence).
- **Bearer token on every request**, including 404s. Tokens are at least 16 characters, printable, without
  whitespace. A token file is opened **once** with `O_NOFOLLOW | O_NONBLOCK`, then the opened descriptor is checked with
  `fstat` (regular file, owned by you, mode `0600`; any group/other bit is refused) and read from that same
  descriptor, so replacing the path between check and read cannot swap the token. The server removes
  `ORCHID_API_TOKEN*` from its environment after reading it, and the git environment drops those variables too, so no
  credential helper or ssh wrapper inherits the token. The comparison is `hmac.compare_digest` over fixed-length SHA-256 digests, so timing reveals neither the
  token nor its length. A missing, malformed or wrong credential gets the same `401` with `WWW-Authenticate: Bearer`.
- **No TLS, no scopes, one token.** Loopback plus one token is the Phase 1–2 model; per-principal scopes and TLS
  belong to the hosted phases.
- Request bodies are limited to 1 MiB and need a single ASCII-decimal `Content-Length` (chunked is refused with 411).
  If a request is rejected before its body is read, the response includes `Connection: close`. Reconnect before the next request.
  JSON objects and arrays may nest up to 128 levels. Deeper bodies return `400 invalid_json` on every supported Python version.
  Errors never include tracebacks, and repository credentials are redacted from messages. An unexpected failure is a
  generic `500 internal_error` ("internal error"): the exception text is never sent to the client.
- **Bounded resources.** At most 32 requests run concurrently; further connections get `503 overloaded`
  (`Retry-After: 1`). Each request has a 30 s read deadline (request line, headers and body together) and a 30 s write
  deadline on top of the per-recv socket timeout, so a trickling or non-reading client is dropped (`408 request_timeout`
  when it can still be told). Response documents are built from a snapshot under a short lock that is released before
  any socket write; mirror fetches for `POST /v1/tasks` use a separate lock readers never wait on.

## Endpoints

| Request | Success | Document |
| --- | --- | --- |
| `GET /v1/capabilities` | `200` | `capabilities` with both loaded contract digests, features, dispatch and planner flags |
| `POST /v1/preflight` | `200` for a valid check | `preflight` with project, base, integration mode, billing and blockers |
| `POST /v1/task-receipts` | `200` exact canonical submission, `404` absent, `409` different contract | `task` on a match |
| `POST /v1/tasks` | `201` created, `200` replay of an identical submission | `task` (+ `Location`) |
| `GET /v1/tasks/{id}[?include=history]` | `200` | `task` with optional attempt history |
| `POST /v1/tasks/{id}/actions` | `200` accepted; `409` refused by the transition table | `action_result` |
| `GET /v1/events?since=<cursor>[&task_id=<id>][&limit=<n>]` | `200` | `event_page` |
| `GET /v1/events?since=<cursor>&plan_id=<id>` or `&include=plans` | `200` | `plan_event_page` ([PLANNER.md](PLANNER.md)) |
| `GET /v1/capacity` | `200` | `capacity` |
| `POST /v1/plans`, `GET /v1/plans[/{id}]`, `POST /v1/plans/{id}/actions` | see [PLANNER.md](PLANNER.md) | `plan`, `plan_list`, `plan_action_result` |

Every failure is an `error` document (`{"kind":"error","code":…,"message":…,"details":[…],"status":N}`), including
failures of the HTTP layer itself: an unknown method (`501 method_not_implemented`), a malformed request line or
target (`400 invalid_request`), oversized headers (`431`), non-ASCII or oversized numbers in `Content-Length`,
`since` or `limit`, numbers beyond Python's integer limit, `NaN`/`Infinity`/`1e999`, and unpaired surrogates in a JSON
string (all `400`). **One explicit exception:** an action the engine *refuses* (`accepted: false`) is `409` with an
`action_result` body, not an `error`.

| Status | Codes |
| --- | --- |
| 400 | `invalid_json`, `invalid_submission`, `invalid_action`, `invalid_task_id`, `invalid_cursor`, `invalid_limit`, `invalid_query`, `invalid_request` |
| 408 / 503 | `request_timeout` / `overloaded` |
| 401 / 403 | `unauthorized` / `forbidden_host` |
| 404 / 405 | `not_found` / `method_not_allowed` |
| 409 | `idempotency_conflict` (and `409` with an `action_result` body for a refused action: the one non-`error` failure) |
| 411 / 413 | `length_required` / `payload_too_large` |
| 422 | `invalid_repo_url`, `base_ref_missing`, `base_sha_missing`, `base_sha_not_reachable` |
| 501 | `not_implemented`, `method_not_implemented` |
| 502 | `fetch_failed`, `mirror_failed` |
| 500 | `internal_error`, `state_unusable` and other root failures |

### Pairing and preflight

Clients can supply `X-Orchid-Contracts` as the value of `contracts.execution`, a dot and `contracts.plan` from a compatible manifest. A mismatched header fails with `409 incompatible_contract` before route execution. The HTTP check is optional for legacy callers. Friday pins the pair on task and plan writes and keeps cancellation available independently.

A `project_check` can preview the repository, base, test commands and publication policy before sharing a task description. Check the complete submission again after confirmation. Treat a nonempty `blockers` list as a refusal to proceed. A planner flag indicates process configuration. The specific project must also have a planner for generated plans. A manually supplied draft has its own validation path. A preflight does not reserve a worker or a dollar allowance.

After a lost submit response look up the exact original `task_submission` via `POST /v1/task-receipts`. This only compares the canonical document. It cannot create work. Replay task-filtered history after binding the returned ID. A page with no public events can still advance the cursor.

### Attempt evidence

The current `candidate`, `candidate_status` and `gates` describe the current output. A missing candidate cannot inherit an older green result. Display `last_verified` separately. With `include=history`, join gates to their own attempt and head. `allowance` separates revision attempts, lifetime attempts, feedback revision and remaining retries. A revision resets the attempt allowance, while the task [wall clock and dollar limits](BUDGET.md) continue. A pending `scope_amendment` includes the paths and candidate for the specific approval. A `drive_incident` describes a persistent supervisor fault.

### Submit and idempotency

The idempotency key is `(correlation_id, revision)`, the same rule as `orchidctl submit`: the task id is
`<correlation_id>-r<revision>`. When that would exceed the 128-character task id limit (a long slug and a huge
revision), the id is derived from a digest of the whole key instead (`<slug-prefix>-<16 hex>`), and the derived id is
validated before any repository or database change, so a submit can never leave a task it cannot render. Resubmitting an identical document returns the existing task (`200`, no new events); a
different document under the same pair is `409 idempotency_conflict`; a new `revision` is a new task. Validation order
is the CLI's: JSON Schema (all violations in `details`), then server-side checks, then the repository (mirror fetch and
base verification) before anything is written, so a failed submit leaves no task. Compare-or-insert is **one store transaction**
(`StateStore.submit_intake`, `BEGIN IMMEDIATE`), so two processes (HTTP and CLI, or two servers) submitting one key
create one task, and whichever arrives second goes through the same contract comparison as any replay: an identical
contract is a replay, a different one is `409 idempotency_conflict`, never an acknowledged replay.

### Accept

The returned task is `DRAFT`. The supervisor's accept step (the loop, or any supervisor driver) checks the repository
(`base_sha` reachable from the task's branch, frozen interface locations readable at `base_sha`), records the ticket
and applies the `high_risk` gate, then moves the task out of `DRAFT`. The task's branch, which it integrates into (or
targets with its pull request), is its own submission's `repo.default_branch`, else `repo.base_ref`, whatever branch
the project (one per remote) was first registered with:

| Outcome | Event | Next step |
|---|---|---|
| `READY` | `state_changed` `DRAFT` → `READY` | the supervisor runs it |
| `BLOCKED`, reason `high_risk_requires_human` (`risk` is not `ordinary`) | `blocked` `{reason: "high_risk_requires_human", reason_code: "high_risk_requires_human"}` | the owner approves with `retry`; `revise` is refused |
| `BLOCKED`, reason `repository_check_failed: <cause>` | `blocked` `{reason: "repository_check_failed: <cause>", reason_code: "repository_check_failed"}` | fix the repository, then `retry` or `revise` (the checks run again first) |

A task that reached `READY` without the accept step (an older intake) runs the same checks before its first dispatch.

### Actions

The request is an `action_request` (`idempotency_key`, `action`, plus `gate`/`decision` for `approve`, `feedback` for
`revise`). It is validated first (`400 invalid_action`), then dispatched:

| Action | Today |
| --- | --- |
| `cancel` | Done, as intake (see [Cancel](#cancel)). `200` with `status: "pending"` (queued) or `"applied"` (already cancelled); `409` with `accepted: false` when the transition table has no edge (a `DONE` task). |
| `revise {feedback}` | Done. Writes intake (see [Revise](#revise)). `200` queued, `409` refused with the reason. |
| `approve {gate, decision[, reason]}` | Done for **`scope_amendment:<id>` gates** (see [Approve](#approve-scope-amendments) and [SCOPE_AMENDMENTS.md](SCOPE_AMENDMENTS.md)): intake, `200` with `status: "pending"`, `409` refused when the gate is not pending. Any other `gate` is `501`: no other human gate exists. |
| `continue_review` | `501`: not exposed through the API yet (it exists as an internal supervisor operation). |
| `pause`, `resume` | Done, per task (see [Pause and resume](#pause-and-resume)). Orchid's global control mode stays `orchidctl pause`/`resume` without `--task`. |
| `retry` | Done, as intake for `BLOCKED` and `RETRYABLE` tasks (see [SUPERVISOR_LOOP.md](SUPERVISOR_LOOP.md#the-retry-action)): `200` with `status: "pending"`, the supervisor applies it as `→ READY` or resumes failed publication at `INTEGRATION`; `409` with `accepted: false` for any other state. |

A `501` changes nothing. `cancel`, `revise`, `retry`, `pause`, `resume` and `approve` use an **action idempotency ledger**
(`api_action_ledger`, migration 0005), keyed by `(task, idempotency_key)` and the digest of the request: a replay of the
same body writes no second event or revision. The receipt can advance from `pending` to `applied` or `refused`.
Changing the body under a recorded key gives `409 idempotency_conflict`. A withdrawal can permanently refuse a delayed revision under its original key.

### Approve (scope amendments)

`approve {gate: "scope_amendment:<id>", decision: "approve" | "reject", reason?}` answers the `approval_required` event the
supervisor emits when a worker's request to widen `owned_files` (or an out-of-scope edit treated as one) is neither
auto-approved nor denied by the standing policy. Same axiom as the other actions: **the request writes intake, the supervisor
reconciles.**

- Accepted: `accepted: true`, `status: "pending"`, the task state (`SELF_TEST`) unchanged, one internal journal event. The
  supervisor applies it at the top of its next pass: `approve` widens the task's effective `owned_files` durably and the gate
  runs; `reject` moves the task to `BLOCKED` (`scope_amendment_denied: ... (owner)`). The same key then reports `applied`.
- Refused (`accepted: false`, `409`, nothing recorded): the gate is not this task's or unknown (a gate id is ASCII digits only), already decided, already
  answered, or the task is no longer in `SELF_TEST`. An answer queued earlier that the supervisor can no longer honour (the task was cancelled, the feature was switched off, or the current policy now denies the path) is replayed as `accepted: false`, `status: "refused"`, never `applied`. So is a rejection the supervisor overtook by closing the gate itself (a void or start-up recovery): the reason names the closing rule, not the owner.
- Replay: the same key and body returns the same receipt and writes nothing; the same key with another body is
  `409 idempotency_conflict`.
- Events: `scope_amendment_requested`, `approval_required` (with `reason_code: "scope_amendment_required"`),
  `scope_amendment_approved` / `scope_amendment_denied` with `decided_by` ([Events](#events)).

### Cancel

`cancel {reason?}` follows the same pattern as revise and pause: **the request writes intake, the supervisor changes
state.**

- The API inserts a `pending` row in `task_cancellations` (migration 0006) keyed by the action's idempotency key and
  appends one `cancel_requested` event. The task state does not change. The receipt is an `action_result` with
  `accepted: true`, `status: "pending"` and the unchanged `state`.
- The supervisor reconciles it at the top of every loop pass (`StateStore.reconcile_cancellations`, even while the task
  is paused): in one transaction it takes the task to `CANCELLED` through the transition table (a `task_transitioned`
  event by `supervisor`) and marks the row `applied`, or, if the table has no edge from the task's state by then
  (it reached `DONE` first), marks it `refused` with the reason and appends a `cancel_refused` event.
  Cooperative test cancellation can interrupt a long check. The supervisor also checks cancellation and elapsed time
  before push or PR creation. A completed external effect can remain visible even if the task is subsequently cancelled.
- Replaying the same key returns the recorded `event_sequence` and the intake's current `status`
  (`pending`, `applied` or `refused`) with the current task `state`; poll the task or the events for the outcome.
  The same key with a different `reason` is `409 idempotency_conflict`.
- For a pending or in-flight feedback request use `cancel` with `revision_key` set to that revision's idempotency key.
  Withdrawal can arrive before the revision. A matching late revision is then refused, leaving the prior result intact.
  Check the current receipt before treating the revision as stopped. This does not revoke an unrelated newer revision.
- For a plain cancellation, a task that is already `CANCELLED` is `accepted: true`, `status: "applied"`, `already cancelled`. A `DONE` task has no
  edge to `CANCELLED` and is refused at intake (`accepted: false`, `status: "refused"`, `409`, not recorded).
- Events: `state_changed` with reason `cancel requested` / `cancel refused: …`, and the cancellation itself as
  `state_changed` `X` → `CANCELLED`.

### Revise

`revise {feedback}` asks for a new attempt on a task whose result is not good enough (CI failure, review comment).

- **Accepted states: `DONE`, `BLOCKED`, `ESCALATED`.** Orchid's implemented machine has 12 states and no `REVISING`
  state; `DONE` is terminal and the table has no edge out of it. `BLOCKED`/`ESCALATED` are where a failed review or an
  exhausted retry budget ends up, and `DONE` is where a merged result a human is unhappy with sits. Every other state is
  refused (`accepted: false`, `409`, reason `cannot revise a task in state X; revise needs one of: BLOCKED, DONE,
  ESCALATED`): a task that is still `READY`/`RUNNING`/`SELF_TEST`/`REVIEW`/`INTEGRATION` has work in flight, and
  `CANCELLED` is final. A second `revise` while one is still pending is refused too (`a revision is already pending`).
- **Not past the `high_risk` gate.** A task `BLOCKED` with `high_risk_requires_human` refuses `revise` (`409`, reason
  `the task is blocked with high_risk_requires_human: approve it with retry before revising`): the owner's `retry` is
  the one explicit approval. After it, the task runs and can be revised like any other. A revision queued before the
  task reached the gate (for example while it was `BLOCKED` `repository_check_failed`) is refused when the task
  stops there: its `task_revisions` row becomes `refused` (with `refused_at` and `refused_reason`, the same reason as
  the `409`), a `revision_refused` event is appended (a `state_changed` `BLOCKED` → `BLOCKED` event whose `reason`
  starts with `revision refused`), and replaying its key reports `accepted: false` with that reason. It never runs
  after the approving `retry`.
- **The request writes intake only.** It inserts a `pending` row in `task_revisions` and one `revision_requested` event;
  the task state does not change (`action_result.state` is the pre-revision state, `accepted: true` means queued).
- **The supervisor reconciles it** (level-triggered, at the top of every loop pass, `StateStore.begin_revision`): in one
  transaction the task goes `DONE`/`BLOCKED`/`ESCALATED` → `READY` (an edge only this call may take), the retry budget
  restarts, the revision is marked `applied` with its attempt number, and a `task_transitioned` event is appended.
  `REVISING` from the design documents is realized as "READY plus an applied revision row"; adding it as a real state is
  deferred. The normal path then runs: attempt N+1 (role `revise`, a new `task/<task>/<execution>` branch in the task's
  branch namespace), self-test, independent review, integration, `DONE`. Every gate runs again.
- **The worker sees the feedback as data.** The context packet gains `operator_feedback`
  (`kind`, `trust: "untrusted_data"`, `revision_id`, `feedback_sha256`, a `notice`, `text`). The notice says the text can
  not widen `owned_files`, lift `prohibited_files`/`frozen_interfaces`, drop required tests or commit rules, or override
  any other instruction; the verifier enforces those independently of the model. Events carry only the digest and byte
  count, never the text.
- **Limitation.** A revision attempt is cut from the task's frozen `base_sha`, like every retry attempt, not from the
  previous candidate. For a `DONE` task the default branch has already moved, so integration rebases the new candidate
  onto it; a change that conflicts with the merged one blocks at integration (`default_moved`/rebase failure). Building on
  the previous candidate is deferred.

### Pause and resume

`pause`/`resume` hold one task (`task_holds` row; `orchidctl pause|resume --task ID`). They are independent of the
task state and of the global control mode.

- A paused task is **never claimed** (`StateStore.claim_task` refuses) and the supervisor starts **no new stage** for it.
- A **running attempt is not killed**. The hold is cooperative and takes effect at the next stage boundary: the provider
  call or test run in flight finishes and its result is persisted, then the supervisor loop returns with reason
  `task_paused` and the task keeps its durable state (`RUNNING`, `SELF_TEST`, ...). `resume` deletes the hold; the next
  supervisor run continues from that durable state (nothing is replayed). `cancel` still works while paused.
- A pending revision of a paused task stays pending until resume. `DONE` tasks may be paused for that reason;
  `CANCELLED` ones cannot.
- Pause and resume are idempotent by state (`already paused` / `already not paused`, accepted) and by key. Each change
  appends a `task_paused`/`task_resumed` event.

### Events

`GET /v1/events?since=<cursor>` is the durable `events` table mapped onto the contract's event types (the table in
[ORCHIDCTL.md](ORCHIDCTL.md#events)), across all tasks, ordered by one global sequence. The cursor is the decimal
sequence and is opaque to clients: pass a page's `next_cursor` back as `since`. `task_id` filters to one task; `limit`
(default 500, max 1000) bounds the raw events scanned per page (the sequence and task filters and the `LIMIT` are
applied in SQL, so a poll near the end of a long history reads only its page), and `next_cursor` advances past events that have no
contract form. Revise and per-task pause/resume are visible as `state_changed` events whose `reason` starts with `revision requested`,
`task paused` or `task resumed` (`from` equals `to`), and the reconcile appears as `state_changed` `DONE`/`BLOCKED`/`ESCALATED`
→ `READY` with reason `revision`. Event types produced today:

| Type | Source | Notes |
|---|---|---|
| `accepted`, `state_changed`, `done`, `blocked`, `failed` | task state transitions (plus opt-in `test_selection` notes as `SELF_TEST -> SELF_TEST` / `INTEGRATION -> INTEGRATION` with mode and reason) | as before |
| `pr_opened`, `pr_updated` | successful pull request publication | `{url, number, branch, head_sha, draft}` |
| `gate_result` | the review verdict; and the outcome of a test whose failure was **rerun** | gate `test_rerun:<test_id>`, same payload shape as any gate (below) |
| `artifact` | every artifact recorded after this change, with a content hash and a regular file on disk | `{kind, sha256, bytes}`; `bytes` is the file's real size. Kinds: `test_result` and `flaky_test` → `test_report`, `diff` → `diff`, `execution_result`/`review`/`integration_result` → `other`. Internal artifacts (routing, policy authorisation, snapshots, context) and ones without a hash or file are not announced. No `url`: nothing serves artifacts yet. Artifacts recorded before this change have no event. |
| `scope_amendment_requested`, `scope_amendment_approved`, `scope_amendment_denied` | a request to widen a task's `owned_files`, and its decision ([SCOPE_AMENDMENTS.md](SCOPE_AMENDMENTS.md)) | new output-only event types, additive in v1. `{amendment_id, paths, source: "explicit" \| "implicit", reason?}`; `approved`/`denied` add `decided_by: {kind: "policy" \| "owner", rule?}` and `decision_reason?`. Only for projects whose standing policy has a `scope_amendment` section; consumers MUST ignore event types and fields they do not know. |
| `approval_required` | a scope amendment waiting for the owner | `{gate: "scope_amendment:<id>", summary, decisions: ["approve", "reject"], reason_code: "scope_amendment_required"}`; `reason_code` is a new optional field. A denial also appears as `blocked` with `reason_code: "scope_amendment_denied"`. |
| `blocked` from the accept step | the `high_risk` gate or a failed repository check ([Accept](#accept)) | `reason_code: "high_risk_requires_human"` or `"repository_check_failed"` |
| `cost` | a provider execution whose **provider reported** a dollar figure | `{usd, provider, model, input_tokens, output_tokens}`; `model` is the configured model **alias**, never the native model id, and `usd` is finite and non-negative. The event commits in the same transaction as the execution result it comes from, and recovery re-announces it from the hashed result (idempotent). Mock providers and subscription CLIs report none, so nothing is emitted: no estimate, no zero. |

The schema also reserves `question` for worker questions (none exist yet).

Plans ([PLANNER.md](PLANNER.md)) add no event type to this feed: a plan's `plan_status_changed` events (no `task_id`) are served only by the opt-in `GET /v1/events?plan_id=P` and `GET /v1/events?include=plans`, as a `plan_event_page` (`contracts/plan.v1.json`).

### Pull request integration

An API task or plan must explicitly include `"publication": "pull_request"` to authorize publishing.
The supervisor checks the immutable submission and project policy before dispatch and again before
integration. Omitting permission blocks publication, including retries of older tasks. The value
`none` allows a verified candidate but stops before any integration or publication. The remote task
remains BLOCKED with reason `review_complete_without_publication`. Retrying cannot widen its permission. Plan children
inherit the approved plan's ceiling. An approved project must authorize a behavioral test command.
Each required suite needs evidence of a passing test in both candidate and integration results. Formatting,
syntax checks, collection, skips and expected failures alone cannot satisfy this check. For Go tests the
verifier requests verbose output through `GOFLAGS` while preserving the authorized command. A package
can report `ok` even when every test skipped. The verifier counts individual leaf results from verbose
or JSON output. A policy that suppresses per-test output cannot produce this evidence.

Set `"integration_mode": "pull_request"` in the repository's existing [standing policy](POLICY.md)
with `orchidctl policy set --project <project-id> <policy.json>`. Use the submission's `project_id`.
For supervisors using the control-plane YAML, set `projects.entries.<project-id>.integration_mode: pull_request`.
An explicit standing-policy value takes precedence in the service loop. The default is `local_ff`.

The supervisor runs the existing candidate gates and independent review, then reruns required tests at
the approved commit. It pushes that exact SHA to `origin` on branch `orchid/<task_id>` and opens a GitHub PR
against the task's own branch: its submission's `repo.default_branch`, else `repo.base_ref` (not the branch the
project was first registered with, so tasks of one remote can target different branches). It leaves merging to the
repository's review process. A `revise` on
the same Orchid task publishes to the same branch and PR. The push lease protects remote edits made since
the prior publication. Closing or merging the PR ends its life as a revision target.

Run the supervisor with `gh` on its path and `GH_TOKEN` or `GITHUB_TOKEN` in its environment. The token
needs repository access to open PRs and, for HTTPS, push branches. SSH origins use non-interactive SSH
authentication for the push. Publication supports `github.com` origins. GitHub Enterprise Server hosts
are unsupported. The offline candidate route requires local integration.

A successful publication emits `pr_opened` or `pr_updated` with `{url, number, branch, head_sha, draft}`,
followed by `done`. Both events commit together with the `DONE` transition. Publication failures park
the task in `BLOCKED` with a stage-specific
`pull_request_failed` reason. After resolving the problem, use `orchidctl retry <task-id>` to resume
publication of the same approved commit. Orchid also recovers a push or PR creation that succeeded
before its response was lost.


**Flaky tests.** With `flaky_reruns: N` in the project's standing policy ([POLICY.md](POLICY.md)), a required test that fails
(a plain non-zero exit; timeouts, cancellation and start failures are not retried) is rerun, at most `N` times (`N` ≤ 5;
default 0 = off). The rerun is the **whole original test command, unchanged** (any command, not only pytest): no case selection (`--lf`, the runner's cache) is used, because a
runner's cache cannot prove which cases ran. A flaky pass requires one complete rerun to pass; failing test ids found in a failed run's output are recorded
in its attempt as evidence only. The cost is honest: the whole suite reruns, bounded by `N`. An attempt is **reserved durably** (`test_attempt_reservation`)
before it launches and completed afterwards (`test_attempt`); after a restart an interrupted reservation stays spent (it is never replenished) and counts as not
passed. Recovered attempt logs are re-hashed against their recorded hashes before use; a mismatch fails closed. If a rerun passes the verdict is `flaky`: the gate passes and a `flaky_test` artifact records every attempt; if every rerun
fails the verdict is `failed` and the gate fails as before. The verdict artifact, its event and the test result commit in one transaction.
The verdict is announced as a `gate_result` with the **existing** payload `{gate: "test_rerun:<test_id>", status: "passed" | "failed",
report_sha256}` (`passed` = a flaky pass; `report_sha256` is the `test_report` artifact listing the attempts). No field was added to any
existing payload, so strict v1 clients keep validating; a client that does not know the `test_rerun:` gate name ignores it. Only the
plain test runner reruns; the sandboxed `contained_tests` path does not yet.

### Capacity

`workers.slots_total` reports the configured `--slots`. The loop drives one task at a time. `slots_free` is at most one
and requires an idle dispatcher and no running work. Inspect `dispatch` for stage, heartbeat, queue age, provider waits
and the earliest known probe. A server without a running loop cannot claim immediate capacity. `reconcilers` can include
incidents in plan or wait processing. `providers` is the live availability tracker
([PROVIDER_AVAILABILITY.md](PROVIDER_AVAILABILITY.md)) mapped to the seven contract states: `available` → `READY`,
`rate_limit` → `THROTTLED`, `usage_window` → `COOLDOWN`, `credits_exhausted` → `CREDITS_EXHAUSTED`, an `unknown` row
with a probe time → `CIRCUIT_OPEN`. The tracker keys rows by provider and account, so `key.engine` is the fixed value
`tracker`. `budget` is omitted (the per-task spend ledger of [BUDGET.md](BUDGET.md) is not summed into a capacity window yet).

## Not done yet

SSE and signed webhooks for events; `GET /v1/tasks` (list); per-principal tokens and TLS; a real `REVISING` state;
revising from the previous candidate instead of the base; and every action marked `501` above. The supervisor driver that accepts `DRAFT` tasks and runs them is separate from this
server by default; `orchidctl serve --loop` adds an opt-in single-host one ([SUPERVISOR_LOOP.md](SUPERVISOR_LOOP.md)).

## Contract tests

`tests/orchidctl/test_server.py` validates every HTTP response against `contracts/execution-api.v1.json` (with both
`jsonschema` and the stdlib validator in `orchidctl.schema`), compares HTTP documents with `orchidctl --json` output,
and covers auth, loopback binding, token files, idempotent submit, malformed bodies, revise/pause/resume and the remaining `501` actions.
`tests/supervisor/test_revise.py` drives revise and pause end to end on the demo fixture; `tests/orchidctl/test_scope_amendment.py` drives scope amendments (policy, owner, caps, restarts, redelivery, HTTP, CLI).
`contracts/validate_examples.py` checks the published examples.
