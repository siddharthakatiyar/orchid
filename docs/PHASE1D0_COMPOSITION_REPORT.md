# Phase 1D0 Config-Driven Mock Composition Report

## Scope

Phase 1D0 adds a mock-only bridge from a verified `ResolvedControlPlaneConfig`, through the Phase
1C1 selected target, to explicitly constructed deterministic mock adapters and the existing
`ProviderGateway`. It proves configured implementation and independent review for both committed
mock profiles without calling or modifying `TruthSliceSupervisor`.

No real provider adapter, credential lookup, supervisor behavior, task lifecycle, state machine,
worker/task schema, process environment policy, or database migration is part of this checkpoint.

## Public API

The following APIs and types are exported from `providers`:

```python
build_mock_composition(
    resolved: ResolvedControlPlaneConfig,
    *,
    adapter_factories: Mapping[str, AdapterFactory],
    mock_plans: Mapping[str, Mapping[str, Any]],
) -> ConfiguredMockComposition

invoke_selected_target(
    composition: ConfiguredMockComposition,
    selected_target: SelectedExecutionTarget,
    worker_input: WorkerInput,
    cancellation: CancellationToken | None = None,
    *,
    invocation_id: str,
) -> ProviderExecutionResult

deterministic_mock_factory(
    identity: ConfiguredMockAdapterIdentity,
    plan: Mapping[str, Any],
) -> ProviderAdapter
```

Supporting immutable types are `ConfiguredMockAdapterIdentity`, `ConfiguredMockRoute`, and
`ConfiguredMockComposition`. `CompositionError` exposes stable `code`, `path`, and secret-free
`message` fields.

## Resolved-input verification

Composition recomputes the canonical typed-config hash and requires it to equal
`resolved_config_hash`. It also runs existing complete cross-catalog validation before considering
any route. It never substitutes source hashes or accepts a stale resolved wrapper around changed
typed content.

## Adapter-factory design

The factory registry is a narrow explicit mapping keyed by configured engine adapter alias:

```python
{
    "deterministic_mock_v1": deterministic_mock_factory,
}
```

There is no dynamic import, generic dependency-injection container, default factory, or first-map
fallback. An unknown required mock adapter produces `COMPOSITION_ADAPTER_UNKNOWN`.

A factory receives only:

- immutable configured engine/adapter/provider/independence/model/billing identity; and
- the explicit plan mapped to that configured provider.

It receives no process environment, credential mapping, control-plane catalog, task, or registry.
Construction exceptions are normalized to their type name without native text. A missing plan is
`COMPOSITION_MOCK_PLAN_MISSING`; the composition root never synthesizes one.

The installed factory creates the existing `DeterministicMockProvider`. The mock gained one
backward-compatible optional constructor argument for a detached configured plan. When absent, all
legacy context-packet plan behavior is unchanged. This preserves the existing deterministic plan
system and failure normalization.

## Active-route filtering

Composition considers only routes reachable through all of:

1. an enabled logical role;
2. its explicit `selection.candidate_order`, in sequence order;
3. an enabled candidate in that order;
4. an enabled engine, model, provider, and billing route; and
5. `engine.kind == mock` with a `local_mock` provider family.

Candidates outside `candidate_order` are inert even if declared and enabled. Disabled resources
are skipped. Non-mock routes are intentionally outside this composition root and are neither
instantiated nor reported as missing adapters here. Consequently disabled and unused Codex,
Claude, OpenCode, DeepSeek, and direct-API catalog entries cannot preflight, access credentials, or
cause unrelated mock startup failures.

Role maps are traversed in sorted logical-role order solely for deterministic construction;
candidate routing order remains the explicit per-role sequence. Provider and factory map iteration
order is never a selection input.

## Provider/adapter lifetime

The root deduplicates construction by configured provider alias and registers each reachable mock
provider exactly once. The committed mock profiles therefore construct three adapters in stable
alias order and reuse them across their reachable roles.

The frozen v1 adapter identity maps one provider plus `cheap|strong` token to one native model. If
one configured provider would require conflicting engine/model/billing identities across active
routes, composition fails with `COMPOSITION_PROVIDER_TARGET_CONFLICT` instead of constructing
multiple ambiguous instances or selecting one by iteration order. A later adapter contract may
support invocation-native target selection; this checkpoint does not broaden it.

## Configured identity authority

The selected target is the authority for:

- engine and adapter aliases;
- provider alias and family;
- independence group;
- model alias and native model ID;
- billing route, credential reference names, timeout, and subscription shadow cost.

The configured independence group becomes the existing frozen `provider_org` audit identity. At
construction, adapter identity must exactly match configured provider, organization, and native
model facts. At invocation, the supplied selected target must exactly match an active composed
route. Neither registry order nor adapter output can replace it.

`ProviderGateway` already discards adapter-returned audit identity and rebuilds audit facts from
the configured adapter identity. The selected-target bridge performs a final result cross-check;
any disagreement is normalized to the safe `NEEDS_HUMAN/configured_identity_mismatch` path with
configured audit values. Existing gateway timeout, exception, invalid-output, and failure
normalization is otherwise unchanged.

## Frozen `cheap|strong` compatibility

`ProviderRequest` v1 still requires a `cheap|strong` model-class token. The bridge contains that
legacy detail in one place:

1. it creates `ProviderRequest(model_class="cheap")`;
2. deterministic adapter construction binds `cheap` to the selected native model ID; and
3. the result audit is checked against the selected native ID.

The resolver never sees `cheap|strong`. The configured model alias stays in the selected target and
execution snapshot. The native model ID reaches only adapter identity/request processing and audit
result boundaries; it is not added to `WorkerInput`, task data, or serialized worker output.

The bridge also applies the selected configured timeout by making an immutable replacement of the
provider-neutral `WorkerInput`; it does not mutate the caller's worker input.

## Pre-supervisor configured-execution proof

`tests/integration/test_configured_mock_execution.py` runs the following real chain independently
for `mock_a` and `mock_b`:

1. strict five-layer loading with guarded ambient secret sentinels;
2. resolved/source hash construction;
3. explicit ready availability and `deterministic_mock_v1` capability;
4. implementation resolution;
5. pre-call implementation snapshot build and artifact persistence;
6. config-driven mock composition;
7. implementation invocation through the existing gateway;
8. verified persisted snapshot conversion to `ContributorIdentity`;
9. independent standard-reviewer resolution;
10. pre-call review snapshot build and artifact persistence;
11. reviewer invocation through the same composed gateway; and
12. artifact/snapshot identity re-verification.

The proof creates only project/task rows needed by the existing artifact foreign key. It does not
claim the task, record an execution result, transition lifecycle state, run deterministic tests,
integrate Git, or call supervisor code.

Observed configured routes are:

| Profile | Implementation result | Review result |
|---|---|---|
| `mock_a` | `mock_b_provider` / `mock_group_b` / `mock_model_b` / `mock-b` | `mock_c_provider` / `mock_group_c` / `mock_model_c` / `mock-c` |
| `mock_b` | `mock_a_provider` / `mock_group_a` / `mock_model_a` / `mock-a` | `mock_b_provider` / `mock_group_b` / `mock_model_b` / `mock-b` |

Both provider results are `SUCCESS`, both review groups differ from their persisted contributors,
and all four persisted snapshot references verify.

## Files changed

Created:

- `src/providers/composition.py`
- `tests/providers/test_composition.py`
- `tests/integration/test_configured_mock_execution.py`
- `docs/PHASE1D0_COMPOSITION_REPORT.md`

Modified:

- `src/providers/mock.py`
- `src/providers/__init__.py`

`ProviderRegistry` and `ProviderGateway` required no change. Their existing APIs and normalization
remain the invocation boundary and compatibility oracle.

## Tests added

Coverage includes both profiles; exact provider/group/model/native identity; deterministic
provider deduplication; unknown adapters; absent plans; inert candidates; disabled/optional real
providers; factory/registry ordering; same-group reviewer rejection; adapter-result identity
spoofing; selected-target tampering; contained `cheap` mapping; provider-neutral task/worker facts;
existing gateway exception normalization; legacy registry API compatibility; guarded credential
non-access; and the two complete persisted-snapshot configured-execution proofs.

Secret sentinels and their values are asserted absent from requests, worker/task data, snapshots,
artifacts, results, composition state, diagnostics, and exceptions. No credential value was read.

## Confirmations and deferred work

- No real Codex, Claude, OpenCode, DeepSeek, or direct API adapter was added.
- `src/supervisor/supervisor.py` and `src/supervisor/demo.py` are untouched.
- No migration, state model, task contract, worker contract, process runner, or lifecycle behavior
  changed.
- Full supervisor integration, recovery wiring, provider child-environment sanitization, real
  preflight/factories, and removal of legacy supervisor mock construction remain deferred.
