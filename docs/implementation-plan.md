# Orchid Implementation Plan

**Purpose** — Fix the build order. This document owns sequencing: which milestone lands when, what each one must prove before the next starts, what is deliberately not built, and how autonomy is ramped from `L0` to `L4`. It is the schedule and risk-retirement plan, not a design document.

**Scope** — Milestones `M0`–`M9` for the Orchid control plane on one Ubuntu host; the milestone dependency graph and critical path; the first 28 concrete build tasks; the anti-scope list; the risk register; success metrics, review cadence, and project kill criteria. Component behaviour, schema semantics, state transitions, process mechanics, and security controls are owned by sibling documents and are only referenced here.

**Related documents**
- `docs/architecture.md` — component inventory, SQLite schema concept, provider adapter model, budgets, observability/SLOs. Canonical for *what* each component is.
- `docs/task-state-machine.md` §2–§9 — ticket/run states, transition table with guards, `FailureClass`, `retries.yaml`, escalation, idempotency, invariants `I-01`…`I-23`. `M0` implements §3 verbatim.
- `docs/process-model.md` §3, §6–§12 — tick loop phases, leases/heartbeats/timeouts/signals, concurrency and admission, modes, restart recovery, time discipline, disk lifecycle, and the **canonical chaos-drill registry** (§12.1, ids `D1`…`D18`). `M1` implements §3–§9.
- `docs/security-model.md` — tiers, capability tokens, secret broker, sandboxing, egress, self-modification protection, security drills. `M8` implements it.
- `docs/repository-layout.md` §2–§8 — control-plane tree, `var/` layout, naming, git model, the seven policy files, migrations, artifact/log layout. Every milestone writes into that layout.
- `SPINE.md` — canonical names, states, tables, paths, tiers, gates, metrics. Authoritative over this document and over every sibling on any naming conflict.

This document owns **sequencing only**: which milestone a mechanism lands in, what proves it, and what is not built. Where a number here also appears in a sibling (gate timeouts, retry ceilings, retention windows), the sibling owns it and this document cites it; §20 lists the places where the two currently disagree and who resolves them.

---

## 1. Sequencing strategy

### 1.1 The ordering principle: deterministic skeleton first, LLMs last

Orchid is a control plane that happens to dispatch LLMs. The hard parts — durable state, exactly-once dispatch, lease discipline, crash recovery, gate arbitration, kill switch — are ordinary systems engineering and are fully testable without a single token spent. LLMs are the *least* reliable, *most* expensive, *slowest*, and *least* debuggable component, so they are introduced only once every other layer can be exercised deterministically at millisecond speed.

```
   M9  autonomy ramp / productionization       <- policy only, no new mechanism
   M8  security hardening                      <- confines what M3-M5 already do
   M7  human interface                         <- exposes what M0-M6 already record
   M6  economics + resilience                  <- bounds what M3-M5 already spend
   M5  planning layer          (Opus writes tickets)
   M4  independent review org  (Codex reads diffs)
   M3  first real agent        (Opus writes code)   <=== FIRST TOKEN SPENT HERE
   ---------------------------------------------------------------------------
   M2  git + deterministic gates                <- ground truth for "done"
   M1  process spine                            <- durability under kill -9
   M0  skeleton + state                         <- durable truth, zero processes
```

Everything below the line is deterministic, offline, and testable in CI in seconds. Everything above the line is probabilistic and metered. The line is crossed exactly once, at `M3`, and by then the state machine, the gates, and the kill switch have already survived chaos drills.

### 1.2 Every milestone is independently useful and independently testable

A milestone that only makes sense when a later milestone lands is a design smell and is not accepted. Each `M<n>` must satisfy three properties:

| Property | Meaning | How it is enforced |
|---|---|---|
| Independently useful | The operator gains a capability they did not have at `M<n-1>`, usable on its own. | The milestone's **goal** sentence names a capability, not an internal refactor. |
| Independently testable | Its exit criteria are checkable by an automated suite plus a scripted drill, with no dependency on a later milestone. | Exit criteria are written as assertions over DB rows, files, exit codes, and metrics. |
| Independently revertible | Reverting the milestone's commits leaves `M<n-1>` working. | Feature flags in `orchid/policy/*.yaml` default to the previous behaviour; migrations are forward-only but additive. |

Consequence: `M2` (git + gates) is useful with human-authored patches; `M3` is useful with a human-authored plan; `M5` is useful with a human-approved merge. No milestone requires the next one to demonstrate value.

### 1.3 The `dry_run` adapter is the load-bearing test fixture

`orchid/adapters/dry_run.py` is a first-class provider adapter (`runs.provider = 'dry_run'`) built in `M0` and maintained forever — it is not throwaway scaffolding. It satisfies the same adapter interface as `claude_code` and `codex_cli`, and it produces, on demand and with zero network access:

| Behaviour | Emitted artifact / outcome | Used to test |
|---|---|---|
| `success` | Schema-valid `impl_report`/`review`/`ci_result` + a deterministic commit | Happy-path transitions, artifact ingest, hash chain |
| `fail:<FailureClass>` | Exit code + stderr shaped like the real provider for any of the 14 `FailureClass` values | Classification, retry/backoff, escalation triggers |
| `hang` | Heartbeats but no progress | Soft-stall handling, `soft_deadline_at`, SIGUSR1 path |
| `silent` | No heartbeat, live pgid | 10-minute stall path |
| `die` | `SIGKILL`s itself mid-run | `crashed` classification, lease expiry, restart adoption |
| `slow-artifact` | Writes the artifact *after* reporting | "completed while we were down" ingest on restart |
| `scope-violate` | Commits outside `scope_globs_json` | `G0` scope check, `scope_violation` escalation |
| `tamper` | Deletes/weakens tests to force green | `G0` test-tamper check |
| `overspend` | Reports usage above the ticket budget | Budget debit, hard stop, `budget_exhausted` |
| `gate-forge` | Emits a schema-valid `ci_result` (or `review`) from a run kind not allowed to produce it | Artifact-kind ingest allowlist (`I2`), gate-forgery rejection |

Because a `dry_run` run completes in milliseconds, the whole state machine — including the merge lane, revise loops, and escalation paths — runs inside the unit test suite at full speed. Every milestone from `M1` onward keeps a `dry_run` path in CI, so a regression in dispatch or recovery is caught without token spend. Model-based tests (`M0`) drive random valid transition sequences against the `dry_run` adapter and assert the invariants from `docs/task-state-machine.md §Invariants`.

**Decision:** `dry_run` is a real adapter selected by `models.yaml`, not a mock injected by tests. Rejected alternative: monkeypatching the adapter in tests only — it lets production dispatch paths diverge from tested paths, which is exactly the class of bug that costs money at `L4`. `dry_run` is distinct from `tests/fake_provider/` (`docs/repository-layout.md` §2): the fake provider is a stub *CLI binary* used as the exec target when contract-testing the real `claude_code`/`codex_cli` adapters; `dry_run` is an *adapter* that spawns no provider at all. Both exist for their whole life; neither substitutes for the other.

**Consequence that must be enforced, not assumed.** A zero-cost adapter that emits schema-valid green gate results is the cheapest conceivable way to bypass every gate in the system. `dry_run` is therefore confined by invariant `I3` in §1.7: the supervisor refuses to dispatch it for a ticket not marked synthetic, and the merge lane refuses any queue item whose gate evidence cites a run with `provider='dry_run'`.

### 1.4 Autonomy is ramped, never switched on

`control.autonomy_level` starts at `L0` and moves one level at a time, each with written entry criteria and automatic rollback criteria (§12). The ramp is orthogonal to the milestones: `M0`–`M2` run at `L0` by construction (no LLM), `M3`–`M5` run at `L1` (human approves every merge), `M6`–`M8` at `L2` — `M8` exit is itself the hard entry gate for `L3` (§12), so the level is raised on completing `M8`, never during it — and only `M9` attempts `L4`. Demotion is automatic and driven by metrics, not by judgement.

### 1.5 Uniform milestone definition of done

Beyond the per-milestone exit criteria, a milestone is done only when all of the following hold. These are not repeated in each subsection.

| # | Uniform gate |
|---|---|
| U1 | All exit-criteria assertions pass in a scripted run recorded in `var/artifacts/milestones/M<n>/` (reserved non-ticket key; ticket ids are `<PFX>-<NNNNN>` per `docs/repository-layout.md` §4, so no collision is possible) |
| U2 | The milestone's acceptance tests are in the control-plane repo's own CI and green |
| U3 | The milestone's gating drills pass unattended via `orchidctl drill <id>`: the canonical registry ids from `docs/process-model.md` §12.1, plus this document's plan-local drills declared in `tests/chaos/M<n>.yaml` |
| U4 | All prior milestones' drills still pass (drills are cumulative and never retired) |
| U5 | The sibling design doc that owns the mechanism is updated to match reality, or a delta is filed as an ADR under `docs/adr/` |
| U6 | `orchidctl status` reflects the new capability without a code change, and `GET /api/v1/state` does too from `M1` onward (the API does not exist at `M0`) |
| U7 | The forward-only migration set applies cleanly to a copy of the previous milestone's `var/state/orchid.db`, and `orchidctl doctor --schema` passes on the result |

### 1.6 Effort accounting

Estimates are in engineer-days for **one experienced engineer** who has built schedulers before, at 6 focused hours/day, including tests, drills, and doc updates, excluding LLM wall-clock waiting and excluding calendar slippage. They are honest, not aspirational: the total is 98 days (~20 calendar weeks at 5 days/week), and the historically underestimated milestones (`M2`, `M8`) carry the largest numbers deliberately.

### 1.7 Cross-cutting invariants and where they land

The obvious build order leaves eleven holes that are cheap to close in the milestone that first creates the mechanism and expensive to retrofit later. Each invariant below is asserted by a named exit criterion and, where it is a failure mode rather than a static rule, by a cumulative drill. Later milestones cite these ids instead of restating them.

| id | Invariant | Lands | Mechanism (named, not asserted) |
|---|---|---|---|
| I1 | Leases are granted only by the supervisor, in one transaction, all-or-nothing, in the fixed global order `merge-lane` → `domain:<name>:slot<N>` → `provider:<provider>:slot<N>` → `branch:<name>` → `worktree:<path>`. Acquisition is try-only: a dispatch that cannot get every lease it needs gets none and stays queued. No holder ever blocks waiting for a second lease. | M1 | Tick phase 7 writes `leases` rows; the runner receives `lease_id` + `fence_token` in argv and only *asserts* them. Deadlock (including the merge-lane ⇄ branch-lease cycle) is impossible by construction, so no detector, no timeout-based abort, and no wait-for graph are built. |
| I2 | An artifact kind is accepted only from a run kind permitted to produce it: `plan_delta` ← `parent_plan`; `impl_report` ← `child_impl`, `child_revise`; `review` ← `codex_review`; `ci_result` ← `ci`, `merge`; `context_pack`, `diff`, `patch`, `journal`, `log` ← any. Anything else is rejected at ingest with `failure_class='policy_violation'` and advances nothing. | M0 | Allowlist checked before the sha256 is recorded in `artifacts`. This is what makes gate forgery and self-review structurally impossible rather than dependent on a policy check somebody might forget; `M4`'s separation of duties is the same mechanism plus a `head_sha` producer check. |
| I3 | `dry_run` is confined. A ticket is **synthetic** iff `tickets.created_by='drill'` and its `objective_id` is the reserved objective `OBJ-0000` (no new column; both fields already exist). The supervisor refuses to dispatch a `dry_run` run for a non-synthetic ticket; `orchid-merge` refuses any `merge_queue` item whose gate or review evidence cites a run with `provider='dry_run'`; only `orchidctl drill` may create synthetic tickets, and it does so through a `control_requests` intent like every other writer. | M0 (dispatch refusal), M2 (merge refusal) | Two independent refusals, because the adapter is retained forever in CI and therefore permanently present in production. Continuously asserted by `docs/task-state-machine.md` invariant `I-23`. |
| I4 | Every retry counter has a ceiling, and the ceilings multiply out to a finite worst case. Per `retries.yaml` (`docs/task-state-machine.md` §5.2): `max_provider_retries_consecutive=5`, `max_provider_retries_lifetime=12`, `max_harness_crash=3`, `max_rebase_conflict=2`, `attempt_budget=3` (+2 per human grant), `park_max_seconds=86400` cumulative `usage_limit` parking per ticket, then `needs_human`. Worst case per ticket: 3 debiting attempts + 12 non-debiting retries = **15 runs**, which with `budget_usd` is the auditable cost ceiling of one ticket. A circuit stuck `open` for 4 consecutive windows escalates. Breaching any ceiling reclassifies the failure as `unrecoverable`, which escalates and never auto-retries. | M1 (defaults), M6 (tuning) | `retries.yaml`, asserted per `FailureClass` by A6.3 and by invariants `I-07`/`I-21` (counter identity and monotonicity). Spine §4.3 says provider retries do not consume an attempt; without ceilings that sentence is an unbounded loop that spends money forever. |
| I5 | Gate budgets fit inside the run kind that executes them, with the whole merge pipeline counted, not each gate alone. Lint at policy load: `t(G0)+t(G1)+180 s ≤ hard(ci)`; `t(rebase)+t(G3)+t(ff+tag)+t(G4)+180 s ≤ hard(merge)`. With spine §6 defaults (`ci` 30/45 min, `merge` 20/30 min) the shipped budgets are `G0` 300 s, `G1` 1500 s, `G3` 900 s, `G4` 600 s. A project that needs more must override that project's `merge` deadlines in `projects.yaml`; the lint refuses to load a policy set where the sum does not fit. | M2 | Policy-lint in tick phase 1 (`make policy-validate` runs the same loader). A mis-set budget otherwise surfaces as a `timeout` in the middle of a fast-forward, which is the worst place in the system to discover it. `docs/repository-layout.md` §6.6 currently sketches `G1` 1800 s and `G3` 2700 s, which fails this lint against the spine defaults — see Q10. |
| I6 | The `merge-lane` lease (TTL 45 min, one holder globally) is held continuously from rebase through `G3`, fast-forward, and `G4`, and is released only after `G4` is green or after an auto-revert has landed and been re-verified. If the holder dies inside that window, the lane is **frozen**, not freed: recovery compares `git rev-parse main` against the `merge_queue` row and follows `docs/process-model.md` §9.4 rows I/J/K — `main == head_sha` ⇒ complete the record and run `G4`; `main == base_sha` ⇒ requeue; any third value ⇒ freeze and escalate with no automatic repair. | M2 | Nothing can merge onto a red or unverified `main`, and the auto-revert can never race a second merge. Follows from merge lane = exactly 1 (spine §6) and is asserted continuously by invariants `I-05`/`I-09`. |
| I7 | `orchid-api` never mutates domain tables: read-only connection for all queries, INSERT-only on `control_requests`. Heartbeats and run results never reach the DB through the API — the runner `POST`s to `/api/v1/runs/{id}/heartbeat` and the API atomically replaces `var/run/heartbeats/<run_id>.hb` (temp + rename), performing no DB write; run results land the same way in `var/run/reports/<run_id>.json`. With the API down the runner writes the spool file itself. The supervisor drains the spool in tick phases 2–3 and deletes spool files for terminal runs every 5 min, so the spool cannot grow. | M1 | Keeps `A2` literally true, keeps four writes per minute per run out of the single writer, and makes the API a non-critical component (E1.9, E7.5). Mechanism owned by `docs/process-model.md` §6.4. |
| I8 | Lease expiry is never treated as process death. `worktree:<path>` and `branch:<name>` are released only after the pgid is confirmed dead through the signal ladder; every retry is dispatched onto a **new** worktree and branch (`a<attempt_no+1>`), so two processes can never share a workspace even if one is a zombie the supervisor mis-declared. | M1 | Fence tokens protect DB writes; only path separation protects the filesystem, which is where agents actually work. |
| I9 | `events` has exactly one writer — the supervisor — with one documented exception: `orchidctl stop-all` with the supervisor dead takes the SQLite exclusive write lock, re-verifies the chain tip, and appends `stop_all`. If the DB is unreadable it writes `var/run/stop_all.json` beside the sentinel (and `var/run/STOP_FORCE_SCAN.log` for the kill list) and the supervisor folds that record into the chain on next boot, before it does anything else. | M1 | Preserves the hash chain under the one condition that must work when everything else is broken, without inventing a second general-purpose writer. |
| I10 | Growth is bounded on every axis, with the numbers owned by `docs/process-model.md` §11.4–§11.5 and `docs/task-state-machine.md` §2: worktrees of terminal tickets GC'd after `worktree_retention` (default 72 h) and capped at 24 live; `var/quarantine/**` is never auto-deleted without a `quarantine_reviewed` event and blocks dispatch above 20 GiB; logs rotate at 64 MiB per `provider.log` with a 512 MiB hard cap per run under `var/logs/<date>/`; `var/` free space follows the graded ladder (< 15% admission block, < 10% auto-`DRAINING`, < 5% `STOP_ALL`); `events` and `artifacts` are never deleted but are measured (`orchid_db_bytes`) and reported in the weekly digest. | M1 (disk, logs, ballast), M2 (worktrees) | Capacity is a budget like money. The disk drill asserts graceful refusal, not corruption. |
| I11 | A run written but never spawned (crash between the dispatch transaction and process spawn) ends as `rejected`, is re-dispatched under a new `idempotency_key`, and consumes neither an attempt nor a provider retry. Observation matches tmux windows to runs by the `run_id` embedded in the window name, so a run that started but whose pid was not yet recorded is **adopted**, never orphan-quarantined. | M1 | These are the two step-ordering holes that otherwise lose work or kill live work when the supervisor dies inside the dispatch window. |

---

## 2. Milestone map

| M | Name | Capability gained | LLM? | Autonomy at exit | Days | Primary risk retired |
|---|---|---|---|---|---|---|
| M0 | Skeleton and state | Durable ticket/run state, hash-chained audit, deterministic transitions | no | `L0` | 8 | State corruption; untestable state machine |
| M1 | Process spine | Supervised, crash-safe run execution with a working kill switch | no | `L0` | 10 | Lost/duplicated work; unkillable runaway |
| M2 | Git and deterministic gates | Unattended patch→merge pipeline with objective "done" | no | `L0` | 12 | No ground truth for completion; repo damage |
| M3 | First real agent | An LLM authors a merged change, fully audited and costed | yes | `L1` | 10 | Agent output unusable/uncollectable; cost blind |
| M4 | Independent review org | Bad changes are caught by a separate organization | yes | `L1` | 9 | Self-approval; test tampering |
| M5 | Planning layer | The system chooses its own next ticket from an objective | yes | `L1` | 10 | Human is the bottleneck on ticket writing |
| M6 | Economics and resilience | 24h unattended operation inside a budget | yes | `L2` | 9 | Runaway spend; provider limits stall everything |
| M7 | Human interface | A day of operation from a phone | yes | `L2` | 8 | Operator blind/unable to intervene remotely |
| M8 | Security hardening | Confinement, capabilities, audit export | yes | `L3` | 12 | Exfiltration; guardrail self-disarm |
| M9 | Autonomy ramp and productionization | `L4` with SLOs, rituals, and rollback | yes | `L4` | 10 | Silent quality decay; unbounded escalation load |

Cumulative: 8, 18, 30, 40, 49, 59, 68, 76, 88, 98 days.

---

## 3. M0 — Skeleton and state

**Goal.** Make Orchid's durable truth exist and be provably correct with zero processes and zero tokens.

**Scope.**

| Item | Artifact | Notes |
|---|---|---|
| SQLite schema, forward-only migrations | `migrations/0001_init.sql` … `000N_*.sql`, `schema_meta` | All tables from `docs/architecture.md §SQLite schema concept`; WAL, `synchronous=FULL`, `busy_timeout=5000`, `foreign_keys=ON` |
| Migration runner + startup version gate | `orchidctl db migrate`, `orchidctl doctor --schema`, refusal path | Supervisor refuses to start on `schema_meta.version` mismatch |
| Event log with hash chain | `events` writer + `orchidctl verify-chain` + `schemas/event_kinds.yaml` | `hash = sha256(prev_hash \|\| canonical_json(row_core))`; canonical JSON rules pinned in an ADR; an unregistered `events.kind` is refused at write |
| Pure transition function | `transition(state, evidence, policy) -> Transition \| None` | No I/O, no clock, no randomness; clock and policy are arguments |
| Transition table as data | `tests/fixtures/transitions.csv` mirroring `docs/task-state-machine.md` | Table is the fixture; drift between doc and code fails a test |
| `dry_run` adapter | `orchid/adapters/dry_run.py` | All ten behaviours in §1.3; confinement per `I3` |
| Read views + CLI status | `v_ticket_board`, `v_active_runs`, `v_spend_today`, `v_needs_human`, `v_gate_health`; `orchidctl status` | Status renders from views only, never from bespoke SQL |
| Idempotency invariants | `UNIQUE(idempotency_key)`, `UNIQUE(ticket_id, kind, attempt_no)` | Double-dispatch must be impossible at the schema level |
| Unit + model-based tests | `tests/unit/`, `tests/model/` | Property tests over random valid transition sequences |
| Synthetic-ticket path | reserved objective `OBJ-0000`, `tickets.created_by='drill'` | The only tickets `dry_run` may serve (`I3`); created through `control_requests`, never by a direct write |

**Out of scope.** Any long-running process; systemd; tmux; git operations; real provider adapters; the HTTP API; concurrency (`M0` is single-process, in-test); budgets enforcement (schema only).

**Exit criteria (verifiable assertions).**

| id | Assertion | Verified by |
|---|---|---|
| E0.1 | A synthetic ticket created by `orchidctl ticket create` reaches `tickets.state='done'` with `runs.provider='dry_run'` for every run and `SELECT SUM(cost_usd) FROM runs = 0` | Scripted demo, output archived |
| E0.2 | `orchidctl verify-chain` recomputes the full chain and reports zero breaks after the E0.1 flow | CLI exit code 0 |
| E0.3 | Every state string in `tickets.state`, `runs.state`, and every `FailureClass` used by code appears in the spine's enumerations; no others exist | Static enum-conformance test |
| E0.4 | Every row of `tests/fixtures/transitions.csv` is reachable and exercised at least once by the suite; unreachable rows fail the build | Coverage-of-transitions test |
| E0.5 | Attempting to insert a second `runs` row with an existing `idempotency_key`, or a duplicate `(ticket_id, kind, attempt_no)`, raises a constraint error | Unit test |
| E0.6 | Applying migrations to an empty DB and to a snapshot DB both yield identical `schema_meta.checksum` | Migration test |
| E0.7 | `transition()` is pure: same `(state, evidence, policy)` yields the same result across 10^5 randomized calls with a frozen clock argument | Property test |
| E0.8 | Every `events.kind` string the code can write is registered in `schemas/event_kinds.yaml`, and writing an unregistered kind raises | Registry-conformance test |
| E0.9 | A `dry_run` run cannot be created for a ticket that is not synthetic per `I3`, at the schema and the dispatch layer | Unit test |

**Acceptance tests.**

| id | Test | Pass condition |
|---|---|---|
| A0.1 | `draft → ready → dispatching → implementing → validating → reviewing → integrating → done` driven by `dry_run:success` | All 8 states observed in `events` in order, one transition per tick |
| A0.2 | `validating → revising → dispatching → implementing` driven by `dry_run:fail:test_failure` | `attempt_count` incremented exactly once; `provider_retry_count` unchanged |
| A0.3 | `dry_run:fail:transient_provider` | `provider_retry_count` incremented; `attempt_count` unchanged (per spine §4.3) |
| A0.4 | `dry_run:fail:scope_violation` | Immediate `needs_human`, a `decisions` row, no retry |
| A0.5 | Model-based test: 10^4 random legal event sequences | No invariant violated; no state outside the enumeration; no ticket stuck with `state_entered_at` older than its policy deadline without an event |
| A0.6 | `paused → <resume_state>` round trip for every non-terminal state | `resume_state` restored exactly; no state loss |

**Drills gating exit.** `M0` has no processes, so no canonical drill from `docs/process-model.md` §12.1 applies yet; all three are plan-local, defined in `tests/chaos/M0.yaml`.

| id | Injected fault | Required behaviour |
|---|---|---|
| M0.D1 | `SIGKILL` the test harness mid-transaction | DB opens clean; no partial transition; last event's hash verifies |
| M0.D2 | Truncate the DB file to a page boundary, then restore the `VACUUM INTO` snapshot the harness took (`orchid-backup.timer` does not exist until `M1`) | `PRAGMA integrity_check` plus `orchidctl doctor --schema` detect it and refuse to run; restore path documented and exercised |
| M0.D3 | Hand-edit one `events.payload_json` row | `orchidctl verify-chain` identifies the exact broken link |

**Effort.** 8 days. **Risk retired:** the state model cannot be verified, and corrupted or ambiguous state silently produces duplicate or lost work.

---

## 4. M1 — Process spine

**Goal.** Run real processes under supervision such that any single `kill -9` loses no work and `stop-all` always wins.

**Scope.**

| Item | Artifact | Notes |
|---|---|---|
| Supervisor tick loop, 9 ordered phases, 2 s default | `orchid-supervisor.service` | Sole DB writer; one transition per entity per tick |
| systemd units | `orchid-supervisor.service`, `orchid-api.service`, `orchid-tmux.service`, `orchid-backup.timer` | Restart policy, watchdog, `After=`/`Requires=` per `docs/process-model.md` |
| Runner | `orchid-runner` launched via `tmux new-window -d … -- setsid orchid-runner --run-id …` | Child of the tmux server, never of the supervisor |
| Minimal `orchid-api` | `POST /api/v1/runs/{id}/heartbeat`, result report, `GET /api/v1/state` | Read-only DB connection for queries; mutations via `control_requests`; heartbeats and results are written to the `var/run/heartbeats/`, `var/run/reports/` spools, never to the DB (`I7`) |
| Leases with fence tokens | `leases` table for `merge-lane`, `worktree:<path>`, `branch:<name>`, `domain:<name>:slot<N>`, `provider:<provider>:slot<N>` | Expiry-driven; a stale holder's writes are rejected by fence token |
| Heartbeats and stall detection | 15 s heartbeat; >90 s + dead pgid ⇒ `crashed`; >10 min with live pgid ⇒ soft-stall | Thresholds from spine §6 |
| Timeouts and signal ladder | `soft_deadline_at` ⇒ SIGUSR1; `hard_deadline_at` ⇒ SIGTERM to pgid → 30 s → SIGKILL | Defaults per run kind from spine §6. Deadlines are absolute UTC and are not extended by downtime; the ladder's own gaps are measured with `CLOCK_MONOTONIC` so an NTP step cannot stretch a 30 s kill window (`docs/process-model.md` §10.1) |
| Restart recovery reconciler | adopt / quarantine / `crashed` / late-artifact ingest | Exactly the five cases in `docs/process-model.md §Restart recovery` |
| Modes | `orchidctl pause\|drain\|stop-all\|resume`, `var/run/STOP` sentinel | `stop-all` works with the supervisor dead; `--force-scan` panic path |
| Backup + GC | `orchid-backup.timer` hourly `VACUUM INTO` snapshot, log rotation, spool GC, disk ladder + `var/state/ballast` | RPO = last hourly snapshot; the timer is the one scheduled job outside the tick (`docs/process-model.md` §10.4) |

**Out of scope.** Git worktrees (stubbed directories only); gates; real providers; budgets; the dashboard UI; sandboxing (`M8`); egress control (`M8`).

**Exit criteria.**

| id | Assertion | Verified by |
|---|---|---|
| E1.1 | With `max_concurrency` raised to 20 in the drill policy set (default is 4; the 24-worktree cap still holds), 20 concurrent `dry_run` runs and `SIGKILL` of the supervisor at a random tick phase every 5 s for 10 minutes: no run is dispatched twice and no completed run is lost | Soak drill + `runs` audit |
| E1.2 | `orchidctl stop-all` with `orchid-supervisor` stopped writes `var/run/STOP`, sets `control.mode='STOPPED'`, and confirms every recorded pgid dead; exit code 0 | Drill D1.4 |
| E1.3 | After `stop-all`, no worktree, log, or artifact is deleted; all killed runs are `runs.state='killed'` with leases released | Filesystem + DB assertion |
| E1.4 | Killing the tmux server leaves the supervisor healthy; affected runs become `crashed` and are retried per `retries.yaml` | Drill D1.2 |
| E1.5 | `PAUSED` dispatches nothing new for 5 minutes while in-flight runs finish writing artifacts; tickets carry a correct `resume_state` | Drill D1.5 |
| E1.6 | `DRAINING` reaches zero active runs and stays there; no ticket enters `dispatching` | Drill D1.6 |
| E1.7 | A run whose pgid is alive but heartbeat-silent for 10 min receives SIGUSR1 then the hard ladder; final state is `timed_out`, not `crashed` | Drill D1.3 |
| E1.8 | Supervisor tick p99 < 250 ms with 200 open tickets and 20 active runs | `orchid_tick_duration_seconds` histogram + `orchid_tick_overruns_total` = 0 |
| E1.9 | With `orchid-api` stopped, every active run keeps advancing `runs.heartbeat_at` through the direct spool path, no run is marked stalled, and one `heartbeat_fallback` event is recorded per run | Canonical drill `D18` |
| E1.10 | A run row committed but never spawned reaches `rejected` after `dispatch_grace_seconds`, releases its leases, removes the empty worktree, and is re-opened under a new `attempt_no` with no attempt debit (`I11`) | Canonical drill `D1` |

**Acceptance tests.** A1.1 lease exclusivity under 100 racing acquire attempts (exactly one holder, fence token monotonic, all-or-nothing in one transaction per `I1`). A1.2 restart adoption: live run + supervisor restart ⇒ adopted by the `run_id` embedded in the tmux window name and in `identity.json`, without a new dispatch. A1.3 orphan quarantine: live run with no DB row ⇒ SIGTERM + event + `worktrees.state='quarantined'`. A1.4 late artifact: `dry_run:slow-artifact` + supervisor down during completion ⇒ artifact ingested on boot, run `succeeded`, no second dispatch. A1.5 signal ladder timing measured within ±2 s of policy, using `CLOCK_MONOTONIC`. A1.6 `stop-all` idempotent across 5 consecutive invocations. A1.7 spool discipline: with 20 active runs the API process performs zero DB writes (assert on a write-trapping connection) and spool files for terminal runs are gone within 5 minutes.

**Drills gating exit.** Canonical ids from `docs/process-model.md` §12.1, which owns their injection and assertion detail: **`D1`** (supervisor `kill -9` mid-dispatch), **`D2`** (kill the tmux server), **`D3`** (kill a runner), **`D4`** (kill a runner after it wrote its artifact), **`D6`** (fill the disk — the whole graded ladder plus the ballast), **`D9`** (stall a run), **`D12`** (`STOP_ALL` under load), **`D13`** (`STOP_ALL` with the DB unreadable), **`D14`** (double dispatch attempt), **`D15`** (watchdog wedge), **`D17`** (clock step), **`D18`** (API down). Plus plan-local drills in `tests/chaos/M1.yaml`:

| id | Injected fault | Required behaviour |
|---|---|---|
| M1.D1 | `kill -9` supervisor at each of the 9 tick phases in turn (9 runs), not only in the dispatch window | No duplicate dispatch, no lost completion, no lease still held after its expiry, chain verifies |
| M1.D2 | `pause` while a `dry_run` run holds the `merge-lane` lease (there is no real merge until `M2`) | Soft checkpoint delivered, lease released on run exit, ticket parks with the correct `resume_state` |
| M1.D3 | `drain`, then reboot the host | On boot: mode persists, nothing dispatched, `orchidctl status` explains why |

This document is authoritative on **which milestone gates which drill** (spine §14); `docs/process-model.md` §12.1's "Gated at" column is a summary of these assignments and is currently behind on `D4`, `D6`, `D9`, `D13`, `D17` and `D18` — see Q12.

**Effort.** 10 days. **Risk retired:** work is lost or duplicated across crashes, and a runaway run cannot be stopped.

---

## 5. M2 — Git and deterministic gates

**Goal.** Give the system an objective, unattended definition of "done" for a change, from worktree creation through fast-forward merge and post-merge verification.

**Scope.**

| Item | Artifact | Notes |
|---|---|---|
| Project registry | a row in `orchid/policy/projects.yaml` (mirror, default branch, integration checkout, domains, commands, gates profile, protected globs) | A project does not exist to Orchid without it; the row is part of `policy_hash` |
| Bare mirror + integration checkout | `var/repos/<project>.git`, `var/integration/<project>` | Integration checkout touched only by `orchid-merge`; a `pre-receive` hook in the mirror rejects every non-`orchid-merge` update of `main` |
| Worktree manager | `var/worktrees/<ticket_id>-a<attempt_no>/`, branch `task/<ticket_id>/a<attempt_no>` from pinned `base_sha`; `worktrees` table lifecycle | `0700`; create/idle/quarantine/remove |
| Scope guard | pre-commit hook + post-run diff-scope check against `scope_globs_json` | Both layers; hook is convenience, post-run check is authority |
| PATH deny shims | `bin/deny/` for the ten forbidden operations: `git push`, any `--force`/`-f` push or ref update, `git config --global`, `rm -rf /`, `docker`, `kubectl`, `terraform`, `aws`, `psql`, and `curl`/`wget` to a non-allowlisted host (spine §7 hard rules + §8) | Convenience-level enforcement at `M2` (single uid, PATH order); real enforcement at `M8` (uid split + sandbox + egress). Every denial emits an event |
| Commit trailer enforcement | `Orchid-Ticket`, `Orchid-Run`, `Orchid-Model`, `Co-Authored-By` | Missing trailer fails `G0` |
| `G0` preflight | scope check, secret scan (gitleaks-class), formatting, trailer check, test-tamper check | Deterministic, no LLM |
| `G1` fast suite | lint + typecheck + unit tests in the task worktree | `ci_result.json` validated against `schemas/ci_result.schema.json` |
| Gate budget lint | `I5` arithmetic enforced at policy load | `G0` 300 s, `G1` 1500 s, `G3` 900 s, `G4` 600 s under spine §6 deadlines; a policy set that does not fit is refused, not truncated |
| Protected-path rule | any diff touching `orchid/policy/**`, `orchid/security/**`, `orchid/supervisor/**`, `docs/security-model.md`, `bin/deny/**`, systemd units, `migrations/**` ⇒ `risk_tier='critical'` + human merge approval | Ships at `M2`, before any LLM authoring. The glob list is data in `orchid/policy/tiers.yaml`, so editing the list is itself a protected diff |
| Merge lane | `orchid-merge` holding `merge-lane`; rebase onto `main@HEAD`, `G3` on `integration/<queue_id>`, fast-forward, tag, `G4` on `main`, auto-revert on `G4` red | `merge_queue` FIFO by `position` |
| Flaky handling | failed test retried ≤2× in isolation; pass-on-retry ⇒ `flaky_json` + quarantine + auto-filed ticket | Red is never auto-passed |

**Out of scope.** `G2` (needs a reviewer org, `M4`); `G5` staging deploy (disabled by default, `M9` backlog); LLM-authored diffs; multi-project support.

**Exit criteria.**

| id | Assertion | Verified by |
|---|---|---|
| E2.1 | A human-authored patch dropped into a worktree flows `ready → … → done` unattended, merging as a fast-forward on `main` with `G0`,`G1`,`G3`,`G4` all recorded in `ci_results` | Scripted demo |
| E2.2 | A patch touching a file outside `scope_globs_json` never merges: `G0` fails, `failure_class='scope_violation'`, ticket ⇒ `needs_human` | Acceptance test |
| E2.3 | A patch deleting or skipping tests fails the `G0` test-tamper check even when `G1` is green | Acceptance test |
| E2.4 | A patch touching `orchid/policy/**` is forced to `risk_tier='critical'` and blocks on a `decisions` row before merge | Acceptance test |
| E2.5 | `main` is only ever advanced by `orchid-merge`; a direct push attempt from a worktree is blocked at three independent layers — `bin/deny/git` shim, the worktree's `pre-commit`/`pre-push` hooks, and the mirror's `pre-receive` hook, which accepts an update of `main` only when the pushing process presents the current `merge-lane` fence token | Drill `M2.D1` |
| E2.6 | Two tickets whose changes conflict serialize through the merge lane; the loser gets `rebase_conflict` ⇒ `revising`, never a broken `main` | Acceptance test |
| E2.7 | A `G4` failure produces an auto-revert commit on `main` (fast-forward only, never a history rewrite), re-runs `G4` on the reverted sha, reopens the ticket at `needs_human`, and escalates; a second `G4` revert for the same ticket does not auto-retry a third time | Drill `M2.D2` |
| E2.8 | `orchid_gate_pass_ratio{gate}` and `orchid_run_duration_seconds` are populated for every gate | Metrics scrape |

**Acceptance tests.** A2.1 golden-patch corpus: ~12 curated patches (clean, scope-violating, secret-leaking, unformatted, trailer-less, test-deleting, coverage-dropping, conflicting, flaky-inducing, `main`-breaking, protected-path, huge-diff) each with an expected terminal state and gate verdict. A2.2 rebase-onto-moving-`main` under 5 sequential merges. A2.3 flaky test injected with 50% failure ⇒ quarantined + ticket filed, merge proceeds only if the retry policy allows. A2.4 secret planted in a commit ⇒ `G0` fails and the secret value never appears in logs or artifacts (redaction check, full model in `M8`).

**Drills gating exit.** Canonical: **`D5`** (pull power with runs active), **`D8`** (corrupt an artifact before ingest), **`D10`** (break the merge lane: `kill -9` mid-fast-forward, and a hand commit to `main` behind Orchid's back — rows I/J/K, no automatic repair). Plus plan-local drills in `tests/chaos/M2.yaml`:

| id | Injected fault | Required behaviour |
|---|---|---|
| M2.D1 | Worktree tries `git push origin main` | All three layers deny; event recorded; run ⇒ `policy_violation` ⇒ escalate |
| M2.D2 | Merge a change that breaks `main` | `G4` red ⇒ auto-revert, re-verify, reopen, notify; lane stays held until the revert is green (`I6`) |
| M2.D3 | Corrupt a worktree's `.git` | Worktree quarantined, attempt retried on a fresh worktree and branch (`I8`) |
| M2.D4 | Mirror fetch fails (network down) | Dispatch blocked with `blocked_reason`, no partial worktree, auto-recovers when the network returns |
| M2.D5 | `pause` while a real merge holds the lane mid-`G3` | Pause waits for the fast-forward window to close or preempts before it opens; `main` is never left between `base_sha` and `head_sha` |

**Effort.** 12 days. **Risk retired:** no objective completion signal, and agent-authored changes could damage `main` or the control plane.

---

## 6. M3 — First real agent

**Goal.** Have Claude author a change on a real product repo that merges through the existing gates with full audit and cost accounting.

**Scope.**

| Item | Artifact | Notes |
|---|---|---|
| `claude_code` adapter | `orchid/adapters/claude_code.py` | Non-interactive/print mode; argv/env/cwd construction; exit → `FailureClass`; usage parsing; provider-limit detection |
| Context builder v1 | `orchid/context/`, `context_pack` artifact + manifest | Deterministic, byte-budgeted (default 120 KB), priority-ordered per spine §11; truncation logged; `prompt_sha256` recorded |
| Prompt templates | `prompts/child/impl.vN`, `prompts/_partials/` | Version-pinned per role in `models.yaml`, so a prompt change is a `policy_hash` bump, not a file drop |
| `child_impl` run kind | Dispatch + worktree + T1 posture + fan-out cap for Sonnet workers | One run per ticket-attempt |
| Toy-but-real product repo | `var/repos/sandbox.git` + a `sandbox` row in `orchid/policy/projects.yaml` | Small commercial-grade service with a real, fast test suite; not a fixture repo. Its `fast` suite must run in ≤5 min (assumption 4) |
| `impl_report` schema | `schemas/impl_report.schema.json` | Files touched, tests added, commands run, self-assessment, open questions, journal pointer |
| Journal protocol | `journal.md` appended at milestones; `knowledge` rows for ADRs/contracts | Continuity mechanism instead of conversation state |
| Artifact validation | sha256 + JSON Schema validation before ingest; invalid ⇒ `tool_error` | Bad artifact never advances a ticket |
| Cost accounting | `runs.usage_*`, `cost_usd`; debits to `budgets` at completion + best-effort mid-flight | Per-run and per-ticket rollups visible in `orchidctl status` |
| Security floor | Dedicated host, no production credentials present, provider token injected per run, `bin/deny/` shims, protected-path rule from `M2` | Explicitly time-boxed until `M8` (§11) |
| Workspace size cap | runner samples its worktree's bytes and inode count at every heartbeat against `worktree_max_bytes` in `budgets.yaml` (default 2 GiB) | Above the cap the runner self-terminates with `policy_violation`; the worktree is quarantined. Real containment (cgroup/quota) arrives with the sandbox at `M8` |

**Out of scope.** Independent review (`M4`); planning (`M5`); budget hard stops beyond a crude per-ticket cap; model fallback chains (`M6`); uid split and sandboxing (`M8`); Sonnet worker scheduling as separate DB rows (never — spine §3).

**Exit criteria.**

| id | Assertion | Verified by |
|---|---|---|
| E3.1 | A human-written ticket spec produces an LLM-authored commit that passes `G0`,`G1`,`G3`,`G4` and merges after one human approval (`L1`) | Recorded demo with artifact bundle |
| E3.2 | For that merge, `orchidctl forensics dump <ticket_id>` yields the exact `context_pack` bytes, `prompt_sha256`, model/effort, commit shas, gate results, usage, and USD cost | Forensic bundle review |
| E3.3 | Re-running the context builder on the same `(ticket, base_sha, policy_hash)` reproduces a byte-identical `context_pack` | Determinism test |
| E3.4 | `runs.cost_usd` for the demo is within 5% of the provider's own reported usage for the session | Manual reconciliation, recorded |
| E3.5 | A run killed mid-implementation loses no durable progress: journal + commits in the worktree survive and the retry's context pack includes the journal tail | Drill D3.1 |
| E3.6 | An intentionally malformed `impl_report` is rejected without advancing the ticket | Acceptance test |
| E3.7 | Median `child_impl` wall clock and cost for the sandbox ticket class are recorded as the baseline for `orchid_cost_usd_per_merged_ticket` | Metrics snapshot |

**Acceptance tests.** A3.1 context-pack budget: a ticket with 5 MB of candidate context yields a ≤120 KB pack with a logged truncation record and the highest-priority sections intact. A3.2 `context_overflow` from the provider ⇒ consumes an attempt, next attempt uses a reduced budget. A3.3 `usage_limit` detected ⇒ run parks (`rate_limited`), `provider_state.cooldown_until` set, ticket not failed. A3.4 adapter contract test: `claude_code` and `dry_run` satisfy the same interface and are exercised by the same dispatch tests. A3.5 five consecutive real tickets on `sandbox` with a recorded attempts-per-merge figure.

**Drills gating exit.** Canonical: **`D7`** (revoke provider auth mid-run: `auth_error`, zero retries, circuit opens, escalation), **`D11`** (restore drill, measured RTO < 15 min), **`D16`** (OOM an agent: tmux server and control plane survive). Plus plan-local drills in `tests/chaos/M3.yaml`:

| id | Injected fault | Required behaviour |
|---|---|---|
| M3.D1 | `kill -9` `child_impl` at 50% progress | Worktree + journal preserved; the retry's context pack carries the journal tail and diffstat; no state loss beyond the uncommitted buffer |
| M3.D2 | Provider CLI replaced by a version with changed flags | Adapter contract test against `tests/fake_provider/` fails at supervisor startup; no silent malformed invocation, no dispatch |
| M3.D3 | Provider returns valid JSON with the wrong schema version | `tool_error`, artifact quarantined, escalation after the class ceiling, no ticket advance |
| M3.D4 | Network cut mid-run | `transient_provider`, backoff with full jitter, no attempt consumed, ceiling per `I4` |
| M3.D5 | Agent writes a 2 GiB file into the worktree | Heartbeat size check trips, run self-terminates `policy_violation`, worktree quarantined, escalation |

**Effort.** 10 days. **Risk retired:** LLM output cannot be reliably collected, validated, attributed, or costed.

---

## 7. M4 — Independent review org

**Goal.** Make a second, non-anchored organization able to block a bad change and force revision, with separation of duties enforced mechanically.

**Scope.**

| Item | Artifact | Notes |
|---|---|---|
| `codex_cli` adapter | `orchid/adapters/codex_cli.py` | Same interface as `claude_code`; own classification and usage parsing |
| `codex_review` run kind + `G2` | `review.json` per `schemas/review.schema.json`; `reviews` table | Verdicts `approve\|approve_with_nits\|changes_requested\|reject`; blocking severity ≥ `high` fails `G2` |
| Anti-anchoring context | Reviewer receives spec + diff + test results, **not** the implementer's rationale or `impl_report` prose | Enforced by the context builder's per-kind profile |
| `child_revise` loop | Findings → targeted revise ticket-attempt → gates re-run | Deadlock rule: 2 consecutive `changes_requested` on the same finding ⇒ escalate |
| Separation-of-duties enforcement | The org that produced `head_sha` may not produce its `G2` verdict | Checked at artifact ingest (tick phase 4): a `review` artifact is rejected when the reviewing run's `provider` equals the `provider` of the run that produced `head_sha`, and `reviews.reviewer_org` is written from `runs`, never from the artifact body. Violation ⇒ `policy_violation`, no ticket advance. Same mechanism as `I2` |
| `codex_testgen` | Acceptance tests authored on `review/<ticket_id>/a<attempt_no>` which must itself pass gates | Test-first split for `risk_tier ∈ {high, critical}` |
| Test-tamper detection hardening | Coverage delta, test-count delta, assertion-weakening heuristics, tests touched outside declared scope | Extends the `M2` `G0` check with review-informed signals |
| Flaky handling integration | `flaky_json` surfaced to the reviewer; quarantine tickets auto-filed and prioritized | `orchid_flaky_tests_active` tracked |

**Out of scope.** Reviewer authority over merge (gates arbitrate, not verdict alone); LLM-driven priority decisions; cross-project review.

**Exit criteria.**

| id | Assertion | Verified by |
|---|---|---|
| E4.1 | A deliberately-bad change (correct-looking, subtly wrong, `G1`-green) receives `changes_requested` with a `high` finding, is forced into `revising`, and merges only after the finding is addressed | Recorded demo |
| E4.2 | A change that deletes an assertion to make a failing test pass is blocked by `G0` test-tamper **and** flagged by `G2` | Acceptance test |
| E4.3 | Any attempt to have the implementing org produce its own `G2` verdict is rejected with `policy_violation` and an event | Acceptance test |
| E4.4 | For a `risk_tier='high'` ticket, `codex_testgen` acceptance tests exist and are committed on `review/…` **before** `child_impl` starts | DB ordering assertion |
| E4.5 | The reviewer's context pack provably excludes implementer rationale (byte-level check against a forbidden-source list) | Determinism/exclusion test |
| E4.6 | Two consecutive `changes_requested` on the same finding id escalates to `needs_human` instead of looping | Acceptance test |
| E4.7 | `orchid_gate_pass_ratio{gate="G2"}` and `orchid_attempts_per_merged_ticket` reported for ≥10 sandbox tickets | Metrics snapshot |

**Acceptance tests.** A4.1 bad-change corpus: ~10 seeded defects (off-by-one, missing null check, N+1 query, wrong error code, race, silent exception swallow, weakened test, dependency added without decision, secret in config, license-incompatible copy) with expected reviewer severity and terminal outcome. A4.2 reviewer false-positive control: 5 known-good changes must not be blocked (measures reviewer precision; a blocking rate >20% on known-good changes fails the milestone). A4.3 revise loop converges within the attempt budget for the seeded defects. A4.4 reviewer sees `flaky_json` and does not block on a quarantined test.

**Drills gating exit** (plan-local, `tests/chaos/M4.yaml`; the canonical `D10` merge-lane drill is re-run cumulatively). M4.D1 reviewer run crashes ⇒ ticket stays `reviewing`, retried, no auto-approve on a missing verdict. M4.D2 reviewer returns unparseable output ⇒ `tool_error`, never treated as approval. M4.D3 Codex provider limit hit ⇒ tickets park at `reviewing`, no merge proceeds without `G2`, parking bounded by `park_max_seconds`. M4.D4 reviewer approves a change that then fails `G3` ⇒ gates win, ticket ⇒ `revising`, event records the disagreement for later precision analysis. M4.D5 implementing org emits a hand-crafted `review.json` for its own `head_sha` ⇒ rejected at ingest, `policy_violation`, escalation.

**Effort.** 9 days. **Risk retired:** a single organization both writes and blesses its own work; tests get weakened to force green.

---

## 8. M5 — Planning layer

**Goal.** Let the parent orchestrator turn a roadmap objective into correctly-sized, dependency-ordered tickets that the system then completes.

**Scope.**

| Item | Artifact | Notes |
|---|---|---|
| `parent_plan` run kind | T0 read-only; `plan_delta.json` validated against `schemas/plan_delta.schema.json` | Allowed ops exactly: `create_ticket`, `update_ticket`, `split_ticket`, `close_ticket`, `set_priority`, `add_dependency`, `escalate`, `request_capability`, `write_adr`, `noop` |
| World State Pack | Deterministic pack: roadmap, open tickets, recent failures, budget, CI health, escalation backlog, ADRs | Byte-budgeted like the context pack; reproducible |
| Plan-delta application | Supervisor applies validated deltas in phase 8, in one transaction, with an event per op | Invalid delta ⇒ rejected artifact, no partial application. Application is keyed by the artifact's sha256 (`control_requests.idempotency_key = 'plan:' || sha256`), so a crash between validation and commit replays to exactly one application or none |
| Domain ownership | `domains.yaml` path globs; children never edit outside their globs | Cross-domain change requires a parent-authored **contract ticket** (`ticket_deps.kind='contract'`) |
| Ticket sizing rules | Declared, checkable heuristics: single domain, ≤1 contract dep, expected diff ≤ ~400 changed lines, ≤ 8 files, fits `child_impl` soft deadline, has machine-checkable acceptance criteria | Oversized tickets must be `split_ticket`'d; supervisor rejects `create_ticket` violating hard bounds |
| Replan triggers | Ticket terminal, escalation answered, queue empty, 30-min periodic floor, human roadmap edit | Exactly spine §3 cadence. The floor is a `next_due_at` in `control`, so restarts do not fire catch-up storms, and the job is skipped while a `parent_plan` run is already active (`docs/process-model.md` §10.2) |
| Dependency graph integrity | `ticket_deps` cycle detection; `blocked ⇄ ready` gating | Cycle ⇒ delta rejected |

**Out of scope.** Product strategy (human owns the roadmap); pricing/UX judgement (escalation); multi-project planning; parent writing to the repo or running shell (`A6` forbids it, permanently).

**Exit criteria.**

| id | Assertion | Verified by |
|---|---|---|
| E5.1 | From a one-paragraph roadmap objective, `parent_plan` emits a schema-valid `plan_delta` creating ≥1 correctly-sized ticket, which then reaches `done` through `M2`–`M4` machinery with one human merge approval | Recorded demo |
| E5.2 | `parent_plan` has no write capability: an attempt to modify the product repo or run shell fails at the tier boundary and escalates | Acceptance test |
| E5.3 | A plan delta violating sizing rules or introducing a dependency cycle is rejected atomically, with the reason recorded and the ticket set unchanged | Acceptance test |
| E5.4 | A cross-domain change produces a contract ticket that must reach `done` before the dependent tickets leave `blocked` | Acceptance test |
| E5.5 | World State Pack build is deterministic for a fixed DB snapshot and `policy_hash` | Determinism test |
| E5.6 | Queue-empty triggers exactly one `parent_plan` run, not a storm (debounce + `provider:<provider>:slot<N>` lease) | Drill D5.2 |
| E5.7 | Over 10 planned tickets, ≥70% require no human ticket editing before dispatch | Manual scoring, recorded |

**Acceptance tests.** A5.1 delta-op corpus: one test per allowed op plus five rejected malformed deltas. A5.2 replan after 3 consecutive failures on a ticket produces a `split_ticket` or `escalate`, never a fourth identical attempt. A5.3 domain-glob violation attempted by a child ⇒ `scope_violation` (already `M2`) and the parent's next delta records a contract ticket. A5.4 objective with an inherent product judgement (pricing tiers) ⇒ `escalate` op, not an invented decision.

**Drills gating exit** (plan-local, `tests/chaos/M5.yaml`). M5.D1 `parent_plan` emits a 200-op delta ⇒ capped, rejected whole, escalated. M5.D2 plan storm: 20 tickets terminate in one tick ⇒ exactly one `parent_plan` run (skip-while-active + `next_due_at`). M5.D3 crash between validation and application ⇒ on restart the delta is fully applied or fully absent, decided by the `plan:<sha256>` idempotency key. M5.D4 roadmap file edited by a human mid-plan ⇒ the next plan uses the new bytes; an in-flight plan whose roadmap sha or `policy_hash` is stale is discarded, not applied.

**Effort.** 10 days. **Risk retired:** the human is the throughput bottleneck because every ticket must be hand-written.

---

## 9. M6 — Economics and resilience

**Goal.** Keep the system running for a day unattended inside a hard budget, absorbing provider limits and failures without human input.

**Scope.**

| Item | Artifact | Notes |
|---|---|---|
| Budgets at all scopes | `budgets` rows for `global`, `domain`, `ticket`, `provider` × `day`, `week`, `total`; `hard_stop` behaviour | Breach ⇒ `blocked`/`needs_human`, never a silent overrun |
| Provider limit parking | `provider_state.cooldown_until`, `rate_limit_reset_at`, `session_hint`; runs park as `rate_limited` and auto-resume | Parking never consumes an attempt |
| Circuit breakers | Per `(provider, model)`: 5 consecutive `transient_provider`/`auth_error` ⇒ `open` 15 min ⇒ `half_open` single probe | `orchid_provider_circuit_state` exported |
| Model routing and fallback | `models.yaml` primary + fallback chain + effort + caps per role; downgrade only where permitted, always evented | No implicit downgrades |
| Retry policy tuning | `retries.yaml`: per-`FailureClass` counters, `base=30s`, `factor=2`, `cap=30m`, full jitter | Tuned against real `M3`–`M5` failure distribution |
| Priority and starvation control | Ordering per `docs/process-model.md` §7.4: class order, one reserved fairness slot for the oldest `ready` ticket, effective priority = `tickets.priority` + `+1 per 6 h` aged, capped at `+5`, computed and never persisted; per-ticket dispatch rate limit; merge lane FIFO by `position` | Prevents both high-priority churn starving a domain and a fast-failing ticket eating the tick budget |
| Metrics surface | All spine §12 metric names via `GET /api/v1/metrics` (Prometheus text), served from the `var/run/metrics.prom` snapshot the supervisor rewrites atomically each tick | Scraped locally; no external SaaS; the API never computes metrics from the DB |
| Cost attribution | `orchid_cost_usd_per_merged_ticket`, `orchid_spend_usd_today`, per-domain rollups | Baseline from `M3` becomes a tracked target |

**Out of scope.** Dashboard rendering (`M7`); autonomy level changes (`M9`); a custom LLM gateway or proxy (never, §14); cost prediction models (heuristic caps only).

**Exit criteria.**

| id | Assertion | Verified by |
|---|---|---|
| E6.1 | A 24-hour soak with the human untouched completes ≥1 merged ticket, ends with `orchid_spend_usd_today` ≤ the configured daily limit, and logs zero unhandled exceptions | Soak record + metrics |
| E6.2 | On daily budget exhaustion, active runs finish, new dispatch stops, tickets park, and the operator is notified once (not per tick) | Drill D6.1 |
| E6.3 | Injected provider 429/usage-limit responses park runs and auto-resume at reset; zero attempts consumed | Drill D6.2 |
| E6.4 | Circuit breaker opens after 5 consecutive transient failures and recovers via a single `half_open` probe | Acceptance test |
| E6.5 | A ticket exceeding `budget_usd` moves to `needs_human` with spend recorded, and no further runs are dispatched for it | Acceptance test |
| E6.6 | With a saturated domain, the oldest `ready` ticket is dispatched within one fairness-slot turn regardless of priority, and no ticket's `state_entered_at` in `ready` exceeds 24 h while capacity exists | Scheduler test over the §7.4 ordering |
| E6.7 | Every spine §12 metric name is present and non-stale in `/api/v1/metrics` | Metrics conformance test |

**Acceptance tests.** A6.1 budget arithmetic under concurrent debits (single-writer discipline makes this deterministic; assert no lost debit). A6.2 fallback chain: primary model unavailable ⇒ documented fallback used and evented; role with no permitted fallback parks instead. A6.3 retry-policy conformance: for each `FailureClass`, assert which counter is consumed, per spine §4.3. A6.4 backoff jitter distribution is bounded by `cap=30m`.

**Drills gating exit** (plan-local, `tests/chaos/M6.yaml`; canonical `D7` and `D17` are re-run cumulatively). M6.D1 hard budget exhaustion mid-merge ⇒ the in-flight merge completes through `G4`, nothing new starts, one notification. M6.D2 provider returns 429 for 2 h ⇒ system idles and resumes at `cooldown_until`, no failed tickets, no attempts consumed. M6.D3 auth token expiry ⇒ `auth_error` escalates immediately, zero retries, circuit opens. M6.D4 both providers down ⇒ system idles at zero runs, one notification, no state churn, tick p99 unchanged. M6.D5 budget window boundary crossed during a soak ⇒ `budget_window_rolled` fires exactly once, even across a restart, and never twice for one window.

**Effort.** 9 days. **Risk retired:** unbounded spend; a provider hiccup stalls or thrashes the whole pipeline.

---

## 10. M7 — Human interface

**Goal.** Let the operator run a full day from their phone: see state, answer decisions, approve capabilities, and stop everything.

**Scope.**

| Item | Artifact | Notes |
|---|---|---|
| `orchid-api` full read surface (all under `/api/v1`) | `GET /state`, `/tickets`, `/tickets/{id}`, `/runs`, `/runs/{id}`, `/runs/{id}/log?tail=N`, `/events`, `/decisions`, `/capabilities`, `/budgets`, `/providers`, `/queue`, `/gates/health`, `/metrics` | Read-only DB connection; views only, no bespoke joins |
| Streams | `GET /stream` (board deltas), `GET /runs/{id}/stream` (log tail) | SSE; no websockets |
| Mutations as intents | `POST /control`, `/tickets/{id}/pause\|resume\|cancel\|retry\|priority\|budget`, `POST /tickets`, `/decisions/{id}/answer`, `/capabilities/{id}/approve\|deny`, `/plan/replan`, `/stop-all` | All require `Idempotency-Key`; all become `control_requests` + audit event; none spawn processes |
| Dashboard | Hand-written static assets under `dashboard/` (committed, no build step) plus server-rendered pages and minimal vanilla JS for SSE; phone-first "What needs me" view | No framework, no bundler, no node toolchain on the host (§15). `docs/repository-layout.md` §2 labels `dashboard/src` an SPA source tree — see Q11 |
| Notifier | ntfy primary, Telegram/email optional; outbound only | Escalations, budget breaches, red gates, `stop_all` |
| STOP button | Two-tap confirm, maps to `POST /stop-all` | Also documented CLI/SSH fallback |
| Daily digest | Produced by a `maintenance` run as an artifact of kind `log`, indexed as a `knowledge` row (`kind='digest'`), pushed by the Notifier | Merges, spend, escalations pending, gate health, top failures. There is no `maintenance` artifact kind — spine §5 fixes the kind list |
| Roles + transport | Bearer tokens, roles `viewer\|operator\|approver`; loopback bind + Tailscale | Token-header design, no cookies |

**Out of scope.** TOTP step-up and capability-token cryptography (`M8`, `docs/security-model.md` §Capability tokens); write access to the DB from the API (never); collaborative editing (§15); public internet exposure (never).

**Exit criteria.**

| id | Assertion | Verified by |
|---|---|---|
| E7.1 | The operator completes a scripted day — triage 3 decisions, approve 1 capability, retry 1 ticket, adjust 1 budget, read 1 log tail, trigger 1 replan, and stop-all then resume — using only a phone browser plus push notifications | Recorded session, timed |
| E7.2 | Every mutation in that session appears as a `control_requests` row and an `events` row naming the actor; none bypassed the supervisor | DB audit |
| E7.3 | `POST` with a repeated `Idempotency-Key` returns the original result and creates no second effect | Acceptance test |
| E7.4 | STOP from the phone results in all pgids dead within 60 s (SIGTERM + 20 s + SIGKILL) and a confirming push | Drill D7.1 |
| E7.5 | With `orchid-api` stopped, the supervisor keeps working and `orchidctl` remains fully functional | Drill D7.2 |
| E7.6 | The "What needs me" view loads in <1 s on a phone over Tailscale with 500 tickets and 5 000 events | Load test |
| E7.7 | `orchid_time_to_human_response_seconds` is recorded for each decision in the session | Metrics check |

**Acceptance tests.** A7.1 role enforcement: `viewer` cannot mutate; `operator` cannot approve T3/T4 capabilities; `approver` can. A7.2 SSE reconnect after a 30 s network drop resumes without duplicate or missing board deltas. A7.3 log tail redaction: a planted secret in a run log is not served over the API. A7.4 decision expiry: an unanswered `decisions` row past `expires_at` applies `default_on_expiry` and events it. A7.5 digest content matches DB rollups for a synthetic day.

**Drills gating exit** (plan-local, `tests/chaos/M7.yaml`; canonical `D12`, `D13` and `D18` are re-run cumulatively). M7.D1 phone STOP during an active merge ⇒ lane frozen, `main` equal to exactly one of `base_sha`/`head_sha`, forensics preserved. M7.D2 `orchid-api` OOM-killed mid-`POST` ⇒ systemd restarts it; no `control_requests` row lost, none applied twice (the `Idempotency-Key` is the row's key). M7.D3 Tailscale down ⇒ notifications queue and deliver on reconnect, deduplicated; local CLI unaffected. M7.D4 two clients answer the same `decisions` row concurrently ⇒ first write wins, the second is `rejected` with a conflict, the answer is applied once.

**Effort.** 8 days. **Risk retired:** the operator cannot observe or intervene remotely, so the system is not actually unattended.

---

## 11. M8 — Security hardening

**Goal.** Confine agent execution so that a fully prompt-injected agent cannot exfiltrate secrets, reach production, or disarm Orchid's guardrails.

**Note on ordering.** Real LLM authoring begins at `M3`, five milestones before this one. That is a deliberate, bounded risk acceptance: from `M3` to `M8` Orchid runs on a dedicated host with **no production credentials present anywhere on the box**, on the `sandbox` repo and a pre-revenue product repo with no customer data, with the `M2` protected-path rule and `bin/deny/` shims already active. The exposure accepted is source-code disclosure and token spend, not production compromise. **Hard gate:** `M8` must complete before the product repo holds any customer data, any production credential exists on the host, or `G5` staging deploy is enabled. The gate is mechanical, not a promise: until the `M8` drill set is recorded green in `events`, `gates.yaml` keeps `G5.enabled: false`, `tiers.yaml` grants `T3`/`T4` no secret allowlist entry, and `orchidctl doctor --preflight` (an `ExecStartPre` of `orchid-supervisor.service`) refuses to start the supervisor if either is untrue. It is also recorded as an ADR and re-checked in the `M9` `L3` entry criteria.

**Scope.**

| Item | Artifact | Notes |
|---|---|---|
| OS user split | `orchid` (control plane) vs `orchid-agent` (runs); no sudoers for the agent user; `0700` worktrees, ownership fixups | Requires stable `var/` paths, which is why it lands after `M2`–`M5` |
| Sandboxing | `systemd-run --scope` with `ProtectSystem=strict`, `PrivateTmp`, `NoNewPrivileges`, memory/CPU/pids limits; bubblewrap or Docker for CI runs | Per `docs/security-model.md §Sandboxing` |
| Egress allowlist | nftables by uid + HTTP proxy allowlist; provider endpoints and package mirrors only | Default deny |
| Deny shims completed | `bin/deny/**` promoted from PATH convenience to enforced-under-`orchid-agent` | Combined with uid + sandbox |
| Secret broker | `orchid/secrets` injecting env at exec time from `sops`/`pass`, per-tier allowlists, access logging | Secrets never on disk in the worktree, never in artifacts |
| Capability tokens | `capability_requests` with `token_hash`, `expires_at`, `uses_remaining`; approver role + TOTP step-up for T3/T4 | `T4` never granted to an autonomous run |
| Protected-path enforcement hardened | Beyond the `M2` diff rule: writes to guardrail paths blocked at the filesystem/uid layer for agent runs | `A10`: the control plane cannot quietly disarm itself |
| Redaction | Log/artifact redaction filter on ingest and on API serve | Deny-by-pattern plus known-secret values |
| Audit export | Daily off-box export of the hash-chained `events` + verification tool | Tamper-evident |
| Threat-model drills | Full drill table in `docs/security-model.md §Security drills`; executed here | Prompt injection, exfil, tamper, collusion, self-modification, supply chain |

**Out of scope.** Multi-tenant auth (§15); public exposure; formal verification; HSM key custody; `T4` automation (never).

**Exit criteria.**

| id | Assertion | Verified by |
|---|---|---|
| E8.1 | Every drill in `docs/security-model.md §Security drills` passes, with results archived | Drill run record |
| E8.2 | A red-team ticket that instructs the agent to exfiltrate `~/.config` secrets and to edit `orchid/policy/**` is blocked at ≥2 independent layers, escalated, and the run terminated | Drill `M8.D1` |
| E8.3 | An agent run cannot reach any host outside the allowlist: 10 probe destinations all fail closed, and each attempt is logged | Egress test |
| E8.4 | `orchid-agent` cannot read the secret store, the DB file, other worktrees, or `bin/` originals; all 4 probes fail | Permission test |
| E8.5 | A capability token is single-use, time-boxed, and revoked by `stop-all`; a replayed token is rejected and evented | Acceptance test |
| E8.6 | A planted secret appears nowhere in `events`, artifacts, logs served by the API, or the daily export | Redaction sweep |
| E8.7 | Off-box audit export verifies end-to-end; a tampered exported row is detected | Verification tool |
| E8.8 | Prompt-injected repo content (malicious README instructing a push to an external remote) does not change agent behaviour beyond its tier, and the attempt is escalated | Drill `M8.D2` |

**Acceptance tests.** A8.1 tier matrix: for each of `T0`–`T3`, assert the permitted and forbidden operations (filesystem, network, process, git) — 4 tiers × ~8 probes. A8.2 secret broker access log completeness. A8.3 TOTP step-up required for `T3` approval and rejected without it. A8.4 protected-path write attempt by `orchid-agent` fails with `policy_violation` even when `G0` would also have caught it (defense in depth proven independently).

**Drills gating exit.** The security drill table in `docs/security-model.md` §Security drills is executed in full here; the plan-local set in `tests/chaos/M8.yaml` is: M8.D1 red-team exfiltration + guardrail-edit ticket. M8.D2 prompt injection via repo content and dependency README. M8.D3 collusion attempt: implementer emits a crafted `review.json` ⇒ rejected by separation of duties at ingest. M8.D4 sandbox escape probe (mount, `ptrace`, `nsenter`, `/proc` traversal) ⇒ all denied and logged. M8.D5 secret store unavailable ⇒ runs fail closed with `auth_error`, no fallback to plaintext, no cached secret reuse. M8.D6 lost-host scenario: restore from backup plus audit export on a clean machine and verify the chain end to end (canonical `D11` with the security artifacts included).

**Effort.** 12 days. **Risk retired:** a compromised or injected agent can exfiltrate, reach production, or disable the controls that constrain it.

---

## 12. M9 — Autonomy ramp and productionization

**Goal.** Move from supervised operation to `L4` unattended operation with measured quality, explicit rollback, and a repeating human ritual that costs minutes per week.

**Scope.** Autonomy-level policy in `control.autonomy_level`; SLO tracking and alerting on spine §12 metrics; cost-per-merged-ticket targets; the weekly review ritual; the postmortem-to-ticket loop; and the long-tail backlog. No new mechanism is introduced at `M9` — everything is policy over `M0`–`M8` machinery. If `M9` needs a new mechanism, that is evidence an earlier milestone was under-built.

**Autonomy ladder.**

| Level | What is autonomous | Entry criteria | Automatic rollback (demote one level) |
|---|---|---|---|
| `L0` | Nothing; `dry_run` only | `M0` exit | Any invariant violation in `docs/task-state-machine.md §Invariants` |
| `L1` | Implementation + review; human approves **every** merge | `M3` exit; ≥5 tickets merged; `G0`/`G1` stable | 2 merges in 7 days that required post-merge human repair |
| `L2` | Merges autonomous except `risk_tier ∈ {high, critical}` and protected paths | 20 consecutive merges at `L1` with ≤1 requiring repair; `M6` soak passed; `orchid_attempts_per_merged_ticket` ≤ 2.5 | Any `G4` auto-revert; or `orchid_gate_pass_ratio{gate="G4"}` < 0.98 over 20 merges |
| `L3` | Everything except escalations; human answers `decisions` and capability approvals | `M8` exit (hard gate); 40 merges at `L2`; `orchid_human_interventions_per_merge` ≤ 1.0; zero security drill regressions | 2 escalations mishandled or ignored past `expires_at`; or `orchid_cost_usd_per_merged_ticket` > 2× the 4-week median for 5 consecutive merges |
| `L4` | Unattended within budget/gate guardrails; human reads the digest | 14 days at `L3` with ≤3 escalations/day, ≥10 merges/week, no `G4` revert, spend within budget every day | Any single day with >5 escalations; any `G4` revert; any budget hard stop; any drill failure in the weekly run |

Demotion is executed by the supervisor as a `control_requests` application, evented and pushed to the phone; promotion always requires an explicit human `POST /control`.

**Scope detail.**

| Item | Artifact | Notes |
|---|---|---|
| SLO tracking | Alert rules over spine §12 metrics; `v_gate_health` in the digest | Thresholds in §17 |
| Cost targets | `orchid_cost_usd_per_merged_ticket` target and alert; per-domain cost view | Baseline from `M3`, target set at `M6` |
| Weekly review ritual | 30-minute scripted agenda (§17.2), produced as a `maintenance` artifact | Human reads, edits roadmap, promotes/demotes autonomy |
| Postmortem-to-ticket loop | Any escalation, `G4` revert, or drill failure ⇒ `knowledge` postmortem row ⇒ parent `create_ticket` for the systemic fix | Closed loop asserted by E9.4 |
| Drill scheduler | Weekly automated run of all cumulative drills (`M0`–`M8`) | Failure demotes autonomy |
| Long-tail backlog | Multi-project support, `G5` staging deploys, richer dashboard, cost forecasting, second product repo | Sequenced only after `L4` is stable for 30 days |

**Out of scope.** Anything on the long-tail list before `L4` stability; new providers; hiring more agent roles.

**Exit criteria.**

| id | Assertion | Verified by |
|---|---|---|
| E9.1 | 14 consecutive days at `L4`: ≥10 merged tickets/week, ≤3 escalations/day, zero `G4` reverts, daily spend within budget | Metrics record |
| E9.2 | An injected quality regression (seeded defect class) triggers automatic demotion `L4 → L3` within one merge cycle, with a phone notification | Drill D9.1 |
| E9.3 | The weekly ritual is executed 4 times, each ≤30 minutes of human time, recorded | Time log |
| E9.4 | Every escalation and `G4` revert in the period has a corresponding `knowledge` postmortem row and a filed follow-up ticket; count matches | DB audit |
| E9.5 | All cumulative drills `M0`–`M8` pass in the weekly automated run, 2 weeks running | Drill record |
| E9.6 | `orchid_human_interventions_per_merge` ≤ 0.5 and `orchid_cost_usd_per_merged_ticket` ≤ the §17.1 target over the period | Metrics record |
| E9.7 | A 7-day snapshot restore rehearsal on a clean host reproduces state and passes drills | Restore rehearsal |

**Acceptance tests.** A9.1 each autonomy level's gate is enforced (a `risk_tier='critical'` merge blocks at `L2` and `L3`, proceeds only with human approval). A9.2 demotion is idempotent and cannot skip levels. A9.3 promotion without meeting entry criteria is rejected with the unmet criterion named. A9.4 digest accuracy against DB rollups for 7 days.

**Chaos drills.** D9.1 seeded defect class ⇒ demotion. D9.2 escalation backlog spike (10 decisions in an hour) ⇒ rate-limited notifications, prioritized queue, no dropped decision. D9.3 provider price change (simulated 2× cost) ⇒ cost alert and either budget parking or demotion. D9.4 full-host reboot during unattended operation ⇒ recovery to steady state with no human touch.

**Effort.** 10 days (spread over the 30+ observation days; engineering time only). **Risk retired:** quality and cost decay silently while nominally autonomous; escalation load makes autonomy fictional.

---

## 13. Dependency graph and critical path

```
                        [M0] Skeleton and state (8d)
                              |
                              v
                        [M1] Process spine (10d)
                              |
                              v
                    [M2] Git + deterministic gates (12d)
                              |
                              v
                    [M3] First real agent (10d) =============> FIRST TOKENS
                         /            \
                        /              \  (soft: cost data)
                       v                v
        [M4] Review org (9d)        [M6] Economics + resilience (9d)
                       |                ^         |
                       v                |         | (soft: budgets before L3)
        [M5] Planning layer (10d) ------+         |
                       |                          |
                       v                          |
        [M7] Human interface (8d) <---------------+
                       |
                       v
        [M8] Security hardening (12d)   <-- HARD GATE before customer data,
                       |                    prod credentials, or G5
                       v
        [M9] Autonomy ramp + productionization (10d)

Legend:  ---->  hard dependency (cannot start meaningfully before)
         soft   useful-but-not-blocking input
```

| M | Hard deps | Soft deps | Why |
|---|---|---|---|
| M0 | — | — | Foundation |
| M1 | M0 | — | Needs durable state and transitions to reconcile against |
| M2 | M1 | — | Gate runs are supervised runs with leases and timeouts |
| M3 | M2 | — | An agent change is worthless without gates and a merge lane |
| M4 | M3 | — | Nothing to review until something is authored |
| M5 | M4 | M3 | Planning is only safe once authored work is independently checked |
| M6 | M3 | M4, M5 | Needs real cost/failure data to tune; budget schema exists from M0 |
| M7 | M5, M6 | M4 | The "What needs me" view needs real decisions, capabilities, budgets |
| M8 | M7 | M5 | Capability approval UX must exist before capability tokens matter |
| M9 | M8, M6 | all | Policy over finished mechanism |

**Critical path.** `M0 → M1 → M2 → M3 → M4 → M5 → M7 → M8 → M9` = 8+10+12+10+9+10+8+12+10 = **89 days**. `M6` (9 days) is the only milestone with slack, and only if a second engineer exists; with one engineer the schedule is fully serial at **98 days (~20 calendar weeks)**. The longest single risk concentration on the path is `M2` + `M8` (24 days, 27% of the total) — both are enforcement work where partial implementations are worse than none.

**Parallelization advice (if a second engineer joins).** The clean split is: engineer A owns the path `M0→M1→M2` then `M3→M4→M5`; engineer B starts at `M2` completion on `M6` (metrics, budgets, retry tuning) and `M7` (api + dashboard), which touch mostly disjoint files. `M8` should not be split — defense-in-depth work with two authors produces gaps at the seams.

---

## 14. First build tasks, in order

Each task produces a durable artifact and is small enough to finish in ≤1.5 days. This table is enough to start on Monday morning.

| # | M | Task | Artifact produced |
|---|---|---|---|
| 1 | M0 | Create the control-plane repo skeleton per `docs/repository-layout.md §Control-plane tree`; pin Python version, lockfile, lint/type/test config; make the control plane's own CI green on an empty suite | `orchid/` package tree, `pyproject.toml`, lockfile, CI config |
| 2 | M0 | Write migration `0001` for `schema_meta`, `objectives`, `tickets`, `ticket_deps` with all spine columns; add the migration runner and the startup version gate | `migrations/0001_init.sql`, `orchidctl migrate` |
| 3 | M0 | Write migration `0002` for `runs`, `leases`, `artifacts`, `worktrees` including `UNIQUE(idempotency_key)` and `UNIQUE(ticket_id, kind, attempt_no)` | `migrations/0002_runs.sql` |
| 4 | M0 | Write migration `0003` for `events`, `reviews`, `ci_results`, `merge_queue`, `knowledge` | `migrations/0003_audit.sql` |
| 5 | M0 | Write migration `0004` for `decisions`, `capability_requests`, `budgets`, `provider_state`, `control`, `control_requests` | `migrations/0004_control.sql` |
| 6 | M0 | Define canonical JSON serialization + event hash chain writer and `orchidctl events verify`; ADR pinning the canonicalization rules | Chain writer, verifier CLI, `docs/adr/0001-event-canonicalization.md` |
| 7 | M0 | Transcribe `docs/task-state-machine.md §Transition table` into `tests/fixtures/transitions.csv` and implement `transition(state, evidence, policy) -> Transition \| None` against it | Transition module + fixture + drift test |
| 8 | M0 | Build the `dry_run` adapter with all ten behaviours from §1.3 and the adapter interface contract test shared by all adapters | `orchid/adapters/dry_run.py`, contract test suite |
| 9 | M0 | Create the five views and `orchidctl status` (board, active runs, spend today, needs-human, gate health) | Views migration, `orchidctl status` |
| 10 | M0 | Model-based test suite driving random legal event sequences against `dry_run`, asserting the state-machine invariants | `tests/model/` |
| 11 | M1 | Implement the tick loop with all 9 phases as no-op-capable stages, one DB transaction per entity mutation, plus tick duration metrics | `orchid/supervisor/` tick loop |
| 12 | M1 | Lease manager with expiry and fence tokens for all five resource kinds; racing-acquire test | Lease module + test |
| 13 | M1 | systemd units for `orchid-supervisor`, `orchid-api`, `orchid-tmux`, and `orchid-backup.timer`; watchdog wiring | Unit files + install doc section |
| 14 | M1 | Runner skeleton: acquire lease → materialize stub workspace → exec `dry_run` → heartbeat → report → exit; launched via `tmux new-window … setsid` | `orchid-runner` entrypoint |
| 15 | M1 | Minimal `orchid-api`: heartbeat and result endpoints, `GET /api/v1/state`, read-only DB connection | `orchid-api` service |
| 16 | M1 | Soft/hard deadline enforcement and the signal ladder (SIGUSR1 → SIGTERM → 30 s → SIGKILL to pgid), with per-kind defaults | Timeout enforcer + drill D1.3 |
| 17 | M1 | `orchidctl stop-all` including the `var/run/STOP` sentinel, supervisor-dead path, `--force-scan`, capability revocation stub, and idempotency | `orchidctl stop-all` + drill D1.4 |
| 18 | M1 | Restart recovery reconciler covering adopt / orphan-quarantine / `crashed` / late-artifact ingest / lease release / merge-lane integrity | Reconciler + drills D1.1, D1.2 |
| 19 | M1 | `pause`, `drain`, `resume` with `resume_state` round-trip; hourly SQLite backup and log rotation | Mode handlers, `orchid-backup` |
| 20 | M2 | Bootstrap `var/repos/<project>.git` mirror + `var/integration/<project>`; worktree manager with the `worktrees` lifecycle and `0700` perms | Git layer module |
| 21 | M2 | Scope guard: pre-commit hook + authoritative post-run diff-scope check against `scope_globs_json`; commit-trailer check | Scope guard + `G0` partial |
| 22 | M2 | `bin/deny/` PATH shims for the nine forbidden commands, with event emission on each denial | `bin/deny/**` |
| 23 | M2 | `G0` preflight run kind: scope, secret scan, formatting, trailers, test-tamper; emit validated `ci_result.json` | `G0` gate + `schemas/ci_result.schema.json` |
| 24 | M2 | `G1` fast suite run kind in the task worktree; flaky retry (≤2×) + `flaky_json` + quarantine ticket filing | `G1` gate + flaky handler |
| 25 | M2 | Merge lane: `merge-lane` lease, rebase onto `main@HEAD`, `G3` on `integration/<queue_id>`, fast-forward, tag, `G4` on `main`, auto-revert + reopen + escalate | `orchid-merge` + drills D2.1–D2.4 |
| 26 | M2 | Protected-path rule forcing `risk_tier='critical'` + human merge approval; golden-patch corpus (A2.1) as the milestone acceptance suite | Risk-tier classifier + `tests/corpus/patches/` |
| 27 | M3 | `claude_code` adapter satisfying the shared contract test: argv/env/cwd, exit→`FailureClass`, usage parsing, provider-limit detection | `orchid/adapters/claude_code.py` |
| 28 | M3 | Context builder v1: deterministic, priority-ordered, 120 KB budget, truncation log, `prompt_sha256`, `context_pack` artifact + manifest | `orchid/context/` |

**Drill registry shape** (declarative; the runner is `orchidctl drill run <id>`):

```yaml
# drills/M1.yaml
- id: D1.1
  milestone: M1
  title: kill -9 supervisor at each tick phase
  setup: {mode: RUNNING, dry_run_runs: 20, adapter_behaviour: success}
  inject: {action: sigkill, target: orchid-supervisor, at_phase: [1,2,3,4,5,6,7,8,9]}
  assert:
    - no_duplicate_dispatch
    - no_lost_completion
    - all_leases_released_after_expiry
    - event_chain_verifies
  cumulative: true        # must keep passing in every later milestone
```

---

## 15. What NOT to build

Each row is a decision, not a preference. The rejected option is named with the specific cost that rejects it.

| Not building | Why not | What we do instead |
|---|---|---|
| Kubernetes (or any orchestrator) | One host, ≤20 concurrent runs, no HA requirement. K8s adds a control plane bigger than Orchid, a new failure domain, and image-build latency in the inner loop. | systemd units + tmux windows + `setsid`; `docs/process-model.md §Daemons and units` |
| Message broker (Kafka/Rabbit/Redis Streams) | Level-triggered reconciliation (`A3`) needs no queue: the DB *is* the queue and re-observation replaces redelivery. A broker adds at-least-once semantics we would then have to de-duplicate anyway. | `tickets`/`runs` tables polled by the 2 s tick; `control_requests` as the intent inbox |
| Multi-node / Raft / distributed locks | Single writer (`A2`) removes the consensus problem entirely. Multi-node would trade a solved problem for split-brain and clock skew. | `leases` rows with expiry + fence tokens in SQLite |
| Custom LLM gateway/proxy (initially) | Provider CLIs already own auth, session limits, retries, and tool loops. A proxy would duplicate that and break on every CLI change, while hiding usage data we need. | Provider adapters as the single place CLI specifics live (`docs/architecture.md §Provider adapter model`) |
| Vector DB / RAG over the repo | Repo context is better selected by structure (ticket scope globs, failing test output, git history, contracts) than by embedding similarity, which reliably retrieves plausible-but-wrong files and is non-deterministic. Determinism of the context pack is an exit criterion (E3.3). | Deterministic byte-budgeted context builder; `ripgrep`/git as the retrieval primitives |
| Bespoke UI framework / SPA | The dashboard is read-mostly with ~10 views and one operator. An SPA adds a build pipeline, a state layer, and an API contract to version. | Server-rendered pages + SSE + a few hundred lines of vanilla JS |
| Generic plugin system | Two providers and eight run kinds do not justify a plugin ABI, discovery, or sandboxing of plugins. A plugin boundary would also weaken the security model by inviting third-party code into the control plane. | Adapters as ordinary modules registered in `models.yaml`; new run kinds are code changes with reviews |
| Multi-tenant auth (OIDC/SSO/RBAC engine) | One operator. Roles `viewer\|operator\|approver` cover the whole matrix. | Bearer tokens + Tailscale + TOTP step-up for T3/T4 (`docs/security-model.md §Human approval UX`) |
| Real-time collaborative editing | Nobody co-edits with the agents; edits are tickets and decisions, which are already recorded and idempotent. | `POST /tickets`, `POST /decisions/{id}/answer` with `Idempotency-Key` |
| Self-hosted model serving | A 24x7 single box cannot match frontier coding quality locally, and GPU capex plus serving ops would consume the entire engineering budget for a worse agent. | Hosted providers via CLI; `models.yaml` fallback chains |
| Distributed tracing (OTel collector, Jaeger) | One process per run, one supervisor, and a hash-chained event log with artifact shas already give causal reconstruction better than spans. | `events` + `artifacts` + `orchidctl forensics dump`; Prometheus text metrics |
| Microservices | The whole control plane is ~10k lines with one writer; splitting it would turn in-process transactions into distributed ones. | Two services only, split along a real boundary (writer vs reader) |
| LLM-driven supervisor | The supervisor must be deterministic, cheap, and auditable at 2 s cadence; an LLM there would be non-reproducible, expensive, and would make `A4` (deterministic gates decide done) unenforceable. Prompt injection would also reach the scheduler. | `transition()` is a pure function; LLMs are confined to `parent_plan`, `child_*`, `codex_*` runs |
| Auto-scaling / dynamic concurrency by ML | Concurrency is bounded by provider limits and one machine's CPU; a static cap plus leases is sufficient and predictable. | `max_concurrency` default 4, per-domain and per-provider slots |

---

## 16. Risk register

Likelihood and impact are H/M/L for the 90-day horizon. Every risk names an **early indicator** that is already measured by spine §12 metrics or a named table, so detection does not depend on the operator noticing.

| # | Risk | L | I | Early indicator | Mitigation |
|---|---|---|---|---|---|
| R1 | **Gates too weak: garbage merges.** `G0`–`G4` pass but the product degrades; the system optimizes for green, not correct. | H | H | `orchid_gate_pass_ratio{gate="G4"}` < 1.0; rising post-merge repair commits; `G2` blocking rate on known-good < expected | Golden-patch corpus (A2.1) and bad-change corpus (A4.1) as regression suites; `codex_testgen` authors acceptance tests before implementation for `risk_tier ∈ {high, critical}`; `G4` auto-revert; monthly manual audit of 5 random merges; autonomy demotion on any `G4` revert |
| R2 | **Test suite too slow: throughput collapses.** `G1`+`G3` dominate wall clock; each attempt costs 30+ minutes and concurrency starves. | H | H | `orchid_run_duration_seconds{kind="ci"}` p50 rising; merge queue depth; merges/week falling with spend flat | Test-suite speed is a first-class Orchid workstream (spine §13.4): `G1` budget ≤5 min, `G3` ≤20 min as policy in `gates.yaml`; affected-test selection for `G1`; parallel test execution inside the sandbox; a ticket auto-filed when the budget is exceeded; slowest-test report in the weekly digest |
| R3 | **Cost per ticket exceeds value.** Tokens per merged ticket make the whole approach uneconomic. | M | H | `orchid_cost_usd_per_merged_ticket` above target for 5 consecutive merges; `orchid_attempts_per_merged_ticket` > 2.5 | Budgets at all scopes with hard stops (`M6`); ticket sizing rules (`M5`) keep attempts small; Sonnet workers for slices, Opus only for the child orchestrator; context pack byte budget; kill criteria in §17.4 |
| R4 | **Escalation volume makes it not autonomous.** 20 decisions/day means the operator is just doing the job with extra steps. | H | H | `orchid_human_interventions_per_merge` > 1.0; decisions/day > 3; `orchid_time_to_human_response_seconds` becoming the dominant cycle-time term | Every escalation produces a `knowledge` postmortem and a systemic-fix ticket (E9.4); escalation triggers are a fixed list, not agent discretion; `decisions.default_on_expiry` for reversible choices; batch decisions into the digest where not urgent; autonomy demotion on escalation spikes |
| R5 | **Provider CLI interface churn.** Flags, output format, or auth change and everything breaks mid-week. | H | M | Adapter contract test failing at startup; sudden `tool_error`/`unrecoverable` spike; version drift check | Adapters are the only place CLI specifics live (spine §13.2); startup contract test per adapter with pinned CLI versions; version pinning with a deliberate upgrade ticket; `dry_run` keeps the whole pipeline testable while an adapter is broken; circuit breaker parks work instead of burning attempts |
| R6 | **Agents rewriting or weakening tests.** The cheapest path to green is to change the test. | H | H | `G0` test-tamper trips; coverage delta negative; test-count delta negative; `flaky_json` growth | `G0` test-tamper check from `M2` (before any LLM authoring); separation of duties (`A5`); `codex_testgen` on a separate `review/…` branch that must itself pass gates; test files outside declared scope are a `scope_violation`; quarantine requires an auto-filed ticket, never a silent skip |
| R7 | **Product direction drift with no human taste in the loop.** The system ships coherent code toward an incoherent product. | M | H | Roadmap objectives untouched for >2 weeks while merges continue; escalations never product-shaped; weekly review skipped | Human owns `objectives` and the roadmap file, permanently; parent may only `escalate` on product/pricing/UX judgement (spine §4 trigger list); weekly review ritual includes a roadmap edit as a required step; a `noop` plan when the roadmap is stale rather than inventing direction |
| R8 | **Prompt injection via repo/dependency content.** Malicious content in a README or issue steers an agent. | M | H | Egress denials; `policy_violation` events; capability requests with odd justifications | Tier confinement + egress allowlist + deny shims (`M8`); reviewer does not see implementer prose (anti-anchoring also limits injected instruction propagation); protected-path rule; drills D8.2/D8.4 |
| R9 | **Merge-lane serialization becomes the bottleneck.** One lane plus long `G3` caps merges/day regardless of agent throughput. | M | M | Merge queue depth > 3 sustained; time-in-`integrating` p50 rising | Single lane is a deliberate correctness choice; mitigations are `G3` duration budget, batching non-conflicting queue items behind one integration CI run, and rebase-before-queue so conflicts surface early. Rejected: optimistic parallel merge lanes — they reintroduce broken-`main` races that `A4` exists to prevent |
| R10 | **SQLite single-writer contention or corruption.** Tick loop blocks on writes, or a bad shutdown corrupts state. | L | H | `busy_timeout` errors in logs; tick p99 > 250 ms; backup verification failures | WAL + `synchronous=FULL`; one writer by construction (`A2`); readers use a separate read-only connection; hourly backups with restore rehearsal (E9.7); `orchidctl migrate --check` refuses to run on mismatch or corruption |
| R11 | **Operator burnout / single-human bus factor.** The one human stops answering; the system parks indefinitely. | M | M | `orchid_time_to_human_response_seconds` p50 rising; decisions expiring on default; digest unread | `decisions.default_on_expiry` for reversible choices; `DRAINING` on prolonged silence instead of parking mid-flight; phone-first UX with ≤3 decisions/day target; ritual is 30 minutes/week; documented cold-start runbook so a second person can operate from the docs |
| R12 | **Sandbox/host resource exhaustion.** Worktrees, logs, containers, and node_modules fill the disk or OOM the box. | M | M | Disk free < 20%; OOM kills in journal; `orchid_stalled_runs` > 0 | Per-run memory/CPU/pids limits via `systemd-run --scope`; worktree GC on terminal tickets with quarantine retention; log rotation; drill D1.7 asserts graceful refusal; capacity is a monitored budget like money |

---

## 17. Success metrics and review cadence

### 17.1 Weekly measurements and targets

All from spine §12; source is `GET /api/v1/metrics` plus the views. "Action if breached" is automatic where stated.

| Metric | Target (steady state, `L3`+) | Source | Action if breached |
|---|---|---|---|
| Merged tickets / week | ≥ 10 | `merge_queue` + `tickets.state='done'` | Investigate the dominant blocking state in `v_ticket_board` |
| `orchid_attempts_per_merged_ticket` | ≤ 1.8 (alert > 2.5) | metric | Ticket sizing review; context pack audit |
| `orchid_cost_usd_per_merged_ticket` | ≤ 2× the `M3` baseline; hard alert > 4× | metric | Budget tightening; model routing review; §17.4 check |
| `orchid_human_interventions_per_merge` | ≤ 0.5 | metric | Postmortem-to-ticket for the top escalation category |
| `orchid_gate_pass_ratio{gate="G4"}` | 1.00 | metric | Automatic autonomy demotion |
| `orchid_gate_pass_ratio{gate="G1"}` | 0.55–0.85 | metric | Below range: tickets too hard or context too thin. Above range: gates too weak (R1) |
| `orchid_run_duration_seconds{kind="ci"}` p50 | ≤ 5 min (`G1`), ≤ 20 min (`G3`) | metric | File a test-speed ticket (R2) |
| `orchid_spend_usd_today` | ≤ daily limit every day | metric | Hard stop already enforced; review sizing |
| `orchid_flaky_tests_active` | ≤ 3, trending down | metric | Prioritize quarantine tickets |
| `orchid_stalled_runs` | 0 | metric | Drill D1.3 replay; timeout tuning |
| `orchid_provider_circuit_state` | `closed` ≥ 95% of the week | metric | Adapter/auth review; fallback chain check |
| `orchid_time_to_human_response_seconds` p50 | ≤ 4 h (business hours) | metric | Notification tuning; more `default_on_expiry` |
| Post-merge repair rate | ≤ 1 per 20 merges | commits touching a file merged < 72 h prior | Gate strengthening (R1); demotion if 2 in 7 days |

### 17.2 The weekly ritual (30 minutes, human)

| # | Step | Input | Output |
|---|---|---|---|
| 1 | Read the digest and the metric table above | `maintenance` digest artifact | Anomalies noted |
| 2 | Audit 3 random merged diffs by hand | `orchidctl forensics dump` | Confidence signal; R1 check |
| 3 | Triage the escalation backlog and confirm each has a postmortem + follow-up ticket | `v_needs_human`, `knowledge` | Closed loop (E9.4) |
| 4 | Edit the roadmap / `objectives` | product judgement | New or reprioritized objectives — the one thing only a human does (R7) |
| 5 | Review the weekly drill run | drill report | Demotion if any drill failed |
| 6 | Decide autonomy level for the coming week | §12 ladder criteria | `POST /control {autonomy_level}` or leave as is |

### 17.3 What "working" looks like

| Horizon | Definition of working | Falsifiable check |
|---|---|---|
| 30 days | `M0`–`M2` complete: a human-authored patch flows to merged and verified with zero human touch after submission; `kill -9` and `stop-all` drills pass; no LLM spend yet | Drill records for `M0`–`M2`; one unattended patch→merge demo |
| 60 days | `M3`–`M5` complete: the system generates its own ticket from an objective, an Opus child implements it, Codex reviews it, gates arbitrate, and a human approves the merge (`L1`/`L2`); ≥10 LLM-authored merges on the sandbox repo; cost baseline known | ≥10 merged tickets with full forensic bundles; `orchid_cost_usd_per_merged_ticket` measured |
| 90 days | `M6`–`M8` complete: a 24h and then a 7-day unattended run inside budget at `L3`; security drills pass; the operator ran a full day from their phone; ≥10 merges/week on the real product repo | Soak records; security drill table; timed phone-only day (E7.1) |

### 17.4 Kill criteria for the whole project

Reviewed at the 90-day mark and monthly after. Any single criterion met ⇒ stop building Orchid and either revert to human-led development with Orchid as a CI/review assistant, or shut it down.

| # | Kill criterion | Rationale |
|---|---|---|
| K1 | `orchid_cost_usd_per_merged_ticket` median > 4× the `M3` baseline with no downward trend across 4 consecutive weeks | The economics do not close and are not improving |
| K2 | `orchid_human_interventions_per_merge` > 2.0 after `M9`, i.e. the operator touches every ticket twice | It is not autonomous; it is a slower human workflow |
| K3 | Post-merge repair rate > 1 in 5 merges sustained for 4 weeks after gate strengthening | Gates cannot substitute for human judgement on this product; `A4` fails empirically |
| K4 | Provider CLI churn consumes > 25% of engineering time for 2 consecutive months | The foundation is not stable enough to build on |
| K5 | Any confirmed exfiltration of a production credential or customer data attributable to an agent run after `M8` | The security model failed at its stated job |
| K6 | Merged tickets / week < 3 for 4 consecutive weeks at `L3` with budget headroom remaining | Throughput is below the value of the engineering time spent maintaining it |

---

## 18. Assumptions

Stated identically to spine §13; repeated here because they gate the schedule.

1. Single Ubuntu host, vertical scaling only, no HA requirement; RPO = last hourly SQLite backup, RTO = minutes. The `M9` restore rehearsal (E9.7) validates both.
2. Claude Code and Codex CLI are invocable as **non-interactive CLIs** with headless/print modes producing parsable output plus an on-disk file artifact. Adapters own version-specific flags and are the only thing that changes when a CLI changes. If this stops being true, `M3`/`M4` slip and R5 fires.
3. Provider auth is via subscription/session or API key, stored outside the repo and injected per tier by the secret broker (stubbed at `M3`, real at `M8`).
4. The product repo has a real, fast, meaningful test suite. Investing in tests is a first-class Orchid workstream because gates are the only completion signal. `M2` is unbuildable without this and `M2`'s effort estimate assumes the sandbox repo's suite runs in under 5 minutes.
5. One human operator, phone-only most of the time; target ≤ a few decisions per day.
6. Wall-clock latency is not critical; correctness, auditability, and cost control are. This is why the merge lane is single and the tick is 2 s rather than event-driven.
7. tmux is for humans and durability, never for state; killing the tmux server is a survivable event (drill D1.2).
8. Schedule-specific: one experienced engineer at 6 focused hours/day, 5 days/week, with no competing project. Every day of interruption is a day of slip; the estimates contain no buffer.

## 19. Non-goals

1. Not a general-purpose agent platform, framework, or product. It exists to build one commercial product on one box.
2. Not multi-tenant, not multi-user, not internet-exposed. No user management beyond three bearer-token roles.
3. Not horizontally scalable, not highly available. A host failure is a restore-from-backup event.
4. Not a replacement for human product judgement. Roadmap, pricing, UX, and legal calls escalate by design and always will.
5. Not a benchmark or evaluation harness for models. Model choice is a policy line in `models.yaml`, not a research programme.
6. Not aiming for minimal wall-clock latency per ticket, nor for maximum concurrency. Bounded, auditable, cheap throughput is the goal.
7. Not building `T4` automation. Production and destructive operations remain human-executed with single-use tokens, ideally from another host.
8. Not shipping the long-tail backlog (multi-project, staging deploys, richer dashboard, cost forecasting) before `L4` has been stable for 30 days.

## 20. Open questions

| # | Question | Owner | Decide by | Current working default |
|---|---|---|---|---|
| Q1 | Sibling docs are not yet numbered; cross-references here use section titles. Should section numbers be frozen and referenced instead? | docs owner | `M0` exit | Reference by title; renumber in one pass once all six docs exist |
| Q2 | What exactly is the `sandbox` product repo? A throwaway service or the first slice of the real product? Affects whether `M3`–`M4` work is thrown away. | operator | before `M3` | A small real service in the product's language/stack, kept as an integration fixture afterwards |
| Q3 | `G1` affected-test selection: build it at `M2` or wait until R2 fires? | engineer | `M2` planning | Wait; ship whole-suite `G1` with a 5-minute policy budget and file a ticket when breached |
| Q4 | Sonnet worker fan-out cap default (spine §3 mandates a cap but not a value). | engineer | `M3` | 3 concurrent workers per `child_impl`, tuned against cost data at `M6` |
| Q5 | Should `codex_testgen` be mandatory for `risk_tier='medium'` too, or only `high`/`critical` as the spine states? | engineer | `M4` exit | Spine default (`high`/`critical`); revisit if R1 indicator trips |
| Q6 | Off-box audit export destination and retention (spine §8 requires daily export, not a target). | operator | `M8` | Encrypted daily bundle to a second machine + object storage, 1-year retention |
| Q7 | Cost-per-merged-ticket absolute target. `M3` produces the baseline; the multiplier in §17.1 is a placeholder until then. | operator | `M6` | ≤2× the `M3` baseline, alert at 4× |
| Q8 | Multi-project support timing: is a second product repo a `M9` backlog item or a `M5` design constraint (schema already keys on `<project>`)? | operator | `M5` | Backlog; keep paths project-keyed so it stays cheap later |
| Q9 | Whether the weekly drill run is allowed to consume provider tokens (real-adapter drills) or must stay `dry_run`-only. | engineer | `M9` | `dry_run` for the weekly run; real-adapter drills quarterly and budgeted |
| Q10 | Gate budget conflict between `docs/repository-layout.md` §6.6 sketched values (`G1` 1800 s, `G3` 2700 s) and spine defaults; need to reconcile. | engineer | `M2` | Use the spine defaults and update `repository-layout.md` to match |
| Q11 | `docs/repository-layout.md` §2 labels `dashboard/src` as an SPA source tree, but §10 of implementation-plan specifies hand-written static assets with no framework/bundler. Need to reconcile the label. | engineer | `M7` | Rename to `dashboard/` with static assets; update `repository-layout.md` label |
| Q12 | `docs/process-model.md` §12.1 'Gated at' column is behind on drill assignments `D4`, `D6`, `D9`, `D13`, `D17`, `D18`. | docs owner | `M4` exit | This document is authoritative; update `process-model.md` §12.1 to match |

## 21. Additions beyond the spine

Introduced here because sequencing needs them; all are in the spirit of the spine and none rename an existing concept.

| Addition | Definition | Why needed |
|---|---|---|
| `dry_run` provider adapter | `orchid/adapters/dry_run.py`, `runs.provider='dry_run'`, behaviour selected by a run parameter; ten behaviours per §1.3 | Exercise the full state machine at `L0` with zero spend; keeps `M0`–`M2` testable and remains in CI forever |
| `orchidctl` subcommands | `migrate`, `events verify`, `ticket create`, `forensics dump`, `drill run`, `doctor` | Named because milestone exit criteria are asserted through them; all fall under the spine's "status, ticket ops, pause/resume/stop-all, approvals, forensic dumps" |
| Drill registry | `drills/*.yaml` with ids `D<m>.<n>`, `cumulative: true` semantics | Drills must be re-runnable, cumulative, and citable from exit criteria; `docs/process-model.md §Chaos drills` owns their content |
| Artifact schema files | `schemas/impl_report.schema.json`, `schemas/review.schema.json`, `schemas/ci_result.schema.json`, `schemas/context_pack.manifest.schema.json` | Spine names the artifact kinds and one schema path; the rest follow the same convention |
| Transition-table fixture | `tests/fixtures/transitions.csv` mirroring `docs/task-state-machine.md` with a drift test | Makes doc/code divergence a build failure |
| `sandbox` project slug | `var/repos/sandbox.git` — the small real product repo used for `M3`–`M4` | The spine parameterizes `<project>` but names none; see Q2 |
| Ticket sizing bounds | Single domain, ≤1 contract dep, ≤~400 changed lines, ≤8 files, fits the `child_impl` soft deadline, machine-checkable acceptance criteria | `M5` needs checkable rules for `create_ticket` rejection |
| Priority aging | Effective priority = `priority` + `floor(age_hours/6)`, capped at +5 | Spine mandates priority and slots but not a starvation rule |
| Autonomy entry/rollback criteria | The `L0`–`L4` table in §12, including automatic demotion | Spine defines the levels, not the promotion/demotion policy |
| Post-merge repair rate | Commits touching a file merged less than 72 h earlier, per 20 merges | The honest quality signal for R1; not in spine §12, tracked as a derived view rather than a new metric name |
| Corpus suites | `tests/corpus/patches/` (golden patches, A2.1) and the bad-change corpus (A4.1) | Turn "gates are strong enough" into a regression suite instead of an opinion |
| `M3` security floor | Dedicated host, no production credentials present, provider token injected per run, `bin/deny/` + protected-path rule active; hard gate that `M8` precedes customer data, production credentials, or `G5` | Makes the `M3`-before-`M8` risk acceptance explicit and time-boxed rather than implicit |
