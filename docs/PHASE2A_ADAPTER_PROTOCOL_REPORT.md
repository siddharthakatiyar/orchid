# Phase 2A Checkpoint A: Adapter Protocol Report

## Result

The provider boundary now follows:

```text
ProviderGateway
  -> validate registered and selected configured identity
  -> ProviderAdapter.invoke_raw(...)
  -> RawAdapterOutcome
  -> classify_adapter_outcome(...)
  -> validate structured worker output
  -> verify configured result identity
  -> frozen ProviderExecutionResult
```

The gateway remains the only supervisor-facing provider invocation boundary. No supervisor
lifecycle or frozen task/worker/result field changed.

## Raw outcome

`src/providers/outcome.py` defines immutable `RawAdapterOutcome` v1 and the closed
`AdapterStatus` set: `completed`, `process_failed`, `timed_out`, `cancelled`, `rate_limited`,
`capacity_exhausted`, `authentication_failed`, `misconfigured`, `invalid_output`, and
`uncertain`.

The raw value records exit/signal facts, explicit timeout/cancellation facts, stdout/stderr and
structured-output artifact references, optional bounded redacted diagnostics, native session and
turn IDs, native usage, stable native category, safe error code, and adapter timestamps. It has no
task state, retry, revision, or routing authority. Native error text has no field. Diagnostic
artifacts must be explicitly redacted and limited to 16 KiB.

## Classifier

```python
classify_adapter_outcome(
    raw_outcome: RawAdapterOutcome,
    selected_target,
    invocation_context: OutcomeClassificationContext,
) -> ProviderExecutionResult
```

The classifier is deterministic and side-effect free. It reads no clock, filesystem,
environment, database, or task state. It uses timestamps already present in the raw outcome and
reconstructs provider, independence group, and model only from the configured selected target.
Usage remains an execution fact. `capacity_exhausted` maps to `SESSION_LIMIT`; `uncertain` maps to
`NEEDS_HUMAN`, so neither is represented as a task revision failure or automatic retry decision.

## Gateway and mock migration

`ProviderAdapter` now declares `invoke_raw()`. An optional explicit-environment raw entry point is
used only when the configured execution service supplies a sanitized child environment.
Preflight supports the existing and Phase 2A availability vocabulary without making a provider
call.

The deterministic mock retains its existing plan, filesystem, command, Git, and report behavior.
It now emits raw facts for completed, timeout, cancellation, transient/process failure, rate
limit, capacity exhaustion, malformed output, misconfiguration, and uncertain outcomes. The
gateway performs worker-output loading and validation after classification, so truth-slice
behavior remains equivalent.

Configured composition passes the exact `SelectedExecutionTarget` into the gateway. The former
post-gateway identity repair in `invoke_selected_target()` was removed because the gateway now
enforces the selected target directly. There is still no registry-order or unknown-adapter
fallback.

## Security properties

- Adapter-returned values contain no configured provider/organization/model authority.
- Native exceptions are reduced to stable safe codes and their class/text is not returned.
- Raw diagnostic bytes are referenced only through a bounded, redacted artifact.
- Artifact paths must exist before they enter a successful normalized result.
- A completed raw outcome with a failed process cannot become success.
- Worker/model claims cannot prove tests or change task state.
- The classifier cannot consume a task revision or choose a retry/fallback.

## Verification

Checkpoint verification commands:

```text
PYTHONPATH=src python -m pytest -q
PYTHONPATH=src python -m pytest -q tests/providers
PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py
git diff --check
```

The focused classifier tests cover every closed status, configured identity mismatch, native
diagnostic redaction, usage preservation, purity, determinism, task/revision non-mutation, and
credential-field absence. Checkpoint evidence was `302 passed` in the full suite, `43 passed` in
`tests/providers`, and `11 passed` in the focused truth slice. `git diff --check` passed.

## Frozen-boundary confirmation

Task contract v1, `WorkerInput`, worker output v1, lifecycle roles, normalized provider execution
result v1, review finding v1, state graph, actions/idempotency, retry semantics, worktree and SHA
authority, integration/review rules, snapshot identity, and global `PAUSE`/`RESUME`/`STOP_ALL`
semantics are unchanged. No provider or model field was added to task or worker contracts, and no
database migration was introduced.

## Deviations

The existing frozen `ProviderExecutionResult` has no dedicated raw-outcome field. Checkpoint A
therefore preserves raw stdout/stderr and structured-report bytes through artifact references and
uses the raw value during gateway audit/classification; it does not change the frozen result shape
to embed a second serialized contract. Durable process/raw journaling is deferred to Checkpoint C,
where process-backed adapters require it.
