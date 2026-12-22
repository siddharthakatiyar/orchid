# Task, plan and daily budgets

Budget policy is applied on each supervisor pass. The final decision uses the selected provider for the invocation, including a fallback. The code lives in [BudgetGuard](../src/policy/budget.py), [the reservation transaction](../src/state/store.py) and [the supervisor](../src/supervisor/supervisor.py).

## Limits and meaning of zero

| Setting | Meaning |
|---|---|
| Submission `budget.usd` | Explicit zero disallows paid calls. Omitting it leaves this part of the task ceiling unset. |
| Project `budget.max_usd_per_task` | A positive value caps each task. The stricter applicable task ceiling wins. Zero disables this policy cap. |
| Project `budget.max_usd_per_day` | Project-wide UTC day ceiling. Zero disables this policy cap. |
| Plan submission `max_total_usd` | One ceiling across children. Explicit zero disallows paid calls. Each child still has its individual limits. |
| Submission `budget.wall_clock_seconds` | One clock beginning with the first durable attempt. Retries, time waiting, restarts and later feedback revisions consume this allowance. |
| Submission `budget.attempts` | Attempts allowed for the current revision. The API exposes lifetime attempts separately. |

## Before a provider invocation

1. A precheck can stop work at an exhausted cap. A forecast may rule out a call. Only an explicitly approved T3 route can reserve an estimate.
2. A selected subscription or offline route can run without a paid reservation, subject to the other applicable checks. An unknown billing mode blocks dispatch.
3. Paid calls need a task ceiling unless the owner approved T3 estimated spend. Plan children also need a plan ceiling. The default requires a provider-enforced bound. T3 implementation and review can instead use an owner-approved per-attempt estimate under [the T3 policy](T3_ENGINE.md#metered-workers). Actual spend can exceed the estimate and any remaining allowance.
4. The reservation path checks reported costs and outstanding reservations for the task, project day and plan inside one SQLite write transaction. Duplicate invocation IDs and reservations exceeding any applicable allowance are refused. An unreported reservation stays held across restart and UTC rollover.
5. A matching cost report settles the reservation. Recorded costs remain in the event log. Unreported amounts must be treated as unknown, including when assessing benchmark costs. An unreported reservation needs reconciliation before its allowance can be reused.

An exhausted limit blocks the task. The owner can inspect `budget_status` on the task document and the reason on the event. A retry repeats admission with the current policy. A new submission is required to change a fixed contract. No automatic increase is made.

## Wall time and cancellation

The clock is checked before dispatch and around verification and publication. The supervisor requests cancellation of cooperative work at expiry and checks again before the next effect. A deadline cannot recall a request already accepted externally. Reconcile any observed PR or provider result before retrying. The task's `budget_status.usd` is the submitted ceiling. It does not express a remaining balance across all policies. No aggregate token cap or billing statement is provided here.

The [reservation migration](../migrations/0012_budget_reservations.sql) is additive. Use a consistent database backup before upgrading. Keep pending rows with their event log during recovery. See [the budget regressions](../tests/orchidctl/test_budget.py) and [migration rehearsal](../tests/state/test_workday_migration.py).
