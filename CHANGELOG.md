# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

No version has been tagged. There are no GitHub releases. Development continues
on `main`. Entries below are milestones taken from the
commit history and from `docs/`. A phase report is the evidence; a design
document in `docs/README.md` is the intended system, which is larger than the
code.

### Added

- Planner: an objective decomposed into a DAG of up to 12 small tasks ([docs/PLANNER.md](docs/PLANNER.md)). A new
  read-only `plan` worker role (T3 `[t3.roles.plan]`, or `plan_outputs` in a mock `--loop-plan`) returns strict JSON
  validated against the new `contracts/plan.v1.json` (acyclic, unique ids, existing deps, node bound, safe scope); an
  invalid draft is retried once with the errors, then the plan is `FAILED`. The role runs on its own thread, in a
  throwaway clone of the mirror, behind a read-only approval gate, and fails if the mirror changes. Hand-written drafts
  are accepted too. Plans are `DRAFT` until the owner approves, rejects or revises a named revision (a stuck
  `GENERATING` plan can be rejected or given a hand-written draft); nothing executes before approval, and every
  decision, refusals included, is replayable by its idempotency key. Approval creates the child tasks, held in
  `DRAFT`, with `task_dependencies`; the loop releases a task only when its dependencies are `DONE`, on the integrated
  tip, and the supervisor's own accept step (including the `high_risk` gate) takes it on. Dependents of a failed
  dependency stay held with a reason; the plan rolls up to `RUNNING`/`BLOCKED`/`DONE`. Plans with dependencies are
  refused on pull-request projects. Additive API: `POST/GET /v1/plans`, `GET /v1/plans/{id}`,
  `POST /v1/plans/{id}/actions`, and opt-in `GET /v1/events?plan_id=` / `?include=plans` (a `plan_event_page`; the
  plain v1 feed is unchanged), an optional `task.plan` field; `orchidctl plan
  create|show|list|approve|reject|revise|events`. Migration `0009_plans.sql`. The accept step's repository check now
  also accepts a bare repository (a remote's mirror).
- Affected-test selection through ContextOS impact (roadmap Phase 2 brownfield readiness; [docs/POLICY.md](docs/POLICY.md)):
  opt-in per project via `test_selection: {"mode": "affected", "fallback": "full"}` (with optional `always_run`,
  `full_run_patterns` and `depth`). In `SELF_TEST`, when `context_provider` is enabled, Orchid queries
  `contextos impact --json` for the candidate diff (using the same hardened `--no-renames`, NUL-delimited,
  `--ignore-submodules=none` changed-file list as scope verification) and runs only the affected pytest test files/node
  ids (verified against the worktree and Python AST) plus any `always_run` tests/selectors. Falls back fail-closed to
  the full required test command whenever ContextOS is disabled/unavailable, the impact report is
  partial/truncated/warned or covers unindexed non-test files (including changed helper modules under `tests/`),
  config/build/test-infrastructure or submodule/gitlink entries changed, pytest CLI options or config `addopts` enable
  doctests or other collection-widening options, an `always_run` selector is missing, or the impact mapping is empty.
  `INTEGRATION` always runs the full suite. Mode, reason and selectors are recorded in
  `verification.json`, a durable `test_selection` artifact (reused on recovery), and a `test_selection` event. Default
  off: existing behaviour and artifacts are byte-identical when not opted in.
- Shared per-project dependency caches for worktree test runs (roadmap Phase 2 brownfield readiness;
  [docs/POLICY.md](docs/POLICY.md), [docs/DURABLE_ROOT.md](docs/DURABLE_ROOT.md)): opt-in per project via
  `dependency_cache: {"enabled": true, "ecosystems": ["uv", "pip", "npm"], "max_bytes": ...}` (default off, 1 GiB cap).
  Creates private (`0700`), stage-isolated, lockfile-hash-keyed cache directories under
  `<durable_root>/caches/<project>/<stage>/<ecosystem>/<hash>` (so `candidate` and `integration` never share a leaf)
  and passes `UV_CACHE_DIR`, `PIP_CACHE_DIR` and `npm_config_cache` to local worktree test runs (preserving credential
  stripping). Includes symlink/ownership/permission checks with leaf self-healing and uncached degradation on cache
  errors, lease-protected bounded LRU cleanup (with PID/TTL staleness reaping), and no Bubblewrap mount wiring yet.
- T3 engine implementer routing (roadmap Phase 2): `[t3.roles.implementation]` takes a ranked `candidates` list with
  static priors (`prior`, and `risk` / `size` tables keyed by task risk and derived size); each attempt runs on the best
  scored candidate that is ready (not already tried, not limited or out of credit in the live tracker, not API-billed
  without a policy that allows the spend, preflight, the submission's provider constraints and the standing policy pass),
  recorded before dispatch (`implementation_selection`, `implementer_selected`). With `allow_switch` (config default
  false; a submission's `provider.constraints.allow_switch` decides per task), an implementer that hits a usage limit or
  runs out of credit mid-attempt is checkpointed (commits plus uncommitted work captured as a commit object under
  `refs/orchid/checkpoints/...` without touching the branch, index or files; `implementation_checkpoint` with the partial
  diff) and the same attempt continues on the next ready candidate in a new thread, told what is already done
  (`implementer_rerouted`); no retry is spent. Otherwise, or with nothing else ready, the task waits in `PROVIDER_WAIT` as
  before, on the candidate that comes back first. After a reroute no implementing family reviews, and the same-model last
  resort is the implementer that produced the candidate. The single `instance_id`/`model` form behaves exactly as before.
- Credit exhaustion is told apart from rate limits: a T3 failure whose code or message says "insufficient balance",
  `insufficient_quota`, "credit balance is too low", a spend cap and the like is `CAPACITY_EXHAUSTED`
  (`t3_credits_exhausted`) with a `credits_exhausted` signal and no reset time. The instance stays exhausted, skipped by
  routing whatever the time, until the owner confirms a top-up with the new `orchidctl topped-up <provider>` (for
  `t3-<instance>` this also clears its per-model records); it is never probed with a real (possibly paid) call:
  `RetryAtElapsedProber` no longer releases exhausted-credit waits, only a prober with a free balance endpoint may poll
  them. A `provider_credits_exhausted` event says what to top up. Execution-API events show the new routing and credit
  events as `state_changed` with a readable reason.
- Implementer routing review fixes: a limited or out-of-credit implementer that is refused for the task (policy,
  preflight, constraints, API billing without a grant) is no longer a wait target, so a task none may run is `BLOCKED`
  (`no_implementer_available`) instead of parked forever; after reroutes the task waits on whichever eligible implementer
  comes back first, including one skipped before dispatch for a usage window; checkpoint commits pin their dates (same
  worktree, same sha) and a `checkpoint.json` written before a crash but never recorded is adopted on restart instead of
  wedging recovery; verification accepts only the worker report of the slot that settled a rerouted attempt; the
  `PROVIDER_WAIT` reconciler never probes exhausted credits unless the prober has a balance endpoint or opts in
  (`probes_exhausted_credits = True`; `RawOutcomeProber` no longer makes a billable probe); `orchidctl topped-up` clears
  both `t3-<instance>` and `t3/<instance>/<model>` whichever is named; underscored credit codes
  (`billing_hard_limit_reached`, `out_of_credits`, `credit_balance_too_low`, `payment_required`) are recognised.
- Scope amendments (roadmap Phase 2, brownfield readiness; [docs/SCOPE_AMENDMENTS.md](docs/SCOPE_AMENDMENTS.md)): a worker
  may ask, in an optional `scope_amendment` field of its report, to add paths to a task's `owned_files`, and a candidate's
  out-of-scope edits are an implicit request (configurable). The standing policy's new `scope_amendment` section approves
  routine paths (`auto_approve`: globs or `@docs`, `@same_directory`, `@tests_next_to_owned`), always denies a `never` list
  on top of a built-in floor (CI, lockfiles, secrets, infra, migrations, `.github/`, agent instruction files, the host-pinned
  paths) and caps `max_paths_per_task` / `max_amendments_per_task`. Anything else is an `approval_required` event
  (`reason_code: scope_amendment_required`) answered through the existing `approve` action (`orchidctl approve`), which is
  intake the supervisor applies; approval widens `owned_files` durably (migration `0008`, the stored contract is untouched)
  and the gate continues, denial blocks with a clear reason. Every request and decision is a durable event
  (`scope_amendment_requested` / `_approved` / `_denied`, with who decided) on `/v1/events` and `orchidctl events`, and
  `orchid bench` reports them apart from unscoped edits. Review hardening: one NUL-delimited, rename-safe diff for the gate and the verifier, a case- and nesting-proof `never` floor, amendments bound to the candidate sha, approvals re-checked against the task state and current policy when committed, the T3 prompt only when enabled, exact-path bench comparison. Second review round: an owner's approval is re-checked inside the write transaction against the freshly read policy and the exact row (compare-and-set), and is bound to the candidate sha (a moved worktree voids it, never strands the task); the scope diff passes `--ignore-submodules=none` so a changed gitlink cannot be hidden by configuration and keeps raw non-UTF-8 bytes distinct from literal escapes; deny matching is case-insensitive per character without length-changing folds, and the contract's `prohibited_files` stay root-anchored; policy patterns reject control characters and Unicode line separators before trimming. Third review round: a gate lives exactly as long as its attempt's `SELF_TEST` (leaving it any other way, such as cancel, stop or a recovery block, denies the open amendment in the same transaction with rule `void:task_<state>`, so an earlier attempt's gate can no longer be approved into a later attempt's scope or make `serve --loop` treat a later attempt as waiting); no gate is opened for a task that left `SELF_TEST` while the gate decided; start-up recovery closes a waiting gate whose candidate did not survive the restart (`void:candidate_drift` / `void:candidate_unavailable`) instead of leaving the task waiting on an answer that could never be applied, and never applies a queued answer itself. Fourth review round: a policy decision is re-made inside the write transaction that records the amendment, against the standing policy read at that moment and the task's stored amendments, so a `never` path or cap added, an `auto_approve` removed or the feature switched off between the gate's decision and its commit denies the request (`void:scope_amendment_disabled` when off) or sends it to the owner instead of auto-approving it under the old policy; `orchidctl recover --json` reports `changed: true` when it closed a gate; replaying the owner's rejection of a gate the supervisor had already closed (a void, recovery) answers `refused` with the closing rule instead of "denied by the owner". Contract change is additive in v1 (consumers MUST ignore unknown event types and optional fields; emitted only for opted-in projects): three output-only event types,
  an optional `reason_code` on `approval_required`, new examples and `validate_examples.py` coverage. Off unless the policy
  has the section.
- Fix: a T3 review chain of more than 15 reviewers (last resort included) is refused when the engine starts. Before,
  a review step whose reviewers were all at their limits could run out of slots and raise instead of blocking.
- T3 engine reviewer chain: `[t3.roles.review]` takes an ordered `candidates = [{instance_id, model}, ...]` list (the
  single `instance_id`/`model` form still works as a chain of one; with neither, every instance of another
  `provider_family`, in declaration order). Each review step takes the first ready candidate (adapter preflight passes,
  the standing policy allows it, its availability-tracker limit has reset) and, when a review ends in a usage limit, falls
  over to the next candidate in the same step without spending a task retry or blocking (each candidate at most once per
  step). `same_model_last_resort` (default `true`) lets the implementer's own model review in a new thread when nothing
  else is ready, recorded as `independence = "same_family_last_resort"` in the selection record and `review.json` and
  shown in the task's events; with no reviewer at all the task blocks with `no_reviewer_available[:retry_at=...]`. The
  chosen reviewer is recorded before dispatch, so a restart resumes the same one. `orchidctl serve` prints the chain.
- `[t3] accepted_server_versions`: the exact T3 Code versions the owner approved (default: the built-in pin `0.1.13`;
  `MAJOR.MINOR.PATCH[-pre][+build]` only, no wildcards such as `0.1.x` or ranges; an empty list is refused), so an
  auto-updated T3 Nightly can be approved without a code change. The version is checked on every connection, reconnects
  included. A T3 engine failure now records its safe code and bounded detail in `execution-result.json` (`failure_reason`,
  `failure_detail`) and in the BLOCKED reason `orchidctl events` prints, e.g.
  `provider_provider_failed:needs_human:t3_version_not_pinned server_version=0.1.15-nightly.20261205.5786` (a reported
  version that is not an exact version, or overlaps the bearer token, is recorded as `unrecognized`). Other providers'
  results and reasons are unchanged. The T3 engine names the run in every `run.interrupt` (`runId` is required by T3
  0.1.15), interrupts every live run of the thread, and confirms a stop only when all runs are terminal. Finishing and
  stopping are judged by one strict reading of the thread: every subscription (reconnects included) starts from a full
  snapshot instead of a replay from the stored cursor, and a run without an id, two entries for one run, an unknown status
  or an out-of-sequence event make the thread "may still be running" instead of being skipped. A missing attempt record,
  or a final record written by an earlier version, is never taken as proof that a thread stopped. A BLOCKED reason after
  the last retry (`retry_exhausted:...`) also carries the T3 code. Accepted versions follow semver numbering (`01.2.3` is
  refused). A thread is taken as finished or stopped only once it is settled: every run terminal, no background work T3
  waits on, nothing received left unread, quiet for a moment, and confirmed by a second full snapshot at the same sequence
  (0.1.15 sends events created right after a snapshot only after it). T3's `continueThreadsAfterServerUpdate` (on by
  default in 0.1.15) is refused like snooze and auto-resume. Stop records written by an earlier Orchid are confirmed again;
  `confirm_stopped` ignores an attempt record bound to another attempt; a launch lost in transit no longer blocks the task
  for good; queued runs are cancelled instead of interrupted; a BLOCKED reason names `remote_run_unconfirmed`.
  Background work a finished worker leaves behind that T3 does not wait on (a dev server) is stopped with `thread.stop`
  once the report is in, instead of hanging the attempt; a stop or recovery that finds every run settled but background
  work, subagents or delegated tasks left sends `thread.stop` instead of nothing. A decline carries feedback only where T3
  0.1.15 takes it (Claude approvals with `supportsFeedback`), so Codex, ACP and question declines are no longer refused
  until the approval timeout. Idle compaction "before the cache expires" (T3 dispatches `/compact` into idle Claude
  threads by itself) is refused (`t3_idle_compaction_enabled`). An approval answer T3 refused (or one recorded with
  feedback T3 would refuse) is sent again under a new commandId instead of the one T3 keeps refusing as previously
  rejected, so the answer lands instead of the run being stopped at the approval timeout; the prompt does the same only
  when T3 proves its commandId rejected. A queued run is cancelled (not interrupted) when an attempt is aborted, derived
  commandIds stay within 128 characters for long execution ids, and idle compaction is judged on enabled instances only.
- `orchidctl serve --loop --t3-config FILE` selects the T3 Code engine ([docs/T3_ENGINE.md](docs/T3_ENGINE.md)): a `[t3]` config
  binds a declared instance and model to each role (`[t3.roles.implementation]`, `[t3.roles.review]`, different provider
  families required), takes the scoped session token from `$ORCHID_T3_TOKEN` (or `token_env`) or a 0600 `token_file` (never
  the config file; the variable is removed from the environment after start-up), accepts a non-loopback URL (plain `ws://`
  only with `allow_plaintext_network = true`), maps Orchid projects to T3 projects, and refuses `require_server_config =
  false` so the version pin and the auto-routing/auto-resume refusal always run. Unknown `[t3]` keys are now refused.
  Without `--t3-config`, `serve` is unchanged.
  Hardened after review: the provider call must be inside the project's standing policy before any T3 connection; no
  launch, prompt or approval answer after a timeout or cancellation; an attempt whose thread may still run is `UNCERTAIN`
  and blocks the task; restart recovery and owner `retry` confirm a T3 worker stopped (interrupting it) before cleaning up
  or starting another, and keep the task `BLOCKED` with its checkout otherwise; a reused thread or cached report must
  match the attempt's checkout and T3 project; approval decisions are persisted and replayed unchanged; the WebSocket
  ignores ambient proxies; a missing `serverVersion` is refused; provider families compare case-insensitively; API-billed
  T3 instances are refused for now.
  The remote-run record is written before `launchThread` (nothing is launched if it cannot be), lost thread ids are found
  again by the deterministic launch `commandId`, recovery keeps any checkout whose T3 worker is not confirmed stopped and
  also covers `REVIEW`, cancelling interrupts the task's T3 worker, and `revise` waits like `retry`.
- Per-task dollar budget (roadmap Phase 2; [docs/BUDGET.md](docs/BUDGET.md)): the submission's `budget.usd`, capped by the
  standing policy's `budget.max_usd_per_task`, plus an optional per-project `budget.max_usd_per_day`. Spend is summed from the
  durable provider-reported `cost_recorded` events; before every paid dispatch the supervisor refuses when it is used up
  (or, where a provider gives an estimate, cannot cover the next call) and moves the task to `BLOCKED` with a
  `budget_exhausted` reason (`reason_code: "budget_cap"` on `/v1/events`). Providers that report no dollars are never blocked.
  The contract is unchanged.
- Provider limits resume by themselves under `orchidctl serve --loop` (roadmap Phase 1 exit criterion): the loop wakes
  `PROVIDER_WAIT` tasks once the durable `retry_at` (plus the stored probe jitter) has passed and never before, with no provider
  call or probe in between; a task still limited after `max_provider_resumes` resumes or parked longer than
  `provider_wait_deadline` becomes `ESCALATED`; `RETRYABLE` tasks are retried after a backoff within their retry budget. The
  `retry` action is implemented as intake (migration `0007`, `task_retries`) for `BLOCKED`/`RETRYABLE`; `blocked` events
  for a parked task carry `reason_code` and `retry_at`. Manual runbook in `docs/SUPERVISOR_LOOP.md`.
- `orchidctl serve --loop`: an opt-in, level-triggered supervisor reconcile loop (`docs/SUPERVISOR_LOOP.md`). It picks up
  submitted tasks and pending cancel/revise intake, builds each project's supervisor through `build_supervisor` (policy and
  `context_provider` apply), recovers at start, backs off failing tasks and stops gracefully on SIGTERM. Single host, one task at a time.
- Fix: when every reserved attempt of a required test (`flaky_reruns`) was interrupted before it completed, the gate now fails
  closed with a `test_rerun_verdict` event carrying the reason, instead of raising on every restart and stranding the task.
- `orchid bench run|report|fetch-prs` and the PR replay benchmark harness (`docs/BENCH.md`, new package `src/bench`,
  console script `orchid`). Merged human PRs listed in a JSON task list (schema `orchid.bench.tasks/v1`) are rebuilt as
  tasks from git history: base is the PR's parent, task text is the PR title and body, the diff is withheld, and the PR's
  own test files are the hidden check. Each task runs through the supervisor in `local_ff` mode on a private clone with a
  chosen engine, provider and ContextOS on/off flag, and is scored against a clean checkout: gates passed, hidden tests,
  files edited outside the contract (zero tolerance; `run` exits 3 if one was integrated), diff size and file overlap
  against the human change, regression rate against the base suite, time and cost. `results.json`
  (`orchid.bench.results/v1`) feeds `report.json` and `report.md` per task type, language and size, with a comparison for
  ablations and provider runs. Validated offline with the mock engine on a three-PR fixture repo; no real provider run and
  no spend. Deferred: a built-in real-provider engine, reviewer verdicts and fit score, `orchidctl serve` as the runner.
- Optional `ContextOSProvider` behind the `ContextBuilder` (`docs/CONTEXTOS_PROVIDER.md`), off by default and enabled by a
  `context_provider` section of the per-project standing policy. For a task pinned to `base_sha` it runs `contextos pack`
  (ContextOS deterministic context packs, `contextos.pack/v1`) through a configurable binary, then verifies the whole packet
  in Python against the pinned checkout (canonical bytes, digest, closed schema, blob id and bytes, `fileSha256`, byte range
  and lines, `chunkHash`, exact content, duplicates, request echo) and appends the verified ranges after the mandatory
  content with their hashes in the manifest. Any mismatch, schema error, timeout, non-zero exit or missing binary fails
  closed: no ContextOS context and an explicit `contextos` diagnostic in the packet plus a `context_provider` artifact. With
  the provider off, nothing changes. Tests use a packet recorded from the real ContextOS CLI. Deferred: wiring into
  `orchidctl/service.py`, token recount without `cli_verify`, facts and links.
- `revise` and per-task `pause`/`resume` in the Execution API and `orchidctl` (`orchidctl revise`, `orchidctl pause|resume
  --task`), no longer `501`. `revise {feedback}` is accepted for `DONE`, `BLOCKED` and `ESCALATED` tasks (any other state is
  refused with the allowed states), writes a `task_revisions` intake row and never changes the state itself; the
  supervisor reconciles it into `READY` plus a new `revise` attempt that runs every gate again, with the feedback in the
  worker context as framed untrusted data (`operator_feedback`) and only its digest in events. Pause is a per-task hold
  (`task_holds`): no claim and no new stage for the task, an in-flight attempt finishes its stage and the supervisor stops at
  the boundary. New migration `0005` adds `task_revisions`, `task_holds` and the `api_action_ledger` that makes `revise`,
  `pause` and `resume` idempotent per action id (same key and body replays the stored result; a different body is `409
  idempotency_conflict`). The `MARK_DONE` decision key now includes the attempt number for attempts after the first.
  Contract descriptions and examples updated. Deferred: a real `REVISING` state and revising from the previous candidate.
- Execution API v1 over HTTP (`docs/EXECUTION_API.md`): `orchidctl serve` serves `POST /v1/tasks`,
  `GET /v1/tasks/{id}`, `POST /v1/tasks/{id}/actions`, `GET /v1/events?since=<cursor>` and `GET /v1/capacity` on a
  loopback address only, with a bearer token (token file mode `0600` or `$ORCHID_API_TOKEN`, constant-time compare,
  non-loopback binds and `Host` headers refused). It is a thin layer over the service functions `orchidctl` uses: submit
  writes a `READY` task into intake (idempotent on `correlation_id` + `revision`) and the supervisor reconciles;
  `cancel` goes through the transition table; `approve`, `continue_review` and `retry` answer `501 not_implemented`
  (`revise` and per-task `pause`/`resume` were added afterwards, see above). The contract (`contracts/execution-api.v1.json`) is now `v1`: it gains an
  `error` document, and `orchidctl capacity` prints the `capacity` document. Contract tests check every document the
  CLI and the server emit against the schema and against each other. Standard library only, no new dependency.
- `t3_thread_v1` engine (`docs/T3_ENGINE.md`): runs an attempt as a thread on a T3 Code server over its WebSocket
  orchestration API, behind the provider gateway (the native Codex adapter stays). Launches with an explicit instance and
  model, `approval-required` runtime mode and the attempt worktree (verified after launch, aborted otherwise), follows
  events from a persisted sequence so a restart resumes, answers each approval through the project's standing policy
  (decline on timeout and on anything outside it), collects the `worker_output/v1` report through `outputSchema`, maps
  `usage_limit` and `resetAt` into the tracker under `t3/<instance>/<model>` (so `PROVIDER_WAIT` applies), and records
  per-turn token and cache usage. Refuses to run with load balancing, `snoozeLimitedThreads` or `autoResumeLimitedThreads`
  on. Config-driven capability descriptors per T3 instance keep implementer and reviewer on different provider families.
  Pinned to T3 Code 0.1.13 with a contract-test fixture. Tested against a fake T3 server only; the live checklist is open.
  Adds the `websockets` dependency.
- Durable root by default (`docs/DURABLE_ROOT.md`): state, journals, mirrors, worktrees and logs live under `~/.orchid`,
  overridable by `--root`, `$ORCHID_HOME` or a `root:` key in the host config. Every start checks that the root is
  owned by the current user, mode `0700` or tighter, not an unexpected symlink, not on a temporary or memory-backed
  filesystem and has no replaceable ancestor, and refuses with a stable error code and the remedy otherwise.
  `orchidctl init [--fix-permissions]` creates or repairs it. Explicit `--root`/`$ORCHID_HOME` paths keep working
  wherever they point (owner and mode are still checked; the existing group- or world-writable refusal now also covers
  group- or world-readable).
- Recovery across reboots (`docs/RECOVERY.md`): `orchidctl recover` reconciles tasks, jobs and worktrees after a reboot or
  crash using `reconcile_process_journal` (the `ps` twin on macOS) and a boot marker. A task recorded as `RUNNING` with
  no live job goes to `RETRYABLE` or `BLOCKED` (or is left for the supervisor when a result is persisted); worktrees
  nobody owns are removed or retained and their records closed. Idempotent and journalled. Adds
  `StateStore.set_worktree_status` and `WorktreeManager.retire_execution`.
- Standing per-project execution policy (`docs/POLICY.md`): a durable, validated, journalled record of allowed engines and
  providers, commands and test commands, network policy, maximum runtime, budget and the actions that still need a
  human grant. The supervisor consults it before each provider call and before verification; anything outside it still
  needs a per-call grant. `orchidctl policy show|set|clear` with `--json`. Migration `0004`. No policy means no change.

- `orchidctl`: the Execution API v1 contract as a CLI (`submit`, `status`, `events [--follow] [--since]`,
  `list`, `cancel`, `pause`/`resume`, `provider-wait-tick`), installed as a console script and runnable
  as `python -m orchidctl`. Every command takes `--json`, emits documents that validate against
  `contracts/execution-api.v1.json`, and uses documented exit codes (`docs/ORCHIDCTL.md`). It reuses
  `StateStore` and the existing `provider-wait-tick` implementation; no migration.
- `repo_url` support: Orchid keeps a managed bare mirror per remote under its durable root
  (`~/.orchid/mirrors/<host>/<path>.git`), fetches it before a task is accepted and before dispatch,
  verifies `base_sha` (present after fetch, reachable from `base_ref`) and cuts the task worktree from the
  mirror. URLs are normalised and credentials are stripped and never logged. Local `repo_path` tasks are
  unchanged. `WorktreeManager` accepts a bare repository and an explicit `worktree_root`;
  `TruthSliceSupervisor` takes an optional `mirror_refresh` callback.
- Packaging: `pyproject.toml` now builds with hatchling (`package = true`) so `uv sync` installs the
  checkout editable and provides the `orchidctl` entry point. `jsonschema` joins the dev group for
  contract tests; there is no new runtime dependency.
- Live provider availability and `PROVIDER_WAIT` reconciliation. A per-provider,
  per-account tracker (migration `0003`), limit-signal parsing into `retry_at`, and
  a reconciler that resumes parked tasks after the reset with no human action, never probes
  before `retry_at`, and follows the documented polling and backoff policy. Tested with the
  mock provider and a fake clock (`docs/PROVIDER_AVAILABILITY.md`).
- `provider-wait-tick` state CLI command and `RetryAtElapsedProber`: an idempotent, control-mode-aware
  pass that releases `PROVIDER_WAIT` tasks to `READY` once `retry_at` has elapsed, drivable from
  cron or launchd.
- Design baseline: architecture, task state machine, process model, security
  model, repository layout, and implementation plan. Index:
  `docs/README.md`.
- MVP control-plane foundation: SQLite state, provider-neutral worker gateway
  contracts, and isolated git, tmux, and process managers.
- Deterministic truth slice. A mock worker and an independent mock reviewer
  take a frozen ticket to `DONE` (`docs/TRUTH_SLICE_REPORT.md`). Configuration
  profiles and immutable snapshots drive that path
  (`docs/PHASE1D2_PROFILE_CUTOVER_REPORT.md`).
- Codex CLI adapter, workspace permission profiles, and managed invocation
  plumbing for a single Ubuntu host.
- Candidate capture, admission, and contained completion, with offline runs
  that reach `DONE` (`docs/PHASE2C2_SUPERVISOR_CANDIDATE_COMPLETION_REPORT.md`).
- Bubblewrap 0.12.0 preparation and an owner-run install handoff for
  `/opt/orchid`, plus a dedicated AppArmor profile. Upstream source is not in
  this repository (`docs/PHASE2C2_PATCHED_BUBBLEWRAP_BUILD_REPORT.md`,
  `docs/PHASE2C2_PATCHED_BUBBLEWRAP_INSTALL_HANDOFF.md`).
- Local patches for Codex CLI 0.153.4 under `tools/patches/` (descriptor
  ownership and workspace lock). Codex source is not vendored.
- OpenCode review adapter and a read-only review contract. One real DeepSeek
  review ran and was rejected by that contract
  (`docs/PHASE2D4_INDEPENDENT_REAL_REVIEW_AND_DONE_REPORT.md`).
- Authorized review-only continuation after a blocked review
  (`docs/PHASE2D4_2_REVIEW_ONLY_CONTINUATION_REPORT.md`).
- Durable lifecycle for synthetic runs, including reopen after process exit,
  through `DONE` (`docs/PHASE2D4_3_DURABLE_LIFECYCLE_READINESS_REPORT.md`).
- Open-source baseline: license, contributor docs, security policy, this
  changelog, third-party notices, project metadata, and GitHub CI scaffolding.

### Fixed

- A task integrates into, and in pull-request mode opens its PR against, the branch its own submission names
  (`repo.default_branch`, else `repo.base_ref`), not the branch its project was first registered with. Projects are
  one per normalised remote (mirror, standing policy, budgets, T3 mappings unchanged), so two checkouts of one remote
  on different branches (for example `main` and `org`) used to share the first submission's `default_branch`: a task
  submitted for `org` was integrated onto, or opened its PR against, `main`. `orchidctl.loop.ticket_for` now takes the
  branch from the task's stored submission, the supervisor's authority check compares the repository path and the
  ticket against the task's own contract (it refused a ticket whose branch differed from the project's), a plan's
  tasks inherit the plan's branch and a dependent is released from that branch's tip, and the plan role's mirror check
  counts Orchid's moves of each task's own branch. A revision keeps its task's branch; resubmitting a key with another
  branch stays an `idempotency_conflict`. No migration: the branch is read from the stored `execution_api` submission.
  A submission or plan whose `repo.default_branch` differs from its `repo.base_ref` is now refused
  (`invalid_submission` / `invalid_plan_submission`): a task integrates into the branch it starts from. **Upgrading
  with tasks in flight:** a task whose branch differs from its project's registered `default_branch` and that was
  already driven before the upgrade may hold state taken from the project's branch (an `INTEGRATION` checkpoint, or a
  pull request opened against it; publishing now names the old base and asks for cancel and resubmit). Cancel and
  resubmit such tasks, and compare each mirror's `refs/heads/<default>` with `refs/remotes/origin/<default>` in case
  the old behaviour fast-forwarded it with another branch's work.
- Local fast-forward into a bare mirror whose `HEAD` names the task's branch (a host git with
  `init.defaultBranch=main`) took the checked-out-branch path and failed on `git status` (exit 128), so the task
  stayed in `INTEGRATION`; a bare repository now always integrates with the compare-and-swap `update-ref`.

- `orchidctl serve --loop` robustness. (1) A task whose worker context cannot be built (`ContextBuildError`, for example
  from the ContextOS context path) was left `RUNNING` and retried for ever; after 3 consecutive failures (through the
  usual back-off) the loop now moves it to `BLOCKED` with `context_build_failed: <cause>`, for the owner to fix and
  `orchidctl retry`. (2) A cancel of a task in the loop's error back-off waited for the back-off to end (up to 5 min); a
  pending cancellation now bypasses it. (3) A pass that drove tasks without changing any of them (for example under a
  global `STOP_ALL`, or a revision waiting on a remote worker) started the next pass at once and spun; the loop now
  sleeps `--loop-interval` unless a pass changed a task's durable state, repeats no identical outcome log line, and an
  accepted API submission or action wakes it at once.

- Review reports never go into the reviewed checkout. Each review dispatch, for every provider, writes to a fresh private
  directory the supervisor creates outside every worktree (`<artifact_root>/review-reports/orchid-review-<random>/
  worker-output.json`, directories `0700`, owned by the supervisor's user, never named to the worker); implementation and
  revision keep the ticket's `required_report` path. A ticket whose report path is outside `.orchid/` (e.g.
  `var/reports/<task>.json`) made the T3 reviewer fail with `t3_adapter_error`: the read-only review checkout cannot create
  it; and no path in the checkout is safe anyway, because the repository can track a file, directory or symlink at any name
  (`.orchid` included, possibly pointing outside the checkout) and a reviewer that can run commands could swap a directory on
  the path during the write. `ProviderRequest` accepts an output path outside the worktree only for a review and only in that
  shape (symlink-free, private directories); the T3 engine writes it one component at a time without following a symlink
  and exclusively (`O_EXCL|O_NOFOLLOW`), so a directory swapped after the request was built makes the write fail
  (`t3_output_unwritable`) instead of landing elsewhere. A tracked `.orchid` file or outward symlink no longer crashes or
  strands review dispatch, restart or configured recovery: no review request resolves anything through the checkout. The
  reserved path is persisted with the invocation and recovery reads it from there; a review result saved by an earlier
  version under the ticket's path still recovers where its invocation was bound. Native Codex (whose
  `codex_permissions.py` output-boundary check is part of its qualification binding) refuses a supervisor-area review
  report before launch (`codex_output_path_escape`) instead of writing into the checkout; native Codex reviews are not
  dispatched by the supervisor (`real_review_authorization_contract_unavailable`). The T3 engine names a report location it
  cannot write (`t3_output_unwritable`, `output_error=EACCES`) and records an unexpected exception's type and Orchid code
  location (`exception_type`, `exception_at`, never its message) in `failure_detail` and a warning log line. The T3 review
  prompt carries the trusted test results recorded for the candidate (`trusted_checks`), tells the reviewer not to rerun
  tests (T3 runs Codex in `approval-required` mode under a `readOnly` sandbox that cannot write temporary files) and not to
  report `blocked` for that, drops the commit rules, and suggests inspection commands the shell-wrapper rule accepts
  (`git log <base>..<candidate>`, `git show --stat`, no `%` formats).
- Read-only review output that names the candidate's files or commit is
  rejected instead of accepted as approval
  (`docs/PHASE2D4_1_READ_ONLY_REVIEW_CONTRACT_REPORT.md`,
  `docs/PHASE2D4_INDEPENDENT_REAL_REVIEW_AND_DONE_REPORT.md`).
- Selected-account runtime and socket-probe failures were recorded and
  repaired in the Phase 2D3 reports without treating a blocked trial as
  `DONE`.
- Ubuntu's packaged Bubblewrap was not accepted for the helper after a
  sandbox-setup fix had been reverted. The project moved to a reviewed
  0.12.0 build (`docs/PHASE2C2_BUBBLEWRAP_REQUALIFICATION_REPORT.md`).

### Security

- Tasks submitted through the Execution API (`POST /v1/tasks`, `orchidctl submit`) now go through the supervisor's
  accept step, as plan tasks do. Intake used to move them `DRAFT` → `READY` itself, so the repository checks, the
  ticket artifact and the `high_risk` gate never ran and a `risk: "high_risk"` submission ran without a human. A submit
  now leaves the task `DRAFT` (the returned `task.state`); the accept step moves it to `READY`, to `BLOCKED`
  `high_risk_requires_human` (released only by an owner `retry`; `revise` is refused, and a revision already queued
  when the task reaches the gate is marked `refused` with a `revision_refused` event, so it never runs later as an
  unrequested attempt; migration `0010_revision_refusal.sql`), or to `BLOCKED`
  `repository_check_failed: <cause>` (fix the repository, then `retry` or `revise`). Both `blocked` events carry a
  matching `reason_code`. A task an older intake left `READY` with no attempt and no ticket runs the same checks
  before its first dispatch, so an existing `high_risk` task stops at the gate.
- Standing-policy commands are now checked past their allowed prefix (`policy/arguments.py`). An entry such as
  `git diff` or `python3 -m pytest` no longer approves `git diff --output=<path>` (writes anywhere),
  `python3 -m pytest -p <plugin>` (imports code by name) or `cat ~/.ssh/id_rsa`. git uses a per-subcommand allowlist of
  exact option spellings for `status`, `diff`, `log`, `show`, `add`, `commit` and `rev-parse` (abbreviations such as
  `--outp` are not on it) and refuses every global option except `--no-pager`/`-P` and a few pathspec/locking flags;
  pytest uses a denylist (`-p` except `-p no:<name>`, `-c`, `-o`, `--rootdir`, `--confcutdir`, `--pyargs`, `--pdbcls`,
  any `@file` argument including option values such as `-k @args`, module-importing `-W` categories, and file-writing
  options outside the worktree); file readers (`ls`, `cat`, `head`, `grep`, `rg`, `find`, ...) refuse paths outside
  the worktree, `rg --pre`/`--hostname-bin`, `find -exec`/`-delete`, list-file options (`--files0-from`, `file -f`,
  `tree --fromfile`), symlink-following recursion (`grep -R`, `rg -L`, `find -L`/`-follow`, `du -L`, `tree -l`,
  `ls -L`) and `tree -o`/`-R`. grep and rg value-taking options are modelled per tool, so `-drecurse` or `-tmake` no
  longer pass for `-e` and hide the path after them, and find's leading options (`-s`, `-E`, `-f <path>`, `-O3`, ...)
  no longer hide the starting points.
  The T3 approval gate passes the attempt worktree, so symlink escapes are caught there; verification test commands
  are checked lexically. New reason codes: `command_option_not_allowed`, `command_path_outside_worktree`. A risky
  option written into the policy entry itself still matches as written. Other commands keep prefix matching.
- Codex sandbox probes found workspace-write reads outside the worktree and an
  inherited environment variable. Write-enabled autonomous Codex stayed
  unqualified at that checkpoint (`docs/PHASE2A_CODEX_SECURITY_REPORT.md`).
- Later host qualification bound a patched Codex CLI, Bubblewrap 0.12.0, and
  the dedicated AppArmor profile. See `SECURITY.md` for what that does and
  what it does not do. No real model-written change has reached `DONE`.

[Unreleased]: https://github.com/siddharthakatiyar/orchid/commits/main
