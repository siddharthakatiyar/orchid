# The supervisor loop under `orchidctl serve`

`orchidctl serve --loop` adds the half the Execution API leaves out: something that drives submitted tasks. It is **off by
default**; without `--loop` the server behaves exactly as before ([EXECUTION_API.md](EXECUTION_API.md)).

**Design axiom, unchanged.** The API only writes intake (`POST /v1/tasks` → a `DRAFT` task, which the supervisor's accept step takes to `READY`, or to `BLOCKED` for a `high_risk` task or a failed repository check ([EXECUTION_API.md](EXECUTION_API.md#accept)); `cancel` / `revise` / `pause` →
rows and events). The loop reconciles. State lives in the store, never in the loop: it keeps no queue, so a crash or restart
rebuilds the same picture from SQLite, and `supervisor.recovery` (level-triggered) runs once at start.

## What a pass does

Before the task selection below, every pass runs the **wait reconcile** (next section) for `PROVIDER_WAIT` and `RETRYABLE`.

`orchidctl.loop.SupervisorLoop` (`src/orchidctl/loop.py`), every `--loop-interval` seconds (default 2) while idle. The
next pass starts at once only when a pass changed some task's durable state (its version); a pass that drove tasks
without changing any (a global `STOP_ALL`, a revision waiting on a remote worker) waits the interval like an idle one,
and an identical outcome is not logged again. An accepted API submission or action (`cancel`, `retry`, `revise`, ...)
wakes the loop at once; intake written by another process (`orchidctl cancel`) is seen at the next pass.

Task and reconciler faults are saved with their retry time. Three repeats of a task fault produce one `drive_stalled` incident.
The loop restores backoff on restart. A pending cancellation bypasses that delay. A different task remains eligible.
See [drive health](../migrations/0011_drive_health.sql) and the [capacity projection](EXECUTION_API.md#capacity).

1. Reads the indexed `drive_candidates` result. A task is eligible when it has work.
   - it is in `DRAFT`, `READY`, `RUNNING`, `SELF_TEST`, `REVIEW` or `INTEGRATION` and is **not paused**, or
   - it has a **pending cancellation** (also when paused, as the supervisor honours cancel while paused), or
   - it is not paused and has a **pending revision** (`DONE` / `BLOCKED` / `ESCALATED` → `READY`), or
   - it is not paused and has a **pending retry** (the `retry` action).

   A `SELF_TEST` task whose scope amendment waits for the owner with no answer queued is **not** work (no provider call, no
   polling) until the owner's `approve` action is queued ([SCOPE_AMENDMENTS.md](SCOPE_AMENDMENTS.md)).
2. Builds the ticket (`ticket_for`): the submission's `task` plus the server-owned fields (id, project, mirror path,
   branch, base sha, retry budget).
3. Builds the project's supervisor with `service.build_supervisor(ctx, project_id, repo_path, **options)` on **every**
   drive, so the project's standing policy, including `context_provider`, `flaky_reruns` and `scope_amendment`, applies and a changed policy
   takes effect on the next drive with no restart.
4. Calls `supervisor.run(ticket)`, which advances the task to a terminal or waiting state and applies cancel/revise intake.

Events appear in `GET /v1/events` exactly as when anything else drives the supervisor.

A task for which a pass raises (misconfigured engine, contract mismatch) is logged to stderr and **backed off**
exponentially (2 s doubling, capped at 5 min, in memory). The loop and the API keep serving; a restart clears the back-off.
A **pending cancellation is never held up** by the back-off: the task is driven at the next pass and cancelled.

A task whose worker context cannot be built (`ContextBuildError`: the mandatory context does not fit its byte budget, a
repository read fails, a recorded context artifact no longer matches its hash) is backed off the same way, but after
`MAX_CONTEXT_BUILD_ATTEMPTS` (3) consecutive failures the loop moves it to **`BLOCKED`** with the reason
`context_build_failed: <cause>` (`blocked` event, no `reason_code`). The task is not retried further; fix the cause and
`orchidctl retry` it. The bound is in memory, so a restart allows another 3 attempts.

## Waiting on a provider limit and retrying (Phase 1 exit criterion)

A task that hits a provider limit is parked by the supervisor in `PROVIDER_WAIT` (RUNNING → PROVIDER_WAIT, no task retry
spent). The limit is recorded in the **availability tracker** (a table, so it survives restarts): the provider's reset
time as `retry_at` when the message or adapter named one (an absolute time, or "try again in 3 hours" resolved at
observation time), and the **next probe time** (`retry_at` plus 1-3 minutes of jitter, drawn once and stored, so a restart
neither re-rolls it nor probes earlier). With no reset hint the fallback is a bounded backoff, 30 s doubling to 15 min.
Exhausted credits are polled (15 min / 30 min / 1 h) only through a free balance endpoint, or by a prober that explicitly
opts in (`probes_exhausted_credits = True`, a probe that costs nothing); the default is never. The loop's prober has neither
(its "probe" is a real attempt, which could spend money), so a task waiting on exhausted credits stays parked until the
owner runs `orchidctl topped-up <provider>` ([T3_ENGINE.md](T3_ENGINE.md#credit-exhaustion)). The loop is level-triggered over that durable state and keeps no timer:

1. **Before the next probe time nothing happens.** No supervisor is built, no provider is called, no probe is recorded
   (`AvailabilityStore.begin_probe` refuses structurally, so even a buggy caller cannot probe early).
2. **After it**, `ProviderWaitReconciler` (with `RetryAtElapsedProber`, which makes no call of its own: the probe *is* the
   next real attempt) marks the key available and moves the task `PROVIDER_WAIT → READY` through the transition table,
   gradually (a token bucket per key), with the reason `provider_ready`. The same pass then drives it like any `READY` task.
3. **Still limited on resume**: the supervisor parks it again (`PROVIDER_WAIT`, the new `retry_at`); the wait starts over.
   This is bounded. After `max_provider_resumes` resumes (default 3) that ended in another limit, or once the task has
   been parked longer than `provider_wait_deadline` (default 8 days, longer than a weekly window), the loop moves it
   `PROVIDER_WAIT → ESCALATED` with the reason `provider_wait_exhausted: ...` and releases its waits. A streak ends when an
   attempt gets past the provider call (SELF_TEST or later), through a `revise`, or through an accepted owner `retry`, so a later,
   unrelated limit starts fresh.
4. Nothing is woken while the global control mode is not `RUNNING`; a per-task pause keeps a task from being driven, and a
   paused `PROVIDER_WAIT` task stays parked past its probe time (its wait stays open) until it is resumed.

`RETRYABLE` (an attempt failed and the budget has room) is retried **automatically**: after a backoff from the moment it
became RETRYABLE (15 s, 30 s, 60 s ... capped at 5 min) the loop moves it `RETRYABLE → READY`. The bound is the task's
`max_retries`: the store refuses a further `RETRYABLE` past it and the supervisor then blocks the task. `BLOCKED` and
`ESCALATED` are **never** woken by the loop: they need a human (`retry` for BLOCKED, `revise` for either).

### The `retry` action

`POST /v1/tasks/{id}/actions {"action": "retry"[, "reason": "..."]}` is intake, like `cancel` and `revise`. For a
`BLOCKED` or `RETRYABLE` task it writes a `pending` row (migration `0007`, table `task_retries`) and a `retry_requested`
event and answers `accepted: true, status: "pending"` with the task state unchanged. The supervisor reconciles it at the
start of its next pass (`reconcile_retries`). An applied owner retry skips automatic backoff and moves the task to
`READY`. If [pull request publication](EXECUTION_API.md#pull-request-integration) failed, the task resumes at
`INTEGRATION`. A retry produces a `retry_refused` event if the task moved first or a review-only continuation
forbids writer scheduling. Any other state is refused at intake (`accepted: false`, nothing recorded); a second
retry while one is pending is refused; the same key replays the same result, a different body under it is a 409. A paused
task keeps its retry pending. The retry budget is **not** reset (`revise` does that); the task keeps the attempts it has.
The action needs the loop (or any supervisor run) to take effect.

### Events (contract unchanged)

Everything below is expressed with existing `execution-api.v1` event types and optional payload fields:

| What happened | Event |
| --- | --- |
| parked on a limit | `blocked` with `reason` (`route_exhausted:...` / `provider_wait:<provider>:...`), `reason_code: "provider_wait"` and `retry_at` (the reset time, or the next probe time when none is known) |
| resumed after the reset | `state_changed` `PROVIDER_WAIT → READY`, `reason: "provider_ready"` |
| escalated after the bounds | `blocked` with `reason: "provider_wait_exhausted: ..."` and `reason_code: "provider_wait_exhausted"` |
| automatic retry | `state_changed` `RETRYABLE → READY`, `reason: "automatic retry"` |
| owner retry | `state_changed` (`retry requested: ...`), then `READY` or `INTEGRATION` with `reason: "operator retry"`; `retry refused: ...` when refused |

The journal also carries the detailed `provider_wait` and `provider_ready` events (provider, account, status, limit kind,
`retry_at`, `next_probe_at`); they have no contract form and stay internal.

## Manual test: a real task near a real limit

Not run by the test suite. The deterministic mock tests prove the mechanism; this checks that a real harness reports a limit
in a form Orchid understands and that the resume really happens. Do it with a real T3 Code or Claude Code task on a
subscription whose window you can safely exhaust (your own account, a throwaway repository).

1. Start the host with the loop and a real engine (`SupervisorLoop` with your `options_for`, see "Running it"), with
   `orchidctl` pointing at the same `--root`. Confirm `orchidctl capacity --json` lists the provider as `READY`.
2. Use the account until the window is nearly exhausted (the harness's own usage display shows the percentage), then submit
   a task that needs more than is left: `orchidctl submit --json task.json`.
3. Watch it park: `orchidctl events <task> --follow` shows a `blocked` event with `reason_code: provider_wait` and a
   `retry_at`. Check `orchidctl status <task>` is `PROVIDER_WAIT` and `orchidctl capacity --json` shows the provider in
   `COOLDOWN` with the same time. **If `retry_at` is absent** the harness did not give a reset time: the fallback backoff
   applies; note the harness's message for `parse_limit_message`.
4. Leave it alone. Check that the task stays `PROVIDER_WAIT` until the reset: no new `execution` rows
   (`sqlite3 <root>/orchid.db 'select * from executions where task_id=...'`), no entries in `provider_probes`, no usage on the
   harness. Restart the host once during the wait (kill and start it again): the task must keep waiting and keep the same
   `next_probe_at`.
5. After the reset (`retry_at` plus up to 3 minutes) it must resume with no action from you: `state_changed PROVIDER_WAIT →
   READY (provider_ready)`, then the task runs on to `DONE` (or its own next state). If the window was reset but the task is
   limited again, it must re-park with a later `retry_at`, and after `max_provider_resumes` of those, `ESCALATED`.
6. Record the harness version, the limit message, the `retry_at` you saw against the real reset time, and the delay between
   the reset and the first dispatch.

## Running it

```
orchidctl serve --token-file ~/.orchid-api-token --loop --loop-plan plan.json
```

| Option | Meaning |
| --- | --- |
| `--loop` | Run the reconcile loop in the server process. |
| `--loop-plan FILE` | JSON `{"implementation_plan": …, "review_plan": …[, "provider_timeout_seconds": 30]}`: the deterministic **mock engine** (the same plans `orchid-truth-slice-demo` uses). An optional `"plan_outputs": [...]` gives the mock `plan` role its drafts ([PLANNER.md](PLANNER.md)). Required with `--loop` unless `--t3-config` is given. |
| `--t3-config FILE` | Instead of `--loop-plan`: run each role on a T3 Code thread ([T3_ENGINE.md](T3_ENGINE.md)); the token comes from `$ORCHID_T3_TOKEN` or a 0600 `token_file`. |
| `--loop-interval S` | Seconds between idle passes (default 2). |
| `--loop-grace S` | On SIGTERM / Ctrl-C, how long to wait for the task in flight (default 30). |

Real engines are not selectable from the command line: they need the host's sandbox stack and a configured execution
service, and that choice belongs to the embedding host. A host passes its own `options_for(ctx, project_id)` (returning
`configured_execution=…` and the like; never `context_provider`) to `SupervisorLoop` and calls `start()` / `stop()`.

## Shutdown and crashes

- SIGTERM (and Ctrl-C) stops the HTTP listener, stops the loop from taking new work and waits up to `--loop-grace` for the
  task in flight. After the grace period the process exits anyway: nothing is cancelled, the task keeps its durable state,
  and the next start picks it up through recovery. A hard kill is the same case.
- The loop changes a task's state only through the transition table (`PROVIDER_WAIT → READY` / `ESCALATED`,
`RETRYABLE → READY`, with actor `provider_reconciler` or `loop`); the supervisor does the rest.

## Limits (single-host version, on purpose)

- **One task at a time.** The supervisor takes a single-writer `flock` per database file for the duration of `run`, so
  concurrency is 1 by construction; a second `SupervisorLoop` or `orchid-truth-slice-demo` on the same database gets
  `SupervisorAlreadyRunning` and the loop backs off. `--slots` describes configuration. The dispatch snapshot reports at most one free slot. Per-task parallelism needs a
  per-task lease instead of a per-database one, plus process isolation: a design decision deferred, not hacked in.
- **One host, one process.** No multi-host lease, no leader election.
- **A long task delays others, including their cancels**, until it reaches a stage boundary or a stop state.
- **`BLOCKED` and `ESCALATED` are not auto-driven**, on purpose: they need a human (`retry`, `revise`, `cancel`).
  `PROVIDER_WAIT` and `RETRYABLE` are woken by the loop as described above; without `--loop` run
  `orchidctl provider-wait-tick` as before. Waking is single-host and in-process: the per-key release token bucket is
  in memory (it only shapes the burst after a reset, so losing it on restart is harmless).
- **A `PROVIDER_WAIT` task with no recorded wait** (a route exhausted without a known limited provider) has no reset time to
  wait for; it is only bounded by `provider_wait_deadline`.
- **Provider pins in a submission are stored but not consumed**: the engine is whatever `options_for` returns for the
  project. Its constraints are consumed only by the T3 engine's ranked implementers (`allow_switch`, `allowed_providers`,
  `allowed_models`, `denied_models`; [T3_ENGINE.md](T3_ENGINE.md#implementer-routing)).
- Tasks run in the project's bare mirror (`<root>/mirrors/…`), where the supervisor creates worktrees and fast-forwards the
  default branch; **nothing is pushed to the origin**. A mirror only has `refs/remotes/origin/*`, so before the first dispatch
  the loop creates `refs/heads/<branch>` (the task's own: its submission's `repo.default_branch`, else `repo.base_ref`,
  so two tasks of one remote can integrate into different branches) at the task's `base_sha`, and later moves it to a
  newer `base_sha` only as a
  fast-forward (compare-and-swap); a diverged branch is left alone. Publishing integrated work upstream is not done.
