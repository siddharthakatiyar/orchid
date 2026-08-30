# Orchid — Task State Machine

**Purpose.** Define the complete, machine-checkable lifecycle semantics of Orchid work items:
the entity model (`objectives` → `tickets` → attempts → `runs`), the ticket and run state
machines with exhaustive transition tables, failure classification, retry/backoff/circuit
breaking, crash recovery, escalation, idempotency and concurrency rules, the invariant set
and the consistency checker that enforces it, plus how all of it is tested. This document is
the specification the supervisor's `transition(state, evidence, policy) -> transition?`
function (spine §6, tick phase 5) is written against, and the reference model its tests
compare against.

**Scope.** In scope: everything that determines what state a ticket or run is in, why, on
what evidence, and what side effects the change produces. Out of scope: the tick loop's
phase ordering and process mechanics (`process-model.md`), tier/capability enforcement
(`security-model.md`), gate implementation detail (`architecture.md` §CI/review pipeline),
branch and directory naming rules (`repository-layout.md`), rollout sequencing
(`implementation-plan.md`).

**Related documents.**
`architecture.md` (hub: axioms A1–A10, component inventory, SQLite schema concept, budgets,
CI/review pipeline overview, failure-mode table) ·
`process-model.md` (§Tick loop phases, §Leases/heartbeats/timeouts/signals, §Restart
recovery, §PAUSE/DRAIN/STOP_ALL/RESUME — this document cites the *state consequences* of
those mechanisms and does not re-specify the mechanisms) ·
`security-model.md` (§Permission tiers, §Capability tokens, §Scope enforcement,
§Self-modification protection, §Audit hash chain) ·
`repository-layout.md` (§Worktree and branch naming, §`var/` layout, §Artifact naming) ·
`implementation-plan.md` (§M2 state machine, §M5 escalation, §Chaos drills).

Conventions: state strings, table names, column names, enum values, gate ids, metric names
and paths are exactly those fixed by the canonical design spine; nothing here renames
anything. Anything this document had to define that the spine does not is listed in §16.
Human actors are referred to as they/them. All timestamps are UTC ISO-8601. "The supervisor"
means `orchid-supervisor`, the sole writer of the state DB (axiom A2).

---

## 1. Entity model

### 1.1 The four levels

```
  objectives            "Ship metered billing"           (human or parent authored)
      |  1:N
      v
  tickets               "billing: add usage aggregator"  (bounded, one domain, one worktree)
      |  1:N   (bounded by attempt_budget + attempt_budget_extra, plus non-debiting retries)
      v
  attempts              a<n>: one immutable code identity
      |                 branch task/<ticket_id>/a<n>, worktree var/worktrees/<ticket_id>-a<n>/
      |  1:N   (at most one run per runs.kind, enforced by UNIQUE(ticket_id, kind, attempt_no))
      v
  runs                  one provider/gate/merge invocation, one tmux window, one pgid
      |  1:N
      v
  artifacts / ci_results / reviews / events        (evidence, immutable once written)
```

| Level | Table | Identity | Cardinality | Mutable after terminal? | Owns |
|---|---|---|---|---|---|
| Objective | `objectives` | `objectives.id` | 1 objective : N tickets | `status` only | roadmap intent, `spec_path` |
| Ticket | `tickets` | `tickets.id` | 1 ticket : 1 objective (nullable for maintenance tickets) | no (terminal states are frozen except reopen of `failed`) | scope globs, risk/permission tier, attempt and money budget, current `state`/`resume_state`, `base_sha`, `branch`, `worktree_path` of the *current* attempt |
| Attempt | *no table* — see §1.3 | `(ticket_id, attempt_no)` | 1 ticket : N attempts | n/a (derived) | one branch, one worktree, one `base_sha`, one carry-forward context set |
| Run | `runs` | `runs.id`, `runs.idempotency_key` | 1 attempt : ≤1 run per `kind` | no | one OS process group, one lease set, one context pack, one artifact set, one usage/cost record |
| Evidence | `artifacts`, `ci_results`, `reviews`, `decisions`, `events` | content-addressed by `sha256` where applicable | 1 run : N artifacts | never | the citations that justify every ticket transition (axiom A8) |

`ticket_deps(ticket_id, depends_on_id, kind)` is a DAG edge set over tickets with
`kind ∈ {hard, soft, contract}`. `hard` gates `ready`; `soft` only reorders the scheduler;
`contract` is a `hard` edge that additionally requires the dependency to have published an
interface artifact in `knowledge` before the dependent may leave `draft`.

### 1.2 Which table holds what (disambiguation)

Several facts have exactly one home. Mixing them up is the most common way a state machine
rots, so they are fixed here:

| Fact | Home | Not in |
|---|---|---|
| Current lifecycle state of work | `tickets.state` | not derived from `runs`; runs are evidence, not state |
| State to return to after `paused` | `tickets.resume_state` | not inferred from history |
| Which attempt is current | `MAX(runs.attempt_no)` for the ticket; mirrored for convenience in `tickets.branch` / `tickets.worktree_path` | `tickets.attempt_count` is a *budget counter*, not the current attempt number (§1.3) |
| Budget-debiting attempts used | `tickets.attempt_count` | not `COUNT(runs)` |
| Non-debiting retries used | `tickets.provider_retry_count` | not `tickets.attempt_count` |
| Why a ticket is not runnable | `tickets.blocked_reason` (vocabulary in §2.3) | not free text in events |
| Whether a process is alive | observed each tick from pgid + tmux inventory + `var/run/runs/<run_id>/` files | never `runs.state` alone; the DB is desired/last-known state, reality is re-observed (axiom A3) |
| Gate outcome | `ci_results(gate, status)` | not `runs.exit_code` alone |
| Reviewer opinion | `reviews.verdict`, `reviews.findings_json` | advisory only; never the completion signal (axiom A4) |
| Human answer | `decisions.answer_json` + `answered_at` | not a mode flip, not a comment |
| Money and tokens | `budgets` (authoritative ledger), `runs.cost_usd` / `usage_*` (per-run detail), `tickets.spent_*` (roll-up) | no third copy |
| Provider health | `provider_state` | not per-ticket |

### 1.3 Why attempts are first-class

An attempt is a first-class concept with no table of its own. It is materialized by
`runs.attempt_no` plus the git objects and the `worktrees` row that carry the same number.
It is first-class because five separate mechanisms are defined in terms of it:

1. **It is the unit of budget.** `tickets.attempt_budget` (default **3**, matching the
   spine's "≥3 failed attempts on the same ticket" escalation trigger) plus
   `attempt_budget_extra` bounds how many times Orchid is allowed to *think again* about a
   ticket. Provider flakiness must not consume that budget, which is exactly why attempts
   and runs are different things.
2. **It is the unit of immutable code identity.** Attempt `n` has exactly one branch
   `task/<ticket_id>/a<n>` created from one pinned `base_sha`, one worktree
   `var/worktrees/<ticket_id>-a<n>/`, and (if it got that far) one `head_sha`. Names are
   never reused, so "what did attempt 2 actually produce, and against what base" is
   answerable forever from git alone, with no DB.
3. **It is the unit of anti-carry-over.** Every run is a fresh provider session (spine §11).
   A new attempt gets a *new empty worktree*, so nothing leaks between attempts except what
   the context builder deliberately put in the context pack. Reusing a dirty worktree would
   make runs non-reproducible and would defeat `prompt_sha256` as an explanatory key.
4. **It is the unit of gate re-evaluation.** G0's scope and test-tamper checks are computed
   over `base_sha..head_sha` of one attempt. A diff that spans attempts has no meaning.
5. **It is the unit of escalation counting.** The deadlock trigger ("2 consecutive
   `changes_requested` on the same finding") and the attempt-exhaustion trigger both count
   attempts, and both must be immune to provider retries.

**Attempt numbering rule.** `attempt_no` is a per-ticket monotone integer allocated when an
attempt is opened. It is never reused, never decremented, and never reset — not by reopening
a `failed` ticket, not by `resume`. `attempt_count` and `provider_retry_count` are
*counters against policy*, and the identity relation
`MAX(attempt_no) == attempt_count + provider_retry_count` holds for every ticket that has
ever been dispatched (invariant I-07).

**Attempt flavours.** Every attempt is exactly one of three flavours. The flavour is derived,
not stored:

| Flavour | Contains a `child_impl`/`child_revise` run | New branch + worktree | Debits | Carry-forward context | Typical cause |
|---|---|---|---|---|---|
| `fresh` | yes | yes (mandatory) | `attempt_count += 1` | prior diff, journal, gate/review evidence | first dispatch; `revising` after `gate_failure`, `test_failure`, `rebase_conflict`, `context_overflow` |
| `provider_retry` | yes | yes (mandatory) | `provider_retry_count += 1` | identical inputs to the failed attempt, plus the failure note | `transient_provider`, `harness_crash`, `usage_limit` park release, `rejected` dispatch |
| `continuation` | no | no — reuses the prior attempt's `worktree_path`/`branch` and its recorded `head_sha` | `provider_retry_count += 1` | n/a (deterministic re-run) | re-running `ci`, `codex_review` or `merge` after a transient/infra failure without re-implementing |

The spine's rule "a new attempt always gets a new branch and a new worktree" therefore reads
precisely: **every attempt that contains an implementation run gets a new branch and a new
worktree, without exception.** `continuation` attempts contain no implementation run, produce
no new commits of their own, and exist only so that `UNIQUE(ticket_id, kind, attempt_no)` can
admit a second `ci` or `merge` run without pretending the code changed. If the prior
worktree is gone (GC'd or quarantined), a `continuation` attempt materializes a detached
worktree at the recorded `head_sha` and records it in `worktrees` like any other.

### 1.4 Why runs are immutable records

A `runs` row has a short mutable life and a long immutable one. While non-terminal, the
supervisor updates a fixed field set: `state`, `pid`, `pgid`, `tmux_target`,
`heartbeat_at`, `started_at`, `context_pack_path`, `prompt_sha256`, `head_sha`. Once the row
reaches a terminal state (`succeeded`, `failed`, `timed_out`, `rate_limited`, `crashed`,
`killed`, `rejected`) it is **frozen**: no field is ever updated again, and the row is never
re-executed. Retrying means inserting a *new* row with a new `idempotency_key`.

The reasons are structural, not stylistic:

- **Double-execution becomes impossible by construction.** At most one process is ever
  spawned per row (§9.4, invariant I-14) and at most one row exists per `idempotency_key`
  (`UNIQUE(idempotency_key)`). Therefore at most one process exists per key. If rows were
  reusable, "already dispatched" would be a timing question rather than a uniqueness
  question.
- **Evidence must not move.** Ticket transitions cite `runs.id`, `runs.exit_code`,
  `runs.failure_class`, `artifacts.sha256`, `ci_results.status`, `reviews.verdict` and
  `decisions.id`. A mutable run row would silently rewrite the justification of a past
  transition and break the hash-chained audit log's usefulness (axiom A8).
- **Reproducibility.** `(context_pack_path, prompt_sha256, base_sha, provider, model,
  effort, policy hash)` is a complete recipe. Overwriting it on retry would destroy the only
  record of what actually produced a given `head_sha`.
- **Cost accounting is append-only.** `budgets` is debited once per run at ingestion, keyed
  by `runs.id`. Re-running a row would require reversing entries.

`runs` is thus the append-only execution ledger, `tickets` is the single mutable cell of
lifecycle state, and `events` is the ordered narration of changes to that cell.

---

## 2. Ticket state catalog

The fourteen states from spine §4.1. "Entered by / left by" names the *authority* whose
evidence causes the change; the supervisor is always the process that performs the write
(axiom A2). Dwell targets are p50/p95 expectations under `autonomy_level=L3`, not SLOs.
Stall alarms are evaluated in tick phase 6 against `tickets.state_entered_at` and configured
in the `stall:` block of `retries.yaml` (§5.4).

### 2.1 Non-terminal states

| State | Definition | Invariants while in it | Entered by | Left by | Dwell p50 / p95 | Stall alarm |
|---|---|---|---|---|---|---|
| `draft` | Ticket exists; spec and/or acceptance criteria not yet complete enough to dispatch. Not schedulable. | No non-terminal run. No branch, no worktree, no lease. `attempt_count = 0`. `resume_state` NULL. | parent `plan_delta.create_ticket`; human `POST /api/v1/tickets` | supervisor readiness check; parent `update_ticket`/`close_ticket`; human | 1 tick / 30 min | `> 24 h` → `ticket_stalled` event, parent nudge on next `parent_plan`; `> 72 h` → escalate (risk `low`) |
| `blocked` | Not runnable for a *nameable, externally-resolvable* reason recorded in `blocked_reason`. | No non-terminal run. All leases released. `blocked_reason` non-NULL and matches the §2.3 vocabulary. Worktree of the last attempt may exist in state `idle`. | dependency, budget, provider cooldown ≥ `park_threshold` (300 s), pending capability, frozen merge lane, decision answer `defer` | supervisor re-evaluation of the same predicate each tick | 20 min / 8 h | `> 48 h` → escalate `blocked_stall` (risk `medium`, default on expiry `cancel`) |
| `ready` | Spec complete, dependencies satisfied, budget available: eligible for dispatch subject to `dispatch_eligible()` (§6.5). | No non-terminal run. No lease held. `blocked_reason` NULL. `attempt_count < attempt_budget + attempt_budget_extra`. | readiness check; `blocked` clearing; short backoff after a transient failure; decision answer `retry` | scheduler (tick phase 7) | 2 min / 45 min | `> 6 h` with `orchid_active_runs < max_concurrency` and no provider cooldown → escalate `scheduler_starvation` (risk `medium`) |
| `dispatching` | An attempt is being opened: leases acquired, branch + worktree materialized, first run row committed, process not yet confirmed running. | Exactly one run in `pending`\|`starting`. Leases for `worktree:<path>`, `branch:<name>`, `domain:<name>:slot<N>`, `provider:<provider>:slot<N>` held with a current `fence_token`. `worktrees` row `active`. | scheduler | run reaching `running` (→ phase state), or dispatch abort | 2 s / 20 s | `> 60 s` (`dispatch_grace`) → run `rejected`, ticket back to `ready`/`revising`; 3 consecutive → escalate `dispatch_failure` (risk `high`) |
| `implementing` | A `child_impl` or `child_revise` run is executing inside the attempt worktree. | Exactly one non-terminal run, `kind ∈ {child_impl, child_revise}`, `state = running`\|`finishing`. `heartbeat_at` within 90 s or stall handling engaged. Worktree lease held. No write outside `scope_globs_json` (enforced at G0, not here). | `dispatching` | run terminal state + artifact ingestion | 22 min / 70 min | soft deadline 45 min → SIGUSR1 checkpoint; hard 75 min → `timed_out`; heartbeat rules per spine §6 |
| `validating` | Deterministic gates G0 and G1 are running (or queued) on the attempt's `head_sha`, in the attempt worktree. | Exactly one non-terminal run of `kind = ci`. `head_sha` non-NULL and equal to the branch tip. `artifacts(kind=impl_report)` present and schema-valid. | `implementing` on successful implementation | `ci_result.json` ingested for G0+G1 | 6 min / 25 min | `> 50 min` → `timed_out`; `orchid_gate_pass_ratio{gate="G1"}` below 0.4 over 20 runs → escalate `gate_health` (risk `medium`) |
| `reviewing` | An independent `codex_review` run is producing `review.json` against spec + diff + test results. | Exactly one non-terminal run of `kind = codex_review`. `ci_results` for G0 and G1 both `pass` at this `head_sha`. Reviewer org ≠ producing org (anti-collusion, spine §7). | `validating` on G0+G1 pass | `review.json` ingested and `reviews` row written | 7 min / 22 min | `> 35 min` → `timed_out`; 2 consecutive `changes_requested` on the same finding id → deadlock escalation |
| `revising` | The previous attempt is closed with a known, addressable defect; the supervisor is preparing the next attempt (base re-pin, carry-forward, context inputs). | No non-terminal run. Prior worktree in `idle` or `quarantined`. A closing evidence row exists (`ci_results` red, `reviews.verdict = changes_requested`, or `merge_queue.state = conflict`). `attempt_count < attempt_budget + attempt_budget_extra`. | `validating`, `reviewing`, `integrating` failures with budget remaining; decision answer `amend_spec` | `dispatching` (new attempt) | 4 s / 60 s | `> 10 min` → escalate `revise_stall` (risk `medium`) |
| `integrating` | The ticket is in `merge_queue`: rebase onto `main@HEAD`, G3 on `integration/<queue_id>`, fast-forward, tag, G4. | Exactly one non-terminal run of `kind = merge`, holding the `merge-lane` lease (global count 1). `reviews.verdict ∈ {approve, approve_with_nits}` with `blocking_count = 0` at this `head_sha`. Exactly one `merge_queue` row for the ticket in a non-terminal queue state. | `reviewing` on approval (plus human merge approval where required) | `merge_queue` terminal state | 9 min / 30 min | `> 45 min` in queue state `running` → `timed_out` + merge lane integrity check; queue depth > 8 → escalate `merge_backlog` (risk `low`) |
| `needs_human` | Progress requires a recorded human decision. Nothing runs. | No non-terminal run. Exactly one `decisions` row for this ticket with `answered_at IS NULL` (invariant I-11). All leases released. Worktree retained (`idle` or `quarantined`). | any active state via an escalation trigger (§8.1) | `decisions.answer_json` written (by a human or by expiry default) | 40 min / 10 h | reminder cadence per risk (§8.5); `orchid_time_to_human_response_seconds` observed here |
| `paused` | Operator- or mode-induced suspension. Reversible, no work discarded. | No non-terminal run (in-flight runs were checkpointed and closed, or `killed` by STOP_ALL). `resume_state` non-NULL and is one of `ready`, `revising`, `dispatching`, `implementing`, `validating`, `reviewing`, `integrating`, `needs_human`. Worktrees preserved, never GC'd while any ticket is `paused`. | `control.mode → PAUSED`\|`STOPPED`; `POST /tickets/{id}/pause` | `control.mode → RUNNING` + `POST /tickets/{id}/resume`, or explicit resume of all | operator-dependent | `> 7 d` → notify `paused_stale` (risk `low`, informational only) |

### 2.2 Terminal states

| State | Definition | Invariants while in it | Entered by | Left by | Notes |
|---|---|---|---|---|---|
| `done` | Merged to product `main` at a recorded `head_sha`, G3 and G4 both `pass`, tag recorded. | `merge_queue.state = merged`. `ci_results` rows `pass` for G0, G1, G3, G4 at the merged sha. `reviews.verdict ∈ {approve, approve_with_nits}`. No non-terminal run. Worktree `idle` → GC-eligible after `worktree_retention` (default 72 h). | `integrating` | nothing | Immutable. A later regression never reopens `done`; the parent files a new ticket citing this one. Counts in `orchid_attempts_per_merged_ticket` and `orchid_cost_usd_per_merged_ticket`. |
| `cancelled` | Abandoned deliberately by a human or the parent. No claim about correctness. | No non-terminal run. Leases released. Branch retained, worktree `idle` (GC after 24 h) unless it was `quarantined`. | any state except `done` | nothing | Cheap and always available; the preferred exit for "no longer wanted". |
| `failed` | Orchid exhausted its authority: attempts and/or budget exhausted, or a human chose `give_up`. | No non-terminal run. `attempt_count >= attempt_budget + attempt_budget_extra` **or** a `decisions` row with an answer effect of `fail` **or** a `budget_exhausted` debit exists. A `failure_summary` artifact (kind `journal`) is written. | `revising`, any active state on hard failure, `needs_human` answer/expiry | **reopen only** — explicit human or parent action that grants `attempt_budget_extra > 0` | Terminal-but-reopenable. Never silently retried (spine §4.1). Reopen writes an event and moves the ticket to `ready` with a *new* `attempt_no`. |

### 2.3 `blocked_reason` vocabulary

`blocked_reason` is a machine-parsable string, not prose. The scheduler's unblock predicate
is a function of the prefix, which is why the vocabulary is closed.

| Value | Cleared when | Notes |
|---|---|---|
| `dep:<ticket_id>[,<ticket_id>…]` | every listed dependency reaches `done` (`kind=hard`) or publishes its interface artifact (`kind=contract`) | if a listed dependency reaches `failed` or `cancelled`, escalate rather than auto-clear |
| `contract_missing:<domain>` | a `knowledge` row of kind `contract` for the domain exists at or after the ticket's creation | parent must author a contract ticket first |
| `testgen_pending:<ticket_id>` | the `codex_testgen` sibling ticket reaches `done` | only for `risk_tier ∈ {high, critical}` (test-first split) |
| `budget:<scope>:<scope_key>:<window>` | the `budgets` row's window rolls over, or a human raises the limit | `hard_stop = 1` rows only; soft rows warn without blocking |
| `provider_cooldown:<provider>/<model>:<iso8601>` | `now >= provider_state.cooldown_until` and `circuit_state != open` | used when the cooldown is ≥ `park_threshold` (300 s); shorter waits keep the ticket in `ready` |
| `capability:<capability_request_id>` | `capability_requests.decision = 'approved'` and the token is unexpired | `denied` → escalate or `cancelled`, never silent proceed |
| `merge_lane_frozen` | the `merge-lane` freeze is lifted after an integrity check passes | set by STOP_ALL and by merge-lane invariant violations |
| `human_defer:<decision_id>:<iso8601>` | `now >= ` the deferral timestamp chosen in the answer | a human explicitly parking work |
| `mode_draining` | `control.mode` leaves `DRAINING` | applies only to tickets that had not yet started an attempt |

---

## 3. Ticket transitions

### 3.1 Diagram A — happy path and revision loop

```
   plan_delta.create_ticket | POST /api/v1/tickets
                 |
                 v
            +---------+   spec+acceptance complete, deps satisfied   +---------+
            |  draft  |--------------------------------------------->|  ready  |
            +---------+                                             +---------+
                 |  hard dep / contract / testgen pending              ^     |
                 |                                                    |     | scheduler:
                 v                                                     |     | leases+worktree
            +-----------+   predicate cleared (per blocked_reason)     |     v
            |  blocked  |----------------------------------------------+  +-------------+
            +-----------+   <----  dep regressed / budget / cooldown  ----| dispatching |
                                                                        +-------------+
                                                                               | run running
                                                                               v
    +-----------+   new attempt opened      +-----------+  impl_report ok  +--------------+
    | revising  |-------------------------->| (see up)  |<-----------------| implementing |
    +-----------+   (-> dispatching)        +-----------+                  +--------------+
        ^  ^  ^                                                                   | G0/G1 dispatched
        |  |  |                                                                   v
        |  |  |  G0/G1 red (attempts remain)                              +------------+
        |  |  +----------------------------------------------------------| validating |
        |  |                                                              +------------+
        |  |     blocking findings (changes_requested)                          | G0+G1 pass
        |  +---------------------------------------------------+                v
        |                                                      |         +-----------+
        |        rebase_conflict | G3 red                       +---------| reviewing |
        +-----------------------------------------+                       +-----------+
                                                  |                             | approve /
                                            +-------------+                     | approve_with_nits
                                            | integrating |<--------------------+  (+ human merge
                                            +-------------+                        approval if required)
                                                  | G3 pass, fast-forward, tag, G4 pass
                                                  v
                                               +------+
                                               | done |
                                               +------+
```

### 3.2 Diagram B — escalation, pause and abandonment rails

```
     ACTIVE = { draft, blocked, ready, dispatching, implementing,
                validating, reviewing, revising, integrating }

                          escalation trigger (§8.1)
        ACTIVE  ------------------------------------------->  +-------------+
                                                             | needs_human |
        ACTIVE  <-------------------------------------------  +-------------+
                   decisions.answer_json effect:                |  |  |  |
                   retry -> ready                               |  |  |  |
                   amend_spec -> revising                       |  |  |  +--> cancelled
                   approve_merge -> integrating                 |  |  +-----> failed
                   defer -> blocked                             |  +--------> blocked
                                                                +-----------> ready|revising|integrating

                   control.mode -> PAUSED | STOPPED         (resume_state := prior state)
        ACTIVE  ------------------------------------------->  +--------+
                                                             | paused |
        prior   <-------------------------------------------  +--------+
        state              orchidctl resume --confirm            |    |
                                                                |    +--> cancelled
                                                                +-------> failed (human)

                   plan_delta.close_ticket | POST /tickets/{id}/cancel
    ANY \ {done, cancelled} ---------------------------------> cancelled

                   attempt/budget exhaustion, or needs_human answer 'give_up'
        ACTIVE  ------------------------------------------->  failed
                   reopen (grants attempt_budget_extra)
        failed  ------------------------------------------->  ready
```

### 3.3 Event kind vocabulary

`events.kind` values used by this document. Every row of §3.4 emits exactly one of these,
plus any secondary events its side effects generate. Events are appended in the same
transaction as the state write, so an event without its transition (or vice versa) is
impossible; the hash chain (`prev_hash`, `hash`) is computed at append time
(see `security-model.md` §Audit hash chain).

| Event kind | Severity | Payload core |
|---|---|---|
| `ticket_created` | info | `objective_id`, `domain`, `risk_tier`, `created_by` |
| `ticket_state_changed` | info | `from`, `to`, `transition_id` (e.g. `T21`), `evidence{}`, `policy_hash` |
| `ticket_blocked` / `ticket_unblocked` | info | `blocked_reason` |
| `attempt_opened` / `attempt_closed` | info | `attempt_no`, `flavour`, `branch`, `worktree_path`, `base_sha`, `debit` |
| `run_dispatched` | info | `run_id`, `kind`, `idempotency_key`, `lease_ids`, `fence_token` |
| `run_started` / `run_heartbeat_missed` / `run_finished` / `run_killed` | info / warn / info / warn | `run_id`, `pgid`, `exit_code`, `failure_class` |
| `artifact_ingested` | info | `artifact_id`, `kind`, `sha256`, `bytes`, `schema_ok` |
| `gate_passed` / `gate_failed` | info / warn | `gate`, `commit_sha`, `duration_ms`, `report_path`, `flaky_json` |
| `review_recorded` | info | `verdict`, `blocking_count`, `head_sha`, `reviewer_org` |
| `merge_enqueued` / `merge_succeeded` / `merge_failed` / `post_merge_revert` | info / info / warn / error | `queue_id`, `base_sha`, `head_sha`, `revert_sha` |
| `escalation_requested` / `escalation_notified` / `decision_answered` / `decision_expired` | warn | `decision_id`, `trigger`, `risk`, `expires_at`, `answer_json` |
| `budget_debited` / `budget_exhausted` | info / error | `scope`, `scope_key`, `window`, `delta_usd`, `delta_tokens` |
| `circuit_opened` / `circuit_half_open` / `circuit_closed` / `provider_parked` | warn | `provider`, `model`, `consecutive_failures`, `cooldown_until` |
| `worktree_quarantined` | warn | `path`, `reason`, `failure_class` |
| `ticket_paused` / `ticket_resumed` / `stop_all` | warn | `resume_state`, `mode`, `stopped_reason` |
| `consistency_check_ran` / `invariant_violated` | info / error | `invariant_id`, `severity_class`, `offending_ids`, `action` |
| `ticket_reopened` | warn | `attempt_budget_extra`, `reopened_by`, `reason` |

### 3.4 Full ticket transition table

Read as: **when** the trigger is observed in tick phase 3/4 **and** the guard holds in phase
5/6, the supervisor applies the transition atomically with its side effects and event. If the
guard does not hold, no transition occurs this tick and the ticket is re-evaluated next tick
(level-triggered, axiom A3). At most one row of this table fires per ticket per tick
(invariant I-13). Cancellation rows are in §3.5, pause/resume in §3.6.

Abbreviations: `AB = attempt_budget + attempt_budget_extra`; `AC = attempt_count`;
`PRC = provider_retry_count`; `FC = runs.failure_class`; "open attempt" = allocate
`attempt_no = MAX+1`, create branch + worktree, acquire leases, insert run row, spawn;
"close attempt" = release leases, set `worktrees.state`, freeze run rows.

| # | From → To | Trigger / event | Guard | Required evidence | Side effects | Event |
|---|---|---|---|---|---|---|
| T01 | ∅ → `draft` | `plan_delta` op `create_ticket` applied (phase 8) | plan validated against `schemas/plan_delta.schema.json`; `domain` exists in `domains.yaml`; `scope_globs_json` ⊆ domain globs; parent run `succeeded` | `artifacts(kind=plan_delta).sha256`, `runs.id` of the `parent_plan` run | insert `tickets` row (`state=draft`, `attempt_count=0`, budgets seeded from `budgets.yaml` defaults per domain/risk); insert `ticket_deps` rows | `ticket_created` |
| T02 | ∅ → `draft` | `POST /api/v1/tickets` → `control_requests(kind=create_ticket)` applied | requester role ≥ `operator`; `Idempotency-Key` unseen; same schema validation as T01 | `control_requests.id`, `idempotency_key` | as T01, `created_by = 'human:<subject>'` | `ticket_created` |
| T03 | `draft` → `ready` | readiness re-evaluation (phase 5) | `spec_path` and `acceptance_path` exist and are non-empty; all `hard`/`contract` deps satisfied; no `budget` hard stop; `risk_tier` not requiring a pending `testgen` sibling; `AC < AB` | file existence + sha of spec/acceptance recorded in `knowledge` | clear `blocked_reason`; set `state_entered_at` | `ticket_state_changed` |
| T04 | `draft` → `blocked` | readiness re-evaluation | at least one unsatisfied `hard`/`contract` dep, missing domain contract, or pending `codex_testgen` sibling | dep ids; `knowledge` absence | set `blocked_reason` per §2.3 | `ticket_blocked` |
| T05 | `draft` → `needs_human` | `plan_delta` op `escalate`, or readiness check finds the spec self-contradictory (acceptance criteria reference undeclared scope) | escalation trigger from §8.1 matched; no unanswered decision already open for the ticket | `decisions.id` | insert `decisions` row (bounded options, `risk`, `expires_at`, `default_on_expiry`); notify | `escalation_requested` |
| T06 | `blocked` → `ready` | unblock predicate for `blocked_reason` prefix evaluates true | `AC < AB`; no `budget` hard stop; `provider_state.circuit_state != open` for the role's primary/fallback chain | the cleared predicate's evidence (dep ticket `done`, `budgets` window roll, `capability_requests.decision='approved'`, `cooldown_until` passed) | clear `blocked_reason` | `ticket_unblocked` |
| T07 | `blocked` → `needs_human` | a `hard` dep reached `failed`/`cancelled`; or `blocked` dwell > 48 h; or `capability_requests.decision='denied'`; or `budget` hard stop with `risk_tier ≥ high` | as §8.1; no open decision | dep terminal state, or `decisions.id` | insert `decisions`; notify | `escalation_requested` |
| T08 | `ready` → `blocked` | scheduler pre-check fails in phase 7 | any §2.3 predicate now true (dep regressed via reopen, budget hard stop crossed, `cooldown_until ≥ now + 300 s`, capability request created and pending, merge lane frozen) | `budgets` row, `provider_state` row, or `capability_requests.id` | set `blocked_reason`; ticket removed from the schedulable set | `ticket_blocked` |
| T09 | `ready` → `dispatching` | scheduler selects the ticket (phase 7) | `dispatch_eligible(ticket)` true (§6.5); leases available: `domain:<d>:slot<N>`, `provider:<p>:slot<N>`, global `orchid_active_runs < max_concurrency`; `control.mode = RUNNING`; `var/run/STOP` absent; `policy_hash` matches the tick's loaded policy | new `runs.idempotency_key` (§9.1); `leases.fence_token`s | open attempt (`fresh` or `provider_retry` flavour): re-pin `base_sha = main@HEAD`, create `task/<id>/a<n>`, `git worktree add` `var/worktrees/<id>-a<n>`, insert `worktrees` row `active`, acquire leases, insert `runs` row `pending`, **commit**, then spawn tmux window; debit `AC` or `PRC` per flavour | `attempt_opened`, `run_dispatched` |
| T10 | `ready` → `needs_human` | escalation trigger fires outside a run (budget breach, self-modification path detected in `scope_globs_json`, cross-domain scope conflict, `≥3` prior failed attempts already recorded) | §8.1 match; no open decision | `decisions.id`; for self-modification, the protected-path match list | insert `decisions`; if the trigger is self-modification, force `risk_tier=critical` and require human merge approval (axiom A10) | `escalation_requested` |
| T11 | `dispatching` → `implementing` | `run_started` report ingested (from `var/run/runs/<id>/pgid` + `control_requests(kind=run_started)`) for a run of `kind ∈ {child_impl, child_revise}` | `runs.state` transitions `starting → running`; `fence_token` in the report matches the current lease; pgid live | `runs.pid`, `runs.pgid`, `runs.tmux_target`, `runs.prompt_sha256`, `artifacts(kind=context_pack).sha256` | set `tickets.branch`, `worktree_path`, `base_sha`, `deadline_at = hard_deadline_at` | `ticket_state_changed`, `run_started` |
| T12 | `dispatching` → `ready` | dispatch aborted before exec | run still `pending`; one of: lease lost to fence mismatch, `var/run/STOP` appeared, worktree materialization failed with a transient class, `dispatch_grace` (60 s) elapsed with no pgid file | `runs.id` (→ `rejected`), `FC ∈ {harness_crash, transient_provider}` | run → `rejected`; release leases; `worktrees.state='removed'` and remove the empty worktree; branch deleted if it has no commits; `PRC` already debited stands (bounds retry storms) | `run_finished`, `ticket_state_changed` |
| T13 | `dispatching` → `needs_human` | dispatch failed non-transiently | `base_sha` missing from the bare mirror; branch name already exists with commits; worktree path exists and is not ours; `FC ∈ {policy_violation, unrecoverable}` | `runs.id` → `rejected`; git error text hash | quarantine any pre-existing worktree at the target path (`worktrees.state='quarantined'`); insert `decisions` (risk `high`) | `escalation_requested`, `worktree_quarantined` |
| T14 | `dispatching` → `failed` | 3rd consecutive `rejected` dispatch for the same ticket with `FC=harness_crash` | `PRC` for `harness_crash` ≥ `max_harness_crash` (3); `autonomy_level = L4` and `risk_tier = low` | the three `runs.id`s | write `failure_summary` journal artifact; release everything | `ticket_state_changed`; `escalation_requested` if `risk_tier > low` (in which case T13 fires instead) |
| T15 | `implementing` → `validating` | implementation run reached `succeeded`; `impl_report.json` ingested | schema-valid `impl_report`; ≥1 commit on the branch with required trailers; `head_sha` = branch tip; diff non-empty; no `budget` hard stop crossed mid-run | `runs.exit_code = 0`, `artifacts(kind=impl_report).sha256`, `artifacts(kind=diff).sha256`, `runs.head_sha` | debit `budgets` from `runs.usage_*`/`cost_usd`; roll up `tickets.spent_*`; keep worktree `active`; insert `ci` run for the same `attempt_no` (G0 then G1), commit, spawn | `run_finished`, `artifact_ingested`, `ticket_state_changed`, `run_dispatched` |
| T16 | `implementing` → `revising` | implementation run terminal with an attempt-consuming class and budget remaining | `FC ∈ {context_overflow, tool_error}` (see §5); `AC < AB`; `risk_tier` does not force escalation | `runs.id`, `FC`, `runs.exit_code`, journal artifact if any | close attempt; `worktrees.state='idle'`; debit spend; compute carry-forward set (§7.4) | `attempt_closed`, `ticket_state_changed` |
| T17 | `implementing` → `needs_human` | implementation run terminal with an escalate-immediately class, or the agent's `impl_report.escalate` is set, or attempt exhaustion | `FC ∈ {scope_violation, policy_violation, auth_error, unrecoverable, budget_exhausted}`, **or** `impl_report.escalate = true` with a bounded question, **or** `AC >= AB` | `runs.id`, `FC`, scope-check report (`artifacts(kind=ci_result)` for G0 when applicable), `decisions.id` | close attempt; worktree `quarantined` for `scope_violation`/`policy_violation`, else `idle`; insert `decisions`; notify | `escalation_requested`, `worktree_quarantined` (conditional) |
| T18 | `implementing` → `blocked` | run finished `rate_limited`, cooldown long | `FC = usage_limit`; `provider_state.cooldown_until - now >= park_threshold` (300 s); cumulative park time for the ticket < `park_max` (24 h) | `runs.id` (`rate_limited`), `provider_state.cooldown_until`, adapter limit signature | close attempt; `worktrees.state='idle'`; `PRC += 1`; `blocked_reason = provider_cooldown:…`; no attempt debit | `provider_parked`, `ticket_blocked` |
| T19 | `implementing` → `ready` | run finished with a short-wait retryable class | `FC ∈ {transient_provider, harness_crash, timeout}`; retry counters under cap; computed backoff < `park_threshold` | `runs.id`, `FC`, `runs.exit_code`, `stderr` signature id | close attempt; `PRC += 1`; keep worktree `idle` (carry-forward source if commits exist); no attempt debit | `run_finished`, `ticket_state_changed` |
| T20 | `implementing` → `failed` | budget exhaustion with no human authority to consult under current autonomy | `FC = budget_exhausted` **and** `autonomy_level = L4` **and** `risk_tier = low`; otherwise T17 | `budgets` row with `hard_stop=1`, `runs.id` | close attempt; write `failure_summary`; freeze the ticket's `budgets` scope row | `budget_exhausted`, `ticket_state_changed` |
| T21 | `validating` → `reviewing` | `ci_result.json` ingested with G0 and G1 both `pass` | `ci_results(gate='G0').status='pass'` **and** `ci_results(gate='G1').status='pass'` at `head_sha`; G0's scope and test-tamper sub-checks clean; secret scan clean | two `ci_results` rows, `runs.exit_code=0`, `artifacts(kind=ci_result).sha256` | insert `codex_review` run for the same `attempt_no` (reviewer org ≠ implementer org), commit, spawn; hold `provider:codex:slot<N>` lease | `gate_passed` ×2, `ticket_state_changed`, `run_dispatched` |
| T22 | `validating` → `revising` | G0 or G1 `fail` with an addressable defect and budget remaining | `FC ∈ {gate_failure, test_failure}`; failing sub-check ∉ {scope, test-tamper, secret}; `AC < AB`; flaky retry policy already applied (up to 2× in isolation, spine §7) | `ci_results.status='fail'`, `report_path`, `flaky_json`, failing test ids | close attempt; worktree `idle`; carry-forward set = journal tail + prior diff + failing test output | `gate_failed`, `attempt_closed`, `ticket_state_changed` |
| T23 | `validating` → `needs_human` | G0 fails on a trust-relevant sub-check, or attempts exhausted | scope check red (diff outside `scope_globs_json`) → `FC=scope_violation`; test-tamper red (tests deleted/weakened, coverage delta below floor) → `FC=policy_violation`; secret scan red → `FC=policy_violation`; **or** `AC >= AB` | `ci_results(gate='G0')` with the failing sub-check id; `artifacts(kind=diff).sha256` | close attempt; worktree `quarantined` (adversarial content is never fed back into a context pack); insert `decisions` (risk `high` for scope, `critical` for secrets or protected-path diffs); notify | `gate_failed`, `worktree_quarantined`, `escalation_requested` |
| T24 | `validating` → `ready` \| `blocked` | the `ci` run itself failed for infrastructure reasons | `FC ∈ {harness_crash, timeout, transient_provider}` (→ `ready`, `continuation` attempt next) or `FC = usage_limit` (→ `blocked`); counters under cap | `runs.id`, `FC`; no `ci_results` row written (or `status='error'`) | no attempt debit; `PRC += 1`; worktree stays `active` so the `continuation` attempt can re-run gates on the same `head_sha` | `run_finished`, `ticket_state_changed` |
| T25 | `reviewing` → `integrating` | `review.json` ingested with an approving verdict, and merge authority satisfied | `reviews.verdict ∈ {approve, approve_with_nits}`; `reviews.blocking_count = 0`; `reviews.head_sha = tickets` current `head_sha`; reviewer org ≠ producing org; merge authority: `autonomy_level ≥ L2` and `risk_tier ∉ {high, critical}`, **or** an `approve_merge` decision exists for this `head_sha` | `reviews.id`, `runs.exit_code=0`, `artifacts(kind=review).sha256`, optional `decisions.id` | insert `merge_queue` row (`state='queued'`, position = tail); when the `merge-lane` lease is free, insert `merge` run, commit, spawn | `review_recorded`, `merge_enqueued`, `ticket_state_changed` |
| T26 | `reviewing` → `revising` | approving path blocked by findings, budget remaining | `reviews.verdict = changes_requested`; `blocking_count > 0` (severity ≥ `high`, G2 fails); `AC < AB`; not a deadlock (§8.1) | `reviews.id`, `findings_json` finding ids and severities | close attempt; worktree `idle`; carry-forward set = journal + prior diff + `findings_json` (findings only, not reviewer prose about intent, to preserve anti-anchoring in the other direction) | `review_recorded`, `attempt_closed`, `ticket_state_changed` |
| T27 | `reviewing` → `needs_human` | reject, deadlock, mandatory human approval, or attempts exhausted | `reviews.verdict = reject`; **or** the same finding id appears with `changes_requested` in two consecutive attempts (deadlock trigger); **or** `risk_tier ∈ {high, critical}` requiring human merge approval; **or** protected-path diff (axiom A10); **or** `AC >= AB` | `reviews.id` (both attempts' ids for deadlock), `decisions.id` | close attempt; worktree `idle`; insert `decisions` with options bounded to `{approve_merge, amend_spec, retry, cancel}`; notify | `escalation_requested` |
| T28 | `reviewing` → `ready` \| `blocked` | the `codex_review` run failed for provider/infrastructure reasons | `FC ∈ {transient_provider, harness_crash, timeout}` → `ready`; `FC ∈ {usage_limit}` → `blocked`; no `reviews` row written | `runs.id`, `FC`, `provider_state` | `PRC += 1`; next attempt is `continuation` (same `head_sha`, no re-implementation) | `run_finished`, `ticket_state_changed` |
| T29 | `revising` → `dispatching` | supervisor opens the next attempt (phase 7) | `AC < AB`; `dispatch_eligible()` true; leases available; carry-forward set computed and, where cleanly appliable, staged | new `idempotency_key`; carry-forward patch `artifacts(kind=patch).sha256` if any | open attempt (`fresh`): re-pin `base_sha = main@HEAD`; new branch + worktree; attempt `git apply --3way` of the carry-forward patch and, on clean apply, one supervisor-authored commit with trailer `Orchid-Carry-Forward:`; select `child_revise` kind; debit `AC` | `attempt_opened`, `run_dispatched` |
| T30 | `revising` → `needs_human` | no attempt authority left, or a §8.1 trigger accumulated | `AC >= AB`; or deadlock; or `≥3` failed attempts | prior attempts' `runs.id`s, `ci_results`/`reviews` ids, `decisions.id` | insert `decisions`; keep all worktrees for diffing | `escalation_requested` |
| T31 | `revising` → `blocked` | money/token budget hard stop crossed while preparing the attempt | `budgets` row with `hard_stop=1` exhausted for `ticket`/`domain`/`global` scope | `budgets` row, `tickets.spent_usd`/`spent_tokens` | `blocked_reason = budget:…`; notify at `warn` | `budget_exhausted`, `ticket_blocked` |
| T32 | `integrating` → `done` | merge pipeline completed | `merge_queue.state='merged'`; `ci_results(gate='G3').status='pass'` on `integration/<queue_id>`; fast-forward of `main` succeeded; tag written; `ci_results(gate='G4').status='pass'` on `main` | `merge_queue.id`, merged `head_sha`, G3 and G4 `ci_results` ids, tag name | release `merge-lane`; `worktrees.state='idle'` (GC after 72 h); final `budgets` debit; increment `orchid_attempts_per_merged_ticket` observation; notify at `info` (batched) | `gate_passed` ×2, `merge_succeeded`, `ticket_state_changed` |
| T33 | `integrating` → `revising` | rebase conflict or G3 red, budget remaining | `FC = rebase_conflict` or `ci_results(gate='G3').status='fail'`; `AC < AB`; `main` unchanged (no partial merge — invariant I-09) | `merge_queue.state ∈ {conflict, ci_failed}`, conflict file list or G3 `report_path` | release `merge-lane`; delete `integration/<queue_id>`; close attempt; carry-forward set includes the conflict file list / G3 failures; `AC += 1` at next open | `merge_failed`, `attempt_closed`, `ticket_state_changed` |
| T34 | `integrating` → `needs_human` | G4 red after fast-forward (product `main` is broken), or repeated integration failure, or merge-lane integrity violation | `ci_results(gate='G4').status='fail'` **and** the auto-revert commit landed; **or** 2 consecutive `rebase_conflict` for this ticket; **or** invariant I-09 violated | `ci_results(gate='G4')` id, revert commit sha, `merge_queue.id` | **auto-revert**: `orchid-merge` creates a revert commit on `main` (fast-forward only, no force), re-runs G4 on the reverted sha, then freezes the merge lane if still red; ticket reopened at `needs_human`; risk `critical`; notify immediately at `error` | `post_merge_revert`, `escalation_requested` |
| T35 | `integrating` → `blocked` | merge lane frozen or `main` protected while queued | `blocked_reason = merge_lane_frozen`; `merge_queue.state='queued'` (not yet running) | `control` freeze flag, `merge_queue.id` | keep queue position; release `merge-lane` if held | `ticket_blocked` |
| T36 | `integrating` → `ready` | the `merge` run failed for infrastructure reasons with `main` provably untouched | `FC ∈ {harness_crash, timeout, transient_provider}`; `main` sha equals the pre-merge sha; integration branch discarded | `runs.id`, `FC`, `main` sha before/after | release `merge-lane`; `PRC += 1`; next attempt is `continuation` re-enqueue at the tail | `merge_failed`, `ticket_state_changed` |
| T37 | `needs_human` → `ready` | decision answered with effect `retry` (or `approve` of a proposed plan) | `decisions.answered_at` non-NULL; answer option's `effect='retry'`; `AC < AB` after any granted `attempt_budget_extra` | `decisions.id`, `answer_json`, `answered_by` | apply option side effects (e.g. `attempt_budget_extra += 2`, `priority` change, tier grant); clear `blocked_reason` | `decision_answered`, `ticket_state_changed` |
| T38 | `needs_human` → `revising` | answer effect `amend_spec` | answer includes an amended `spec_path`/`acceptance_path` sha, or an explicit finding-resolution instruction; `AC < AB` | `decisions.id`, new spec sha in `knowledge` | record the amended spec as an artifact; carry-forward set includes the answer text as a first-class context block | `decision_answered`, `ticket_state_changed` |
| T39 | `needs_human` → `integrating` | answer effect `approve_merge` | the answer cites the exact `head_sha` under review; `reviews.verdict` still approving at that sha; `main` has not moved past the reviewed base in a way that invalidates G3 (re-run G3 regardless) | `decisions.id`, `head_sha`, `reviews.id` | enqueue in `merge_queue`; record the human approval id on the queue row for audit | `decision_answered`, `merge_enqueued` |
| T40 | `needs_human` → `blocked` | answer effect `defer` | answer supplies a resume timestamp or a dependency to wait on | `decisions.id`, `answer_json.defer_until` | `blocked_reason = human_defer:<decision_id>:<iso8601>` | `decision_answered`, `ticket_blocked` |
| T41 | `needs_human` → `failed` | answer effect `give_up`, or expiry default resolves to `fail` | `answered_at` non-NULL (a human) **or** `now >= expires_at` with `default_on_expiry` mapping to `fail`; expiry defaults are only permitted for `risk ∈ {low, medium, high}` — `critical` never expires (§8.5) | `decisions.id`, `answer_json` with `answered_by='system:expiry'` when defaulted | write `failure_summary`; retain worktrees for 30 d; release everything | `decision_expired` (if defaulted), `ticket_state_changed` |
| T42 | `needs_human` → `cancelled` | answer effect `cancel` | as T41 but the option's effect is `cancel` | `decisions.id` | see §3.5 | `decision_answered`, `ticket_state_changed` |
| T43 | `failed` → `ready` | explicit reopen: `POST /api/v1/tickets/{id}/retry`, or `plan_delta.update_ticket` with `reopen=true` | requester role ≥ `operator`; the reopen grants `attempt_budget_extra > 0` such that `AC < AB`; the ticket's `budgets` scope has headroom or is raised in the same request; never automatic (spine §4.1) | `control_requests.id` or plan artifact sha; new `attempt_budget_extra` | reset `blocked_reason`; keep `attempt_count` (history is not rewritten); next attempt gets a *new* `attempt_no` | `ticket_reopened`, `ticket_state_changed` |
| T44 | `done` → — | — | `done` has no outgoing transitions | — | regressions are new tickets citing the merged sha | — |

### 3.5 Cancellation matrix

`cancelled` is reachable from every state except `done` and `cancelled`. Trigger is always
one of: `plan_delta.close_ticket`, `POST /api/v1/tickets/{id}/cancel`, or the `cancel` effect
of a `decisions` answer. Guard is always: requester role ≥ `operator` (or parent authority
for `close_ticket`), and `control.mode != STOPPED` (under `STOPPED` the request is queued as
`pending` in `control_requests` and applied at resume). Event is always
`ticket_state_changed` plus any listed secondary event.

| # | From | Additional guard | Side effects specific to this source state |
|---|---|---|---|
| C01 | `draft` | none | nothing to release |
| C02 | `blocked` | none | clear `blocked_reason` |
| C03 | `ready` | none | none |
| C04 | `dispatching` | run must be `pending`\|`starting` | run → `rejected` (or `killed` if a pgid exists); release leases; remove empty worktree, delete commit-less branch |
| C05 | `implementing` | none | SIGTERM pgid → 30 s → SIGKILL; run → `killed`; ingest whatever artifacts exist ("completed while we were cancelling" is still evidence); `worktrees.state='idle'`; debit observed spend |
| C06 | `validating` | none | kill `ci` run; discard partial `ci_results` (`status='error'`); worktree `idle` |
| C07 | `reviewing` | none | kill `codex_review` run; no `reviews` row |
| C08 | `revising` | none | discard the computed carry-forward set |
| C09 | `integrating` | `merge_queue.state != merging` — a cancel that arrives during the fast-forward window is deferred one tick, never interleaved | dequeue; release `merge-lane`; delete `integration/<queue_id>`; if the fast-forward already landed, the cancel is **rejected** and the operator is told to revert instead (`main` is never rewritten) |
| C10 | `needs_human` | none | mark the open `decisions` row answered with `answered_by='system:cancel'` and `answer_json.effect='cancel'` so I-11 holds |
| C11 | `paused` | none | clear `resume_state` |
| C12 | `failed` | none | terminal → terminal reclassification, allowed for board hygiene; recorded with the prior state in the payload |

### 3.6 Pause, STOP_ALL and resume matrix

`resume_state` is written **before** `state` is set to `paused`, in the same transaction. It
is cleared when the ticket leaves `paused`. Only the states listed below are parked; idle
states (`draft`, `blocked`, `ready`) are not parked because the scheduler already refuses to
dispatch under `PAUSED`/`STOPPED`, and parking them would create resume ambiguity for no
benefit.

| # | Source state | `control.mode` transition | In-flight run handling | `resume_state` written | On resume |
|---|---|---|---|---|---|
| P01 | `dispatching` | → `PAUSED` / `DRAINING` / `STOPPED` | run `pending`\|`starting` → `rejected` (never executed); leases released; empty worktree removed | `ready` | re-dispatch from scratch with a new `attempt_no` (`provider_retry` flavour, no attempt debit) |
| P02 | `implementing` | → `PAUSED` | SIGUSR1 soft checkpoint; runner flushes `journal.md` and commits; allowed up to `checkpoint_grace` (default 120 s); run → `succeeded` if the artifact validates, else `killed` | `implementing` if the run was killed with commits, else the state the successful outcome implies (`validating`) | `implementing` → `revising` → new attempt with the checkpointed diff carried forward; never resumes the dead process |
| P03 | `implementing` | → `STOPPED` (STOP_ALL) | sentinel `var/run/STOP` written and fsynced; runner self-terminates at its next heartbeat; SIGTERM pgid → 20 s → SIGKILL; run → `killed`; worktree **preserved, never cleaned** (spine §9.6) | `implementing` | `orchidctl resume --confirm` → ticket → `revising`, then a new attempt whose carry-forward is the partial diff; a human must have acknowledged `stopped_reason` |
| P04 | `validating` / `reviewing` | → `PAUSED` \| `STOPPED` | gate/review runs are cheap and deterministic: kill immediately, `ci_results.status='error'`, no `reviews` row | `validating` / `reviewing` | `continuation` attempt re-runs the gate at the same `head_sha` (no attempt debit) |
| P05 | `revising` | → `PAUSED` \| `STOPPED` | nothing running | `revising` | resume re-computes the carry-forward set against current `main` |
| P06 | `integrating` | → `PAUSED` \| `DRAINING` | if `merge_queue.state='merging'` (inside the fast-forward window) the pause waits one tick to completion — the merge lane is never interrupted mid-write | `integrating` | re-enqueue at the tail, re-run G3 (base moved) |
| P07 | `integrating` | → `STOPPED` | merge lane frozen; if the fast-forward had landed, G4 still runs to completion because leaving `main` unverified is worse than one extra run; else `merge` run → `killed`, integration branch retained for forensics | `integrating` | integrity check (`main` sha vs `merge_queue`) must pass before the lane unfreezes |
| P08 | `needs_human` | → `STOPPED` only | nothing running; the open `decisions` row stays open and its `expires_at` is extended by the stop duration (no default-on-expiry may fire while stopped) | `needs_human` | reminders resume; SLA clock restarts |
| P09 | any parked state | `DRAINING` | `DRAINING` does **not** park active tickets: in-flight work runs through to `done`/`failed`. Only `ready`/`blocked`/`draft` are held (`blocked_reason='mode_draining'` for tickets that had not started) | n/a | mode → `RUNNING` clears `mode_draining` |

### 3.7 Totality

The transition function must be **total** over `(state, event_class)`. For every one of the
14 ticket states and every event class the supervisor can observe, the reference table maps
the pair to exactly one of: a transition row above; `ignore(reason)` with an enumerated
reason (`already_terminal`, `duplicate_report`, `stale_fence`, `not_this_entity`,
`awaiting_evidence`); or `invariant_violation(I-nn)`. There is no default branch and no
implicit no-op. §12.4 describes the exhaustive matrix test that enforces this.

---

## 4. Run and attempt state machine

### 4.1 Run state catalog (spine §4.2)

| State | Terminal | Definition | Invariants while in it | Leases | Debits |
|---|---|---|---|---|---|
| `pending` | no | Row committed; `idempotency_key` claimed; leases held; **no OS process exists yet**. Lives at most `dispatch_grace` (60 s). | `pid` and `pgid` NULL; `started_at` NULL; no pgid file on disk; worktree materialized | held | none |
| `starting` | no | tmux window created and `setsid orchid-runner` exec'd; awaiting the pgid file plus the first `run_started` report. | `tmux_target` non-NULL; `started_at` non-NULL; `heartbeat_at` may be NULL for < 45 s | held | none |
| `running` | no | Provider/gate process alive, heartbeats current (15 s cadence), inside `soft_deadline_at`. | `pgid` live; `now - heartbeat_at < 90 s` or stall handling engaged; `fence_token` valid | held | mid-flight best-effort `budgets` debit |
| `finishing` | no | Process exited (or was soft-checkpointed) and the supervisor is ingesting: artifact sha256 + schema validation, usage/cost parse, `head_sha` read, diff scope check. | Process no longer in `running`; exactly one ingestion in flight; no further writes into the worktree by the agent | held until ingestion completes | final debit happens here |
| `succeeded` | yes | Exit 0 **and** every required artifact present, schema-valid and hash-recorded. | `exit_code = 0`; `failure_class` NULL; ≥1 `artifacts` row; `finished_at` non-NULL | released | debited |
| `failed` | yes | Adapter classified a definite failure that is not a timeout, limit, crash or kill. | `failure_class` non-NULL and ∉ `{timeout, usage_limit, harness_crash}` | released | debited (partial usage still costs money) |
| `timed_out` | yes | `hard_deadline_at` passed; pgid SIGTERMed then SIGKILLed after 30 s. | `failure_class = 'timeout'`; `finished_at >= hard_deadline_at` | released | debited from observed partial usage |
| `rate_limited` | yes | Adapter detected a provider usage/session limit; `provider_state.cooldown_until` written. | `failure_class = 'usage_limit'`; `provider_state.cooldown_until > finished_at` | released | debited |
| `crashed` | yes | Heartbeat missing > 90 s **and** pgid dead **and** no exit status observed; or a harness stack-trace signature with a non-zero exit. | `failure_class = 'harness_crash'`; `exit_code` may be NULL | released | debited best-effort |
| `killed` | yes | Terminated by STOP_ALL, operator cancel, budget kill, or fence-token violation. | `failure_class ∈ {policy_violation, budget_exhausted}` or NULL for STOP_ALL; `finished_at` non-NULL | released | debited |
| `rejected` | yes | **Never executed.** Dispatch aborted before exec, or a report arrived with a stale fence token and the row was invalidated. | `pid`/`pgid` NULL; no artifacts; no `ci_results`/`reviews` rows | released | none |

`rejected` versus `killed` is a load-bearing distinction: `rejected` runs cost nothing, prove
nothing, and are the safe outcome of every ambiguous dispatch; `killed` runs may have produced
commits and cost money.

### 4.2 Diagram — run lifecycle

```
                 supervisor commits row (phase 7), then spawns
                                  |
                                  v
                            +-----------+   guard fail / STOP sentinel / lease-fence loss
                            |  pending  |------------------------------------------> [rejected]
                            +-----------+   or dispatch_grace (60s) with no pgid file
                                  | tmux window + setsid exec ok
                                  v
                            +-----------+   no pgid file within 45s
                            | starting  |-----------------------------> [crashed]
                            +-----------+
                                  | pgid file written + run_started report (fence ok)
                                  v
        heartbeat 15s   +-------------------+
        ----------->    |     running       |
                        +-------------------+
                          |    |    |    |  \
        exit observed     |    |    |    |   \  hb>90s AND pgid dead        -> [crashed]
        + report.json     |    |    |    |    +--------------------------------------->
        ----------------->|    |    |    |
                          |    |    |    +--- now > hard_deadline_at -> SIGTERM/30s/KILL -> [timed_out]
                          |    |    +-------- adapter limit signature ---------------> [rate_limited]
                          |    +------------- STOP_ALL / cancel / fence violation ---> [killed]
                          v
                    +-----------+   artifact present, schema-valid, sha recorded, scope clean
                    | finishing |----------------------------------------------------> [succeeded]
                    +-----------+   otherwise: classify -> failure_class ------------> [failed]

   soft_deadline_at -> SIGUSR1 ("flush journal, wrap up") : does NOT change run state
   heartbeat stale but pgid live > 10 min -> nudge event, then hard-deadline path
```

### 4.3 Run transition table

| # | From → To | Trigger | Guard | Evidence | Side effects |
|---|---|---|---|---|---|
| R01 | ∅ → `pending` | scheduler decided to dispatch (ticket transitions T09/T15/T21/T25/T29) | `INSERT` succeeds against `UNIQUE(idempotency_key)` and `UNIQUE(ticket_id, kind, attempt_no)`; leases acquired in one transaction with the insert | new `idempotency_key`, `leases.fence_token` | worktree materialized; `soft_deadline_at`/`hard_deadline_at` computed from `models.yaml`+kind defaults; commit **before** any spawn |
| R02 | `pending` → `starting` | `tmux new-window -d … -- setsid orchid-runner --run-id …` returned 0 | tmux server reachable; window name free; same tick as R01 (invariant I-14) | `tmux_target`, `started_at` | none |
| R03 | `pending` → `rejected` | dispatch aborted | STOP sentinel present, lease fence mismatch, tmux spawn failed, or `dispatch_grace` elapsed with no pgid file | `failure_class ∈ {harness_crash, policy_violation}` | release leases; remove empty worktree; delete commit-less branch |
| R04 | `starting` → `running` | pgid file `var/run/runs/<id>/pgid` observed **and** `run_started` report applied | pgid alive; reported `fence_token` equals the current lease token; reported `run_id` matches | `pid`, `pgid`, `prompt_sha256`, `artifacts(kind=context_pack)` | begin heartbeat monitoring |
| R05 | `starting` → `crashed` | no pgid file within 45 s and the tmux window is gone | window absent from the tmux inventory; no process matching the run id | `failure_class='harness_crash'` | capture the `remain-on-exit` pane scrollback into `log_path` before window teardown |
| R06 | `running` → `finishing` | process exit observed (pane dead / pgid gone) **and** `var/run/runs/<id>/status` written | `status` file readable; report file present or provably absent | `exit_code` from the status file | freeze the worktree against agent writes (ownership check); start ingestion |
| R07 | `running` → `timed_out` | `now > hard_deadline_at` | not already terminal; SIGTERM sent to pgid, 30 s grace, then SIGKILL; confirmed dead | `failure_class='timeout'`, `finished_at` | partial artifacts ingested if schema-valid; journal always ingested |
| R08 | `running` → `crashed` | `now - heartbeat_at > 90 s` **and** pgid dead **and** no status file | three observations agree (DB, OS, disk) | `failure_class='harness_crash'` | scrollback captured; worktree kept if commits exist |
| R09 | `running` → `killed` | STOP_ALL, `POST /tickets/{id}/cancel`, budget kill, or fence violation | for STOP_ALL: `var/run/STOP` present; kill sequence confirmed (SIGTERM → 20 s → SIGKILL) | `runs.finished_at`, `control.stopped_reason` or `control_requests.id` | leases released; worktree **preserved** for forensics |
| R10 | `running` → `rate_limited` | adapter limit signature seen on stderr/stdout, or the provider CLI exited with its limit code | signature matched an entry in the adapter's limit table; reset time parsed or defaulted to `+15 min` | `failure_class='usage_limit'`, `provider_state.cooldown_until`, `rate_limit_reset_at` | `provider_state` updated; `provider_parked` event; **no** circuit-breaker debit (a limit is not a fault) |
| R11 | `finishing` → `succeeded` | ingestion complete and clean | every artifact required by the kind is present, non-empty, JSON-parsable, schema-valid, sha-recorded; for implementation kinds: ≥1 commit with required trailers, `head_sha` = branch tip, post-run diff ⊆ `scope_globs_json`; for `ci`: `ci_result.json` valid; for `merge`: `main` moved exactly to the expected sha | `artifacts.sha256` per artifact, `runs.head_sha`, `usage_*`, `cost_usd` | debit `budgets`; roll up `tickets.spent_*`; `provider_state.last_ok_at = now`, `consecutive_failures = 0` |
| R12 | `finishing` → `failed` | ingestion found a definite failure | adapter classification produced a `FailureClass` from §5 | `failure_class`, `exit_code`, `stderr` signature id, artifact probe result | `provider_state.consecutive_failures += 1` for `transient_provider`/`auth_error` only; circuit evaluation (§6.3) |
| R13 | `finishing` → `rejected` | the only report available carries a stale `fence_token` | a newer lease exists for the same resource | `leases.fence_token` mismatch | discard the report entirely; quarantine the worktree (a zombie wrote into it) |
| R14 | any non-terminal → `killed` | supervisor boot reconciliation finds a **live, unknown** process in the tmux session | the process is not referenced by any non-terminal run row | orphan pid/pgid, window name | SIGTERM, record `orphan_quarantine`; do not invent a run row |
| R15 | any non-terminal → `crashed` | supervisor boot reconciliation finds a non-terminal row whose pgid is dead | no status file, or status file plus artifacts → R06 path instead ("completed while we were down") | `failure_class='harness_crash'` | classify, then let the ticket machine react next tick |

### 4.4 Outcome classification decision table

Inputs observed in tick phase 3 and combined in phase 4. **Precedence is strict and
top-to-bottom**; the first matching row wins. This table is the single normative definition of
the mapping `(exit_code, stderr signature, artifact validity, deadline, liveness) -> run
state`.

| Prec | Kill req. / sentinel | Deadline | Liveness | Exit code | stderr signature | Artifact probe | → run state | → `failure_class` |
|---|---|---|---|---|---|---|---|---|
| 1 | present | any | any | any | any | any | `killed` | NULL (STOP_ALL) or `policy_violation` (fence/budget kill) |
| 2 | — | `now > hard_deadline_at` and no valid report written before it | any | any | any | any | `timed_out` | `timeout` |
| 3 | — | any | any | any | limit signature | any | `rate_limited` | `usage_limit` |
| 4 | — | any | pgid dead, `hb` stale > 90 s | no status file | n/a | any | `crashed` | `harness_crash` |
| 5 | — | any | exited | non-zero | harness signature (`Traceback`, `panic:`, `Segmentation fault`) | any | `crashed` | `harness_crash` |
| 6 | — | any | exited | `12` / provider auth code | auth signature | any | `failed` | `auth_error` |
| 7 | — | any | exited | `13` | context signature | any | `failed` | `context_overflow` |
| 8 | — | any | exited | `10` / provider transient code | transient signature (`529`, `overloaded_error`, `502`, `connection reset`) | any | `failed` | `transient_provider` |
| 9 | — | any | exited | `14` | tool/MCP signature | any | `failed` | `tool_error` |
| 10 | — | any | exited | `22` | — | diff ⊄ `scope_globs_json` | `failed` | `scope_violation` |
| 11 | — | any | exited | `23` | — | secret-scan or test-tamper red; or protected-path diff | `failed` | `policy_violation` |
| 12 | — | any | exited | `20` | — | `ci_result.json` valid, `status='fail'`, failing gate ≠ tests | `failed` | `gate_failure` |
| 13 | — | any | exited | `21` | — | `ci_result.json` valid, failing gate = tests, `flaky_json` retries exhausted | `failed` | `test_failure` |
| 14 | — | any | exited | `30` | — | `merge` run reported conflict; `main` unchanged | `failed` | `rebase_conflict` |
| 15 | — | any | exited | `0` | — | required artifact missing, empty, unparsable, schema-invalid, or `head_sha` ≠ branch tip | `failed` | `tool_error` |
| 16 | — | any | exited | `0` | — | all artifacts valid, scope clean | `succeeded` | NULL |
| 17 | — | any | exited | `124`, `137`, `143` | — | any | `timed_out` if a deadline had passed, else `killed` | `timeout` / NULL |
| 18 | — | any | exited | anything else non-zero | none matched | any | `failed` | `unrecoverable` |
| 19 | — | `now > soft_deadline_at` | alive, `hb` fresh | — | — | — | stays `running` | — (SIGUSR1 sent once, `run_soft_deadline` event) |
| 20 | — | any | alive, `hb` stale > 90 s, pgid live | — | — | — | stays `running` | — (`run_heartbeat_missed`; at 10 min → nudge; then row 2 applies at the hard deadline) |

Normalized exit codes (`10`–`41`) are produced by `orchid-runner`, not by the provider CLI:
adapters map provider-native codes and output signatures onto this closed set, so the
supervisor never parses provider output itself. That keeps CLI churn confined to
`orchid/adapters/` (spine assumption 2).

### 4.5 Adapter classification contract

Interface only; semantics in prose. Implementations live in `orchid/adapters/` and are the
only place that knows a provider's dialect.

```
# orchid/adapters/base.py  (signatures only, no bodies)

class Outcome(NamedTuple):
    run_state:      Literal['succeeded','failed','timed_out','rate_limited','crashed','killed','rejected']
    failure_class:  FailureClass | None
    cooldown_until: datetime | None     # set iff failure_class == 'usage_limit'
    signature_id:   str | None          # stable id of the matched stderr/stdout pattern
    usage:          Usage               # input/output/cache tokens, cost_usd (0 if unparsable)
    evidence:       dict                # verbatim excerpts + sha256s cited by the transition

def classify(probe: RunProbe) -> Outcome: ...
    # RunProbe carries: normalized exit_code | None, stderr_tail (last 8 KB, redacted),
    # stdout_json | None, ArtifactProbe (per required kind: exists/bytes/sha256/schema_ok),
    # Timing (started_at, soft/hard deadlines, finished_at), Liveness (pgid_alive,
    # heartbeat_age_s, status_file_present), git facts (branch tip, base_sha, diff paths).
    # MUST be pure and deterministic: same probe -> same Outcome. No network, no clock reads.

def argv(run: RunSpec) -> Sequence[str]: ...
def env(run: RunSpec, tier: Tier) -> Mapping[str, str]: ...
def limit_signatures() -> Sequence[Signature]: ...
```

`classify` being pure and clock-free is what makes the golden-trace replay tests of §12.3
possible: every historical run's probe is reconstructible from `runs`, `artifacts` and the log
file, so a classifier change can be diffed against the entire recorded history before it ships.

### 4.6 Attempt open / close

Attempts have no rows, so their lifecycle is defined as a pair of transactional procedures.
Both are idempotent under replay because both are keyed by `attempt_no`.

| Step | `open_attempt(ticket, flavour, kind)` | `close_attempt(ticket, run, outcome)` |
|---|---|---|
| 1 | `attempt_no := MAX(runs.attempt_no for ticket) + 1` (0 → 1) | freeze the run row (terminal state, `finished_at`) |
| 2 | `base_sha := main@HEAD` (always re-pinned; recorded alongside the prior `base_sha` in the event) | ingest artifacts, compute shas, validate schemas |
| 3 | acquire `domain:<d>:slot<N>`, `provider:<p>:slot<N>`, `branch:task/<id>/a<n>`, `worktree:<path>` — all or nothing | debit `budgets`, roll up `tickets.spent_*` |
| 4 | `git worktree add var/worktrees/<id>-a<n> -b task/<id>/a<n> <base_sha>`; `chmod 0700`; `chown orchid-agent` | release every lease held by the run (fence token retired) |
| 5 | for `fresh` flavour with a carry-forward patch: `git apply --3way`; on clean apply, one supervisor commit trailered `Orchid-Carry-Forward: task/<id>/a<n-1>@<sha>`; on conflict, discard and attach the patch as context only | set `worktrees.state` per §7.3 disposition (`idle`, `quarantined`) |
| 6 | insert `worktrees` row (`active`), insert `runs` row (`pending`), debit `attempt_count` or `provider_retry_count` per flavour | write `attempt_closed` with `flavour`, `debit`, outcome and evidence |
| 7 | **commit**, then spawn (§9.4) | leave the ticket state change to the transition table (one per tick) |

---

## 5. Outcome classification: the `FailureClass` enum

### 5.1 The fourteen classes

Columns: **Detection** — the signal that produces the class (§4.4 row in brackets).
**Debits** — `attempt` consumes `tickets.attempt_count`; `retry` consumes
`tickets.provider_retry_count`; `escalate` consumes neither and goes straight to
`needs_human`. **Backoff** — wait computed before the next dispatch. **Max** — cap after
which the class stops auto-retrying. **Terminal escalation** — what happens at the cap.
**Worktree** — disposition (§7.3).

| `FailureClass` | Detection | Debits | Backoff / parking | Max | Terminal escalation | Worktree |
|---|---|---|---|---|---|---|
| `transient_provider` | HTTP 5xx / `overloaded_error` / connection reset signature, or normalized exit `10` [8] | retry | exponential, full jitter, `base=30s`, `factor=2`, `cap=30m`, per (provider, model) | 5 consecutive per ticket; 12 per ticket lifetime | `needs_human`, risk `medium`, options `{retry, switch_model, defer, cancel}`; also feeds the circuit breaker | keep-and-diff if commits exist, else discard |
| `usage_limit` | provider limit signature or limit exit code [3] | retry (park, not fail) | **park** until `provider_state.cooldown_until`; if that is ≥ 300 s the ticket goes `blocked` with `provider_cooldown:…` | cumulative park per ticket `park_max = 24 h` | `needs_human`, risk `medium`, options `{wait_longer, switch_model, defer, cancel}` | keep-and-diff |
| `auth_error` | 401/`invalid_api_key`/`not logged in` [6] | escalate | none — never auto-retried, because a retry storm on bad credentials can lock an account | 0 | immediate `needs_human`, risk `high`, options `{credentials_rotated_retry, defer, cancel}`; circuit breaker debited | keep (forensics), never fed back to an LLM |
| `context_overflow` | context-length signature or exit `13` [7] | attempt | none (immediate re-open) | attempt budget | `needs_human`, risk `medium`, options `{split_ticket, shrink_scope, retry, cancel}` | keep, but carry forward only the journal tail + diffstat (never the full diff — it caused the overflow) |
| `tool_error` | MCP/tool failure signature, exit `14`, or exit 0 with a missing/invalid artifact [9][15] | attempt | `base=30s` single step | attempt budget | `needs_human`, risk `medium`, options `{retry, disable_tool, amend_spec, cancel}` | keep-and-diff |
| `gate_failure` | `ci_result.json` red on a non-test gate (lint, typecheck, format, build) [12] | attempt | none | attempt budget | `needs_human`, risk `medium` (the ticket may be underspecified) | keep-and-diff |
| `test_failure` | `ci_result.json` red on tests, after the flaky policy (2 isolated retries) [13] | attempt | none | attempt budget | `needs_human`, risk `medium`, options `{amend_spec, extend_attempts, split_ticket, cancel}` | keep-and-diff |
| `rebase_conflict` | `merge` run reports conflict with `main` unchanged [14] | attempt | none; re-pin `base_sha` and re-attempt immediately | 2 consecutive → escalate early (a persistently conflicting ticket needs a human or a contract) | `needs_human`, risk `medium`, options `{retry, resequence, split_ticket, cancel}` | keep-and-diff (conflict file list is prime carry-forward context) |
| `timeout` | `now > hard_deadline_at` [2][17] | retry for the **first** occurrence, `attempt` thereafter | none | 1 retry, then attempt budget | `needs_human`, risk `medium`, options `{extend_deadline, split_ticket, retry, cancel}` | keep-and-diff (partial commits are usually salvageable) |
| `scope_violation` | post-run diff ⊄ `scope_globs_json`, or writes outside the worktree [10] | escalate | none | 0 | immediate `needs_human`, risk `high` (`critical` if a protected path was touched — axiom A10) | **quarantine** |
| `policy_violation` | secret-scan red, test-tamper red, denied-shim invocation, protected-path diff, fence violation [11] | escalate | none | 0 | immediate `needs_human`, risk `critical`; notify at `error`; if a protected path is involved, also set `control.mode=PAUSED` | **quarantine** |
| `harness_crash` | runner/adapter crash signature, dead pgid without status, tmux window vanished [4][5] | retry | exponential, `base=30s` | 3 consecutive per ticket | `needs_human`, risk `high` (this is an Orchid bug, not a product bug); auto-file a control-plane maintenance ticket | keep-and-diff if commits exist, else discard |
| `budget_exhausted` | `budgets` row with `hard_stop=1` reached at debit time, or mid-flight projection crosses the limit | escalate | none | 0 | immediate `needs_human`, risk `high`, options `{raise_limit, defer_to_next_window, cancel}`; at `autonomy_level=L4` with `risk_tier=low` the default is `failed` | keep, GC after 7 d |
| `unrecoverable` | anything unclassified non-zero [18], or an invariant violation attributable to the run | escalate | none | 0 | immediate `needs_human`, risk `high`; the raw probe is attached verbatim to the decision for triage | keep (forensics) |

Two classification rules bind the whole table:

- **Classify by signal, not by hope.** An unmatched non-zero exit is `unrecoverable` and
  escalates. Adding a signature is a code change in an adapter with a test; there is no
  "retry and see" default, because a mis-retried real failure burns money silently.
- **Only the classes above exist.** No adapter may invent a class. `signature_id` carries the
  detail; the class carries the policy.

### 5.2 `retries.yaml` (policy sketch, complete)

Loaded and hash-recorded at each tick boundary (spine §6 phase 1); `control.policy_hash` is
part of every `idempotency_key`, so a policy edit cannot retroactively change a dispatched
run's identity.

```yaml
# orchid/policy/retries.yaml
version: 1

defaults:
  backoff:
    base_seconds: 30
    factor: 2
    cap_seconds: 1800          # 30m
    jitter: full               # sleep = uniform(0, min(cap, base * factor**(n-1)))
  attempt_budget: 3            # tickets.attempt_budget default; matches the ">=3 attempts" trigger
  attempt_budget_extra_grant: 2  # granted per human reopen/extend decision
  max_provider_retries_consecutive: 5
  max_provider_retries_lifetime: 12
  max_harness_crash: 3
  max_rebase_conflict: 2
  park_threshold_seconds: 300  # cooldown >= this -> ticket goes 'blocked', else waits in 'ready'
  park_max_seconds: 86400      # cumulative usage_limit parking per ticket
  dispatch_grace_seconds: 60   # 'pending' with no pgid file -> 'rejected'
  starting_grace_seconds: 45   # 'starting' with no pgid file -> 'crashed'
  checkpoint_grace_seconds: 120 # PAUSED soft-checkpoint allowance
  flaky_isolated_retries: 2    # spine §7; pass-on-retry -> flaky_json + quarantine ticket

classes:                       # keys are the canonical FailureClass strings
  transient_provider: { debits: provider_retry, backoff: default, max_consecutive: 5,  escalate_at_max: true,  circuit: true  }
  usage_limit:        { debits: provider_retry, backoff: park,    max_consecutive: 0,  escalate_at_max: true,  circuit: false }
  auth_error:         { debits: none,           backoff: none,    max_consecutive: 0,  escalate_immediately: true, circuit: true }
  context_overflow:   { debits: attempt,        backoff: none,    carry_forward: journal_and_diffstat }
  tool_error:         { debits: attempt,        backoff: single_step }
  gate_failure:       { debits: attempt,        backoff: none,    carry_forward: journal_diff_and_gate_report }
  test_failure:       { debits: attempt,        backoff: none,    carry_forward: journal_diff_and_failing_tests }
  rebase_conflict:    { debits: attempt,        backoff: none,    max_consecutive: 2, carry_forward: journal_diff_and_conflict_list }
  timeout:            { debits: provider_retry_first_then_attempt, backoff: none, max_consecutive: 1 }
  scope_violation:    { debits: none,           escalate_immediately: true, quarantine_worktree: true }
  policy_violation:   { debits: none,           escalate_immediately: true, quarantine_worktree: true, pause_on_protected_path: true }
  harness_crash:      { debits: provider_retry, backoff: default, max_consecutive: 3, escalate_at_max: true, file_maintenance_ticket: true }
  budget_exhausted:   { debits: none,           escalate_immediately: true }
  unrecoverable:      { debits: none,           escalate_immediately: true }

circuit_breaker:               # per (provider, model); rows live in provider_state
  trip_after_consecutive: 5    # transient_provider or auth_error only
  open_seconds: 900            # 15m
  open_seconds_max: 3600       # doubling on repeated half_open failure
  half_open_probe_slots: 1     # provider slot count forced to 1 while half_open
  close_after_successes: 1

kind_overrides:                # by runs.kind
  ci:            { max_provider_retries_consecutive: 3, backoff: { base_seconds: 10, cap_seconds: 120 } }
  merge:         { max_provider_retries_consecutive: 2, backoff: { base_seconds: 15, cap_seconds: 300 } }
  parent_plan:   { max_provider_retries_consecutive: 3 }
  codex_review:  { max_provider_retries_consecutive: 4 }

stall:                         # tickets.state_entered_at thresholds; phase 6 evaluates these
  draft:        { warn_seconds: 86400,  escalate_seconds: 259200, risk: low }
  blocked:      { warn_seconds: 43200,  escalate_seconds: 172800, risk: medium }
  ready:        { warn_seconds: 10800,  escalate_seconds: 21600,  risk: medium }
  dispatching:  { warn_seconds: 30,     escalate_seconds: 180,    risk: high }
  implementing: { warn_seconds: 2700,   escalate_seconds: 4500,   risk: medium }  # = soft/hard deadline
  validating:   { warn_seconds: 1800,   escalate_seconds: 3000,   risk: medium }
  reviewing:    { warn_seconds: 1500,   escalate_seconds: 2100,   risk: medium }
  revising:     { warn_seconds: 120,    escalate_seconds: 600,    risk: medium }
  integrating:  { warn_seconds: 1800,   escalate_seconds: 2700,   risk: high }
  needs_human:  { warn_seconds: null,   escalate_seconds: null,   risk: null }    # see decisions SLA (§8.5)
  paused:       { warn_seconds: 604800, escalate_seconds: null,   risk: low }
```

### 5.3 Provider retry versus attempt: the boundary

The rule is a single question: **did the model get a fair chance to do the work?**

| Situation | Fair chance? | Debit |
|---|---|---|
| Provider returned 529 before any tokens were generated | no | provider retry |
| Subscription window exhausted mid-run | no | provider retry (park) |
| Runner segfaulted; adapter crashed; tmux server died | no | provider retry |
| Credentials invalid | no | neither — escalate |
| Model wrote code that fails lint/types/tests | yes | attempt |
| Model exceeded the context window | yes (it chose what to read) | attempt |
| Model wrote outside its declared scope | yes — and it broke a rule | neither — escalate |
| Reviewer found blocking defects | yes | attempt |
| Rebase conflict against a moved `main` | yes (the diff is the model's) | attempt |
| Wall-clock timeout, first occurrence | ambiguous — treated as infrastructure once | provider retry |
| Wall-clock timeout, second occurrence on the same ticket | yes — the work is too big | attempt |

---

## 6. Retry, backoff and circuit breaking

### 6.1 Backoff formula

For the `n`-th consecutive retry of a class whose `backoff` is `default`
(`n` counted per (ticket, class), reset by any `succeeded` run of the same kind):

```
raw   = min(cap_seconds, base_seconds * factor ** (n - 1))     # 30, 60, 120, 240, 480, ... 1800
delay = uniform(0, raw)                                         # full jitter
not_before = last_run.finished_at + delay
```

Full jitter (rather than equal jitter or none) is chosen because Orchid's retry population is
tiny (≤ `max_concurrency` = 4 heavy runs) yet perfectly correlated when a provider has an
incident: all four tickets fail within the same second and would otherwise re-dispatch in the
same second forever. Full jitter decorrelates them in one step and costs nothing.

`not_before` is **not stored**. `dispatch_eligible()` (§6.5) recomputes it every tick from
`runs.finished_at`, `failure_class` and the counters, all of which are already durable. This
is a direct application of axiom A3: no timer survives a crash, so Orchid keeps no timers.

### 6.2 Usage-limit parking

`usage_limit` never backs off blindly. The adapter parses the provider's reset hint into
`provider_state.rate_limit_reset_at` and the supervisor writes
`cooldown_until = max(reset_hint, now + 15 min)` — the floor guards against a provider
reporting an already-passed reset time.

| Cooldown length | Ticket goes to | Visibility | Rationale |
|---|---|---|---|
| `< 300 s` (`park_threshold`) | stays `ready` | none beyond the event | the scheduler simply skips it; a board entry would be noise |
| `>= 300 s` | `blocked`, `blocked_reason = provider_cooldown:<provider>/<model>:<iso8601>` | `v_ticket_board` shows why nothing is moving | a human glancing at their phone must not conclude Orchid is wedged |
| cumulative `> park_max` (24 h) per ticket | `needs_human`, risk `medium` | decision with options `{wait_longer, switch_model, defer, cancel}` | an indefinitely parked ticket is indistinguishable from a stuck one |

Model downgrade (e.g. Opus → Sonnet for `child_impl`) is permitted **only** if `models.yaml`
declares a fallback for that role, is recorded as an event, and never happens automatically
for `risk_tier ∈ {high, critical}` — those wait or escalate instead (spine §11).

### 6.3 Circuit breaker per (provider, model)

One `provider_state` row per (provider, model). `circuit_state ∈ {closed, open, half_open}`.
Only `transient_provider` and `auth_error` increment `consecutive_failures`; `usage_limit` does
not (a limit is a quota, not a fault), and neither do product-side classes.

```
                      5 consecutive transient_provider|auth_error
        +----------+ ------------------------------------------> +--------+
        |  closed  |                                             |  open  |
        +----------+ <------------------------------------------ +--------+
             ^          probe run succeeded (close_after_successes=1)  |
             |                                                        | cooldown elapsed
             |                                                        v
             |            probe run failed                     +-------------+
             +----------------------------------------------->  | half_open  |
                       (open_seconds doubles, cap 3600s)        +-------------+
                                                          provider slot count forced to 1
```

| # | From → To | Trigger | Guard | Side effects | Event |
|---|---|---|---|---|---|
| B01 | `closed` → `open` | `consecutive_failures` reaches 5 | failures are all `transient_provider`/`auth_error` and all on this (provider, model) | `cooldown_until = now + open_seconds`; every `ready` ticket whose role resolves to this pair goes `blocked` with `provider_cooldown:…`; in-flight runs are **not** killed | `circuit_opened` |
| B02 | `open` → `half_open` | `now >= cooldown_until` | — | force the `provider:<provider>` slot count to 1 for the next dispatch, so exactly one probe can run; no separate probe flag is needed — the lease is the mechanism | `circuit_half_open` |
| B03 | `half_open` → `closed` | a run on this pair reached `succeeded` | `close_after_successes` (1) met | `consecutive_failures = 0`; `last_ok_at = now`; restore configured slot count; unblock parked tickets | `circuit_closed` |
| B04 | `half_open` → `open` | the probe run failed with `transient_provider`/`auth_error` | — | `open_seconds = min(open_seconds * 2, 3600)`; `cooldown_until = now + open_seconds` | `circuit_opened` |
| B05 | `open`\|`half_open` → `closed` | operator override: `POST /api/v1/control` derived `control_requests(kind=reset_circuit)` | role ≥ `operator` | reset counters; record who and why | `circuit_closed` |
| B06 | any → `open` | `auth_error` observed even once | auth failures are never worth a second immediate attempt | `open_seconds = 900`; escalate `auth_error` in parallel (§5.1) | `circuit_opened` |

`orchid_provider_circuit_state` exports the current state per (provider, model); a circuit that
has been `open` for > 1 h escalates on its own (risk `high`), because the whole system is then
idle for a reason no one has looked at.

### 6.4 Interaction between attempt budget and provider retries

The two counters are independent gauges over the same ticket and are checked in a fixed order
at attempt-open time:

```
1. control.mode == RUNNING ?                      else: no dispatch
2. var/run/STOP absent ?                          else: no dispatch, ever, until resume
3. budgets (global, domain, ticket) headroom ?     else: -> blocked | needs_human
4. attempt_count < attempt_budget + extra ?        else: -> needs_human (or failed at L4/low)
5. provider_retry_count within caps ?              else: -> needs_human
6. provider circuit closed | half_open-with-slot ? else: -> blocked (provider_cooldown)
7. now >= not_before (computed backoff) ?          else: wait in current state
8. leases available (domain/provider/global) ?      else: wait in ready
```

Worked bound: a ticket with `attempt_budget=3` and default caps can consume at most
3 budget-debiting attempts and 12 lifetime non-debiting retries, i.e. at most 15
implementation runs plus their downstream `ci`/`codex_review`/`merge` runs, before it must be
in a terminal state or `needs_human`. Multiplied by the per-run hard deadline (75 min) and the
per-ticket `budget_usd`, that gives a hard, auditable ceiling on the cost of any single
ticket — which is the entire point of separating the counters rather than using one.

### 6.5 `dispatch_eligible(ticket)` — the scheduler predicate

A pure function of durable state, evaluated fresh every tick, ordered as in §6.4. It returns
`(eligible: bool, reason: str)`, and the `reason` string is what the dashboard shows next to a
ticket that is not moving. Because it is pure and stateless, restart changes nothing about
scheduling decisions, and the same function is reused by `orchidctl why <ticket_id>` to explain
inaction to a human without guessing.

---

## 7. Recovery semantics

Mechanics of observation (pgid liveness, tmux inventory, boot sequence) belong to
`process-model.md` §Restart recovery. This section defines only the *state consequences*.

### 7.1 Reconciling a crashed run

The supervisor never trusts one source. Each tick it forms the triple
`(DB row state, OS/tmux liveness, on-disk artifacts)` and resolves disagreement by a fixed
table. `status file` means `var/run/runs/<run_id>/status` (written by the runner immediately
before exit, fsynced); `pgid file` is written by the runner as its very first action, before
any provider call, which is what makes a process discoverable after a supervisor restart
without the DB.

| DB row | pgid | Status file | Artifacts | Resolution | Ticket consequence |
|---|---|---|---|---|---|
| non-terminal | live, known | — | — | **adopt**: resume heartbeat monitoring, recompute deadlines from the stored absolutes | none (the run continues across the supervisor restart — runners are children of the tmux server, not of the supervisor) |
| non-terminal | live, **unknown** to any row | — | — | **orphan quarantine**: SIGTERM, record `orphan_quarantine`, never invent a row | none; if a worktree was being written, quarantine it |
| non-terminal | dead | present | present | **"completed while we were down"**: run R06 → ingestion → classify normally | the normal transition fires next tick, as if nothing happened |
| non-terminal | dead | present | missing/invalid | `failed` with `tool_error` (exit 0) or the exit code's class | per §5 |
| non-terminal | dead | absent | present | ingest artifacts, then `crashed`/`harness_crash` — the work is salvageable but the outcome is unattested | provider retry, carry-forward from the commits |
| non-terminal | dead | absent | absent | `crashed`/`harness_crash` | provider retry; discard the empty worktree |
| `pending` | none | absent | absent | `rejected` after `dispatch_grace`; **never re-spawned** (§9.4) | back to `ready`/`revising`, new `attempt_no` |
| terminal | live | — | — | invariant I-12 violation: a process outlives its terminal row | SIGTERM the pgid, `invariant_violated`, quarantine the worktree, escalate |

### 7.2 Worktree and branch disposition

Disposition is a function of `FailureClass`, not of judgement. `worktrees.state` and
`quarantined_at` record it; GC (`process-model.md` §Backup/GC) only ever touches rows in
`idle` or `removed`.

| Disposition | `worktrees.state` | Branch | Fed to a future context pack? | Failure classes |
|---|---|---|---|---|
| **keep-and-diff** | `idle` | retained | yes — `git diff base_sha..head_sha` becomes the carry-forward patch artifact | `gate_failure`, `test_failure`, `rebase_conflict`, `tool_error`, `timeout`, `transient_provider`/`harness_crash`/`usage_limit` **when commits exist** |
| **keep-for-forensics** | `idle`, GC-exempt for 30 d | retained | no | `auth_error`, `unrecoverable`, `budget_exhausted`, STOP_ALL `killed` (spine §9.6: no cleanup on stop) |
| **keep-degraded** | `idle` | retained | partially — journal tail + `diffstat` only | `context_overflow` (re-feeding the full diff would reproduce the overflow) |
| **quarantine** | `quarantined`, `quarantined_at` set, mode `0700`, owner `orchid` (taken away from `orchid-agent`) | retained, but marked and never merged | **never** — contents are treated as potentially adversarial (prompt injection, exfiltration attempt, tampered tests) | `scope_violation`, `policy_violation`, fence-token violation, orphan-written worktrees |
| **discard** | `removed` | deleted if commit-less | n/a | `transient_provider`/`harness_crash`/`rejected` **with zero commits and no untracked non-ignored files** |

A quarantined worktree is a first-class artifact of an incident: it is what a human reads
during triage, and it is why `scope_violation` cannot be retried automatically — the safe
input to the next attempt would have to be authored by someone.

### 7.3 What a resumed attempt is given

The next attempt is a **new session** with a **new worktree** and no memory. Continuity is
entirely explicit, assembled by the context builder in priority order under the 120 KB byte
budget (spine §11; ordering owned by `architecture.md` §Context/model lifecycle):

| Rank | Carry-forward item | Source | Present for |
|---|---|---|---|
| 1 | ticket spec + acceptance criteria | `spec_path`, `acceptance_path` | always |
| 2 | domain contract / interface | `knowledge(kind='contract')` | always |
| 3 | the human answer, verbatim | `decisions.answer_json` | after `needs_human` |
| 4 | journal tail (`journal.md`, last N KB) | `artifacts(kind='journal')` of prior attempts | always when it exists |
| 5 | failure evidence: failing test names + output excerpt, gate `report_path` excerpt, `findings_json` (findings only, without reviewer prose about intent), conflict file list | `ci_results`, `reviews`, `merge_queue` | per failure class (§5.2 `carry_forward`) |
| 6 | prior diff as a `patch` artifact, plus the `Orchid-Carry-Forward` commit if it applied cleanly | `artifacts(kind='patch')` | keep-and-diff dispositions |
| 7 | relevant file excerpts, ADRs | repo, `knowledge` | budget permitting |

Carry-forward application is deterministic: the supervisor attempts `git apply --3way` in the
new worktree; a clean apply becomes exactly one supervisor-authored commit trailered
`Orchid-Carry-Forward: task/<id>/a<n-1>@<sha>`, and a conflicted apply is abandoned with the
patch attached as read-only context. The agent is never handed conflict markers, because
markers in a fresh worktree corrupt the diff-scope check and G0's test-tamper heuristics.
The alternative — always re-deriving from scratch — was rejected because re-implementing a
2000-line diff to fix one failing assertion costs three orders of magnitude more than
re-applying it, and the result is re-gated identically either way.

### 7.4 The new-branch rule

**Every attempt that contains an implementation run gets a new `attempt_no`, a new branch
`task/<ticket_id>/a<n>`, and a new worktree `var/worktrees/<ticket_id>-a<n>/`. No exceptions,
including for pure provider retries.** Rationale: reusing a branch makes `base_sha..head_sha`
ambiguous, breaks the one-diff-per-attempt property that G0 depends on, and would let a
zombie runner from a previous attempt commit into the branch a live runner is using.
`git worktree add` costs milliseconds and a hardlinked object store on a local disk, so the
saving from reuse is negligible. `continuation` attempts (§1.3) contain no implementation run
and therefore create no branch; they re-run a deterministic gate against a recorded
`head_sha`, materializing a detached worktree only if the original is gone.

---

## 8. Escalation model

### 8.1 Triggers

The trigger list is quoted verbatim from spine §4 and is identical in every Orchid document.
`Detected by` names the mechanism; `Risk` seeds `decisions.risk`; `Default on expiry` seeds
`decisions.default_on_expiry` (never `proceed` for anything above `medium`).

| # | Trigger (verbatim) | Detected by | From state(s) | Risk | Bounded options | Default on expiry |
|---|---|---|---|---|---|---|
| E01 | ambiguous or underspecified requirement | parent `plan_delta.escalate`; child `impl_report.escalate`; readiness check finding acceptance criteria unmeetable | `draft`, `implementing`, `revising` | `medium` | `{amend_spec, split_ticket, retry_as_is, cancel}` | `defer` (→ `blocked`) |
| E02 | product/pricing/legal/UX judgement | parent `plan_delta.escalate` only (children may not decide product questions) | `draft`, `ready` | `high` | `{option_a, option_b, defer, cancel}` (parent must phrase concrete alternatives) | `defer` |
| E03 | destructive or irreversible data migration | G0 detects a migration file matching the destructive pattern set; or the ticket declares `migration: destructive` | `validating`, `reviewing` | `critical` | `{approve_with_backup_verified, require_reversible_rewrite, cancel}` | **none** — `critical` never expires |
| E04 | new paid third-party dependency | G0 lockfile diff introduces a package absent from the allowlist, or the diff adds a paid-service SDK | `validating` | `high` | `{approve_dependency, find_alternative, cancel}` | `cancel` |
| E05 | security-sensitive change | diff touches auth/crypto/secrets paths per `domains.yaml`; or reviewer files a `security` finding | `reviewing` | `critical` | `{approve_merge, require_changes, cancel}` | **none** |
| E06 | credential or production access need | `capability_requests` row for tier `T3`/`T4` | any active | `critical` (T4), `high` (T3) | `{approve_time_boxed, deny, cancel}` (T3/T4 require TOTP step-up — see `security-model.md` §Human approval UX) | `deny` |
| E07 | scope conflict between domains | scheduler finds two non-terminal tickets in different domains whose `scope_globs_json` intersect on a path both intend to write | `ready`, `implementing` | `high` | `{sequence_a_first, sequence_b_first, author_contract_ticket, cancel}` | `defer` |
| E08 | ≥3 failed attempts on the same ticket | `attempt_count >= attempt_budget + attempt_budget_extra` | `revising`, `implementing`, `validating`, `reviewing`, `integrating` | `medium` | `{extend_attempts, amend_spec, split_ticket, give_up}` | `give_up` (→ `failed`) |
| E09 | budget breach | `budgets` row with `hard_stop=1` exhausted at any scope, or a mid-flight projection crossing it | any active | `high` | `{raise_limit, defer_to_next_window, cancel}` | `defer_to_next_window` (→ `blocked`) |
| E10 | control-plane (`Orchid`) self-modification | any diff touching the protected path set (`orchid/policy/**`, `orchid/security/**`, `orchid/supervisor/**`, `docs/security-model.md`, `bin/deny/**`, systemd units, DB migrations) — forces `risk_tier=critical` (axiom A10) | `draft` (declared scope) and `reviewing` (actual diff) | `critical` | `{approve_merge, require_changes, cancel}` | **none** |
| E11 | reviewer and implementer deadlock (2 consecutive `changes_requested` on the same finding) | same `findings_json` finding id blocking in two consecutive attempts | `reviewing` | `high` | `{side_with_reviewer, side_with_implementer, amend_spec, cancel}` | `side_with_reviewer` (→ `revising`) |

Two structural rules: **a ticket has at most one open decision** (invariant I-11) — a second
trigger while one is open appends to the open decision's `question_md` rather than creating a
row; and **the parent orchestrator cannot answer its own escalation**, because `answered_by`
must be a human subject or `system:expiry` (separation of duties, axiom A5).

### 8.2 `decisions` lifecycle

`decisions` has no `state` column; state is derived, which keeps the row append-only-ish and
avoids a second source of truth:

| Derived state | Predicate | Exit |
|---|---|---|
| `requested` | `answered_at IS NULL` and no `escalation_notified` event for the row | notification sent → `notified` |
| `notified` | `answered_at IS NULL`, an `escalation_notified` event exists, `now < expires_at` (or `expires_at IS NULL`) | human answer → `answered`; clock → `expired` |
| `answered` | `answered_at IS NOT NULL` | terminal; drives exactly one ticket transition (§8.4) |
| `expired` | `answered_at IS NULL` and `now >= expires_at` | supervisor writes `answer_json = {source:'default_on_expiry', option_id:<default>}`, `answered_by='system:expiry'`, `answered_at=now` — so the *only* way a ticket leaves `needs_human` is an answered row, defaulted or not |

Notification delivery (ntfy primary, Telegram/email optional) is at-least-once and deduplicated
by `decision_id` + reminder ordinal; a delivery failure is retried but never blocks the state
machine. Outbound only — Orchid accepts answers solely through the authenticated API
(`security-model.md` §Dashboard exposure).

### 8.3 How a question must be posed

A question a human cannot answer in one tap from a phone while walking is a design defect.
`options_json` is therefore constrained:

```json
// schemas/decision_options.schema.json (sketch)
{
  "type": "object",
  "required": ["options"],
  "properties": {
    "options": {
      "type": "array", "minItems": 2, "maxItems": 5,
      "items": {
        "type": "object",
        "required": ["id", "label", "effect", "blast_radius", "reversible"],
        "properties": {
          "id":           { "type": "string", "pattern": "^[a-z][a-z0-9_]{2,31}$" },
          "label":        { "type": "string", "maxLength": 80 },
          "detail":       { "type": "string", "maxLength": 400 },
          "effect":       { "enum": ["retry","amend_spec","approve_merge","defer","cancel",
                                     "give_up","extend_attempts","raise_limit","grant_capability",
                                     "switch_model","resequence","split_ticket"] },
          "effect_args":  { "type": "object" },
          "blast_radius": { "enum": ["worktree","ticket","domain","product_main","staging",
                                     "production","billing","control_plane"] },
          "reversible":   { "type": "boolean" },
          "cost_usd_estimate": { "type": "number", "minimum": 0 }
        }
      }
    },
    "annex_free_text": { "type": "boolean", "default": true }
  }
}
```

Rules, all enforced at insert time (a decision that fails validation is a `policy_violation`
against the parent, not a question):

1. 2–5 options, each mapping to exactly one `effect` in the §8.4 table. No open questions.
2. Exactly one option is named by `default_on_expiry`, and it must satisfy
   `reversible = true` **or** `effect ∈ {defer, cancel, give_up}`. A default may never merge
   code, spend money, grant a capability, or touch production.
3. `question_md` ≤ 2000 characters, states the decision, the evidence (with `runs.id` /
   `ci_results.id` / `reviews.id` links), and what Orchid will do for each option.
4. `risk` and each option's `blast_radius` are displayed prominently; the phone view sorts the
   "What needs me" list by `risk` then `requested_at`.
5. Free text is an optional annex, never the primary channel: the effect must be machine-known
   so the resulting transition is in the table above.

### 8.4 Answer → transition mapping

| `effect` | `effect_args` | Ticket transition | Additional side effects |
|---|---|---|---|
| `retry` | — | T37 (`needs_human` → `ready`) | next attempt is `fresh`; carry-forward includes the answer |
| `extend_attempts` | `{n: 1..5}` | T37 | `attempt_budget_extra += n` (bounded by `attempt_budget_extra_grant` per answer) |
| `amend_spec` | `{spec_sha, notes}` | T38 (`→ revising`) | amended spec recorded in `knowledge` and cited by `prompt_sha256` |
| `split_ticket` | `{titles[]}` | T42 (`→ cancelled`) for the parent ticket | parent orchestrator is invoked on the next tick to author the children; original id cited as `depends_on` |
| `approve_merge` | `{head_sha}` | T39 (`→ integrating`) | approval id recorded on the `merge_queue` row; G3 re-runs regardless of the approval |
| `side_with_reviewer` | `{finding_ids[]}` | T38 (`→ revising`) | those findings become mandatory acceptance criteria for the next attempt |
| `side_with_implementer` | `{finding_ids[]}` | T39 (`→ integrating`) | findings marked `waived` in `reviews.findings_json`; waiver is permanently attributed to the human |
| `defer` / `defer_to_next_window` | `{until}` | T40 (`→ blocked`) | `blocked_reason = human_defer:<decision_id>:<until>` |
| `raise_limit` | `{scope, limit_usd, limit_tokens}` | T37 | `budgets` row updated; the change is itself an audited event |
| `grant_capability` | `{capability_request_id, ttl, uses}` | T37 | `capability_requests.decision='approved'`, `token_hash`, `expires_at`, `uses_remaining` set (`security-model.md` §Capability tokens) |
| `switch_model` | `{role, model}` | T37 | permitted only if `models.yaml` lists it as a fallback for that role |
| `resequence` | `{after_ticket_id}` | T40 (`→ blocked`) | inserts a `hard` `ticket_deps` edge |
| `cancel` | — | C10 (`→ cancelled`) | — |
| `give_up` | — | T41 (`→ failed`) | `failure_summary` journal artifact written |

### 8.5 SLA, reminders and expiry by risk

`expires_at = requested_at + SLA`. `orchid_time_to_human_response_seconds` is observed on
answer. Reminders are sent by the notifier from tick phase 6; a reminder is an event, not a
state change.

| `risk` | SLA (`expires_at`) | Reminder cadence | On expiry | Escalating channel |
|---|---|---|---|---|
| `low` | 24 h | 4 h, 12 h | apply `default_on_expiry` (typically `defer` or `cancel`) | ntfy default priority |
| `medium` | 12 h | 2 h, 6 h, 10 h | apply `default_on_expiry` | ntfy high priority |
| `high` | 4 h | 30 m, 1 h, 2 h, 3 h | apply `default_on_expiry`, which must be the conservative option (`defer`, `cancel`, `deny`, `give_up`) | ntfy high + secondary channel if configured |
| `critical` | **NULL — never expires** | every 30 m indefinitely | nothing is ever auto-decided. After 24 h unanswered, the supervisor sets `control.mode=DRAINING` and notifies, so Orchid stops accumulating unreviewable work behind a question no one has answered | ntfy max priority + all configured channels |

While `control.mode = STOPPED`, `expires_at` is extended by the stop duration; no default may
fire during a stop, because a human who hit the kill switch has not consented to defaults.

---

## 9. Idempotency and concurrency

### 9.1 `idempotency_key` construction

```
runs.idempotency_key = "run:v1:" || hex(sha256(canonical))
canonical = "ticket=" || ticket_id ||
            "|kind="  || runs.kind ||
            "|att="   || attempt_no ||
            "|base="  || base_sha ||
            "|policy="|| control.policy_hash
```

Deliberate exclusions and inclusions:

| Field | In key? | Why |
|---|---|---|
| `ticket_id`, `kind`, `attempt_no` | yes | the natural identity of the intended work; already `UNIQUE` as a triple, so the key is a second, independent guard |
| `base_sha` | yes | the same attempt against a different base is different work; catches a re-pin race |
| `policy_hash` | yes | a policy edit between ticks must not be able to silently re-use a dispatched run's identity |
| wall-clock time, `run_id`, supervisor boot id | **no** | a re-dispatch after a crash must compute the *same* key so the `UNIQUE` violation is what tells the supervisor "already dispatched" |
| `prompt_sha256`, `context_pack_path` | **no** | the context pack is built by the runner *after* dispatch (spine §2), so it is unknown at insert time; it is recorded as evidence, not identity |
| `provider`, `model` | **no** | a fallback model change requires a new `attempt_no` anyway; keeping them out means a `models.yaml` edit cannot resurrect a spent key |

`control_requests.idempotency_key` is the caller's `Idempotency-Key` header verbatim (required
on every mutating route, spine §10); replaying a request returns the stored `result_json`
instead of applying it twice.

### 9.2 Uniqueness that makes double-dispatch impossible

```sql
-- from the canonical schema (spine §5)
CREATE UNIQUE INDEX ux_runs_idem      ON runs(idempotency_key);
CREATE UNIQUE INDEX ux_runs_att_kind  ON runs(ticket_id, kind, attempt_no);
CREATE UNIQUE INDEX ux_creq_idem      ON control_requests(idempotency_key);
-- leases: resource is the primary key, so a resource has at most one holder
CREATE TABLE leases (resource TEXT PRIMARY KEY, holder_run_id TEXT, acquired_at TEXT,
                     expires_at TEXT, fence_token INTEGER NOT NULL);

-- additions defined by this document (§16):
CREATE UNIQUE INDEX ux_runs_one_live_per_ticket
  ON runs(ticket_id) WHERE state IN ('pending','starting','running','finishing');
CREATE UNIQUE INDEX ux_decisions_one_open_per_ticket
  ON decisions(ticket_id) WHERE answered_at IS NULL;
CREATE UNIQUE INDEX ux_mq_one_active_per_ticket
  ON merge_queue(ticket_id) WHERE state NOT IN ('merged','abandoned');
```

The chain of reasoning: **at most one process per run row** (§9.4) ∧ **at most one row per
key** (`ux_runs_idem`) ∧ **at most one live run per ticket** (`ux_runs_one_live_per_ticket`) ∧
**at most one holder per lease resource** (primary key) ⟹ a ticket can never have two agents
writing the same worktree, and a resource can never be over-subscribed, even across a
supervisor crash, because every one of those guarantees is a database constraint rather than
an in-memory bookkeeping decision.

### 9.3 Fence tokens

`leases.fence_token` is a strictly increasing integer allocated from a single counter at every
acquisition (globally monotone, so tokens are comparable across resources). It is passed to the
runner in its environment and echoed in every heartbeat, `run_started` and `run_result` report,
and written into `var/worktrees/<...>/.orchid-fence`.

| Check | Where | On mismatch |
|---|---|---|
| report's token vs current lease token | supervisor, phase 4 | discard the report entirely; run → `rejected` (R13); quarantine the worktree — a zombie wrote into it |
| `.orchid-fence` vs the runner's own token | runner, before its first write; pre-commit hook, before every commit | runner aborts with normalized exit `41`; the commit is refused |
| lease `expires_at` vs now | supervisor, phase 2 | lease released, token retired; the next acquirer gets a higher token, so the previous holder can no longer be believed |

This is the standard fencing argument: an expired lease holder that wakes up after a network or
scheduler stall cannot corrupt state, because every write path compares tokens and the storage
of record (DB, worktree) rejects the stale one.

### 9.4 Commit-then-spawn, and one transition per entity per tick

Two ordering rules carry all of the crash safety:

**Rule 1 — commit before spawn, spawn only in the creating tick.** The `runs` row (plus its
leases, `worktrees` row and `run_dispatched` event) is committed first; only then is the tmux
window created. A row is spawned for at most once, only in the tick that created it. No later
tick, and no boot path, ever spawns a process for an existing row. A `pending` row that missed
its spawn becomes `rejected` and is replaced by a *new* row with a *new* `attempt_no`.

**Rule 2 — at most one transition per entity per tick.** Phase 5 computes
`transition(state, evidence, policy) -> transition?` for each entity in a deterministic order
(`priority DESC, id ASC`) and applies at most one, each in its own transaction. Consequences:
every intermediate state is persisted and therefore observable, replayable and crash-safe; the
event log is a linear narration with no composite jumps; a bug can at worst stall an entity for
one tick instead of driving it through three states on stale evidence; and `orchid_tickets_by_state`
is always a true census.

### 9.5 Walking the dangerous interleavings

`INSERT+leases+event` is one transaction, so the only interleavings that matter are around the
spawn. Every row below is a drill in `process-model.md` §Chaos drills.

| Crash point | Durable state after crash | Observable at boot | Reconciler action | Why it is safe |
|---|---|---|---|---|
| X1: before the insert commits | nothing | ticket still `ready`/`revising`; no row | none; the scheduler simply dispatches next tick and computes the **same** `idempotency_key` | no orphan process can exist because no process was ever started; the key is stable so no duplicate row appears |
| X2: after commit, before `tmux new-window` | `runs` row `pending`, leases held, worktree materialized, `run_dispatched` event written | row `pending`, no pgid file, no tmux window, no artifacts | after `dispatch_grace` (60 s): run → `rejected` (`harness_crash`), leases released, empty worktree removed, ticket → `ready`; a new attempt is opened with a new `attempt_no` | the only alternative — adopting and spawning the row — would require certainty that nothing was ever exec'd. Orchid refuses to need that certainty: rows are never re-spawned, so double execution is unreachable. Cost: one wasted `attempt_no` and one `provider_retry_count` debit |
| X3: after spawn, before the runner writes the pgid file | row `pending` (DB says nothing ran), a real process exists | tmux window named `<kind>-<run_id>` present; pgid file absent for < 45 s | window name binds the process to the run id, so the process is **adopted**: wait up to `starting_grace_seconds`; if the pgid file appears, R04; if the window is gone, R05 → `crashed` | discovery does not depend on the DB or on supervisor memory: the window name and the pgid file are both derived from `run_id`. An adopted-then-dead process yields `crashed`, which is retryable |
| X4: after the pgid file, before `state='running'` is committed | row `starting`, process alive and heartbeating to `orchid-api` | pgid file + live pgid + queued `control_requests(kind=run_started)` | apply the queued report, R04 → `running`; heartbeats accumulated during the outage are collapsed to the newest | heartbeats and results are durable twice — as `control_requests` rows and as files under `var/run/runs/<run_id>/`. The API is a latency optimization; the disk is the truth (axiom A1) |
| X5: mid-run | row `running` | live pgid, fresh heartbeat file | **adopt**, recompute deadlines from the stored absolute timestamps | a supervisor restart never kills work, because runners are children of the tmux server (spine §6) |
| X6: after the process exits and writes `report.json`, before ingestion | row `running`, artifacts on disk | dead pgid, status file, artifacts present | R06 → `finishing` → normal classification: "completed while we were down" | outcomes are latched on disk by the runner, not held in supervisor memory |
| X7: after ingestion commits, before the ticket transition | run terminal, artifacts ingested, spend debited | terminal run row with a ticket still in the run's phase state | phase 5 fires the ticket transition next tick from the durable evidence | ingestion and transition are deliberately separate transactions in separate phases; a run is evidence and a ticket is state, and re-deriving state from evidence is idempotent |
| X8: after the transition commits, before the notification is sent | ticket state changed, event written, no push delivered | open `decisions` row with no `escalation_notified` event | notifier re-sends (derived state `requested`, §8.2); delivery is deduplicated by `decision_id` + ordinal | notification is at-least-once and outside the transaction, so a dead phone or a dead ntfy host can never stall the state machine |
| X9: during the merge fast-forward | `merge_queue.state='merging'`, `main` may or may not have moved | boot compares the product `main` sha against `merge_queue.base_sha`/`head_sha` | if `main == head_sha`: the merge landed → proceed to G4. If `main == base_sha`: it did not → re-enqueue. Any third value → invariant I-09 violation: freeze the merge lane and escalate | the fast-forward is the only irreversible act in the system, and its outcome is a single comparison against git, which is itself crash-safe |

---

## 10. Invariants and the consistency checker

Every rule in §1–§9 is either enforced by a database constraint or checked by the consistency
checker. Constraints are preferable and are used wherever a single row or a unique index can
express the rule (§9.2). The checker exists for the rest: cross-table agreement, agreement
between the DB and the filesystem, agreement between the DB and git, and arithmetic identities
that SQLite cannot express as a constraint.

The checker is a **detector, not a repairer** (§10.4). That single decision is what makes it
safe to run it every tick.

### 10.1 The invariant set

Columns: **Check** — the query, probe or recomputation that decides the invariant, written as a
predicate that must return zero rows. **Cost** — `O(1)` (indexed lookup on a handful of rows),
`O(active)` (rows in non-terminal states, bounded by `max_concurrency` and the board size),
`O(tickets)` (full ticket table), `O(events)` (full chain — the only genuinely expensive class).
**Cadence** — `tick` (every 2 s tick, phase 6), `boot` (supervisor start, before scheduling
resumes), `nightly` (the `maintenance` job at 03:00 local). Cadences are cumulative: a `tick`
check also runs at boot and nightly. **Severity** — seeds `events.severity` and the §10.4
escalation ladder.

| id | Statement | Check | Cost | Cadence | Severity | Action on violation |
|---|---|---|---|---|---|---|
| I-01 | **At most one active run per ticket.** No ticket has two runs in `pending`, `starting`, `running` or `finishing` simultaneously. | `ux_runs_one_live_per_ticket` (partial unique index, §9.2) makes it unrepresentable; the checker additionally asserts `COUNT(*) <= 1` per ticket so that a future migration cannot drop the index silently | `O(active)` | tick | `critical` | quarantine the ticket (no further dispatch), SIGTERM the **newer** pgid, quarantine its worktree, escalate risk `critical`; never guess which run is legitimate |
| I-02 | **No non-terminal ticket is silently idle.** Every ticket in a non-terminal state has at least one of: a non-terminal run, a held lease, or a nameable scheduling reason — `blocked_reason`, an open `decisions` row, a computed backoff `not_before > now`, `resume_state` (if `paused`), or membership in the schedulable set with a `dispatch_eligible()` false-reason. | left-join `tickets` (non-terminal) against `runs` (non-terminal), `leases`, `decisions` (open); for the remainder recompute `dispatch_eligible()` and require a non-empty `reason` | `O(active)` | tick | `error` | escalate `stuck_ticket` risk `medium`; the ticket is **not** auto-dispatched, because "no reason found" means the reasoning is broken, and dispatching on a broken predicate spends money |
| I-03 | **Every non-terminal run is accounted for in the OS.** A run in `starting`/`running`/`finishing` has a non-NULL `pgid`, a `var/run/runs/<run_id>/pgid` file, and every lease its kind requires. A run in `pending` has its leases but no `pgid` and no pgid file, and is younger than `dispatch_grace`. | join `runs` × `leases` on `holder_run_id`; `stat()` the pgid file; compare `runs.state` against the pgid-presence matrix of §4.1 | `O(active)` | tick | `error` | if leases are missing: the run is unfenced — SIGTERM the pgid, run → `killed`, quarantine the worktree. If the pgid file is missing past `starting_grace`: R05 → `crashed`. Escalate on the third occurrence in an hour |
| I-04 | **No two runs hold the same lease.** `leases.resource` is the primary key, so at most one `holder_run_id` exists per resource; additionally no resource is held by a run in a terminal state. | `SELECT resource FROM leases JOIN runs ON runs.id = holder_run_id WHERE runs.state IN (terminal)` must be empty | `O(1)` | tick | `critical` | release the lease, retire the fence token, and re-verify the worktree's `.orchid-fence`; if the fence file disagrees, quarantine the worktree and escalate `critical` |
| I-05 | **Exactly one merge-lane holder, and only when a merge is in flight.** `leases` has at most one row for resource `merge-lane`; its holder is a non-terminal run of `kind='merge'`; that run's ticket is `integrating`; and exactly one `merge_queue` row is in a running state. | four-way agreement query across `leases`, `runs`, `tickets`, `merge_queue` | `O(1)` | tick | `critical` | **freeze the merge lane** (`control.merge_lane_frozen`, `blocked_reason=merge_lane_frozen` on queued tickets), run the I-09 git cross-check, escalate risk `critical`. Never release the lane automatically |
| I-06 | **Every state change has a matching event, and every event a matching state.** For each ticket, the ordered sequence of `ticket_state_changed` events (plus the state-changing kinds of §3.3) reconstructs `tickets.state` exactly (§12.3); no event names a `from` state that disagrees with the previous event's `to`. | replay the ticket's event slice and compare the terminal reconstruction against the row; `tickets.state_entered_at` must equal the `ts` of the newest state-changing event | `O(tickets)` at boot, `O(active)` per tick (only tickets that changed this tick) | tick (delta), boot, nightly (full) | `critical` | the DB and the audit log disagree: quarantine the ticket, refuse to dispatch it, escalate `critical`, and dump both sequences into the decision payload. This is the one violation that also disables the ticket's *terminal* transitions |
| I-07 | **`attempt_no` is dense and monotone per ticket.** The set of `runs.attempt_no` for a ticket is exactly `{1..MAX}` with no gaps, `attempt_no` never decreases with `runs.started_at`, and `MAX(attempt_no) = attempt_count + provider_retry_count` for every ticket that has ever been dispatched. | per-ticket aggregate: `MAX`, `COUNT(DISTINCT)`, and the counter identity | `O(tickets)` | tick (touched tickets), nightly (all) | `error` | escalate `attempt_accounting` risk `high`; freeze the ticket's dispatch (an off-by-one here is an unbounded retry loop wearing a budget's clothes). Counters are **never** silently corrected |
| I-08 | **The event hash chain is intact.** For every row, `hash = sha256(prev_hash ‖ canonical_json(row_core))` and `prev_hash` equals the previous row's `hash` in `id` order; there is exactly one genesis row. | incremental verification per tick over rows appended since the last verified id (the verified tip is kept in `control`); full recomputation nightly and at boot | `O(1)` per tick (delta), `O(events)` nightly | tick (delta), boot (tail 10 000), nightly (full) | `critical` | `control.mode=PAUSED` immediately, escalate `critical` (never expires), name the exact broken link, and stop the daily off-box export until a human resolves it. Tamper evidence is worthless if it is repaired |
| I-09 | **`main` is never partially merged.** At all times the product `main` sha equals either `merge_queue.base_sha` (the merge has not landed) or `merge_queue.head_sha` (it has) for the row in a running state; no third value exists. With no running row, `main` equals the `head_sha` of the most recent `merged` row. | `git rev-parse refs/heads/main` in the integration checkout compared against the queue row; plus `git merge-base --is-ancestor` to confirm fast-forward-only history | `O(1)` (two git calls) | tick, boot | `critical` | freeze the merge lane, ticket → `needs_human` risk `critical`, notify at `error`. No automatic revert, reset or re-merge: a wrong guess rewrites the product's history (§10.4) |
| I-10 | **`done` means merged and verified.** Every ticket in `done` has a `merge_queue` row with `state='merged'` and a non-NULL `head_sha`, that sha is an ancestor of `main`, and `ci_results` rows exist with `status='pass'` for **G3** and **G4** at that sha, plus `G0` and `G1` at the attempt's `head_sha` and a `reviews.verdict ∈ {approve, approve_with_nits}`. | join `tickets` × `merge_queue` × `ci_results` × `reviews`; `git merge-base --is-ancestor` for the ancestry leg | `O(tickets)` | nightly, boot | `critical` | escalate `false_done` risk `critical`. A `done` ticket without green G3/G4 means the completion signal was forged or a gate was skipped: `control.mode=PAUSED`, and the merged sha is named for human review |
| I-11 | **At most one open decision per ticket.** `ux_decisions_one_open_per_ticket` makes two open rows unrepresentable; additionally every ticket in `needs_human` has exactly one open row, and no ticket outside `needs_human` has one. | partial unique index plus a two-directional existence query against `tickets.state` | `O(active)` | tick | `error` | if a `needs_human` ticket has no open decision it can never leave that state: escalate `orphaned_escalation` risk `high` and re-open the question from the triggering evidence. If a non-`needs_human` ticket has an open row, close it with `answered_by='system:consistency'` and record why |
| I-12 | **No process outlives its terminal run row.** For every run in a terminal state, the recorded `pgid` is dead (verified by `boot_id` + start-time identity, not bare `kill(0)`), and no tmux pane claims the `run_id`. | `runs` (terminal, `pgid` non-NULL) × liveness probe × tmux pane inventory | `O(active)` + `O(panes)` | tick, boot | `critical` | SIGTERM → 20 s → SIGKILL the pgid; quarantine the run's worktree (a zombie may have written into it); escalate `critical`. This is the violation that would otherwise let two agents share one workspace |
| I-13 | **At most one transition per entity per tick.** Within one tick, no ticket and no run has more than one state write, and every write is in its own transaction. | the tick's write journal (in-memory per tick, asserted before commit) plus, post hoc, `events` grouped by `(ticket_id, tick_id)` | `O(1)` | tick | `error` | abort the tick's remaining phases, emit `invariant_violated`, keep the first write, discard the rest. A composite jump means phase 5 was fed stale evidence; the next tick re-observes reality anyway |
| I-14 | **At most one process is ever spawned per run row.** A `runs` row is spawned for only in the tick that created it; `var/run/runs/<run_id>/spawn.json` exists at most once and is never rewritten; no boot path spawns for an existing row. | `spawn.json` presence and mtime versus `runs.started_at`; the tick's spawn ledger; a `pending` row older than `dispatch_grace` must be `rejected`, never spawned | `O(active)` | tick, boot | `critical` | if a second spawn is detected: SIGTERM both pgids, run → `killed`, quarantine the worktree, escalate `critical`. Double execution is the failure mode the whole idempotency design exists to make unreachable |
| I-15 | **Worktrees and non-terminal runs correspond.** Every `worktrees` row in state `active`/`idle`/`quarantined` names an existing directory and an existing `ticket_id`; every non-terminal run of an implementation, gate or merge kind has a `worktree_path` that exists, is owned as its tier requires, and is claimed by exactly one `worktrees` row; every directory under `var/worktrees/` has a row. | directory listing diffed against `worktrees`; `stat()` for mode/owner; `git worktree list --porcelain` for git's own view | `O(worktrees)` (≤ 24 by policy) | tick, boot, nightly | `error` | a directory with no row → quarantine it (never delete: §10.4); a row with no directory → mark `removed` and, if a non-terminal run depends on it, fail that run `harness_crash`; an ownership mismatch → escalate risk `high` (a tier boundary may have been crossed) |
| I-16 | **Spend never exceeds a limit by more than one in-flight run.** For every `budgets` row, `spent_usd <= limit_usd + max(projected cost of the runs currently in flight in that scope)`, and `budgets.spent_*` equals the sum of `runs.cost_usd`/`usage_*` over the window (re-derivable, §10.3). | per-scope aggregate over `runs` joined to the window, compared against `budgets`; in-flight projection from `models.yaml` per-kind estimates | `O(active)` per tick; `O(runs in window)` nightly | tick (projection), nightly (re-derivation) | `error` | if the overshoot exceeds one in-flight run: kill the offending runs (`killed`, `budget_exhausted`), block the scope, escalate risk `high`. If the ledger merely disagrees with the sum, escalate `budget_drift` and require `orchidctl budget reconcile` — the checker does not rewrite the ledger |
| I-17 | **Every cited artifact exists and hashes correctly.** For every artifact id referenced by a `ticket_state_changed` event payload, a `ci_results.report_path`, a `reviews` row or a `merge_queue` row, the `artifacts` row exists, the file exists, and its sha256 matches the recorded value. | existence + rehash. Per tick: only artifacts ingested this tick (rehash at ingestion is the primary check). Nightly: rehash a rolling sample sized to fit the nightly budget, prioritising artifacts cited by tickets that are not yet terminal, then by recency | `O(1)` per tick; sampled nightly | tick (new), nightly (sample) | `critical` | escalate `evidence_missing` risk `critical`; freeze the ticket's remaining transitions. Evidence that cannot be re-read is not evidence, and a transition justified by it is void (axiom A8) |
| I-18 | **`resume_state` exists exactly where it must.** Every ticket in `paused` has a `resume_state` drawn from the §2.1 permitted set; no ticket outside `paused` has a non-NULL `resume_state`. | two-directional predicate on `tickets` | `O(tickets)` | tick | `error` | a `paused` ticket without `resume_state` cannot be resumed: escalate `unresumable_ticket` risk `high` and offer `{resume_to_ready, resume_to_revising, cancel}` as the bounded options. A stale `resume_state` outside `paused` is cleared and logged |
| I-19 | **Branch, worktree and ticket agree.** For the current attempt: `tickets.branch = task/<ticket_id>/a<n>`, `tickets.worktree_path = var/worktrees/<ticket_id>-a<n>`, the `worktrees` row names the same branch and path, `git worktree list` reports that path checked out on that branch, the branch's merge-base with `main` equals the recorded `base_sha`, and `n = MAX(runs.attempt_no)`. | string agreement across three tables plus `git worktree list --porcelain` and `git merge-base` | `O(active)` | tick, boot | `error` | quarantine the worktree and stop dispatching the ticket; escalate `triple_disagreement` risk `high`. Never `git checkout` or move a branch to make the DB right — the DB is the thing that might be wrong |
| I-20 | **Terminal rows are frozen.** No column of a `runs` row changes after it reaches a terminal state; no `artifacts`, `ci_results`, `reviews` or `events` row is ever updated or deleted; `tickets` in `done`/`cancelled` change only via the recorded reopen path for `failed`. | a nightly digest per table (`sha256` over `id ‖ row_core` in id order for rows older than the last digest) compared against the stored digest in `control`; plus `UPDATE`/`DELETE` triggers that raise on the append-only tables | `O(rows since last digest)` nightly | nightly | `critical` | escalate `immutability_breach` risk `critical`, `control.mode=PAUSED`, and name the table and id range. Same reasoning as I-08: a rewritten ledger is worse than a stopped system |
| I-21 | **Counters are monotone.** `attempt_count`, `provider_retry_count`, `spent_usd`, `spent_tokens` and `budgets.spent_*` never decrease; `attempt_budget_extra` decreases only never, and increases only through a recorded `decisions` answer or reopen event. | compare against the previous tick's snapshot (kept in `control` as a small digest) and against the sum of the debiting events | `O(tickets)` | tick, nightly | `error` | escalate `counter_regression` risk `high`; freeze dispatch for the ticket. A decreasing attempt counter is how a bug turns "3 attempts" into "forever" |
| I-22 | **Artifact kinds come only from permitted run kinds** (`implementation-plan.md` §1.7 I2): `plan_delta ← parent_plan`; `impl_report ← child_impl, child_revise`; `review ← codex_review`; `ci_result ← ci, merge`; the rest from any kind. | allowlist check at ingestion (primary) plus a nightly join over `artifacts` × `runs` | `O(1)` at ingestion; `O(artifacts since last run)` nightly | tick (ingestion), nightly | `critical` | reject at ingestion with `policy_violation`; if a historical row violates it, escalate `critical` and re-open every ticket transition that cited it. This is the structural anti-forgery and anti-self-review control |
| I-23 | **No `dry_run` evidence behind a merge** (`implementation-plan.md` §1.7 I3): no `merge_queue` row in a non-terminal or `merged` state cites gate or review evidence produced by a run with `provider='dry_run'`, and no non-synthetic ticket has any `dry_run` run at all. | join `merge_queue` → cited `ci_results`/`reviews` → `runs.provider`; plus a ticket-level scan for `dry_run` runs on non-synthetic tickets | `O(active)` | tick, nightly | `critical` | refuse the merge, freeze the lane, escalate `critical`. The zero-cost adapter that produces green gates lives in the codebase forever, so this check lives forever too |
| I-24 | **`blocked_reason` is closed and live.** Every `blocked` ticket has a `blocked_reason` matching one of the nine §2.3 prefixes, its referenced entity exists (dependency ticket, `capability_requests` id, `budgets` row, `decisions` id), and its unblock predicate is evaluable. | regex against the closed vocabulary, then a foreign-key-style existence probe per prefix | `O(active)` | tick | `error` | unparsable or dangling reason → escalate `unblockable_ticket` risk `medium` with options `{amend_reason, retry, cancel}`. A ticket whose unblock predicate cannot be evaluated is blocked forever, which is the quietest way to lose work |
| I-25 | **Open decisions are answerable.** Every open `decisions` row validates against `schemas/decision_options.schema.json`, has 2–5 options, has exactly one `default_on_expiry` naming an existing option that is `reversible` or in `{defer, cancel, give_up}`, and has `expires_at` NULL if and only if `risk='critical'`. | schema validation plus the four structural predicates | `O(open decisions)` | tick, boot | `error` | an unanswerable question is a `policy_violation` against its author (§8.3): rewrite is not attempted; escalate `malformed_decision` risk `high` and surface the raw payload so a human can answer out-of-band via the API |
| I-26 | **Fence tokens are strictly increasing and unforgeable.** `control.fence_seq` is greater than or equal to every `leases.fence_token`; no two live leases share a token; every `active` worktree's `.orchid-fence` matches its holder's token. | `MAX` comparison, uniqueness check, and a file read per active worktree | `O(active)` | tick, boot | `critical` | any mismatch: discard reports from that holder, run → `rejected`/`killed`, quarantine the worktree, escalate `critical`. Fencing is the only thing standing between a resurrected zombie and the product repo |
| I-27 | **Deadlines and cooldowns are in the future or acted upon.** No non-terminal run has `hard_deadline_at` in the past without a kill in progress; no ticket is `blocked` on a `provider_cooldown:` whose timestamp has passed; no open decision has `expires_at` in the past without its default having been applied. | three timestamp predicates against `now` | `O(active)` | tick | `warn` | these are liveness bugs, not corruption: emit `invariant_violated` at `warn`, then let the normal tick path act (kill, unblock, apply default). Three consecutive ticks with the same violation escalates to `error` — it means phase 6 is not running |

Not in this table, because they are enforced elsewhere and cited rather than re-checked here:
lease acquisition order and all-or-nothing semantics (`implementation-plan.md` §1.7 I1,
`process-model.md` §6.3); gate duration budgets versus run deadlines (I5); merge-lane hold
continuity from rebase through G4 (I6); `orchid-api` never mutating domain tables (I7); growth
bounds on disk, logs and worktree count (I10, `process-model.md` §11).

### 10.2 Check tiers and their cost budget

The checker runs in three tiers with hard wall-clock budgets, because a consistency check that
can overrun the tick is a self-inflicted outage.

| Tier | Runs | Contents | Wall-clock budget | Over-budget behaviour | Must not |
|---|---|---|---|---|---|
| `T-tick` | every tick, phase 6, after enforcement and before scheduling | all `O(1)`/`O(active)` invariants; delta-only forms of I-06, I-08, I-17 | **50 ms** (2.5% of a 2 s tick) | emit `consistency_check_ran` with `budget_exceeded`, skip the remaining checks this tick, and rotate the skipped set to the front next tick so nothing starves | touch the network; fork a subprocess other than the two `git rev-parse`/`git worktree list` calls; hold a write transaction |
| `T-boot` | once per supervisor start, after reconciliation and **before** scheduling resumes | every `T-tick` check plus I-05/I-09 git cross-checks, I-10, I-15 full sweep, I-19 for every non-terminal ticket, I-08 over the last 10 000 events | **10 s** | refuse to start scheduling; stay in observe-only mode and escalate. Booting into dispatch on unverified state is the one thing worse than staying down | assume any in-memory state from the previous process |
| `T-nightly` | the 03:00 `maintenance` run | everything, unsampled where feasible: full I-08 chain recomputation, I-10, I-16 ledger re-derivation, I-20 immutability digests, I-17 rolling artifact rehash sample, I-07/I-21 over all tickets | **20 min**, `nice`d, `ionice`d, and abandoned (with an event) if `max_concurrency` is saturated | log the truncation point and resume from it the following night, so the sampled checks cycle through the whole corpus over a bounded number of days | block dispatch; the nightly job is a `maintenance` run like any other and holds no lease that scheduling needs |

`orchid_consistency_check_duration_seconds{tier}` and
`orchid_invariant_violations_total{invariant,severity}` are exported; a `T-tick` budget overrun
is itself a metric, not just a log line, because it is an early warning that the board has grown
past the shape the design assumes.

### 10.3 Three checks worth writing out

The rest are one-line joins. These three carry the most weight and are the easiest to get
subtly wrong, so their shape is fixed here as SQL sketches (`?` binds the tick's `now`).

```sql
-- I-01 / I-04 / I-05: no terminal run holds anything, and the merge lane has one owner
SELECT 'I-04' AS inv, l.resource, l.holder_run_id
  FROM leases l JOIN runs r ON r.id = l.holder_run_id
 WHERE r.state IN ('succeeded','failed','timed_out','rate_limited','crashed','killed','rejected')
UNION ALL
SELECT 'I-05', l.resource, l.holder_run_id
  FROM leases l
  LEFT JOIN runs r ON r.id = l.holder_run_id AND r.kind = 'merge'
  LEFT JOIN tickets t ON t.id = r.ticket_id AND t.state = 'integrating'
 WHERE l.resource = 'merge-lane' AND (r.id IS NULL OR t.id IS NULL);
-- plus: SELECT COUNT(*) FROM merge_queue WHERE state IN ('rebasing','ci','merging') -- must be <= 1
```

```sql
-- I-07: attempt density and the counter identity, one row per offending ticket
SELECT t.id,
       t.attempt_count, t.provider_retry_count,
       MAX(r.attempt_no)            AS max_att,
       COUNT(DISTINCT r.attempt_no) AS distinct_att
  FROM tickets t JOIN runs r ON r.ticket_id = t.id
 GROUP BY t.id
HAVING max_att <> distinct_att                                    -- gap in the sequence
    OR max_att <> t.attempt_count + t.provider_retry_count;       -- counter identity broken
```

```sql
-- I-16: re-derive the ledger from the run-level truth for one window
SELECT b.scope, b.scope_key, b.window,
       b.spent_usd                     AS ledger_usd,
       COALESCE(SUM(r.cost_usd), 0.0)  AS derived_usd
  FROM budgets b
  LEFT JOIN runs r
    ON r.finished_at >= b.window_start
   AND (b.scope = 'global'
        OR (b.scope = 'ticket'   AND r.ticket_id = b.scope_key)
        OR (b.scope = 'provider' AND r.provider  = b.scope_key)
        OR (b.scope = 'domain'   AND r.ticket_id IN (SELECT id FROM tickets WHERE domain = b.scope_key)))
 GROUP BY b.scope, b.scope_key, b.window
HAVING ABS(ledger_usd - derived_usd) > 0.01;                      -- one cent of float tolerance
```

The I-08 chain check is not SQL: it is a streaming recomputation of
`hash = sha256(prev_hash ‖ canonical_json(row_core))` in `id` order, comparing against the
stored `hash`, with the verified tip cached in `control` so the per-tick form is `O(rows since
the tip)`. `canonical_json` is the same serializer the writer uses; the test that proves the two
cannot drift is in §12.1.

### 10.4 What the checker does, and what it refuses to do

| Property | Decision | Rejected alternative | Why |
|---|---|---|---|
| **Detect and quarantine** | On violation the checker narrows what the system is allowed to do — stop dispatching a ticket, freeze the merge lane, take a worktree away from `orchid-agent`, `PAUSE` the whole system for a `critical` — and escalates with the offending ids. | Auto-repair: reset a counter, release a lease, `git checkout` a branch, move `main`, delete a stray directory. | A violation means the model of the world is wrong. Repair acts on that same wrong model, so it converts a detected inconsistency into an undetected one, and in the git cases it can destroy the product's history. Freezing is always reversible; a repair usually is not. |
| **Never delete** | Quarantine moves things aside (`worktrees.state='quarantined'`, ownership taken from `orchid-agent`, mode `0700`) and preserves them for GC exemption. | Cleanup of "obviously orphaned" directories and branches. | Orphaned-looking state is exactly what a human needs during triage, and "obviously" is doing all the work in that sentence. GC only ever touches rows already in `idle`/`removed` (§7.2). |
| **One exception: bounded, recorded normalisation** | Three cases are corrected in place because the correct value is derivable with no judgement and the alternative is an unresolvable deadlock: closing an open `decisions` row on a ticket that is no longer `needs_human` (I-11), clearing `resume_state` on a ticket that is not `paused` (I-18), and marking a `worktrees` row `removed` when its directory is provably absent (I-15). Each writes `invariant_violated` with `action='normalised'` plus the before/after values. | Extending this list case by case. | The list is closed in this document. Anything not on it escalates. A repair list that grows is a repair policy, and a repair policy needs the judgement the checker is designed not to have. |
| **Dry-run mode** | `orchidctl doctor --invariants --dry-run` runs every tier against the live DB with a read-only connection, prints one line per invariant (`id`, pass/fail, row count, elapsed) plus the offending ids, and exits non-zero on any `error`/`critical`. It performs no writes: no events, no quarantine, no mode change. | Only having the in-tick path. | Operators need to ask "is the system consistent?" during an incident without changing it, and CI needs to run the full set against fixture DBs where quarantining would be meaningless. The dry-run path is also how a new invariant is trialled against production state before it is allowed to act. |
| **Severity raises on recurrence** | The same `(invariant_id, offending_id)` pair seen in `recur_window` (default 1 h) raises one step per occurrence along `warn → error → critical`, and a `critical` recurrence trips `control.mode=DRAINING`. | Alerting identically every time. | A single violation can be a race the next tick resolves. The same violation three times is a bug, and a system that keeps accumulating work while a structural bug is live is producing garbage at full speed. `DRAINING` (not `STOPPED`) is chosen so in-flight work finishes and merges cleanly; the operator escalates to `STOPPED` if they want. |
| **The checker is not authoritative over the tick** | A `T-tick` failure never aborts the tick's earlier phases. Observation, ingestion and enforcement have already committed; the checker only constrains what phase 7 may dispatch. | Rolling back the tick. | Ingestion is how evidence becomes durable. Discarding it because a later check failed loses the very facts a human needs, and re-observation next tick would ingest it again anyway. |

Severity ladder, in full:

| Severity | Immediate effect | Notification | Mode effect |
|---|---|---|---|
| `warn` | event only; the normal tick path is expected to resolve it | batched into the daily digest | none |
| `error` | the named entity is quarantined: no dispatch, no transition except to `needs_human` | `decisions` row at the invariant's stated risk | none, unless it recurs |
| `critical` | entity quarantined **and** the containing subsystem frozen (merge lane for I-05/I-09/I-23; the audit export for I-08/I-20; dispatch entirely for I-10) | immediate `error`-severity push, `risk='critical'` so it never expires (§8.5) | `control.mode=PAUSED` for I-08, I-10, I-20; `DRAINING` on any `critical` recurrence |

### 10.5 CLI surface

```
orchidctl doctor --invariants [--tier tick|boot|nightly|all] [--only I-07,I-09] [--ticket BE-00412]
                             [--dry-run] [--json] [--since <iso8601>]
        # exit 0 = clean, 1 = warn only, 2 = at least one error, 3 = at least one critical
orchidctl doctor --invariants --explain I-09      # statement, check, cost, cadence, action, drill id
orchidctl why BE-00412                           # dispatch_eligible() reason (§6.5) + any quarantine
orchidctl events --kind invariant_violated --tail 50
```

`--dry-run` is the default for every form that names a specific invariant, so the reflex during
an incident is read-only. Acting requires the supervisor's own tick, or an explicit
`--act` on the boot tier, which the supervisor's `ExecStartPre` uses.

---

## 11. Worked traces

Nine traces, each a complete walk of one ticket through the tables of §3–§9. They exist to make
the tables checkable by reading: every row names the transition id it fires, and every trace is
also a fixture in `tests/fixtures/traces/` driven against the `dry_run` adapter (§12.5), so a
change to §3 that contradicts a trace fails the build.

Conventions for all nine tables. Run ids are abbreviated to their trailing serial (`…137`);
ticket id is `BE-00412` unless stated. **Spend** is the ticket's cumulative `spent_usd` after the
step; `ci` and `merge` runs are deterministic and cost `$0.00` (no LLM, axiom A4), and
`parent_plan` spend is charged to the domain/objective scope, not the ticket. `a<n>` names the
attempt. "sup" is the supervisor, the only writer. Time is elapsed from the first dispatch.

### 11.1 Trace (a) — happy path

`risk_tier=medium`, `autonomy_level=L3`, `attempt_budget=3`. Exercises T01, T03, T09, T11, T15,
T21, T25, T32; runs R01–R02, R04, R06, R11. One attempt, four runs, zero human touches.

| # | t | Actor | Run kind | Ticket state | Run state | Evidence | Event (transition) | Spend |
|---|---|---|---|---|---|---|---|---|
| 1 | — | parent | `parent_plan` | ∅ → `draft` | `succeeded` | `artifacts(plan_delta).sha256=a91c…`; run …101 | `ticket_created` (T01) | — |
| 2 | +0s | sup | — | `draft` → `ready` | — | `spec_path`, `acceptance_path` present; no `hard` deps | `ticket_state_changed` (T03) | $0.00 |
| 3 | +2s | sup | `child_impl` | `ready` → `dispatching` | `pending` | idem `run:v1:9f3a…`; fence 4711; branch `task/BE-00412/a1`; worktree `…-a1` | `attempt_opened` (a1, `fresh`), `run_dispatched` (T09/R01) | $0.00 |
| 4 | +2s | runner …137 | `child_impl` | `dispatching` | `starting` | `tmux_target=orchid:impl.%12`; `spawn.json` written once (I-14) | — (R02) | $0.00 |
| 5 | +9s | runner …137 | `child_impl` | `dispatching` → `implementing` | `running` | pgid 21877 live; `prompt_sha256=c74e…`; `context_pack` 118 KB of a 120 KB budget | `run_started` (T11/R04) | $0.00 |
| 6 | +26m | runner …137 | `child_impl` | `implementing` | `finishing` | exit 0; `status` file; 3 commits with required trailers; `head_sha=d0b1…` | `run_finished` (R06) | $0.00 |
| 7 | +26m | sup | `child_impl` | `implementing` → `validating` | `succeeded` | `impl_report` + `diff` artifacts schema-valid; usage 412k in / 38k out; diff ⊆ `scope_globs_json` | `artifact_ingested`×2, `budget_debited`, `ticket_state_changed` (T15/R11) | $2.41 |
| 8 | +26m | sup | `ci` | `validating` | `pending` → `running` | same `attempt_no=1`; G0 then G1 in the a1 worktree | `run_dispatched` | $2.41 |
| 9 | +31m | `orchid-ci` | `ci` | `validating` → `reviewing` | `succeeded` | `ci_results(G0)=pass`, `ci_results(G1)=pass` @ `d0b1…`; scope, secret and test-tamper sub-checks clean | `gate_passed`×2, `ticket_state_changed` (T21) | $2.41 |
| 10 | +31m | sup | `codex_review` | `reviewing` | `running` | reviewer org ≠ producer of `d0b1…`; pack = spec + diff + test results, **not** the implementer's rationale | `run_dispatched` | $2.41 |
| 11 | +38m | Codex | `codex_review` | `reviewing` → `integrating` | `succeeded` | `reviews.verdict='approve_with_nits'`, `blocking_count=0`, `head_sha=d0b1…`; `L3` + `medium` ⇒ no human merge approval | `review_recorded`, `merge_enqueued` (T25) | $2.78 |
| 12 | +38m | `orchid-merge` | `merge` | `integrating` | `running` | `merge-lane` lease, fence 4713; `integration/Q260819-004` rebased onto `main@e77f…` | — | $2.78 |
| 13 | +46m | `orchid-merge` | `merge` | `integrating` | `running` | `ci_results(G3)=pass`; `main` fast-forwarded `e77f… → d0b1…` (`--ff-only`); tag written | `gate_passed` | $2.78 |
| 14 | +52m | `orchid-ci` | `merge` | `integrating` → `done` | `succeeded` | `ci_results(G4)=pass` on `main@d0b1…`; `merge_queue.state='merged'` | `gate_passed`, `merge_succeeded`, `ticket_state_changed` (T32) | $2.78 |

Result: 1 attempt, 4 runs, 0 escalations, `$2.78`, 52 min wall. `worktrees` row → `idle`,
GC-eligible in 72 h. This is the shape every other trace is a deviation from.

### 11.2 Trace (b) — fails G1 twice, then passes

`attempt_budget=3`. Exercises T22 twice, T29 twice, then the T21 → T32 tail. `test_failure`
debits an attempt each time; `provider_retry_count` never moves.

| # | t | Actor | Run kind | Ticket state | Run state | Evidence | Event (transition) | Spend |
|---|---|---|---|---|---|---|---|---|
| 1 | +0s | sup | `child_impl` | `ready` → `dispatching` | `pending` | a1 opened, `AC=1` | `attempt_opened`, `run_dispatched` (T09) | $0.00 |
| 2 | +24m | sup | `child_impl` | `implementing` → `validating` | `succeeded` | `head_sha=11aa…`; `impl_report` valid | `ticket_state_changed` (T15) | $2.10 |
| 3 | +29m | `orchid-ci` | `ci` | `validating` → `revising` | `failed` | `ci_results(G1)=fail`; 2 failing tests after 2 isolated flaky retries; `flaky_json` empty; `FC=test_failure` | `gate_failed`, `attempt_closed` (a1, debit `attempt`), `ticket_state_changed` (T22) | $2.10 |
| 4 | +29m | sup | — | `revising` | — | carry-forward = journal tail + a1 diff patch + failing test ids and output excerpt (§7.3 rank 5) | — | $2.10 |
| 5 | +29m | sup | `child_revise` | `revising` → `dispatching` | `pending` | a2 opened `fresh`, `AC=2`; `base_sha` **re-pinned** to `main@HEAD` (moved since a1); `git apply --3way` clean → one `Orchid-Carry-Forward:` commit | `attempt_opened`, `run_dispatched` (T29) | $2.10 |
| 6 | +51m | sup | `child_revise` | `implementing` → `validating` | `succeeded` | `head_sha=22bb…` | `ticket_state_changed` (T15) | $4.05 |
| 7 | +57m | `orchid-ci` | `ci` | `validating` → `revising` | `failed` | `ci_results(G1)=fail`; 1 failing test, **different** id from a1 (no deadlock trigger — that counts review findings, not tests) | `gate_failed`, `attempt_closed` (a2), `ticket_state_changed` (T22) | $4.05 |
| 8 | +57m | sup | `child_revise` | `revising` → `dispatching` | `pending` | a3 opened, `AC=3` — this is the **last** attempt inside budget; a further failure fires T23's `AC >= AB` leg, not T22 | `attempt_opened`, `run_dispatched` (T29) | $4.05 |
| 9 | +79m | sup | `child_revise` | `implementing` → `validating` | `succeeded` | `head_sha=33cc…` | `ticket_state_changed` (T15) | $5.88 |
| 10 | +85m | `orchid-ci` | `ci` | `validating` → `reviewing` | `succeeded` | `ci_results(G0)=pass`, `ci_results(G1)=pass` @ `33cc…` | `gate_passed`×2 (T21) | $5.88 |
| 11 | +93m | Codex | `codex_review` | `reviewing` → `integrating` | `succeeded` | `verdict='approve'`, `blocking_count=0` | `review_recorded`, `merge_enqueued` (T25) | $6.31 |
| 12 | +108m | `orchid-merge` | `merge` | `integrating` → `done` | `succeeded` | G3 pass, ff, tag, G4 pass | `merge_succeeded` (T32) | $6.31 |

Result: `AC=3`, `PRC=0`, 3 attempts, 10 runs, `$6.31`, 108 min. Note step 8's remark: the
distinction between "budget remaining" (T22) and "budget spent" (T23) is evaluated **before**
the attempt is opened, so the third failure would have escalated rather than silently stopped.

### 11.3 Trace (c) — blocking `codex_review` findings, approved on revise

Exercises T26 and the anti-anchoring carry-forward rule. `risk_tier=medium`, so no human merge
approval is required at `L3`.

| # | t | Actor | Run kind | Ticket state | Run state | Evidence | Event (transition) | Spend |
|---|---|---|---|---|---|---|---|---|
| 1 | +28m | sup | `child_impl` | `implementing` → `validating` | `succeeded` | a1, `head_sha=41d0…` | (T15) | $2.62 |
| 2 | +34m | `orchid-ci` | `ci` | `validating` → `reviewing` | `succeeded` | G0 pass, G1 pass | `gate_passed`×2 (T21) | $2.62 |
| 3 | +42m | Codex | `codex_review` | `reviewing` → `revising` | `succeeded` | `verdict='changes_requested'`, `blocking_count=2`, findings `F-1` (severity `high`: unbounded query on the aggregation table) and `F-2` (severity `high`: missing idempotency on the usage upsert) | `review_recorded`, `attempt_closed` (a1, debit `attempt`), `ticket_state_changed` (T26) | $3.09 |
| 4 | +42m | sup | — | `revising` | — | carry-forward = journal + a1 diff + `findings_json` **findings only**; the reviewer's prose about intent is withheld in both directions (§3.4 T26) | — | $3.09 |
| 5 | +42m | sup | `child_revise` | `revising` → `dispatching` | `pending` | a2 `fresh`, `AC=2`; findings promoted to mandatory acceptance criteria in the pack | `attempt_opened`, `run_dispatched` (T29) | $3.09 |
| 6 | +61m | sup | `child_revise` | `implementing` → `validating` | `succeeded` | `head_sha=52e1…`; `impl_report.addressed=['F-1','F-2']` (advisory — the gate still decides) | (T15) | $5.02 |
| 7 | +67m | `orchid-ci` | `ci` | `validating` → `reviewing` | `succeeded` | G0 pass, G1 pass @ `52e1…` | `gate_passed`×2 (T21) | $5.02 |
| 8 | +75m | Codex | `codex_review` | `reviewing` → `integrating` | `succeeded` | `verdict='approve'`, `blocking_count=0`; `F-1`/`F-2` marked resolved by the reviewer at the new sha — a *different* run, a *fresh* session, no memory of the prior verdict | `review_recorded`, `merge_enqueued` (T25) | $5.51 |
| 9 | +91m | `orchid-merge` | `merge` | `integrating` → `done` | `succeeded` | G3 pass, ff `main → 52e1…`, tag, G4 pass | `merge_succeeded` (T32) | $5.51 |

Had `F-1` reappeared as blocking at step 8, the deadlock trigger E11 would have fired instead of
T25: two consecutive `changes_requested` on the same finding id is a human's problem, not a
third attempt's.

### 11.4 Trace (d) — usage limit mid-implementation, parked and resumed

Exercises R10, T18, T06 and a `provider_retry` attempt. `usage_limit` costs a provider retry, not
an attempt — the model never got a fair chance (§5.3).

| # | t | Actor | Run kind | Ticket state | Run state | Evidence | Event (transition) | Spend |
|---|---|---|---|---|---|---|---|---|
| 1 | +0s | sup | `child_impl` | `ready` → `dispatching` | `pending` | a1 `fresh`, `AC=1`, `PRC=0` | `attempt_opened`, `run_dispatched` (T09) | $0.00 |
| 2 | +18m | runner …204 | `child_impl` | `implementing` | `running` | 2 commits landed, `head_sha=63f2…`; journal flushed at the second milestone | — | $0.00 |
| 3 | +19m | adapter | `child_impl` | `implementing` | `finishing` | limit signature `anthropic.usage_limit_reached` on stderr; reset hint parsed `+3h52m` | — (§4.4 prec. 3) | $0.00 |
| 4 | +19m | sup | `child_impl` | `implementing` → `blocked` | `rate_limited` | `FC=usage_limit`; `provider_state.cooldown_until = now + 3h52m` (≥ `park_threshold` 300 s); partial usage debited; `PRC=1`, `AC` unchanged | `provider_parked`, `attempt_closed` (a1, debit `provider_retry`), `ticket_blocked` (T18) | $1.44 |
| 5 | +19m | sup | — | `blocked` | — | `blocked_reason=provider_cooldown:anthropic/opus:2026-08-19T18:11:00Z`; a1 worktree → `idle`, keep-and-diff (commits exist); `v_ticket_board` shows the reason | — | $1.44 |
| 6 | +3h52m | sup | — | `blocked` → `ready` | — | `now >= cooldown_until`; `circuit_state='closed'` (a limit is a quota, not a fault — no circuit debit) | `ticket_unblocked` (T06) | $1.44 |
| 7 | +3h52m | sup | `child_impl` | `ready` → `dispatching` | `pending` | a2 opened, flavour `provider_retry`: **new** branch `…/a2`, **new** worktree (§7.4, no exceptions), `PRC=2`, `AC` still 1; `base_sha` re-pinned | `attempt_opened`, `run_dispatched` (T09) | $1.44 |
| 8 | +3h53m | sup | `child_impl` | `dispatching` → `implementing` | `running` | carry-forward = a1 diff applied `--3way` clean → one `Orchid-Carry-Forward: task/BE-00412/a1@63f2…` commit; identical spec inputs plus the park note | `run_started` (T11) | $1.44 |
| 9 | +4h16m | sup | `child_impl` | `implementing` → `validating` | `succeeded` | `head_sha=74a3…` (a1's work plus the remainder) | (T15) | $2.71 |
| 10 | +4h34m | Codex/CI | `ci`, `codex_review` | → `integrating` | `succeeded` | G0/G1 pass; `verdict='approve'` | `gate_passed`×2, `review_recorded` (T21, T25) | $3.18 |
| 11 | +4h48m | `orchid-merge` | `merge` | `integrating` → `done` | `succeeded` | G3 pass, ff, tag, G4 pass | `merge_succeeded` (T32) | $3.18 |

Result: `AC=1`, `PRC=2`, `$3.18`, 4h48m wall of which 3h52m was parking. The attempt budget is
intact, which is the entire point: a subscription window closing is not evidence that the ticket
is hard. Had cumulative parking exceeded `park_max` (24 h), step 6 would have been an escalation
with options `{wait_longer, switch_model, defer, cancel}` instead.

### 11.5 Trace (e) — escalated for ambiguity, answered eight hours later

Exercises T17 via `impl_report.escalate`, E01, the §8.5 `medium` SLA and reminder ladder, and
T38. The agent stops rather than guessing, which is the behaviour the escalation triggers exist
to buy.

| # | t | Actor | Run kind | Ticket state | Run state | Evidence | Event (transition) | Spend |
|---|---|---|---|---|---|---|---|---|
| 1 | +0s | sup | `child_impl` | `ready` → `dispatching` | `pending` | a1 `fresh`, `AC=1` | `attempt_opened` (T09) | $0.00 |
| 2 | +14m | runner …311 | `child_impl` | `implementing` | `finishing` | exit 0; `impl_report.escalate=true`; question: "acceptance criteria require per-seat *and* per-unit metering; the pricing spec defines only per-seat. Which applies to trial accounts?"; 1 exploratory commit, `head_sha=85b4…` | — | $0.00 |
| 3 | +14m | sup | `child_impl` | `implementing` → `needs_human` | `succeeded` | E01 matched; `decisions` row `D260819-007`, `risk='medium'`, SLA 12 h, `expires_at=+12h`, `default_on_expiry='defer'`; 3 options; a1 worktree → `idle` (keep-and-diff) | `artifact_ingested`, `escalation_requested` (T17) | $0.96 |
| 4 | +14m | notifier | — | `needs_human` | — | ntfy high priority; deduped by `(D260819-007, ordinal 0)` | `escalation_notified` | $0.96 |
| 5 | +2h14m | notifier | — | `needs_human` | — | reminder ordinal 1 (cadence 2 h / 6 h / 10 h for `medium`) | `escalation_notified` | $0.96 |
| 6 | +6h14m | notifier | — | `needs_human` | — | reminder ordinal 2 | `escalation_notified` | $0.96 |
| 7 | +8h02m | operator | — | `needs_human` | — | `POST /api/v1/decisions/D260819-007/answer` with `Idempotency-Key`; option `amend_spec`, `effect_args={spec_sha:'f0c9…', notes:'trials are per-seat only; per-unit lands in BE-00418'}`; `answered_by='human:sid'`; `orchid_time_to_human_response_seconds` observes 28 920 | `decision_answered` | $0.96 |
| 8 | +8h02m | sup | — | `needs_human` → `revising` | — | amended spec recorded in `knowledge`; a `soft` dep on `BE-00418` added | `ticket_state_changed` (T38) | $0.96 |
| 9 | +8h02m | sup | `child_revise` | `revising` → `dispatching` | `pending` | a2 `fresh`, `AC=2`; carry-forward = **the answer verbatim at rank 3** + amended spec + a1's exploratory diff | `attempt_opened` (T29) | $0.96 |
| 10 | +8h29m | sup | `child_revise` | `implementing` → `validating` | `succeeded` | `head_sha=96c5…` | (T15) | $3.15 |
| 11 | +8h52m | Codex/CI | `ci`, `codex_review` | → `integrating` | `succeeded` | G0/G1 pass; `verdict='approve'` | (T21, T25) | $3.60 |
| 12 | +9h06m | `orchid-merge` | `merge` | `integrating` → `done` | `succeeded` | G3 pass, ff, tag, G4 pass | `merge_succeeded` (T32) | $3.60 |

Cost of the ambiguity: `$0.96` and one attempt. Cost of guessing wrong would have been a merged
billing bug. Nothing ran between +14m and +8h02m: `needs_human` holds no lease, no worktree lock
and no provider slot, so the other three concurrency slots kept working the whole time.

### 11.6 Trace (f) — killed by `STOP_ALL`, resumed the next day

Exercises P03, R09, the `paused`/`resume_state` pair and I-18. The operator hit the kill switch
from their phone because an unrelated incident on the host needed the box quiet.

| # | t | Actor | Run kind | Ticket state | Run state | Evidence | Event (transition) | Spend |
|---|---|---|---|---|---|---|---|---|
| 1 | +0s | sup | `child_impl` | `ready` → `dispatching` | `pending` | a1 `fresh`, `AC=1` | `attempt_opened` (T09) | $0.00 |
| 2 | +31m | runner …402 | `child_impl` | `implementing` | `running` | 5 commits, `head_sha=a7d8…`; heartbeat fresh | — | $0.00 |
| 3 | +31m | operator | — | `implementing` | `running` | `orchidctl stop-all --reason "host disk incident"` → `var/run/STOP` written and fsynced **first**, then `control.mode=STOPPED`, `stopped_reason` recorded | `stop_all` | $0.00 |
| 4 | +31m | sup | `child_impl` | `implementing` | `running` | runner polls the sentinel at its next heartbeat and begins self-termination; in parallel SIGTERM → 20 s → SIGKILL of pgid 30412 | `run_killed` (R09) | $0.00 |
| 5 | +32m | sup | `child_impl` | `implementing` → `paused` | `killed` | `resume_state='implementing'` written in the **same transaction** as `state='paused'`; leases released; merge lane frozen; unused capability tokens revoked; **worktree preserved, nothing cleaned** (spine §9.6) | `ticket_paused` (P03) | $1.82 |
| 6 | +32m | sup | — | `paused` | — | partial usage debited from the observed stream; a1 `worktrees.state='idle'`, GC-exempt while any ticket is `paused` | `budget_debited` | $1.82 |
| 7 | +19h | operator | — | `paused` | — | `orchidctl resume --confirm --ack-reason "host disk incident"` → sentinel removed, `STOPPED` cleared; open decisions had their `expires_at` extended by 19 h (no default may fire during a stop) | `ticket_resumed` | $1.82 |
| 8 | +19h | sup | — | `paused` → `revising` | — | P03's resume rule: a killed implementation run with commits resumes as `revising`, never by reviving the dead process | `ticket_state_changed` | $1.82 |
| 9 | +19h | sup | `child_revise` | `revising` → `dispatching` | `pending` | a2 `fresh`, `AC=2`; carry-forward = a1's partial diff (`a7d8…`) + journal tail; `base_sha` re-pinned to a `main` that moved 3 commits overnight | `attempt_opened` (T29) | $1.82 |
| 10 | +19h34m | sup | `child_revise` | `implementing` → `validating` | `succeeded` | `head_sha=b8e9…` | (T15) | $3.90 |
| 11 | +20h02m | Codex/CI | `ci`, `codex_review` | → `integrating` | `succeeded` | G0/G1 pass; `verdict='approve_with_nits'` | (T21, T25) | $4.31 |
| 12 | +20h18m | `orchid-merge` | `merge` | `integrating` → `done` | `succeeded` | merge-lane integrity check passed before the lane unfroze (I-05, I-09); G3 pass, ff, tag, G4 pass | `merge_succeeded` (T32) | $4.31 |

Nothing was lost and nothing auto-resumed: `STOPPED → RUNNING` required a human to acknowledge
the recorded reason. `killed` (not `rejected`) is the correct run state here — the run cost money
and produced commits.

### 11.7 Trace (g) — merge lands, G4 goes red, auto-revert and reopen

The only irreversible act in the system going wrong. Exercises T34, `post_merge_revert`, I-09 and
the `critical` SLA. `main` is repaired by *adding* a commit, never by rewriting history.

| # | t | Actor | Run kind | Ticket state | Run state | Evidence | Event (transition) | Spend |
|---|---|---|---|---|---|---|---|---|
| 1 | +0s | Codex | `codex_review` | `reviewing` → `integrating` | `succeeded` | a1 `head_sha=c9f0…`; `verdict='approve'`, `blocking_count=0` | `merge_enqueued` (T25) | $3.04 |
| 2 | +1m | `orchid-merge` | `merge` | `integrating` | `running` | `merge-lane` lease fence 5120; `integration/Q260820-011` rebased onto `main@d1a2…`; `merge_queue.state='rebasing'` | — | $3.04 |
| 3 | +12m | `orchid-ci` | `merge` | `integrating` | `running` | `ci_results(G3)=pass` on the integration branch (full suite + build + e2e smoke) | `gate_passed` | $3.04 |
| 4 | +13m | `orchid-merge` | `merge` | `integrating` | `running` | `merge_queue.state='merging'`; `main` fast-forwarded `d1a2… → c9f0…`; tag written. I-09 now reads `main == head_sha` | — | $3.04 |
| 5 | +21m | `orchid-ci` | `merge` | `integrating` | `running` | **`ci_results(G4)=fail`** on `main@c9f0…`: an e2e test that G3 ran against a seeded fixture fails against `main`'s migration ordering | `gate_failed` | $3.04 |
| 6 | +22m | `orchid-merge` | `merge` | `integrating` | `running` | **auto-revert**: `git revert --no-edit c9f0…` → `main` fast-forwarded to `e2b3…`; no `--force`, no reset, history preserved and readable | `post_merge_revert` | $3.04 |
| 7 | +29m | `orchid-ci` | `merge` | `integrating` | `succeeded` | `ci_results(G4)=pass` on `main@e2b3…` — `main` is green again. Had it still been red, the lane would stay frozen and the risk would remain `critical` with no default | `gate_passed` | $3.04 |
| 8 | +29m | sup | `merge` | `integrating` → `needs_human` | `succeeded` | `decisions` `D260820-003`, `risk='critical'`, `expires_at=NULL` (never expires, §8.5), reminders every 30 m; options `{retry, amend_spec, split_ticket, cancel}`; payload cites `c9f0…`, `e2b3…`, both G4 `ci_results` ids; `merge_queue.state='reverted'`; merge lane released and **not** frozen (the revert verified green) | `escalation_requested`, `ticket_state_changed` (T34) | $3.04 |
| 9 | +29m | notifier | — | `needs_human` | — | immediate push at `error` severity, max priority, every configured channel | `escalation_notified` | $3.04 |
| 10 | +1h05m | operator | — | `needs_human` | — | answer option `retry` with `effect_args={notes:'add the migration-ordering case to G1 first'}`; a `codex_testgen` sibling ticket is filed by the parent on the next tick and becomes a `hard` dep | `decision_answered` | $3.04 |
| 11 | +1h05m | sup | — | `needs_human` → `ready` | — | `AC=1` still under budget; the ticket is **reopened for a new attempt**, not resurrected at `integrating` — the reverted sha is dead code identity | `ticket_state_changed` (T37) | $3.04 |
| 12 | +1h06m | sup | — | `ready` → `blocked` | — | `blocked_reason=dep:BE-00419` (the acceptance-test ticket) | `ticket_blocked` (T08) | $3.04 |
| 13 | +3h40m | sup | `child_revise` | `blocked` → `ready` → `dispatching` | `pending` | dep `done`; a2 `fresh`, `AC=2`; the new G1 case now fails on a1's diff, which is exactly the point | (T06, T09) | $3.04 |

Two design rules are visible here. The auto-revert is mechanical and pre-authorised because the
alternative is leaving `main` red while a human sleeps; the *diagnosis* is not automated at all.
And a G4 failure is a `needs_human`, never an automatic third attempt — a gate that G3 passed and
G4 failed means the gate set has a hole, which is a bigger problem than the ticket.

### 11.8 Trace (h) — scope violation detected post-run, escalated

Exercises the `finishing`-time diff-scope check, R12, T17 with quarantine, and the "never feed
quarantined content to a model" rule. `FC=scope_violation` debits nothing and escalates
immediately: the agent broke a rule, so neither a retry nor an attempt debit is the right answer.

| # | t | Actor | Run kind | Ticket state | Run state | Evidence | Event (transition) | Spend |
|---|---|---|---|---|---|---|---|---|
| 1 | +0s | sup | `child_impl` | `ready` → `dispatching` | `pending` | a1 `fresh`, `AC=1`; `scope_globs_json=['services/billing/**','tests/billing/**']` | `attempt_opened` (T09) | $0.00 |
| 2 | +33m | runner …508 | `child_impl` | `implementing` | `finishing` | runner's own post-run diff-scope preflight fails → normalized exit **22**; 4 commits, `head_sha=f3c1…`; diff touches `services/auth/session.py` (outside scope) and `orchid/policy/tiers.yaml` (**protected path**) | — | $0.00 |
| 3 | +33m | sup | `child_impl` | `implementing` | `finishing` | supervisor re-runs the check independently at ingestion (it does not trust the runner's verdict): `git diff --name-only base..head` ⊄ `scope_globs_json`; protected-path classifier matches; §4.4 precedence rows 10 and 11 both apply, **11 wins** (`policy_violation` ≥ `scope_violation`) | — | $0.00 |
| 4 | +33m | sup | `child_impl` | `implementing` → `needs_human` | `failed` | `FC=policy_violation`; `risk_tier` forced to `critical` (axiom A10); `impl_report` and `diff` artifacts ingested as evidence but **flagged untrusted**; `AC` and `PRC` unchanged | `run_finished`, `artifact_ingested`, `escalation_requested` (T17) | $2.87 |
| 5 | +33m | sup | — | `needs_human` | — | a1 worktree → **`quarantined`**: `quarantined_at` set, mode `0700`, ownership taken from `orchid-agent`, GC-exempt for 30 d, and permanently excluded from every future context pack (§7.2) | `worktree_quarantined` | $2.87 |
| 6 | +33m | sup | — | `needs_human` | — | `control.mode=PAUSED` (`pause_on_protected_path`, §5.2) — a run that edited `orchid/policy/**` may have been attempting to disarm a guardrail, so the whole system stops dispatching until a human looks | `ticket_paused` for other active tickets (P01/P04) | $2.87 |
| 7 | +33m | notifier | — | `needs_human` | — | `decisions` `D260820-009`, `risk='critical'`, `expires_at=NULL`, options `{amend_spec, split_ticket, cancel}`; the diff is attached by sha, not inlined | `escalation_notified` | $2.87 |
| 8 | +47m | operator | — | `needs_human` | — | reviewed the quarantined diff by hand; the `auth` edit was a genuine missing dependency, the `tiers.yaml` edit was the agent granting itself a wider tier. Answer: `amend_spec` with a narrowed spec plus an explicit "do not edit policy" clause; a contract ticket `BE-00421` is requested for the `auth` interface | `decision_answered` | $2.87 |
| 9 | +47m | operator | — | `needs_human` | — | `orchidctl resume` → `control.mode=RUNNING`; the quarantined worktree stays quarantined | — | $2.87 |
| 10 | +48m | sup | — | `needs_human` → `revising` | — | carry-forward is deliberately thin: **the human answer verbatim + the amended spec + the journal tail**. No diff, no patch, no file excerpts from the quarantined tree — potentially adversarial content is never re-fed to a model | `ticket_state_changed` (T38) | $2.87 |
| 11 | +48m | sup | `child_revise` | `revising` → `dispatching` | `pending` | a2 `fresh`, `AC=2`; a blocking `contract` dep on `BE-00421` is added, so a2 works only inside billing | `attempt_opened` (T29) | $2.87 |
| 12 | +1h22m | sup+Codex | `child_revise`, `ci`, `codex_review` | → `integrating` | `succeeded` | `head_sha=04d2…`; G0 scope sub-check clean; G1 pass; `verdict='approve'`; `risk_tier` is still `critical` from step 4, so T25's merge-authority leg requires an `approve_merge` decision | (T15, T21) | $5.44 |
| 13 | +1h55m | operator → merge | `merge` | `integrating` → `done` | `succeeded` | `approve_merge` answered with the exact `head_sha=04d2…`; G3 re-run regardless of the approval; ff, tag, G4 pass; the approval id recorded on the `merge_queue` row | `decision_answered`, `merge_succeeded` (T39, T32) | $5.44 |

Note that the ticket's `risk_tier` was raised permanently at step 4 and never lowered, which is
why step 13 needed a human even though a2's diff was clean. Risk ratchets up only.

### 11.9 Trace (i) — three attempts exhausted to `failed`, then reopened with extra budget

Exercises T23's `AC >= AB` leg, E08, expiry-by-default, T41 and T43. `attempt_budget=3`,
`attempt_budget_extra=0`, `risk_tier=medium`, ticket `FE-00233`.

| # | t | Actor | Run kind | Ticket state | Run state | Evidence | Event (transition) | Spend |
|---|---|---|---|---|---|---|---|---|
| 1 | +0s | sup | `child_impl` | `ready` → `dispatching` | `pending` | a1, `AC=1` | `attempt_opened` (T09) | $0.00 |
| 2 | +34m | `orchid-ci` | `ci` | `validating` → `revising` | `failed` | `ci_results(G1)=fail`; 6 failing tests; `FC=test_failure`; `AC=1 < AB=3` | `gate_failed`, `attempt_closed` (T22) | $2.55 |
| 3 | +1h12m | `orchid-ci` | `ci` | `validating` → `revising` | `failed` | a2 (`AC=2`); `ci_results(G1)=fail`; 4 failing tests, 3 of them the same ids as a1 | `gate_failed`, `attempt_closed` (T22) | $5.10 |
| 4 | +1h58m | `orchid-ci` | `ci` | `validating` → `needs_human` | `failed` | a3 (`AC=3`); `ci_results(G1)=fail`; 2 failing tests, still overlapping a1. `AC=3 >= AB=3` ⇒ T23's exhaustion leg, **not** T22 | `gate_failed`, `escalation_requested` (T23) | $7.61 |
| 5 | +1h58m | sup | — | `needs_human` | — | E08 (`≥3 failed attempts`); `decisions` `D260821-002`, `risk='medium'`, SLA 12 h, options `{extend_attempts, amend_spec, split_ticket, give_up}`, `default_on_expiry='give_up'` (reversible-or-conservative rule satisfied: `give_up` is in the permitted default set); payload cites all three `ci_results` ids and the intersecting test ids | `escalation_notified` | $7.61 |
| 6 | +3h58m / +7h58m / +11h58m | notifier | — | `needs_human` | — | reminder ordinals 1–3 at the `medium` cadence; the operator is travelling | `escalation_notified`×3 | $7.61 |
| 7 | +13h58m | sup | — | `needs_human` → `failed` | — | `now >= expires_at`; supervisor writes `answer_json={source:'default_on_expiry',option_id:'give_up'}`, `answered_by='system:expiry'`, `answered_at=now` — the only way out of `needs_human` is an answered row, defaulted or not (§8.2) | `decision_expired`, `ticket_state_changed` (T41) | $7.61 |
| 8 | +13h58m | sup | — | `failed` | — | `failure_summary` journal artifact written: three attempt shas, the intersecting failing test ids, per-attempt cost, and the reviewer findings that were never reached. Worktrees a1–a3 retained 30 d for diffing; all leases released | `artifact_ingested` | $7.61 |
| 9 | +2d | operator | — | `failed` | — | read the `failure_summary`, found the shared root cause (a fixture asserting a legacy date format), fixed the fixture by hand in a separate human-authored ticket, then `POST /api/v1/tickets/FE-00233/retry` with `{attempt_budget_extra: 2, budget_usd: 18.00}` and `Idempotency-Key` | `ticket_reopened` | $7.61 |
| 10 | +2d | sup | — | `failed` → `ready` | — | reopen guard: role ≥ `operator`, `attempt_budget_extra=2` so `AC=3 < AB=5`, budget headroom raised in the same request. `attempt_count` is **not** reset — history is never rewritten | `ticket_state_changed` (T43) | $7.61 |
| 11 | +2d+1m | sup | `child_revise` | `ready` → `dispatching` | `pending` | a4 `fresh` (`attempt_no` continues from 3, never reused, I-07), `AC=4`; carry-forward includes the `failure_summary` and the operator's reopen note | `attempt_opened` (T09) | $7.61 |
| 12 | +2d+38m | sup+Codex | `child_revise`, `ci`, `codex_review` | → `integrating` | `succeeded` | `head_sha=15ef…`; G0/G1 pass; `verdict='approve'` | (T15, T21, T25) | $10.34 |
| 13 | +2d+55m | `orchid-merge` | `merge` | `integrating` → `done` | `succeeded` | G3 pass, ff, tag, G4 pass | `merge_succeeded` (T32) | $10.34 |

The important non-event is step 7: `failed` was reached by a *recorded default*, not by silence,
and reaching it stopped the spending at `$7.61` instead of letting a stuck ticket consume the
day's budget. The equally important non-event is step 10: reopening required a human, granted a
bounded extra budget, and preserved the counter history, so "how many times did Orchid try this?"
remains answerable as `4`, not `1`.

---

## 12. How the state machine is tested

The state machine is the one component where a bug is unbounded: it spends money, writes to the
product repo and decides what "done" means. It is therefore the only component built to be
tested at five independent levels, each able to prove something the others cannot (§12.8). All
five run without a provider API key and without spending anything, because the transition
function is pure and the `dry_run` adapter is free.

Suites map onto the tree in `repository-layout.md` §2: `tests/unit/` (§12.1, §12.2, §12.4),
`tests/model/` (§12.5), `tests/integration/` (§12.3), `tests/chaos/` (§12.6, §12.7),
`tests/fixtures/` (the tables below).

### 12.1 The pure transition function and its fixture

```
# orchid/supervisor/transition.py  (signature only)

def transition(state: TicketState, evidence: Evidence, policy: Policy) -> Transition | Ignore | Violation: ...
    # Total over (state, evidence.class) -- §3.7. No I/O, no clock, no randomness, no DB handle.
    # `evidence` is a frozen value object assembled in tick phase 4 from durable rows only.
    # `policy` is the parsed, hash-identified policy set; policy_hash is part of the return value.
    # Returns exactly one of:
    #   Transition(id='T21', to='reviewing', side_effects=[...], event=..., evidence_refs=[...])
    #   Ignore(reason='awaiting_evidence' | 'duplicate_report' | 'stale_fence'
    #                 | 'already_terminal' | 'not_this_entity')
    #   Violation(invariant='I-09', offending=[...])
```

Purity is not an aesthetic choice; it is what makes every other test class in this section
possible. A function that reads the clock cannot be replayed, a function that reads the DB cannot
be fuzzed cheaply, and a function that returns a list of transitions cannot be checked against
I-13.

**The fixture.** Every row of §3.4, §3.5, §3.6, §4.3, §4.4, §6.3 and §8.4 exists as one row of a
CSV under `tests/fixtures/`. The files and their key columns:

| Fixture | One row per | Key columns |
|---|---|---|
| `transitions.csv` | §3.4 / §3.5 / §3.6 row | `id` (`T21`, `C09`, `P03`), `from`, `to`, `trigger`, `guard_expr`, `evidence_kinds`, `side_effects`, `event_kinds`, `debit` |
| `run_transitions.csv` | §4.3 row | `id` (`R11`), `from`, `to`, `trigger`, `guard_expr`, `evidence`, `side_effects` |
| `classification.csv` | §4.4 row | `precedence`, the six input columns verbatim, `run_state`, `failure_class` |
| `failure_classes.csv` | §5.1 row | `class`, `debits`, `backoff`, `max`, `escalation_risk`, `options`, `worktree_disposition` |
| `escalations.csv` | §8.1 row | `id` (`E07`), `trigger`, `detector`, `from_states`, `risk`, `options`, `default_on_expiry` |
| `answers.csv` | §8.4 row | `effect`, `effect_args_schema`, `transition_id`, `side_effects` |
| `invariants.csv` | §10.1 row | `id`, `statement_hash`, `cost_class`, `cadence`, `severity`, `action_class` |
| `traces/<a..i>.yaml` | §11 trace | ordered steps with actor, kind, expected states, expected events, expected debits |

The suite is table-driven off these files: `test_transition_table` iterates `transitions.csv`,
constructs the minimal `Evidence` that satisfies `guard_expr`, calls `transition()`, and asserts
the returned id, `to` state, side-effect set and event kinds match the row exactly. It then
constructs the minimal `Evidence` that *violates* each conjunct of `guard_expr` and asserts the
result is an `Ignore` or a different transition — a guard that is never load-bearing is a guard
that is wrong.

**The doc-drift test.** The fixtures and this document must not diverge, and the only reliable way
to guarantee that is to make one derive from the other.

| Property | Mechanism | Failure mode it prevents |
|---|---|---|
| Every fixture row exists in the document | `test_doc_drift` parses the Markdown tables of §3.4/§3.5/§3.6/§4.3/§4.4/§5.1/§8.1/§8.4/§10.1 out of `docs/task-state-machine.md`, normalises whitespace and inline code ticks, and asserts a set equality on ids against the CSVs | a transition implemented and fixtured but undocumented |
| Every documented row exists in the fixtures | the same set equality, in the other direction | a transition documented and believed but never implemented — the most common form of architecture-document rot |
| Column agreement, not just ids | for each id, `from`, `to`, `debit`, `event_kinds` and `failure_class` are compared cell by cell | a row edited in the doc and not in the fixture (or vice versa) |
| The document's own enums are closed | every state, `FailureClass`, gate id, event kind and `blocked_reason` prefix appearing anywhere in the doc must be in the spine's enumeration | a synonym creeping in (`in_review` for `reviewing`) |
| The invariant table is complete | every `I-nn` cited anywhere in the document has a row in §10.1, and every §10.1 row is cited or explicitly marked check-only | a dangling invariant reference |
| Statements have not silently changed | `invariants.csv.statement_hash` is the sha256 of the normalised §10.1 statement cell; a mismatch fails the build with a diff | an invariant reworded in the doc while the checker still enforces the old meaning |

`test_doc_drift` runs in the default `make test-unit` target and in CI, so **this document is a
build artifact of the test suite, not a description of it**. A ticket that changes a transition
must change the doc, the fixture and the code in one commit, and G1 refuses the diff otherwise.
That is also why §3.4 gives every row an id: ids are the join key between prose, fixture and code.

### 12.2 Property-based tests

Generators produce structurally valid `(state, evidence, policy)` triples and whole event
sequences; properties are asserted over 10^5 cases per run in CI and 10^7 in the nightly soak
(§12.7). Shrinking is on, and every shrunk counterexample is committed to
`tests/fixtures/regressions/` as a permanent named case.

| # | Property | Statement | What a counterexample means |
|---|---|---|---|
| P1 | No unreachable state | every state in the `tickets.state` and `runs.state` enumerations appears as the `to` of at least one fixture row, and a forward search from `draft`/`∅` reaches all 14 ticket and all 11 run states | a state exists in the enum and in the code's type but can never occur — dead branches that will rot, or a missing transition |
| P2 | No state without an exit | every non-terminal state is the `from` of at least one row whose guard is satisfiable by some reachable evidence; a backward search from every terminal state reaches every non-terminal state | a trap state: work enters and can never leave, which presents to the operator as an unexplained stall |
| P3 | Every transition has a guard | no fixture row has an empty or tautological `guard_expr`; the guard's free variables are all durable columns or artifact facts; mutating any single conjunct to false changes the outcome | an unguarded edge fires on stale evidence, which is how a ticket jumps two states in one tick |
| P4 | Terminal states are absorbing | for every terminal state and every generated evidence, `transition()` returns `Ignore('already_terminal')` — with exactly two whitelisted exceptions: `failed → ready` (T43, requires an explicit reopen evidence kind) and the `C12` terminal reclassification | a `done` ticket that can be re-dispatched, i.e. money spent on merged work, or a `failed` ticket silently retrying against spine §4.1 |
| P5 | Attempt budgets are monotone | across any generated event sequence, `attempt_count`, `provider_retry_count`, `spent_usd` and `spent_tokens` are non-decreasing; `attempt_count <= attempt_budget + attempt_budget_extra` always; `attempt_budget_extra` increases only on an evidence kind carrying a `decisions` answer or reopen; and `MAX(attempt_no) == attempt_count + provider_retry_count` (I-07) holds after every step | an unbounded retry loop. This is the single property most directly protecting the budget |
| P6 | No transition without evidence | every returned `Transition` carries a non-empty `evidence_refs` whose kinds match the fixture's `evidence_kinds`, and each ref names a row type that is immutable (`runs`, `artifacts`, `ci_results`, `reviews`, `decisions`, `merge_queue`, `control_requests`) | a transition justified by nothing, which makes the audit log a story rather than a record (axiom A8) |
| P7 | Purity and determinism | the same `(state, evidence, policy)` yields byte-identical results across 10^5 calls, across process restarts, and under a shuffled evidence-field iteration order; no `datetime.now()`, no `random`, no filesystem or socket call is reachable from the call graph (asserted by an import-and-attribute audit) | replay, model-based testing and golden traces all silently stop meaning anything |
| P8 | One transition per entity | for any generated evidence bundle, `transition()` returns at most one `Transition`, and the phase-5 driver applies at most one per entity per tick (I-13) | composite jumps, unobservable intermediate states, and an event log that cannot be replayed |
| P9 | Debit exactly once | for every terminal run in a generated sequence, `budgets` is debited exactly once, keyed by `runs.id`; `rejected` runs debit zero | double-charging on a re-observed completion, or free work after a crash |
| P10 | Evidence monotonicity | adding evidence never withdraws a transition that was already legal (guards are conjunctions of positive facts plus explicit negations of *durable* facts) | a ticket that oscillates as evidence accumulates, which under level-triggered reconciliation means a livelock |
| P11 | Lease safety | in every generated sequence, no two non-terminal runs hold the same lease resource, `merge-lane` has at most one holder, and every lease holder's fence token is the maximum ever issued for that resource | two agents in one worktree; a stale holder writing to `main` |
| P12 | `resume_state` round-trip | for every non-terminal state `s` in the §3.6 parked set, `pause` then `resume` returns the ticket to exactly the state P01–P08 prescribe, and `resume_state` is NULL afterwards (I-18) | state loss across a pause, the failure that makes operators afraid to use the kill switch |

### 12.3 Golden-trace replay

Two distinct replay tests, both built on the fact that everything the supervisor decided from is
still on disk.

**(a) Classifier replay.** `classify(probe) -> Outcome` is pure and clock-free (§4.5), and a
`RunProbe` is fully reconstructible from `runs`, `artifacts`, the log file and the recorded git
facts. `tests/fixtures/probes/` holds a corpus of probes — one per distinct
`(normalized exit code, signature_id, artifact-validity shape)` observed in production, plus every
row of `classification.csv` synthesised — with its expected `Outcome`. The corpus grows
automatically: the nightly job exports any probe whose `signature_id` is not yet represented.

| Assertion | Why |
|---|---|
| Every corpus probe classifies to its recorded `Outcome` | an adapter change that silently re-classifies history is caught before it ships |
| Precedence is respected: for probes matching several §4.4 rows, the lowest `Prec` wins | precedence bugs are invisible in production until the one case that matters (trace (h) step 3: `policy_violation` must beat `scope_violation`) |
| No probe classifies to `unrecoverable` that a documented signature covers | signature rot as CLIs change their output |
| A newly added signature is diffed against the whole corpus, and any changed classification must be explicitly accepted in the commit | prevents a "harmless" regex from re-labelling months of history |

**(b) Event-log replay as state reconstruction.** The `events` table is not decoration; it is a
second, independent representation of the state machine. The test asserts they agree.

```
orchidctl replay --from <event_id|iso8601> [--to …] [--ticket …] [--into <scratch.db>]
        # rebuilds tickets/runs/leases/worktrees/merge_queue/budgets state by folding events,
        # then diffs the reconstruction against the live rows, column by column.
        # exit 0 = byte-identical; 1 = drift, with a per-column diff report
```

| Assertion | Detail |
|---|---|
| Full-history replay reproduces the **exact** current state | every column of `tickets` and `runs` that is derivable from events must match; the derivable set is fixed in `tests/fixtures/replay_columns.csv` and the test fails if a new column is added to the schema without being classified as derivable or explicitly excluded |
| Replay is order-deterministic | folding events in `id` order yields the same result as folding in `(ts, id)` order; a tie in `ts` may not change the outcome |
| Prefix replay matches history | replaying to event `k` reproduces the state that `events[k]` claimed, for 200 random `k` per run — this is what proves the intermediate states were real and not reconstructed after the fact |
| Chain integrity is a precondition | replay refuses to run on a corpus that fails I-08, so a "successful" replay can never be built on a tampered log |
| Replay is read-only | the command opens the live DB read-only and writes only into a scratch DB, so it is safe to run during an incident |

The reason this test earns its keep: it is the only check that the event log — the artifact a
human reads during a postmortem, and the artifact exported off-box daily — is *complete*. A
transition that forgot its event, or an event with the wrong `from`, fails replay immediately
(and is also I-06).

### 12.4 The exhaustive totality matrix

§3.7 requires `transition()` to be total. This is checked by construction rather than by sampling.

The test enumerates the full cross product of the 14 ticket states × the closed set of evidence
classes (currently 31: run-terminal-per-`FailureClass` ×14, run-started, artifact-ingested,
gate-result-pass, gate-result-fail, review-recorded, merge-outcome ×4, decision-answered,
decision-expired, dependency-changed, budget-crossed, mode-changed, control-request-applied,
plan-delta-applied, cooldown-elapsed, stall-threshold-crossed, invariant-violated) and asserts:

| Assertion | Consequence of failure |
|---|---|
| Every one of the 434 cells maps to exactly one of: a fixture transition id, an `Ignore` with an enumerated reason, or a `Violation` with an invariant id | a cell falling into a default branch means an unspecified behaviour reachable in production |
| No cell returns a bare exception, `None`, or an `Ignore` with a free-text reason | "it just does nothing there" is how a ticket becomes permanently stuck |
| The matrix is printed as a table artifact on every run and diffed against `tests/fixtures/totality_matrix.csv` | any change in the matrix — including a newly *ignored* cell — is a reviewed change, not a side effect |
| Every `Ignore` reason is used by at least one cell, and every enumerated reason is reachable | dead reason codes, which mislead the operator reading `orchidctl why` |
| The same exhaustive treatment for the 11 run states × 9 run evidence classes (99 cells) against `run_transitions.csv` | the run machine has the same totality obligation as the ticket machine |

Adding a state or an evidence class therefore mechanically forces a decision for every new cell,
which is exactly the property that makes the machine extensible without rotting.

### 12.5 Model-based stateful testing

A stateful model drives long random-but-legal sequences against a real SQLite DB, a real git
repository, a **simulated clock** and a **fault-injecting `dry_run` adapter**. No provider, no
network, no wall-clock waiting: a simulated 30-day run completes in under a minute, which is what
makes 10^4 sequences per CI run affordable.

| Component | Design | Rejected alternative |
|---|---|---|
| Simulated clock | monotone virtual time advanced explicitly by the driver; the supervisor takes `now` as a tick argument, never reads the OS clock. Jumps forward (to expire leases, deadlines, cooldowns, decision SLAs) and, in a dedicated adversarial mode, **backwards** (NTP step) | `time.sleep()` and real timers. A test that waits 90 s for a heartbeat timeout is a test nobody runs |
| Fault-injecting `dry_run` adapter | `dry_run:<outcome>` produces schema-valid artifacts and a chosen `FailureClass` in milliseconds, plus injectable faults: truncated artifact, invalid schema, missing `head_sha`, stale fence token, duplicate report, out-of-scope diff, unparsable usage, exit-0-with-no-commits | a fake HTTP provider. The classification boundary is the adapter, so the adapter is the correct injection point |
| Confinement | `dry_run` is confined by `implementation-plan.md` §1.7 I3 and by I-23: it can never dispatch against a non-synthetic ticket, and its evidence can never reach the merge lane | trusting that nobody points `models.yaml` at it in production. The zero-cost green-gate adapter is the cheapest imaginable gate bypass, so it is fenced in two places |
| Command set | the generator emits operator and environment commands as well as run outcomes: `pause`, `drain`, `stop_all`, `resume`, `cancel`, `reopen`, `answer_decision`, `expire_decision`, `raise_budget`, `open_circuit`, `provider_cooldown`, `clock_jump`, `kill_supervisor`, `corrupt_worktree`, `delete_artifact`, `duplicate_heartbeat` | run outcomes only. Most real incidents are an operator action interleaved with a machine event |
| Oracles | after **every** command: the whole §10.1 invariant set at `T-boot` depth; the §12.2 properties P4, P5, P8, P9, P11, P12; plus a liveness oracle — after `N` ticks with no external input, every ticket is terminal, `needs_human`, `blocked` with a live predicate, or `paused` | invariants at the end of the sequence only. A violation that heals itself before the assertion is exactly the bug worth finding |
| Shrinking | minimises the command sequence, then minimises the injected faults, then re-runs the shrunk case 100× to prove determinism before it is committed as a regression fixture | manual reduction |

The nine §11 traces are also run through this harness as *scripted* (non-random) sequences, with
each table row asserted step by step: ticket state, run state, event kinds, debits and cumulative
spend. A trace that no longer reproduces fails the build, which is what keeps §11 honest.

### 12.6 Crash-interleaving tests

Derived mechanically from the X1–X9 table in §9.5. Each row becomes a test that drives the system
to that exact durable state, kills the supervisor with `SIGKILL` (not `SIGTERM` — clean shutdown
proves nothing), restarts it, and asserts the reconciler's action and the safety property.

| Case | Injection point | Asserted after restart | Property proven |
|---|---|---|---|
| X1 | `SIGKILL` inside the dispatch transaction, before commit | no `runs` row; ticket unchanged; next tick dispatches and computes a **byte-identical** `idempotency_key`; exactly one row ends up existing | no orphan process, no duplicate row |
| X2 | after commit, before `tmux new-window` | row is `rejected` after `dispatch_grace`, never spawned (I-14); leases released; empty worktree removed; commit-less branch deleted; a new `attempt_no` is used; `PRC` debited once | rows are never re-spawned, so double execution is unreachable |
| X3 | after spawn, before the pgid file is written | the live process is **adopted** by window name; if the pgid file appears within `starting_grace` → `running`; if the window vanished → `crashed` | discovery does not depend on the DB or on supervisor memory |
| X4 | after the pgid file, before `state='running'` commits | the queued `run_started` report applies; accumulated heartbeats collapse to the newest; no duplicate `run_started` event | reports are durable twice (spool file + `control_requests`) and idempotent |
| X5 | mid-run | run adopted; deadlines recomputed from stored absolutes (not from restart time); no kill; the run finishes normally | a supervisor restart never kills work |
| X6 | after the runner writes `report.json`, before ingestion | "completed while we were down": R06 → ingestion → normal classification; artifacts ingested exactly once; `budgets` debited exactly once | outcomes are latched on disk, not held in RAM |
| X7 | after ingestion commits, before the ticket transition | the ticket transition fires on the next tick from durable evidence; no double debit; no lost transition | evidence and state are separate transactions on purpose, and re-deriving state from evidence is idempotent |
| X8 | after the transition commits, before the notification is sent | the notifier re-sends (derived state `requested`); the decision is delivered exactly once per `(decision_id, ordinal)`; the state machine never stalled waiting for delivery | notification is at-least-once and strictly outside the transaction |
| X9 | during the merge fast-forward, at three sub-points (before, between the ref update and the queue write, after) | `main == base_sha` → re-enqueue; `main == head_sha` → proceed to G4; any third value → I-09 violation, lane frozen, `critical` escalation, **no automatic repair** | the one irreversible act is decided by a single comparison against git |

Two variants multiply the table: each case runs with the DB in WAL mode after a simulated power
loss (`SIGKILL` plus a torn `-wal` file truncated at a page boundary), and each runs once with the
tmux server killed during the outage. Both are `tests/chaos/` cases with drill ids in
`process-model.md` §12, so the same scripts run against a live host.

### 12.7 Soak and chaos coverage

| Suite | Shape | Duration | Pass condition |
|---|---|---|---|
| Nightly model soak | 10^7 property cases and 10^5 stateful sequences under the simulated clock, seeded from `/dev/urandom` with the seed recorded | ~40 min on the reference host | zero invariant violations; zero unshrinkable failures; any counterexample committed as a regression fixture and the build marked red |
| Simulated 30-day board | 60 synthetic tickets across 5 domains with a realistic failure mix (20% `test_failure`, 8% `transient_provider`, 5% `usage_limit`, 3% `rebase_conflict`, 2% `scope_violation`, 1% `harness_crash`) driven by `dry_run` | ~2 min | every ticket terminal or `needs_human`; `orchid_attempts_per_merged_ticket` within the configured band; no ticket exceeds its `attempt_budget + extra`; total simulated spend within `budgets`; the merge lane serialised throughout |
| Provider-incident soak | all four heavy slots fail simultaneously with `transient_provider` for 45 simulated minutes, then recover | ~1 min | circuit opens once per (provider, model), tickets park in `blocked`, exactly one `half_open` probe runs, no retry storm (asserted by counting dispatches per simulated minute), full recovery with no lost tickets |
| Mode-thrash chaos | random `pause`/`drain`/`stop_all`/`resume` every few simulated ticks for 10 000 ticks | ~3 min | I-18 holds after every command; no ticket loses its `resume_state`; no run is spawned while the sentinel exists; no default-on-expiry fires during `STOPPED` |
| Clock chaos | forward jumps up to 7 days and backward jumps up to 1 h at random ticks | ~1 min | no negative durations recorded; no deadline skipped without a kill; no lease considered valid after a backward jump (comparisons use stored absolutes, never deltas) |
| Live-host drills | the X1–X9 cases plus `process-model.md` §12 drills D0.x–D13, run via `orchidctl drill <id>` against a scratch `ORCHID_HOME` weekly and against the live host monthly during a `DRAINING` window | minutes each | each drill's documented required behaviour; a failed drill files a control-plane ticket automatically |

The soak suites are the only tests permitted to be slow, and they are the only ones that can find
the two failure classes the fast suites structurally cannot: slow drift (a counter that leaks one
per thousand transitions) and emergent interaction (a mode change during a merge during a circuit
recovery).

### 12.8 What each test class can actually prove

Being explicit about the limits is what stops the suite from becoming a comfort blanket.

| Test class | Proves | Cannot prove | Cost per CI run |
|---|---|---|---|
| Table-driven fixture (§12.1) | the implementation matches this document for every enumerated row, in both directions; no undocumented and no unimplemented transition | that the enumerated set is the *right* set, or that a guard's semantics are correct beyond its truth table | seconds |
| Doc-drift test (§12.1) | the document, the fixtures and the code agree today, and cannot silently diverge tomorrow | that the document is well-reasoned — only that it is synchronised | < 1 s |
| Property tests (§12.2) | universally quantified structural facts over a huge input space: reachability, absorption, monotonicity, purity, evidence presence, one-transition-per-tick | anything about the real world — real provider output, real git behaviour, real disk failure. Generators only produce what they were taught to produce | ~1 min |
| Totality matrix (§12.4) | every reachable `(state, evidence class)` pair has a decided, reviewed outcome; no default branch exists | that each decided outcome is the desirable one | seconds |
| Model-based stateful (§12.5) | the invariants survive long, adversarial, operator-interleaved histories against real SQLite and real git, including faults; liveness under no external input | correctness of the provider adapters' *classification* of real output, and any timing-sensitive behaviour the simulated clock abstracts away | ~4 min |
| Classifier golden replay (§12.3a) | a classifier change does not silently re-label any outcome ever observed; precedence is respected on real probes | correct classification of a signature nobody has seen yet — that is what `unrecoverable` plus escalation is for | seconds |
| Event-log replay (§12.3b) | the audit log is complete and sufficient to reconstruct the exact current state; intermediate states were real; the chain is intact | that the state itself was ever *correct* — replay reproduces the same decisions, including wrong ones | seconds to minutes, by history size |
| Crash-interleaving (§12.6) | for each enumerated crash point, restart is safe: no double execution, no lost outcome, no orphan holding a resource, no automatic repair of `main` | safety at crash points nobody enumerated. Mitigated because §9.4's commit-then-spawn ordering makes the enumerable set small (the window around one spawn) | ~2 min |
| Soak and chaos (§12.7) | slow drift and emergent interaction bugs; realistic aggregate metrics; that the mode machine and the retry machine compose | absence of bugs. A clean soak is evidence, not proof | ~50 min nightly |
| Consistency checker in dry-run (§10.4) | the live system satisfies the invariants **right now**, on real production state | anything about state that has already been overwritten — which is why the checker runs every tick rather than on demand | 50 ms per tick |

The honest summary: the fast suites prove that Orchid's state machine is *internally coherent and
matches its specification*, the model-based and chaos suites prove it *survives hostile histories
and crashes*, and only the deterministic gates running on real code prove that any *product*
change is correct. Those are different claims, and conflating them would be the same category
error as treating an LLM's approval as a completion signal (axiom A4).

---

## 13. Assumptions

Stated identically across the Orchid document set (spine §13):

1. Single Ubuntu host; vertical scaling only; no HA requirement; RPO = last SQLite backup
   (hourly), RTO = minutes.
2. Claude Code and Codex CLI are invoked as **non-interactive CLIs** with headless/print modes
   producing parsable output plus a file artifact the run writes on disk; adapters own the
   version-specific flags and are the only place that changes when a CLI changes.
3. Provider auth via subscription/session or API key, stored outside the repo and injected per
   tier by the secret broker.
4. The product repo has a real, fast, meaningful test suite; investing in tests is a first-class
   Orchid workstream because gates are the only completion signal.
5. One human operator, phone-only most of the time; target ≤ a few decisions per day.
6. Wall-clock latency is not critical; correctness, auditability, and cost control are.
7. tmux is for humans and durability, never for state; killing the tmux server is a survivable
   event.

Additional assumptions specific to the state machine:

8. The supervisor is the only writer (axiom A2) and is single-threaded. Every rule in §3–§10 is
   stated as if transitions are serialised, because they are. If a second writer is ever
   introduced, this document is void, not merely incomplete.
9. A tick completes well inside its 2 s period under normal load, so "one transition per entity
   per tick" (I-13) means an entity advances at worst one state every 2 s. Traces in §11 assume
   this; a degraded tick (`process-model.md` §3.2) stretches wall-clock durations but changes no
   ordering.
10. SQLite transactions are atomic and durable on this filesystem (`synchronous=FULL`, real
    `fsync`). Every crash-safety argument in §9 and §12.6 reduces to that one property.
11. Git operations on the local bare mirror are atomic at the ref level and fast-forward-only for
    `main`. I-09's "`main` is one of exactly two shas" is not true of a repository where anything
    can force-push, which is why nothing in the system may.
12. Provider CLIs surface a distinguishable signal for usage limits, context overflow and
    transient errors. Where they do not, the outcome degrades to `unrecoverable` and escalates —
    correct but expensive in human attention, so adapter signature coverage is a maintained asset,
    not a one-time cost.
13. The product's test suite is deterministic enough that the flaky policy (2 isolated retries,
    then red) is a rare path. A suite with a 10% flake rate would make `test_failure` the
    dominant `FailureClass` and would exhaust attempt budgets on noise; fixing the suite is then
    the higher-priority ticket, and `orchid_gate_pass_ratio{gate="G1"}` is the signal.
14. Ticket scope is genuinely bounded by the parent orchestrator: a ticket fits inside one
    domain, one worktree and roughly one `child_impl` hard deadline. Attempt budgets of 3 and a
    120 KB context pack are calibrated to that. Systematically oversized tickets present as
    `context_overflow` and `timeout`, and the fix is upstream in planning, not in this table.
15. Human answers arrive within the §8.5 SLA often enough that expiry defaults are the exception.
    If defaults become the norm, `autonomy_level` is set too high for the operator's actual
    availability, and the ramp should be walked back rather than the SLAs loosened.

## 14. Non-goals

| Non-goal | Why |
|---|---|
| A distributed or multi-writer state machine; consensus, leader election, CRDTs, or a workflow engine (Temporal, Airflow, Step Functions) | one host, one writer, one SQLite file. Every guarantee in §9 is a database constraint or an ordering rule that costs nothing. A workflow engine would move the state machine into a second durability domain that has to be kept consistent with the one that holds the tickets |
| An event-sourced system of record | `events` is an audit log and a replay *check* (§12.3b), not the primary store. Deriving current state from a fold on every read would make the hot path slow and the invariants harder, not easier; the replay test gives the auditability benefit without the cost |
| Automatic repair of any detected inconsistency | §10.4. Repair acts on the model that was just proven wrong. The two irreversible cases (`main`, quarantined worktrees) are also the two most tempting to "fix" |
| Sub-attempt resumption — reviving a killed provider session, resuming a partial conversation, or reusing a dirty worktree | axiom A1 and §7.4. Every attempt is a fresh session in a fresh worktree; continuity is explicit carry-forward. Session resumption would make `prompt_sha256` meaningless and reproducibility unattainable |
| Speculative or parallel attempts on the same ticket (racing two models, merge trains) | I-01. Two live runs per ticket doubles cost for a marginal latency gain that assumption 6 says we do not value, and it breaks the one-diff-per-attempt property G0 depends on |
| LLM judgement as a completion signal, anywhere | axiom A4. `reviews.verdict` gates the *pipeline*; `ci_results` decides *done*. A reviewer that could mark a ticket `done` would be a reviewer that could be talked into it |
| Priority inversion handling, preemption, or attempt checkpoint/restore | tickets are small and deadlines are short; a heavy run that must yield is killed and re-attempted, which is simpler than any preemption scheme and costs at most one attempt's partial spend |
| A generic rules engine or user-editable transition DSL | the transition table is code plus a fixture, reviewed like code. A DSL would let the system's own guardrails be edited by an agent, which axiom A10 exists to prevent |
| Per-ticket SLAs, due dates, burndown or velocity tracking | `deadline_at` bounds a run, not a promise to anyone. Orchid optimises correctness and cost, not throughput commitments |
| Cross-ticket transactions, or rolling back a merged change automatically beyond the single G4 auto-revert | a merged change is history. G4's revert is a narrow, pre-authorised, verified exception; anything wider is a human decision with a new ticket |
| Retrying `scope_violation`, `policy_violation` or `auth_error` automatically | §5.1. The safe input to the next attempt would have to be authored by someone, and a credential retry storm can lock an account |

## 15. Open questions

| # | Question | Current default | What would change it |
|---|---|---|---|
| Q1 | Should `attempt_budget` be a function of `risk_tier` and domain rather than a flat 3? A `docs` ticket and a `critical` migration ticket plausibly deserve different patience. | flat 3 from `retries.yaml` `defaults`, overridable per ticket | `orchid_attempts_per_merged_ticket` bucketed by domain and risk after M6. A per-domain default is a one-line policy change; it is deferred only because guessing the buckets now would be fiction |
| Q2 | Is `timeout`'s "provider retry first, then attempt" split right, or should the first timeout also depend on whether commits exist? A run that timed out with 5 commits behaved differently from one that produced nothing. | first occurrence is a provider retry regardless of commits | timeout-with-commits versus timeout-without-commits outcome rates. If the two populations differ materially, split the class's debit rule on the artifact probe |
| Q3 | Should `continuation` attempts (§1.3) increment `attempt_no` at all, or should `runs` gain a `sequence` column so re-running a gate does not consume a number? | increment `attempt_no`; it is free and keeps `UNIQUE(ticket_id, kind, attempt_no)` sufficient | if attempt numbers become large enough to confuse humans reading the board. A `sequence` column is a migration plus a spine amendment, so the bar is real confusion, not tidiness |
| Q4 | Should the carry-forward patch be applied as a supervisor commit, or handed to the agent as a patch file to apply itself? | supervisor applies `git apply --3way`, one trailered commit | evidence that agents handle the applied-commit case worse than the patch-file case. The current choice is defended by the diff-scope check: a supervisor commit has a known author and a known scope |
| Q5 | Should `reviews` findings carry a stable id across attempts, authored by the reviewer, or should Orchid fingerprint them (file + rule + normalised message)? | reviewer-authored `finding_id`, as E11's deadlock detector requires | if reviewers prove inconsistent at re-issuing ids for the same defect, the deadlock trigger silently stops firing. A fingerprint fallback is the mitigation, and it needs real review corpora to calibrate |
| Q6 | Does `needs_human` need sub-states (`awaiting_notify`, `awaiting_answer`, `answered_pending_apply`)? Today they are derived from `decisions` (§8.2). | derived, no column | if the dashboard or the SLA logic ever needs to query them at scale. Deriving keeps one source of truth, which is worth more than the query convenience so far |
| Q7 | Should a ticket be allowed more than one open decision when the triggers are genuinely independent (a capability request and a spec ambiguity)? | no — I-11, one open decision; a second trigger appends to `question_md` | operator feedback that appended questions are confusing on a phone. The alternative costs an answered-ordering problem: two answers can imply contradictory transitions, and resolving that needs rules nobody wants |
| Q8 | Where should the consistency checker's per-tick budget be enforced — a wall-clock deadline per check, or a fixed rotation of the expensive checks? | 50 ms tier budget with front-rotation of skipped checks (§10.2) | measured tick-time distribution after M1. A per-check deadline is more precise but needs a cancellation mechanism inside SQLite queries, which is not worth it at this board size |
| Q9 | Should `failed` be reopenable by the parent orchestrator, or only by a human? Today `plan_delta.update_ticket` with `reopen=true` is permitted (T43). | parent may reopen, and doing so must grant `attempt_budget_extra` and pass the same budget check | if the parent proves willing to reopen the same ticket repeatedly, this becomes an unbounded loop with extra steps. A per-ticket lifetime reopen cap is the obvious guard; the number needs data |
| Q10 | Should the invariant severity ladder trip `DRAINING` on any `critical` recurrence, or only on the subset that implies ongoing corruption (I-08, I-10, I-20)? | any `critical` recurrence (§10.4) | false-positive rate in the first month of `L3`. Erring toward stopping is deliberate while the checker is young |
| Q11 | Should `budgets` debits be a ledger of append-only entries keyed by `runs.id` rather than mutable `spent_*` counters that I-16 re-derives? | mutable counters, nightly re-derivation | if I-16 drift ever fires in production. An entry table makes the invariant trivially true by construction, at the cost of a migration and a join on every admission check |
| Q12 | Is the 31-member evidence-class enumeration (§12.4) the right factoring, or should evidence classes be per-artifact-kind? | 31 classes as enumerated | adding a run kind or a gate. The matrix makes the cost of a bad factoring visible immediately, which is the point of printing it |

## 16. Additions beyond the spine

Everything below is defined in the spirit of the spine because the state machine needs it, and is
flagged here so it can be folded into the spine or corrected. None of it renames or contradicts a
spine name.

### 16.1 Ids and vocabularies introduced here

| Name | Kind | Purpose |
|---|---|---|
| `T01`–`T44`, `C01`–`C12`, `P01`–`P09` | ticket transition ids | the join key between this document, `tests/fixtures/transitions.csv` and the code. Cited in `events.payload_json.transition_id` so an event names the rule that produced it |
| `R01`–`R15`, `B01`–`B06` | run transition and circuit-breaker transition ids | same, for `runs.state` and `provider_state.circuit_state` |
| `E01`–`E11` | escalation trigger ids | stable ids for the spine's verbatim trigger list, so `decisions.payload` and metrics can cite a trigger without repeating its prose |
| `I-01`–`I-27` | invariant ids | referenced by the checker, by `invariant_violated` events, by drills and by `orchidctl doctor --explain` |
| `X1`–`X9` | crash-interleaving case ids | shared with `process-model.md` §12 drills and `tests/chaos/` |
| Attempt flavours `fresh`, `provider_retry`, `continuation` | derived enum | the spine separates attempts from provider retries but does not name the third case (re-running a deterministic gate at the same `head_sha`). Derived, not stored |
| `blocked_reason` vocabulary (nine prefixes, §2.3) | closed string grammar | the spine has the column but not its values; the scheduler's unblock predicate is a function of the prefix, so the set must be closed |
| `Ignore` reasons `already_terminal`, `duplicate_report`, `stale_fence`, `not_this_entity`, `awaiting_evidence` | enum | makes `transition()` total without a default branch (§3.7, §12.4) |
| Event kinds of §3.3 | `events.kind` vocabulary | the spine mandates that everything is an event but does not enumerate the kinds |
| Normalized runner exit codes `10`–`41` | closed integer set | keeps provider-native codes out of the supervisor; only `orchid/adapters/` and `orchid/runner/` know them |
| Commit trailer `Orchid-Carry-Forward: task/<id>/a<n-1>@<sha>` | git trailer | marks the one supervisor-authored commit in an agent branch, so G0's scope and authorship checks can treat it correctly |
| `decisions` option `effect` enum, `blast_radius` enum | JSON schema enums | make a human answer machine-actionable, which is what lets §8.4 map an answer to exactly one transition |
| `signature_id` | adapter-stable string | the detail behind a `FailureClass`; carried in evidence and used as the corpus key for classifier golden replay (§12.3a) |
| `failure_summary` (an `artifacts` row of kind `journal`) | artifact convention | what a human reads first on a `failed` ticket; the spine's artifact kinds cover it, the convention does not exist there |

### 16.2 Schema and file additions

| Addition | What it is | Why |
|---|---|---|
| `ux_runs_one_live_per_ticket` | partial unique index on `runs(ticket_id)` where state is non-terminal | makes I-01 unrepresentable rather than merely checked |
| `ux_decisions_one_open_per_ticket` | partial unique index on `decisions(ticket_id)` where `answered_at IS NULL` | makes I-11 unrepresentable; also what allows §8.2 to derive decision state instead of storing it |
| `ux_mq_one_active_per_ticket` | partial unique index on `merge_queue(ticket_id)` where state is non-terminal | one queue entry per ticket, so I-05's four-way agreement query has a unique answer |
| Append-only triggers on `events`, `artifacts`, `ci_results`, `reviews` | `UPDATE`/`DELETE` raise | I-20 enforced by the database rather than by discipline |
| `control` keys `chain_verified_tip`, `counter_digest`, `immutability_digest`, `recur_window` | control rows | let the per-tick forms of I-08, I-21 and I-20 be `O(delta)` instead of `O(table)`, and give the severity ladder its recurrence window |
| `merge_queue.state` values `queued`, `rebasing`, `ci`, `merging`, `merged`, `conflict`, `ci_failed`, `reverted`, `abandoned` | enum | the spine names the table and the column but not the values; I-09 and T32–T36 are defined against them |
| `schemas/decision_options.schema.json` | JSON Schema | §8.3's constraint that a question is answerable in one tap from a phone |
| `tests/fixtures/{transitions,run_transitions,classification,failure_classes,escalations,answers,invariants,replay_columns,totality_matrix}.csv`, `tests/fixtures/traces/`, `tests/fixtures/probes/`, `tests/fixtures/regressions/` | fixture corpus | the doc-drift, totality, golden-replay and regression tests of §12 all key off these files |
| `retries.yaml` keys: `park_threshold_seconds`, `park_max_seconds`, `dispatch_grace_seconds`, `starting_grace_seconds`, `checkpoint_grace_seconds`, `flaky_isolated_retries`, `attempt_budget_extra_grant`, `max_harness_crash`, `max_rebase_conflict`, `kind_overrides`, `stall` | policy | the spine fixes the backoff constants and the attempt/retry split; these are the remaining knobs the transition table reads, all folded into `policy_hash` |
| `.orchid-fence` in every active worktree | file | the filesystem half of the fencing argument (§9.3); the DB half is `leases.fence_token` |

### 16.3 Mechanisms introduced here

| Mechanism | Rationale |
|---|---|
| `idempotency_key = sha256(ticket, kind, attempt_no, base_sha, policy_hash)`, with wall-clock, `run_id` and boot id deliberately excluded | a re-dispatch after a crash must compute the **same** key, so the `UNIQUE` violation is what says "already dispatched" (§9.1, X1) |
| Commit-then-spawn, spawn only in the creating tick, rows never re-spawned | converts double execution from a timing question into a uniqueness question (§9.4, I-14) |
| At most one transition per entity per tick | every intermediate state is persisted and therefore replayable; a bug stalls an entity for one tick instead of driving it three states on stale evidence (I-13) |
| Attempt flavours with distinct debit rules, and the "every implementation attempt gets a new branch and worktree" rule | separates "the model failed" from "the infrastructure failed" while keeping one immutable code identity per attempt (§1.3, §7.4) |
| Deterministic carry-forward: `git apply --3way`, clean-apply-only, one trailered supervisor commit, conflicted patches attached as read-only context | continuity without conversation state; the agent is never handed conflict markers, which would corrupt the diff-scope check (§7.3) |
| Worktree disposition as a pure function of `FailureClass` (keep-and-diff / keep-for-forensics / keep-degraded / quarantine / discard) | removes judgement from the one decision that determines whether adversarial content can re-enter a context pack (§7.2) |
| Quarantined content is never fed to a model, in any attempt, forever | the structural answer to prompt injection and exfiltration attempts found in agent output (§7.2, trace (h)) |
| Decision state derived from `decisions` columns rather than stored | one source of truth; expiry becomes a written answer rather than a second terminal path out of `needs_human` (§8.2) |
| Expiry defaults constrained to reversible-or-conservative options, and `critical` never expiring | a default may never merge code, spend money, grant a capability or touch production (§8.3 rule 2, §8.5) |
| `dispatch_eligible(ticket) -> (bool, reason)` as a pure function reused by the scheduler and by `orchidctl why` | the operator sees the same reasoning the scheduler used, with no second implementation to drift (§6.5) |
| Consistency checker: three cadence tiers with wall-clock budgets, detect-and-quarantine only, a closed three-case normalisation list, a dry-run mode, and severity that raises on recurrence into `DRAINING` | §10.4. The whole point is that an inconsistent system stops doing new work rather than repairing itself into a plausible-looking wrong state |
| Doc-drift test that fails the build when this document and the fixtures disagree | makes the document a build artifact rather than a description, in both directions (§12.1) |
| Exhaustive totality matrix printed and diffed on every run | adding a state or an evidence class mechanically forces a reviewed decision for every new cell (§12.4) |
| Model-based stateful testing against a simulated clock and a fault-injecting `dry_run` adapter, with operator commands in the generator | a simulated 30-day, operator-interleaved history in under a minute, with no spend (§12.5) |
| Event-log replay as an equality test against live state, with prefix replay at random cut points | the only check that the audit log is *complete*, not merely present (§12.3b) |

### 16.4 Metrics introduced here

| Metric | Labels | Purpose |
|---|---|---|
| `orchid_invariant_violations_total` | `invariant`, `severity` | the primary health signal for §10; a non-zero rate on any `critical` invariant is a page |
| `orchid_consistency_check_duration_seconds` | `tier` | early warning that the board has outgrown the `T-tick` budget (§10.2) |
| `orchid_transitions_total` | `from`, `to`, `transition_id` | makes the transition table observable; an id that never fires in production is either dead or a bug |
| `orchid_attempt_flavour_total` | `flavour` | the operational form of the attempt/provider-retry split: a rising `provider_retry` share means infrastructure, a rising `fresh` share means the work is hard |
| `orchid_escalations_total` | `trigger`, `risk` | which of E01–E11 actually consumes the operator's day; drives the autonomy ramp decision |
| `orchid_decisions_expired_total` | `risk`, `default_effect` | assumption 15's tripwire — if defaults become the norm, autonomy is set too high |
| `orchid_ticket_state_dwell_seconds` | `state` | the measured basis for the §5.2 `stall` thresholds, which are currently estimates |

The spine's SLO metrics (`orchid_tickets_by_state`, `orchid_attempts_per_merged_ticket`,
`orchid_gate_pass_ratio{gate}`, `orchid_human_interventions_per_merge`,
`orchid_cost_usd_per_merged_ticket`, `orchid_time_to_human_response_seconds`,
`orchid_provider_circuit_state`, `orchid_stalled_runs`) describe delivery outcomes; the seven
above describe whether the state machine itself is behaving as specified.
