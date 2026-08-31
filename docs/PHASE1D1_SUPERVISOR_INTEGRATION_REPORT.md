# Phase 1D1 Supervisor Integration Report

## Baseline

- Baseline HEAD: `ea4fdd0 fix(control-plane): harden configuration snapshot boundaries`
- Full suite before editing: 264 passed in 22.47s.
- Truth-slice suite before editing: 11 passed in 3.85s.
- The worktree was clean.

## Pre-implementation boundary audit

The exact migration points identified before implementation were:

- `TruthSliceSupervisor.__init__` selected the implementation and review provider aliases,
  constructed both deterministic mock adapters, supplied `mock-worker-org` and
  `mock-review-org`, and built the gateway.
- `_execute_implementation` selected `self.implementation_provider`; `_review` selected
  `self.review_provider`; `_provider_request` supplied those aliases and relied on the frozen
  `ProviderRequest` default `cheap` model class.
- `_invoke_or_recover` was the supervisor's provider invocation entry point and called
  `ProviderGateway.invoke`; `providers.composition.invoke_selected_target` was the existing
  configuration-selected invocation entry point.
- Implementation recovery used `execution-result-<execution-id>` when a known result existed.
  An `invocation-<execution-id>` without a result was treated as uncertain and was not
  redispatched. Review used the same recovery method and artifact convention.
- `_normalized_payload` mapped gateway outcomes to the existing safe execution statuses and
  failure kinds. `_retry_or_block` moved provider failures and product failures to `RETRYABLE`,
  which increments the task revision counter in `StateStore.transition_task`.
- `StateStore.claim_task` atomically created the RUNNING attempt and lock. Route exhaustion can
  use the already-existing `PROVIDER_WAIT`, `BLOCKED`, or `ESCALATED` transition without a task
  revision increment; no state or schema change is necessary.
- Provider timeout came from `TruthSliceSupervisor.provider_timeout_seconds`; configured mock
  composition already implemented candidate, role, then runtime-default precedence. Candidate
  verification retained ticket test timeouts. Integration had two direct 60-second Git process
  timeouts.
- `LocalProcessRunner.start(environment=...)` merged the supplied mapping over `os.environ`.
  Deterministic mock commands therefore inherited the ambient process environment, while other
  deterministic Git and test processes relied on the runner's legacy ambient behavior.
- Execution records persisted provider, organization, and model from the normalized gateway
  result. Phase 1C2 already supplied immutable snapshot artifact persistence and idempotent
  post-result metadata attachment, but the supervisor did not call those APIs.

## Configured-execution service API

`src/supervisor/configured_execution.py` adds `ConfiguredExecutionService` with these narrow
operations:

- `routing_request` maps lifecycle intent and authoritative task facts to immutable resolver
  input.
- `prepare_invocation` resolves one target, builds the explicit child environment, creates and
  verifies the snapshot, persists it, and re-reads the persisted bytes before returning an
  invocable `PreparedInvocation`.
- `invoke_prepared` verifies the persisted snapshot again and invokes the exact target through
  configured mock composition and `ProviderGateway`.
- `prepare_and_invoke` composes the two operations while preserving typed route exhaustion.
- `load_verified_snapshot`, `contributor_from_execution`, `attach_prepared_snapshot`, and
  `attach_verified_snapshot` provide the recovery and metadata bridge.
- `provider_request_from_snapshot` and `selected_target_from_snapshot` reconstruct only persisted
  selection facts for recovery; they do not consult current catalogs.

## Supervisor construction modes

Checkpoint A retains the legacy plan/provider/gateway construction path unchanged for regression
coverage and adds an explicit `configured_execution` path. Construction rejects any mixture of a
configured service with legacy plans, provider names, gateway, or timeout. `DemoFixture` exposes
`configured_supervisor(profile=...)` for Checkpoint A proof, while its normal `supervisor()` path
remains legacy until Checkpoint B.

## Lifecycle-to-logical-role mapping

One immutable internal map is used:

- `implement` -> `implementation_worker`
- `revise` -> `implementation_worker`
- `review` -> `standard_reviewer`

The execution row and worker output retain the frozen lifecycle role. `critical_reviewer` is not
selected by the truth slice.

## Routing-request construction

The service builds routing-request v1 from execution/project identity, the internal logical role,
the frozen lifecycle role, task risk, authorized additive capabilities, contributor identities,
known terminal provider failures, escalation authority, and the separate provider invocation
retry context. Role and project capabilities remain resolver-owned. Task, repository, worker,
provider, and adapter text cannot supply target identity.

## Snapshot-before-invocation ordering

The prepared invocation does not exist until the snapshot verifies, its artifact is durable, and
the artifact has been loaded and verified again. `invoke_prepared` repeats that durable check.
The observing-adapter test verifies at callback time that snapshot/execution/invocation/selected
provider facts match and that neither an execution row nor an execution-result artifact exists.
The persistence-failure test proves that the adapter is never called when snapshot persistence
raises.

## Execution metadata attachment

After the normalized result and execution row are durable, the verified full snapshot and artifact
reference are attached idempotently without replacing existing metadata. Convenience keys include
snapshot/artifact IDs and hashes, resolved-config hash, profile, logical role, engine, configured
provider and independence group, model alias and native ID, billing mode, candidate, and complete
candidate trace. Provider/organization/model columns are written from the selected target, not the
adapter result.

## Contributor identity and review independence

Review loads every relevant successful implementation/revision execution, verifies its metadata
snapshot against the immutable artifact, and derives `ContributorIdentity` only from those
persisted facts. Resolver independence is therefore evaluated against historical execution facts,
not the active profile or mutable catalogs. A same-group mutation rejects the reviewer before an
adapter call and blocks integration. The existing state-store organization guard remains unchanged
and covered by its original artificial-reachability test.

## Route exhaustion and retry separation

`provider_wait`, `block`, and `escalate` remain typed resolver outcomes. The supervisor records a
secret-free routing-decision artifact and an existing `FAIL_TASK` or `BLOCK_TASK` action, then uses
the existing `PROVIDER_WAIT`, `BLOCKED`, or `ESCALATED` state. It performs no gateway, registry,
legacy-provider, or mock fallback. These transitions do not increment task `retry_count`.

Provider invocation history is reconstructed from immutable execution snapshots and normalized
failure kinds. Candidate invocation counts, forward switch count, total count, and terminal prior
failures are passed back to the resolver. A policy-authorized provider retry receives a new
invocation ID and snapshot; a product test failure or rejected review continues to use the frozen
task revision path. Candidates never move backward because all retry selection remains in the
existing resolver.

## Recovery

Known results are validated against their persisted snapshot and can repair a missing execution row
without current-profile resolution. An invocation intent (or completed preparation) without a
known result is treated as uncertain: the original snapshot is loaded and retained, no provider is
called, no replacement snapshot is created, and the task follows the existing fail-closed
`ESCALATED` path without consuming a task retry. The profile-change test starts under `mock_a`,
restarts under `mock_b`, observes zero new calls, and retains exactly the original `mock_a`
snapshot. A separate known-terminal test proves that policy-authorized new work receives a new
snapshot while the first remains immutable. Legacy metadata continues to classify as
`legacy-unresolved` through the existing Phase 1C2 API.

## Environment sanitization

`src/execution/environment.py` is a pure builder over an explicit ambient mapping. It copies only
engine-allowlisted names, exactly requested credential references from the narrow
`ExplicitEnvironmentCredentialSource`, and explicit execution-local names. It never consults
`os.environ`, scans names, logs values, or serializes values. Missing selected credentials fail with
name-only diagnostics.

`LocalProcessRunner.start` retains ambient inheritance only as its explicit legacy default and adds
`inherit_ambient_environment=False` for a complete environment. Configured gateway calls require
the adapter's explicit-environment entry point. Deterministic mock commands and its internal Git
inspection use that exact mapping. Mock profiles have no credential references; the observed child
contains only the two execution-local names. Tests prove unrelated OpenAI, Anthropic, DeepSeek,
AWS, and arbitrary values are absent.

## Runtime limits and deferred concurrency

Configured candidate/role/runtime timeout precedence remains in composition and sets `WorkerInput`
at the bridge. Configured context maximum, integration Git timeout, and cancellation grace are now
wired directly. Ticket-defined deterministic test timeouts remain authoritative. Global, role,
engine, and provider concurrency admission is deferred; the existing implementation claim cap and
atomic `StateStore.claim_task` semantics are unchanged.

## Files and tests

Created:

- `src/execution/environment.py`
- `src/supervisor/configured_execution.py`
- `tests/execution/test_environment.py`
- `tests/supervisor/test_configured_execution.py`
- `docs/PHASE1D1_SUPERVISOR_INTEGRATION_REPORT.md`

Modified:

- `src/execution/process/__init__.py`
- `src/execution/process/runner.py`
- `src/providers/__init__.py`
- `src/providers/composition.py`
- `src/providers/gateway.py`
- `src/providers/mock.py`
- `src/state/store.py`
- `src/supervisor/__init__.py`
- `src/supervisor/demo.py`
- `src/supervisor/integration.py`
- `src/supervisor/supervisor.py`
- `tests/execution/test_process_runner.py`

The suite increased from 264 to 281 tests. The Checkpoint A gate passed: 281 full-suite tests,
11 independently run truth-slice tests, 6 execution tests, and `git diff --check`.

## Frozen boundaries, rollback, and unresolved issues

No task, worker, worker-output, provider-result, review-finding, action, state, retry, worktree,
evidence, exact-SHA, integration, control, table, column, or database-migration contract changed.
No real provider adapter was added. The temporary `cheap` token remains contained in the selected
target provider-request bridge; selected native model identity is authoritative.

Rollback is a normal revert of the Checkpoint A commit, returning to baseline `ea4fdd0`; there is no
schema or data migration to reverse. Remaining work is the Checkpoint B normal factory cutover and
two-profile equivalence proof. Concurrency-policy admission and real-provider adapters remain
explicitly deferred.
