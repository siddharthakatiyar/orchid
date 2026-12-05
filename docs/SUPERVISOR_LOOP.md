# The supervisor loop under `orchidctl serve`

`orchidctl serve --loop` adds the half the Execution API leaves out: something that drives submitted tasks. It is **off by
default**; without `--loop` the server behaves exactly as before ([EXECUTION_API.md](EXECUTION_API.md)).

**Design axiom, unchanged.** The API only writes intake (`POST /v1/tasks` → a `READY` task; `cancel` / `revise` / `pause` →
rows and events). The loop reconciles. State lives in the store, never in the loop: it keeps no queue, so a crash or restart
rebuilds the same picture from SQLite, and `supervisor.recovery` (level-triggered) runs once at start.

## What a pass does

`orchidctl.loop.SupervisorLoop` (`src/orchidctl/loop.py`), every `--loop-interval` seconds (default 2) while idle:

1. Reads `list_tasks()` and picks a task when it has work:
   - it is in `DRAFT`, `READY`, `RUNNING`, `SELF_TEST`, `REVIEW` or `INTEGRATION` and is **not paused**, or
   - it has a **pending cancellation** (also when paused, as the supervisor honours cancel while paused), or
   - it is not paused and has a **pending revision** (`DONE` / `BLOCKED` / `ESCALATED` → `READY`).
2. Builds the ticket (`ticket_for`): the submission's `task` plus the server-owned fields (id, project, mirror path,
   branch, base sha, retry budget).
3. Builds the project's supervisor with `service.build_supervisor(ctx, project_id, repo_path, **options)` on **every**
   drive, so the project's standing policy, including `context_provider` and `flaky_reruns`, applies and a changed policy
   takes effect on the next drive with no restart.
4. Calls `supervisor.run(ticket)`, which advances the task to a terminal or waiting state and applies cancel/revise intake.

Events appear in `GET /v1/events` exactly as when anything else drives the supervisor.

A task for which a pass raises (misconfigured engine, contract mismatch) is logged to stderr and **backed off**
exponentially (2 s doubling, capped at 5 min, in memory). The loop and the API keep serving; a restart clears the back-off.

## Running it

```
orchidctl serve --token-file ~/.orchid-api-token --loop --loop-plan plan.json
```

| Option | Meaning |
| --- | --- |
| `--loop` | Run the reconcile loop in the server process. |
| `--loop-plan FILE` | JSON `{"implementation_plan": …, "review_plan": …[, "provider_timeout_seconds": 30]}`: the deterministic **mock engine** (the same plans `orchid-truth-slice-demo` uses). Required with `--loop`. |
| `--loop-interval S` | Seconds between idle passes (default 2). |
| `--loop-grace S` | On SIGTERM / Ctrl-C, how long to wait for the task in flight (default 30). |

Real engines are not selectable from the command line: they need the host's sandbox stack and a configured execution
service, and that choice belongs to the embedding host. A host passes its own `options_for(ctx, project_id)` (returning
`configured_execution=…` and the like; never `context_provider`) to `SupervisorLoop` and calls `start()` / `stop()`.

## Shutdown and crashes

- SIGTERM (and Ctrl-C) stops the HTTP listener, stops the loop from taking new work and waits up to `--loop-grace` for the
  task in flight. After the grace period the process exits anyway: nothing is cancelled, the task keeps its durable state,
  and the next start picks it up through recovery. A hard kill is the same case.
- The loop never changes a task's state itself; only the supervisor does, through the transition table.

## Limits (single-host version, on purpose)

- **One task at a time.** The supervisor takes a single-writer `flock` per database file for the duration of `run`, so
  concurrency is 1 by construction; a second `SupervisorLoop` or `orchid-truth-slice-demo` on the same database gets
  `SupervisorAlreadyRunning` and the loop backs off. `--slots` still only reports capacity. Per-task parallelism needs a
  per-task lease instead of a per-database one, plus process isolation: a design decision deferred, not hacked in.
- **One host, one process.** No multi-host lease, no leader election.
- **A long task delays others, including their cancels**, until it reaches a stage boundary or a stop state.
- **`RETRYABLE`, `PROVIDER_WAIT`, `BLOCKED`, `ESCALATED` are not auto-driven.** They are stop states in the supervisor
  today (the `retry` action is still `501`); run `orchidctl provider-wait-tick` as before for `PROVIDER_WAIT`.
- **Provider pins and constraints in a submission are stored but not consumed**: the engine is whatever `options_for`
  returns for the project.
- Tasks run in the project's bare mirror (`<root>/mirrors/…`), where the supervisor creates worktrees and fast-forwards the
  default branch; **nothing is pushed to the origin**. A mirror only has `refs/remotes/origin/*`, so before the first dispatch
  the loop creates `refs/heads/<default_branch>` at the task's `base_sha`, and later moves it to a newer `base_sha` only as a
  fast-forward (compare-and-swap); a diverged branch is left alone. Publishing integrated work upstream is not done.
