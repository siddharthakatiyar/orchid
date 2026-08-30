# Phase 1A Configuration Audit

## Scope and evidence basis

This audit covers the code and migrations currently present in the repository. It does not treat
an architectural sketch as implemented behavior. In particular, the policy files and hot-reload
loop described in `docs/architecture.md`, `docs/repository-layout.md`, and
`docs/process-model.md` do not exist in the current source tree.

The repository baseline was verified on 2026-08-31 with:

```text
PYTHONPATH=src python -m pytest -q
41 passed
```

No implementation or database migration was changed during this audit.

## Current configuration-relevant architecture

The implemented truth slice is a small set of flat Python packages under `src/`:

| Area | Current responsibility | Configuration relevance |
|---|---|---|
| `src/contracts/` | Frozen task, worker, provider request/result, and validation shapes | Correctly keeps provider-native names out of task and serialized worker output. The live `ProviderRequest` nevertheless carries a caller-selected provider and a two-value `model_class`. |
| `src/providers/` | Adapter protocol, registry, gateway, deterministic mock, and a small standalone provider config parser | Has a useful provider-neutral boundary, but the config parser is not connected to registry construction, gateway invocation, or supervisor selection. |
| `src/supervisor/` | Single-ticket deterministic lifecycle, context, verification, review, integration, recovery, and controls | Constructs its own mock adapters and chooses implementation/review providers directly. This is the main routing coupling. |
| `src/state/` | SQLite migrations, atomic task claim, state transitions, actions, artifacts, executions, reviews, integration evidence, and `PAUSE`/`RESUME`/`STOP_ALL` | Execution rows already have provider/model fields and JSON metadata suitable for a redacted configuration snapshot. Task rows do not contain provider-specific routing fields. |
| `src/execution/process/` | Local process groups, timeouts, cancellation, and logs | Has a configurable call surface, but presently inherits the supervisor's complete environment. |
| `src/git/` and `src/tmux/` | Execution worktrees and optional session execution | Provider-neutral. Tmux accepts an explicit environment mapping but its own tmux client inherits the host environment. |
| `migrations/0001_persistent_state.sql` | Core state, including `projects`, `tasks`, `executions`, and `reviews` | `executions.metadata_json` is the additive persistence point for an execution snapshot. |
| `migrations/0002_truth_slice.sql` | Actions, artifacts, worktrees, tests, integration, and controls | `supervisor_artifacts` can persist a content-addressed snapshot before invocation. |

There is no packaging/dependency manifest in the repository and no YAML parser in the current
implementation. The only implemented configuration loader accepts JSON or TOML.

## Implemented data flow

The live selection path is:

```text
TruthSliceSupervisor constructor
  -> implementation_provider / review_provider string
  -> optionally constructs two DeterministicMockProvider instances
  -> registers them by name in ProviderRegistry
  -> _provider_request selects one provider string
  -> ProviderGateway invokes that registered adapter
  -> supervisor normalizes and persists provider/org/model on the execution
```

There is no role-to-capability-to-candidate resolution step. The gateway is a lookup and
normalization boundary, not a router. The task lifecycle itself remains provider-neutral except
for the supervisor methods that construct provider requests.

## Existing hard-coded assumptions

### Live code

| Assumption | Evidence | Consequence |
|---|---|---|
| The only default implementation engine is the deterministic mock. | `src/supervisor/supervisor.py:31`, `:100-118` imports and constructs `DeterministicMockProvider`. | A new engine requires supervisor construction changes unless registry construction moves behind configuration. |
| Implementation and review are named providers, not logical role policies. | `src/supervisor/supervisor.py:72-75`, `:93-95`, `:406`, `:644`. | Profiles cannot rebind roles without changing constructor arguments/call sites. |
| Mock organization identities are fixed in supervisor code. | `src/supervisor/supervisor.py:106`, `:114`. | Review independence depends on constructor literals rather than authoritative configuration. |
| Every invocation implicitly requests `model_class="cheap"`. | `src/contracts/worker.py:119`; `_provider_request` does not pass another class at `src/supervisor/supervisor.py:890-895`. | Risk, capability, escalation, and profile policy cannot select a model candidate. |
| Model choice is only the adapter's `cheap`/`strong` map. | `src/contracts/worker.py:135-145`, `src/providers/mock.py:40`. | Stable model aliases, qualification, billing mode, and candidate ordering are absent. |
| First attempt means `implement`, later attempt means `revise`; both use the same configured implementation provider. | `src/supervisor/supervisor.py:334`, `:398-406`. | Logical implementation role and lifecycle report role are conflated, and retry cannot change candidate. |
| Ordinary review always uses the one `review_provider`. | `src/supervisor/supervisor.py:633-645`. | There is no standard/critical reviewer selection or ordered independent fallback. |
| Provider timeout is one supervisor-wide number. | `src/supervisor/supervisor.py:75`, `:873-882`. | No role, engine, candidate, or hard-ceiling timeout policy. |
| Implementation concurrency defaults to three and is constructor-local. | `src/state/store.py:105-121`, `:328-335`. | There are no global, role, engine, or provider caps in a single resolved policy. Only tasks currently in `RUNNING` count. |
| Integration Git operations use a literal 60-second timeout. | `src/supervisor/integration.py:80-84`, `:212-216`. | Runtime limits are split between task data, constructor values, and literals. |
| Context maximum defaults to 64 KiB in the supervisor. | `src/supervisor/supervisor.py:74`, `:90`. | Context policy is not profile- or role-addressable. |
| Task retry default is selected in supervisor code if absent. | `src/supervisor/supervisor.py:253`; store default is separately `3` at `src/state/store.py:212`. | Two defaults disagree (`1` in the truth-slice path, `3` in direct store use). |
| All implementation, review, timeout, unavailable, and quota failures funnel through the same task retry counter. | `src/supervisor/supervisor.py:415-420`, `:653-658`, `:1165-1182`. | Retry behavior assumes one candidate and cannot distinguish provider retry, candidate fallback, capacity parking, or task revision. |
| Missing/unqualified/misconfigured providers all normalize to `NEEDS_HUMAN`, then mostly to `provider_unavailable`. | `src/providers/gateway.py:45-62`, `src/supervisor/supervisor.py:1054-1063`. | Disabled, optional, auth-misconfigured, and temporarily unavailable providers cannot receive distinct policy behavior. |
| Provider identity originates in adapter construction. | `src/providers/gateway.py:51-52`; `ProviderConfig.provider_org` is unused by registry/gateway. | The gateway protects against a forged result identity, but a misconfigured adapter can still declare the authoritative identity. This is also recorded in `docs/MVP_ADVERSARIAL_AUDIT.md` P1-05. |
| Process children inherit the whole supervisor environment. | `src/execution/process/runner.py:133-137`. | Passing any environment override still merges every ambient variable, so unrelated provider credentials could reach a worker. |

No implemented code hard-codes real Opus, Sonnet, Codex, DeepSeek, OpenCode, OpenAI, or Anthropic
model assignments. Those names occur in comments, tests, and design documents, not the executable
truth-slice routing path. The current live coupling is more basic: it assumes two named mock
providers and a `cheap|strong` model class.

### Design-document assumptions not implemented in code

The older architecture inventory is explicitly vendor-shaped:

- `docs/process-model.md:61` and `:609` map parent/implementation roles to `claude` and review/test
  generation roles to `codex`.
- `docs/repository-layout.md:643-660` and `docs/architecture.md:1599-1624` map role-like run kinds
  directly to Claude/Codex and Opus/Sonnet/Codex model names.
- Names such as `codex_review` and `codex_testgen` encode an engine/provider in the logical run kind.
- `docs/architecture.md:1429` forbids a particular cross-provider review fallback rather than
  expressing the general organizational-independence invariant.

These documents are useful inventory but should not be copied into the new contract unchanged.
Stable roles should be `standard_reviewer`, `critical_reviewer`, and so on; the selected engine,
provider, and model belong in an execution snapshot.

## Role, provider, and model coupling

Three different concepts currently use the word `role`:

1. The frozen worker report role is `implement|revise|review`.
2. Worktree roles add `integration`.
3. Older design documents use provider-shaped run kinds such as `child_impl` and `codex_review`.

None represents the complete logical engineering role taxonomy required for configuration. The
frozen worker role should remain a lifecycle/report role. A new internal logical role must be
resolved outside that contract and recorded in execution snapshot metadata. For the existing
slice, the additive mapping is:

| Lifecycle/report role | Internal logical role |
|---|---|
| `implement` or `revise` | `implementation_worker` |
| ordinary-risk `review` | `standard_reviewer` |
| high-risk `review` when later enabled | `critical_reviewer` |
| deterministic integration code | no model role; `integration_investigator` is selected only when a future failure requires model investigation |

This mapping preserves serialized v1 worker reports while permitting richer routing.

## Persistence audit

### Task records

Task records are not provider-specific:

- `tasks.contract_json` stores the frozen ticket.
- The current demo ticket has no provider, engine, organization, model, or billing field.
- `max_retries` is task lifecycle policy, not a provider identity.
- `validate_task_contract` validates only provider-neutral authority and acceptance fields.

Provider/model selection must not be added to the task contract. Optional future capability hints
may be additive, but the initial migration can derive required capabilities from logical role,
project policy, and risk without touching schema v1.

### Execution and review records

`executions` already persists `role`, `provider`, `provider_org`, `model`, and `metadata_json`
(`migrations/0001_persistent_state.sql:60-78`). That is correct placement for the actual selected
target, although the `role` column currently stores the frozen lifecycle role. The JSON metadata
can add `logical_role`, `engine_alias`, `model_alias`, `billing_mode`, and a complete redacted
snapshot without a migration.

`reviews.reviewer_org` and the state-store guards compare it with all implementation execution
organizations (`src/state/store.py:1550-1599`). This is a reusable, provider-neutral safety
invariant. The configured provider's `independence_group` should map to the frozen
`provider_org`/`reviewer_org` fields.

### Execution results

Execution results are substantially provider-neutral:

- adapter-native exceptions are normalized by the gateway;
- the supervisor writes the frozen normalized status/failure shape;
- provider/model identity and usage are audit facts, not task authority;
- worker output contains no serialized provider/model fields.

There is one known pre-existing contract discrepancy: `docs/FROZEN_CONTRACTS.md` specifies
`invoke(raw) -> classify(outcome)`, while `src/providers/base.py` exposes a cooperative-cancellation
`invoke(...) -> ProviderExecutionResult` protocol without a separate pure classifier. The new
configuration system should not entrench that discrepancy and does not need to correct it in the
loader operation.

## Retry and availability audit

The store has a durable task retry counter and a maximum. It does not have a provider retry
counter, candidate index, fallback history, circuit state, or cooldown state. The supervisor
returns after putting the task in `RETRYABLE`; it does not automatically transition it to `READY`.
On a later attempt it uses the same implementation-provider string.

Consequences for the contract:

- provider invocation retries and candidate fallback must be separate from task revision attempts;
- a fallback selection must be recorded before a new provider call;
- a missing optional provider should be skipped, not consume a task attempt;
- a disabled or unconfigured last candidate must produce an explicit route-exhausted action such
  as park/block, never an implicit mock or first-registered fallback;
- a restart must reuse the snapshot recorded before an uncertain invocation, not resolve the same
  provider alias against newly reloaded configuration.

## Review audit

The current review path has strong reusable properties:

- review uses a separate read-only worktree;
- the review request is bound to the exact verified candidate;
- findings are validated and the supervisor derives the verdict;
- implementation organizations are collected from persisted executions;
- same-organization review is blocked in both supervisor and state-store guards;
- review cannot bypass deterministic tests or integration.

The reviewer selection itself is hard-coded to one provider name. The configuration resolver must
filter candidates using persisted contributor independence groups before invocation. The existing
state-store guard remains the final defense and must not become configurable to `false`.

## Existing configuration and reload behavior

`src/providers/config.py` defines a frozen `ProviderConfig` and loads a `providers` array from JSON
or TOML. It validates name uniqueness and `cheap|strong` model classes. It does not support:

- YAML;
- profiles or layered merge;
- environment overrides or environment references;
- runtime overrides;
- engines, models, logical roles, capabilities, projects, billing, limits, or snapshots;
- registry construction; or
- reload.

The module is tested only by `tests/providers/test_config.py`. No production or demo caller invokes
it. There is no current environment-based configuration. `PAUSE`, `RESUME`, and `STOP_ALL` are
durable controls, not configuration reload.

The older documents describe loading committed policy at tick boundaries and HUP reload, but no
tick-level policy loader, SIGHUP handler, last-known-good config, `policy_hash`, or snapshot directory
exists in code. Therefore configuration reload is **not currently possible**.

## Reusable interfaces to freeze

The following boundaries should remain unchanged in meaning:

- task contract v1 and `validate_task_contract`—do not add provider/model selection;
- worker input/output v1 and the serialized `implement|revise|review` role values;
- evidence reference shape;
- normalized execution-result v1 status and failure kinds;
- review finding v1 and supervisor-derived review verdict;
- organizational independence as a mandatory minimum review guard;
- supervisor action idempotency and existing action kinds;
- task state transition graph for the truth slice;
- `StateStore.claim_task` atomicity and implementation-cap enforcement;
- worktree naming/isolation and exact-SHA verification/integration;
- `ProviderGateway` as the only supervisor-facing provider invocation boundary;
- `PAUSE`, `RESUME`, and `STOP_ALL` behavior.

The documented frozen adapter interface remains the target contract. Its existing implementation
mismatch is a separate compatibility correction, not permission to redesign the frozen boundary.

## Interfaces needing additive extension

| Interface | Additive extension |
|---|---|
| Supervisor construction | Accept one resolved configuration service/resolver instead of provider-name defaults; retain a temporary legacy adapter during migration. |
| Dispatch input | Add an internal `ExecutionRoutingRequest` containing logical role, required capabilities, project, risk, contributor identities, and recorded failure context. Keep it out of the task/worker v1 payload. |
| Registry construction | Build enabled engine adapters from the resolved engine/provider catalog; do not let adapters author independence identity. |
| Execution metadata | Add full redacted `configuration_snapshot`, snapshot hash, logical role, aliases, billing mode, and candidate evaluation trace. |
| Invocation artifact | Persist the same snapshot before calling a provider so crash recovery does not re-resolve mutable configuration. |
| StateStore API | Optionally add idempotent helpers for snapshot artifacts/config events; reuse existing tables and keep current methods compatible. |
| Process runner | Add an explicit clean/allowlisted environment mode. Selected provider secret values are injected only into its selected execution and never stored in the snapshot. |
| Demo fixture | Select a named mock profile without changing its ticket or lifecycle. |

## Contract violations and coupling risks

1. **Most serious coupling:** `TruthSliceSupervisor` is simultaneously lifecycle coordinator,
   registry composition root, provider selector, mock adapter factory, and organization-identity
   source. This prevents profile switching and makes review independence depend on constructor
   literals.
2. The standalone `ProviderConfig` gives a false impression of configured identity because it is
   disconnected from the live registry/gateway.
3. `cheap|strong` is both a routing abstraction and a closed model taxonomy. It cannot express the
   required capabilities, risk restrictions, billing route, or benchmark qualification.
4. Retry treats every provider failure as a task attempt against the same provider; fallback and
   capacity wait are not modeled.
5. Ambient environment inheritance can expose unrelated credentials to any process worker.
6. Recovery artifacts record provider name and model class but no immutable resolved config. A
   config change across restart could otherwise alter the meaning of an alias.
7. Runtime constants are scattered across task fields, constructor defaults, store defaults, and
   integration literals.
8. Provider availability and disabled-provider behavior are not distinct, producing coarse
   `provider_unavailable` outcomes.

## Backward-compatibility and migration risks

| Risk | Required mitigation |
|---|---|
| Existing tests instantiate `TruthSliceSupervisor` with plans and optional provider names. | Keep a compatibility constructor/factory for one release or migrate all internal call sites atomically. |
| Existing tests construct `ProviderRequest(provider_name=...)` directly. | Resolver output should adapt into the current request; do not change frozen serialization in the loader phase. |
| Existing persisted invocation artifacts lack snapshots. | Recovery treats them as legacy snapshots derived from their recorded provider/model identity and never redispatches an uncertain invocation. New invocations require snapshots. |
| Existing executions have provider-native `model` but no alias/engine/profile. | Readers accept missing snapshot metadata and label it `legacy-unresolved`; do not backfill by guessing. |
| Profiles may reorder candidates while a task is in flight. | Pin per execution before invoke; a new execution may use new config, but recovery of the same invocation must use its old snapshot. |
| Provider aliases may be renamed. | Aliases are stable IDs. Renames are add-new/deprecate-old migrations, not in-place semantic reuse. |
| Independence grouping may be configured incorrectly. | Require a non-empty immutable `independence_group`, source the frozen `provider_org` from it, and retain the state-store cross-check. |
| Environment overrides can undermine committed policy. | Only explicitly declared, schema-allowlisted environment variables are read; secret and independence paths cannot be overridden. |
| Emergency overrides could silently widen authority. | Runtime override may disable/narrow immediately. Widening project/provider/risk authority requires an explicitly audited privileged operation or, preferably, a committed change. |
| YAML merge behavior can make candidate order ambiguous. | Maps merge recursively; scalars replace; lists replace wholesale; null deletion and YAML merge keys are forbidden. |
| Old architecture uses provider-shaped run-kind names. | Keep those names only as legacy lifecycle labels where needed; never use them as keys in the new logical-role catalog. |

## Database-change assessment

No database migration is required for the minimal configuration migration or the mandatory two-
profile proof:

- full redacted snapshots fit in `executions.metadata_json`;
- content-addressed pre-invocation snapshots fit in `supervisor_artifacts`;
- selected provider/org/model already have execution columns;
- project allowlists belong in committed configuration, not task rows;
- a persisted global emergency override can initially be an atomic, control-plane-owned JSON file
  under `var/state/config/`, with immutable revision files and hashes.

A later migration may be justified for indexed configuration-history queries, provider cooldowns,
or an operator-facing runtime-override API. None is necessary to prove profile independence and no
existing migration should be edited.

## Truth-slice preservation conclusion

Yes: the current truth slice can be preserved without a task-schema, state-machine, or database-
schema change. Its supervisor can map lifecycle roles to new logical roles, resolve the same two
mock executions through a profile, and store snapshots in existing JSON/artifact fields. The
existing transition, verification, review, integration, restart, and operator-control paths remain
the acceptance oracle during migration.

## Exact files likely to change in implementation

### New files

```text
config/control-plane.yaml
config/profiles/codex-heavy.yaml
config/profiles/claude-max-active.yaml
config/profiles/deepseek-economy.yaml
config/profiles/mock-a.yaml
config/profiles/mock-b.yaml
src/config/__init__.py
src/config/schema.py
src/config/loader.py
src/config/resolver.py
src/config/validation.py
src/config/snapshot.py
tests/config/__init__.py
tests/config/test_schema.py
tests/config/test_loader.py
tests/config/test_resolver.py
tests/config/test_snapshot.py
```

The proposed top-level `config/` is consistent with the current flat repository and clearly
separates committed deployment policy from `src/`. The Python package should be `src/config/`
because existing packages are also flat under `src/`. The older documents' `orchid/policy/`
location is not present in this repository; introducing that larger package tree only for
configuration would be an unnecessary rebuild. If the project is later packaged as `orchid`, the
directory can move in a deliberate packaging change while aliases and file schema remain stable.

### Existing files

| File | Likely implementation change |
|---|---|
| `src/providers/config.py` | Deprecate as a compatibility shim or re-export the new provider schema loader; remove only after callers/tests migrate. |
| `src/providers/registry.py` | Add config-driven adapter registration/factory input while preserving explicit unknown-provider refusal. |
| `src/providers/gateway.py` | Consume authoritative configured identity/selected target; keep provider normalization and no-silent-fallback behavior. |
| `src/providers/mock.py` | Allow distinct configured mock model aliases/identities without embedding role meaning. |
| `src/supervisor/supervisor.py` | Replace provider-name defaults and mock construction with logical-role resolution; persist snapshot before invoke and attach it to execution metadata. Do not change lifecycle transitions. |
| `src/supervisor/demo.py` | Accept a profile/resolver and keep the same ticket/worker/review plans. |
| `src/state/store.py` | At most add idempotent snapshot/config-event helpers; reuse existing JSON and artifact columns. |
| `src/execution/process/runner.py` | Stop ambient environment inheritance for provider processes and accept a fully constructed allowlisted environment. |
| `src/supervisor/integration.py` | Read integration Git timeouts from resolved runtime limits when runtime-limit wiring occurs. |
| `tests/providers/test_config.py` | Move coverage to the typed configuration package; retain a shim test if compatibility is promised. |
| `tests/providers/test_gateway.py` | Assert identity comes from resolved configuration and secrets are absent from requests/results/snapshots. |
| `tests/supervisor/test_truth_slice.py` | Add the two-profile proof and snapshot/restart assertions without changing the asserted lifecycle. |

`src/contracts/task.py`, `src/contracts/worker.py`, `src/state/models.py`, both existing migrations,
worktree logic, verifier semantics, and integration state transitions should not need changes for
the configuration loader and profile proof.
