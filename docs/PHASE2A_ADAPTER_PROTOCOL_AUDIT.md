# Phase 2A Adapter Protocol Audit

## Baseline

- Baseline HEAD: `1628e532209ffeef286c4b5d336b90bb46795238`
- Python: `3.14.4`
- OS: `Linux <HOST> 7.0.0-28-generic x86_64`
- Codex CLI: `/home/<USER>/.nvm/versions/node/v22.23.2/bin/codex`
- Codex CLI version: `codex-cli 0.151.0`
- Full baseline: `285 passed in 33.47s`
- Truth-slice baseline: `11 passed in 6.23s`
- Baseline tree and `git diff --check`: clean

## Existing adapter protocol

`src/providers/base.py` defines `ProviderAdapter` with `identity()`, non-billable
`preflight()`, and `invoke(ProviderRequest, CancellationToken) ->
ProviderExecutionResult`. The optional configured-environment entry point is discovered with
`getattr(adapter, "invoke_with_environment", None)` rather than declared by the protocol.

This means the adapter currently returns the frozen supervisor-facing result itself. There is no
provider-neutral immutable representation of facts observed before control-plane classification,
and there is no pure classifier boundary.

## Existing mock return type

`DeterministicMockProvider.invoke()` and `invoke_with_environment()` return
`ProviderExecutionResult` directly. The mock constructs `AuditMetadata`, selects
`NormalizedOutcome`, writes and embeds `WorkerOutput`, and reports process artifact paths. Its
fixture planning model is the `context_packet.mock_plan` mapping or an immutable configured plan.

## Cancellation and timeout

- `ProviderGateway.invoke()` creates or accepts a `CancellationToken` and passes it to the
  adapter.
- The gateway runs the adapter in a single-worker thread pool. A `FutureTimeout` at
  `WorkerInput.timeout_seconds` cancels the token and returns `NormalizedOutcome.TIMEOUT`.
- The mock checks the token during deterministic delay and while polling child processes.
- `LocalProcessRunner` enforces child deadlines with a timer, starts a new process session, sends
  signals to the process group, and escalates after its configured cancellation grace period.
- Supervisor `STOP_ALL` reaches live calls through registered cancellation tokens.

Timeout is therefore classified in two places: the gateway's thread deadline and the mock's
translation of `ProcessState.TIMED_OUT`. Cancellation is likewise translated by both the gateway
pre-call check and the mock process loop.

## Status normalization

Status normalization is split across layers:

1. Adapters currently select `NormalizedOutcome` directly.
2. `ProviderGateway` rewrites malformed return types, bad artifact paths, nonzero-success
   combinations, invalid worker output, and blocked/failed worker reports.
3. `Supervisor._normalized_payload()` maps `NormalizedOutcome` into frozen serialized execution
   status and failure kind. In particular, `RATE_LIMITED` and `SESSION_LIMIT` become
   `provider_quota`, `NEEDS_HUMAN` becomes `provider_unavailable`, and an otherwise generic
   `FAILED` becomes `unknown_provider_failure`.

This makes provider-native invocation facts indistinguishable from policy classification inside
the adapter and leaves the supervisor compensating for the adapter/gateway mismatch when it emits
the frozen normalized execution-result v1 record.

## Identity validation and authority

Configured identity is protected in several places:

- `build_mock_composition()` chooses factories by exact configured adapter alias and
  `_validate_factory_identity()` compares provider, independence group, and native model.
- `provider_request_for_selected_target()` requires `_selected_target_matches()` across every
  selected route fact before creating the legacy `ProviderRequest`.
- `ProviderGateway` constructs `AuditMetadata` from its registered adapter identity and replaces
  adapter-returned audit metadata before returning.
- `invoke_selected_target()` performs a second comparison with `SelectedExecutionTarget`; on a
  disagreement it repairs the audit identity and returns `configured_identity_mismatch`.
- Configuration snapshots remain the durable source of the selected provider, independence
  group, model, billing mode, timeout, and adapter alias.

The second comparison in `invoke_selected_target()` is the current composition/supervisor
compensation that should become a gateway invariant.

## Callers expecting `ProviderExecutionResult` directly

Production callers are:

- `ProviderGateway.invoke()` callers in the legacy supervisor provider path;
- `invoke_selected_target()` in `src/providers/composition.py`;
- `ConfiguredExecutionService.invoke_prepared()` through `invoke_selected_target()`;
- the supervisor recovery paths, which construct `ProviderExecutionResult` for a known missing
  terminal result without invoking an adapter.

Test callers and fixtures are:

- `tests/providers/test_gateway.py`, which invokes the gateway and defines direct-result adapters;
- `tests/providers/test_composition.py`, which invokes selected routes and defines a
  direct-result adapter;
- `tests/supervisor/test_configured_execution.py` and
  `tests/supervisor/test_profile_cutover.py`, whose wrappers delegate to
  `invoke_with_environment()` and sometimes inspect or replace a direct result;
- `tests/integration/test_configured_mock_execution.py`, which invokes selected routes;
- `tests/supervisor/test_truth_slice.py` indirectly through both supervisor paths.

All of these gateway-facing callers require the normalized result to remain backward-compatible.
Only adapter implementations and adapter test doubles should migrate to `RawAdapterOutcome`.

## Checkpoint A migration constraints

The migration will preserve `ProviderGateway.invoke() -> ProviderExecutionResult` for all
supervisor-facing callers while changing the adapter protocol to `invoke_raw() ->
RawAdapterOutcome`. A pure classifier will receive an immutable raw outcome, the selected
configured target, and immutable invocation context. It will not read clocks, environment,
filesystem, database, or task state. Worker-output validation remains a gateway concern because
it necessarily reads an artifact and binds it to the frozen request.

No task, worker, task-state, action, retry, snapshot, review, worktree, verification, integration,
or global-control contract is changed by this migration.
