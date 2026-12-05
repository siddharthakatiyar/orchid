# Per-task and per-day dollar budgets

Roadmap Phase 2 ("per-task budget"), `PLATFORM_ROADMAP.md` 3.2, 7.4 and decision 12 (no auto-spend). The execution API
contract is **unchanged**: `budget.usd` already existed in the submission, and `reason_code` is an open string.

## The limit

* **Per task:** the submission's `budget.usd`, capped by the project's standing policy `budget.max_usd_per_task`
  (`0` there means no cap, the default). The lower one applies. A submission with neither has no dollar limit (today's
  behaviour). An explicit `budget.usd: 0` is a real limit: no paid spend.
* **Per day (optional):** policy `budget.max_usd_per_day` caps what *all tasks of the project* spend in one UTC day;
  it resets at midnight UTC. `0` = off.

The policy is read when each supervisor is built (level-triggered), so `orchidctl policy set` applies from the next pass.

## The ledger

There is no separate counter. Spend is the sum of the `cost_recorded` events in the durable, append-only event log
(`StateStore.reported_spend_usd`): one per invocation, deduplicated, written in the same transaction as the hashed result
and re-announced by recovery if a crash lost it. Nothing is cached, so a restart changes nothing. **Only a dollar figure a
provider reported is counted.** A plan- or subscription-billed provider reports none, adds nothing and is never stopped by a
dollar budget.

## Enforcement

`policy.BudgetGuard.check` runs at the top of each supervisor step that can make a paid call (`READY`, `RUNNING`,
`REVIEW`), so it runs before every dispatch and after every step that reported a cost:

* **With an estimate** (an optional `estimate(task, role)` that a provider can supply; none does yet): refuse when
  `spent + estimate > limit`.
* **Without one:** refuse once `spent > 0 and spent >= limit`, i.e. check after each step.

A refusal moves the task to `BLOCKED` with the reason `budget_exhausted: ... (task budget | day budget)` through the normal
transition table (`BLOCK_TASK` action, evidence, event). `/v1/events` reports it as `blocked` with
`reason_code: "budget_cap"` (the code the contract's `budget` definition names). A budget is never raised automatically:
an owner `retry` re-checks and blocks again until the limit is raised (a new submission revision) or, for the daily cap, the
day rolls over. The API only writes intake; the guard runs in the reconciler's supervisor.

## Not done

* The cost event does not record the billing mode, so a *subscription* provider that reports notional dollars counts
  against the budget; today none of the shipped routes does.
* No provider supplies a pre-call estimate yet, so enforcement is after each step (one call can overshoot).
* `GET /v1/capacity` still omits `budget`; token and wall-clock budgets are not enforced.
