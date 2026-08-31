# Phase 1D1/1D2 Narrow Adversarial Audit

## Scope and baseline

The audit began only after Checkpoint A (`df40988fd0ca14b835b4c394862755a06f669559`)
and Checkpoint B (`4d2b5c2923c73e07a07babe70747a98cb55e3cca`) were committed, all 284 tests
passed, and the worktree was clean. Scope was limited to invocation ordering, snapshot/recovery
authority, retry separation, review independence, identity spoofing, environment/credential
leakage, compatibility/fallback paths, lifecycle state, and integration eligibility.

## Findings

### P0

1. **A later uncertain retry could be masked by an older known terminal result.** Recovery first
   checked whether any result existed for the logical execution. If invocation 1 had a known
   timeout result and policy started invocation 2, then invocation 2 died after its intent but
   before its result, a restart could recover invocation 1 and begin invocation 3. That violated
   the no-redispatch rule for the uncertain invocation.

   Fixed by correlating every invocation intent to result invocation ID before considering known
   results. Any unresolved intent or unreferenced completed preparation now wins recovery ordering,
   loads its exact snapshot, and fails closed. A regression test creates a known timeout followed
   by an uncertain retry, changes from `mock_a` to `mock_b`, and proves zero restart calls, exactly
   two preserved snapshots, original-profile recovery facts, `ESCALATED`, and zero task retries.

No other P0 was found.

### P1

1. **Route-exhaustion artifact IDs were not task-scoped.** Identical decisions for two tasks in one
   store could generate the same artifact ID and conflict with the artifact's task ownership.
   Fixed by including `task_id` in the canonical safe decision payload and therefore its hash.

2. **Recovery request construction did not explicitly compare worker and snapshot identities.**
   Existing call sites supplied matching values, but the boundary did not independently reject a
   mismatched execution ID, lifecycle role, or project. Fixed with a stable, value-free
   `EXECUTION_RECOVERY_IDENTITY_MISMATCH` failure before `ProviderRequest` construction.

3. **Cancellation could race route-exhausted or uncertain recovery transitions.** A concurrent
   `STOP_ALL` could make the task `CANCELLED` just before the handler attempted `PROVIDER_WAIT`,
   `BLOCKED`, or `ESCALATED`. Fixed with a fail-closed cancellation check at both handlers, matching
   the task-retry cancellation guard added during cutover.

No other clear, contained P1 was found.

### P2 / deferred

- The deprecated `legacy_supervisor()` deliberately bypasses resolution for one migration window.
  It is explicit, cannot mix with configured execution, is not the normal demo/factory path, and
  never falls back from configured routing. Removal remains future compatibility cleanup.
- Global/role/engine/provider concurrency admission remains deferred as documented; existing
  `claim_task` implementation capacity and atomicity are unchanged.
- Explicit sanitized child environments are active for configured mocks. Real process-backed
  adapter implementation and its OS-level recovery remain future work; no real adapter was added.
- Snapshot signing remains deliberately absent and prohibited for these phases. Existing hashes,
  immutable artifacts, and complete structural verification remain the authority boundary.

## Negative audit results

No path was found that:

- invokes a configured provider before durable verified snapshot persistence;
- re-resolves the current profile for an uncertain invocation;
- moves backward or cycles candidates through registry iteration;
- consumes a task revision merely for route exhaustion;
- permits same-group review or integration without a verified independent approval;
- trusts adapter-returned provider, organization, or model identity;
- overwrites or substitutes an existing snapshot;
- merges ambient credentials into configured provider children;
- serializes selected credential values into snapshots, requests, results, logs, or diagnostics;
- silently falls back to a legacy provider, deterministic mock, first registry member, previous
  profile, disabled adapter, or real provider; or
- adds or skips a lifecycle state.

## Verification and rollback

The hardening gate passed with 285 full-suite tests, 11 independently run truth-slice tests,
6 execution tests, and `git diff --check`. The hardening commit can be reverted independently to
return exactly to Checkpoint B; there is no schema or data migration to reverse.
