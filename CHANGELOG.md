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
  `orchid bench` reports them apart from unscoped edits. Review hardening: one NUL-delimited, rename-safe diff for the gate and the verifier, a case- and nesting-proof `never` floor, amendments bound to the candidate sha, approvals re-checked against the task state and current policy when committed, the T3 prompt only when enabled, exact-path bench comparison. Second review round: an owner's approval is re-checked inside the write transaction against the freshly read policy and the exact row (compare-and-set), and is bound to the candidate sha (a moved worktree voids it, never strands the task); the scope diff passes `--ignore-submodules=none` so a changed gitlink cannot be hidden by configuration and keeps raw non-UTF-8 bytes distinct from literal escapes; deny matching is case-insensitive per character without length-changing folds, and the contract's `prohibited_files` stay root-anchored; policy patterns reject control characters and Unicode line separators before trimming. Contract change is additive in v1 (consumers MUST ignore unknown event types and optional fields; emitted only for opted-in projects): three output-only event types,
  an optional `reason_code` on `approval_required`, new examples and `validate_examples.py` coverage. Off unless the policy
  has the section.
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

- Codex sandbox probes found workspace-write reads outside the worktree and an
  inherited environment variable. Write-enabled autonomous Codex stayed
  unqualified at that checkpoint (`docs/PHASE2A_CODEX_SECURITY_REPORT.md`).
- Later host qualification bound a patched Codex CLI, Bubblewrap 0.12.0, and
  the dedicated AppArmor profile. See `SECURITY.md` for what that does and
  what it does not do. No real model-written change has reached `DONE`.

[Unreleased]: https://github.com/siddharthakatiyar/orchid/commits/main
