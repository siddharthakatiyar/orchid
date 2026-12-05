# Standing per-project execution policy

Today every live provider call needs its own owner authorization (one call, no retries). That cannot work once
another system submits tasks. A **standing policy** is the owner's durable answer to "what may Orchid do in this
project without asking again". It covers routine work; anything outside it still needs a per-call grant.

**Default: no standing policy.** A project without one behaves exactly as before: nothing is consulted, nothing is
recorded, every grant requirement is unchanged.

## The record

One record per project (`project_id`), stored in `project_policies` (migration `0004`), validated on every write.
Every list defaults to empty, which allows nothing.

```json
{
  "policy_version": 1,
  "allowed_engines": ["codex_cli"],
  "allowed_providers": ["openai_primary"],
  "allowed_commands": ["git status", "ruff check"],
  "test_commands": ["pytest -q"],
  "network": {"mode": "allowlist", "allowlist": ["github.com"]},
  "max_runtime_seconds": 1800,
  "budget": {"max_usd_per_task": 5, "max_usd_per_day": 20},
  "human_grant_required": ["deploy", "escalation", "merge", "paid_api_spend"]
}
```

| Field | Meaning |
| --- | --- |
| `allowed_engines`, `allowed_providers` | Engine and provider aliases from the control-plane configuration that may be used. |
| `allowed_commands`, `test_commands` | Argv **prefixes** (`pytest -q` allows `pytest -q tests/x.py`, not `pytest`, not `sh -c ...`). Shell syntax (`; & \| $ \` < >`) is rejected when the policy is written. Required test commands must be in `test_commands`; `allowed_commands` also accepts every test command. |
| `network` | `none` (default), `allowlist` (hosts listed) or `unrestricted`. |
| `max_runtime_seconds` | Required. A call whose timeout is longer is outside the policy. |
| `budget` | `max_usd_per_task` and `max_usd_per_day`, default 0. |
| `scope_amendment` | Optional. Lets a task's `owned_files` grow by a recorded decision: `auto_approve`, `never`, `max_paths_per_task`, `max_amendments_per_task`, `implicit_requests`. Absent = off, and absent from the stored document, so existing policy hashes do not change. See [SCOPE_AMENDMENTS.md](SCOPE_AMENDMENTS.md). |
| `human_grant_required` | Actions that always need a human grant. Default `paid_api_spend`, `escalation`, `deploy`, `merge`. Known names: those plus `credential_use`. Removing a name is the owner's explicit choice to pre-authorize it. |

## How it is consulted

`policy.gate.authorize` is the single decision point and the supervisor calls it:

1. **Provider calls.** After routing selects a target and before anything is invoked, the selected engine, provider,
   billing mode and timeout are evaluated against the policy.
2. **Verification.** Before the deterministic verifier runs the task's required tests, each test command is evaluated.
3. **Escalation routes.** `escalation_authorized` in the routing request is true only if the policy exists and the owner
   removed `escalation` from `human_grant_required`.

The result is one of:

| Source | When | What happens |
| --- | --- | --- |
| `no_policy` | the project has no policy | nothing recorded; the existing per-call mechanism applies untouched |
| `standing_policy` | the request is inside the policy | proceeds without a grant |
| `per_call_grant` | outside the policy, but a grant is attached to the run | proceeds; the grant is still verified by its own code |
| `grant_required` | outside the policy, no grant | the task is `BLOCKED` with reason `policy_grant_required:<codes>` before anything runs |

A run that consulted a policy leaves one `policy_authorization` artifact per decision (source, reason codes, policy
version and hash) and cites it as the block evidence. The grant that counts as "attached" is whatever the run already
carries: a restricted-trial authorization on the offline candidate route or an operator review-continuation
authorization. Those files are still verified exactly as before.

Reason codes: `engine_not_allowed`, `provider_not_allowed`, `runtime_exceeds_policy`, `command_not_allowed`,
`test_command_not_allowed`, `network_not_allowed`, `paid_api_spend_needs_grant`, `budget_not_established`,
`budget_exceeded`, `escalation_needs_grant`, `<action>_needs_grant`.

A task blocked this way is recoverable: the owner widens the policy (`orchidctl policy set`) and moves the task
`BLOCKED -> READY`. There is no per-call grant for test commands today, so those are only ever opened by changing the policy.

## Not covered yet

- **Paid API spend** stays a per-call grant by default. Even when the owner removes `paid_api_spend` from
  `human_grant_required`, a call is only inside the policy if its estimated cost is known and within
  `max_usd_per_task`; Orchid does not yet estimate per-call cost, so it reports `budget_not_established`. `max_usd_per_day`
  is recorded and validated but not yet enforced.
- **The Codex restricted-trial and OpenCode review grants** are hash-bound, one-use controller records verified deep in
  the candidate pipeline (`providers/codex_trial_authorization.py` and the managed-job code). The standing policy decides
  whether a *call* needs one; it does not mint or replace them. Making routine Codex work run without a trial grant means
  changing the host-pinned and managed-job files, which this change does not touch.
- Network and `allowed_commands` are decided by the policy but enforced only where Orchid launches the command through
  the gate (test commands today); sandbox-level egress control is the Phase 3 work.

## `orchidctl policy`

```
orchidctl policy show [--project P] [--history] [--json]
orchidctl policy set --project P <file|-|json> [--reason R] [--json]
orchidctl policy clear --project P [--reason R] [--json]
```

- `show --project P` prints the policy (`"policy": null` when none). Without `--project` it lists every policy.
  `--history` adds the journal.
- `set` validates the whole document (all problems listed, exit 2) and replaces the policy. Setting an identical
  document changes nothing.
- `clear` removes the policy, returning the project to per-call grants.

JSON documents carry `kind` (`policy` or `policy_list`) and `schema_version`; they are orchidctl-local shapes the
Execution API draft does not define.

## Journal

Every `set` and `clear` appends a row to `policy_journal` in the same transaction as the change: sequence, project,
action, actor (`operator` for the CLI), reason, and the full before and after documents with their SHA-256. The table
is append-only: triggers abort any `UPDATE` or `DELETE`.

## `flaky_reruns`

An integer 0 to 5, default 0 (off; absent from the stored document, so existing policy hashes do not change). When a
required test (any command) fails, the **full original command** is rerun, unchanged, up to this many times before the gate fails. No case selection is used, so the whole suite reruns (bounded). Attempts are reserved durably before launch, so the budget holds across restarts and an interrupted attempt is never replenished; a pass on rerun is recorded as a
visible `flaky` verdict, not hidden (see [EXECUTION_API.md](EXECUTION_API.md#events)). The setting is read from the durable policy
whenever tests run.

## `context_provider` and the service

`orchidctl.service.build_supervisor(ctx, project_id, repo_path, ...)` is the one place a service-managed supervisor is built.
It reads the project's standing policy and passes `context_provider` (a `ContextOSProvider`, or none when absent or
`enabled: false`) to the supervisor, so `orchidctl policy set` takes effect on the next supervisor built. The supervisor is bound to that project and refuses a ticket naming another one. Disabling the provider after a dispatch does not strand a running task: the recorded packet is reused and a `context_provider_disabled` event notes it.
See [CONTEXTOS_PROVIDER.md](CONTEXTOS_PROVIDER.md).
