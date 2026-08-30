# Phase 1C1 Resolver Report

## Scope and public API

Phase 1C1 adds a pure, ordered routing layer without connecting it to the supervisor or provider
gateway. The public API is exported from `config`:

```python
resolve_execution_target(
    config: ControlPlaneConfig,
    request: ExecutionRoutingRequest,
    availability: AvailabilityView,
    adapter_capabilities: AdapterCapabilityView,
) -> SelectedExecutionTarget | RouteExhaustedDecision

build_preflight_plan(config: ControlPlaneConfig) -> PreflightPlan

validate_operational_readiness(
    config: ControlPlaneConfig,
    availability: AvailabilityView,
    adapter_capabilities: AdapterCapabilityView,
) -> OperationalReadinessReport

validate_cross_catalog(config: ControlPlaneConfig) -> tuple[ConfigDiagnostic, ...]
```

`build_ready_availability_view` is an explicit test/fixture helper. It creates a complete ready
view from declared catalogs and a supplied adapter-capability view; the resolver itself never
assumes readiness.

## Purity guarantees

The resolver, plan builder, structural validator, and readiness validator consume immutable values
only. They do not:

- instantiate or invoke providers or adapters;
- import provider SDKs;
- inspect credentials or ambient environment variables;
- inspect a clock or perform a probe;
- mutate configuration, request history, task state, or execution state;
- read or write files or database rows; or
- consult registry or mapping iteration order for routing.

Candidate traversal uses only `selection.candidate_order`. Reason codes are de-duplicated and
ordered lexically. For a selected route, evaluation stops and later candidates are omitted. For an
exhausted route, candidates that cannot be advanced to are recorded as `not_reached`.

## Routing request

`ExecutionRoutingRequest` is deeply immutable and contains:

- routing request version, execution ID, project ID;
- logical role and frozen lifecycle role (`implement`, `revise`, or `review`);
- risk and additive request capabilities;
- immutable persisted contributor identities;
- immutable prior terminal/uncertain outcomes;
- escalation authorization; and
- immutable candidate invocation, switch, and total invocation counters.

It has no field for engine, provider, model, billing route, candidate, or caller-authored
independence group. A `ContributorIdentity` carries its prior snapshot ID, logical role, engine,
provider, independence group, and model as authoritative persisted facts. This phase accepts a
snapshot ID as contributor input but does not create, hash, or persist snapshots.

## Availability semantics

`AvailabilityView` has separate engine, provider, model, and adapter maps. Each record has a closed
status, optional stable reason code, and optional explicitly supplied retry time. Statuses are:

```text
ready disabled unavailable misconfigured cooldown circuit_open capacity_exhausted
```

An absent entry is deterministically `unavailable`; absence is never ready. Retry times are copied
into rejected candidate evaluation records and are never compared with an implicit current time.

## Rejection and failure codes

The complete Phase 1C1 routing reason catalog is:

```text
disabled
unavailable
misconfigured
cooldown
circuit_open
billing_unavailable
adapter_unavailable
transient_failure
timeout
capacity_exhausted
qualification_unavailable
project_disallowed
risk_disallowed
capability_mismatch
independence_conflict
engine_provider_mismatch
billing_mode_unsupported
activation_not_satisfied
retry_limit_exhausted
candidate_switch_limit_exhausted
total_invocation_limit_exhausted
uncertain_prior_invocation
```

Raw adapter exception text cannot enter this catalog. Operational statuses remain distinct rather
than being collapsed into a generic provider-unavailable result.

## Retry and fallback interpretation

The resolver interprets persisted provider-invocation history only; it does not change the task
retry counter or lifecycle. A known terminal failure can retry the same candidate only when the
failure maps to a configured retryable kind and per-candidate and total limits permit another
invocation. Advancement consumes candidate switches, moves only forward, and requires at least one
preceding rejection/failure reason in `fallback_on`. There is no cycling or movement back to an
earlier candidate.

The Phase 1B fallback-condition enum was extended with the Phase 1C1 static and adapter reason
codes so committed policies can explicitly permit advancement after those rejections. Static
policy rejection is never made acceptable by same-candidate retry.

Any `known_terminal: false` prior invocation returns route exhaustion with
`uncertain_prior_invocation` and `recovery_required: true`. No same-candidate retry or provider
switch is selected.

## Review independence

Standard and critical reviewer candidates are compared with every supplied contributor whose
logical role is included by the configured reviewer policy. A different independence group is an
immutable minimum. Optional provider-, model-, and engine-alias differences are enforced in
addition. The contributor identity is used directly and is not resolved through the current
catalog. Exhausted reviewers return the role's configured `block` or `escalate` action and never
self-approve or skip review.

Whole-set validation also proves that a required-at-startup reviewer has a potentially independent
route relative to required-at-startup contributor routes. It compares configured independence
groups, never alias inequality alone.

## Adapter-capability view

Phase 1C1 uses a separate immutable `AdapterCapabilityView` containing installed engine-adapter
implementation aliases. `ProviderRegistry` remains a registry of configured provider adapter
instances, so treating its provider names as engine adapter capabilities would conflate two
identities and invite registry-order fallback. The registry was therefore left unchanged.

Acceptance tests supply only `deterministic_mock_v1`. No Codex, Claude, OpenCode, direct API, or
other real adapter was added or constructed.

## Cross-catalog validation

`validate_cross_catalog` collects safe errors and returns them in path/code/message order. The
loader continues to raise `ConfigError` for invalid configuration, with the complete sorted error
tuple retained on `error.errors` and the first stable diagnostic exposed through the compatible
`code`, `path`, and `message` attributes.

Validation covers catalog aliases and references, provider billing defaults, candidate engine/model
and billing compatibility, concurrency references, exact project provider references, explicit
candidate order and duplicate detection, active-route capability/risk/timeout satisfiability,
project capability floors, reviewer policy references and structural independence, required role
candidate presence, qualification gates, and disabled future routing.

Enabled candidate definitions outside `candidate_order` remain inert for routing, capability/risk
route satisfiability, planning, and readiness. Their catalog references and declared compatibility
must still be well formed.

## Preflight plan and readiness

`build_preflight_plan` returns sorted adapter aliases, engine aliases, provider/billing/auth routes,
credential environment-reference names, and required-at-startup roles. It includes only enabled
resources reachable from enabled candidates in explicit candidate order. Disabled resources,
inactive candidates, and wholly unused optional providers are excluded. It does not execute
preflight or retrieve a credential.

`validate_operational_readiness` applies captured adapter and operational availability to each
enabled role in ordered fallback semantics. A required-at-startup role without a usable candidate
adds `CFG_READINESS_ROLE_UNAVAILABLE`. A non-required unavailable role remains visible in the role
report without failing unrelated required roles.

## Mock-profile proof

Both profiles were loaded through the real strict Phase 1B loader with project
`truth-slice-demo`, ordinary risk, a complete ready view, and only `deterministic_mock_v1` installed.
The resolver produced:

| Profile | Parent orchestrator | Implementation worker | Standard reviewer |
|---|---|---|---|
| `mock_a` | `mock_model_a` | `mock_model_b` | `mock_model_c` |
| `mock_b` | `mock_model_c` | `mock_model_a` | `mock_model_b` |

In both cases the implementation selection was converted to an immutable contributor identity and
the reviewer resolved to a different independence group. Same-group reviewer candidates were
rejected. Unknown projects and empty allowlists denied every exact provider alias.

This proves resolver profile rebinding only. The supervisor and truth-slice lifecycle were not
migrated.

## Files changed

Created:

- `src/config/resolver.py`
- `tests/config/test_resolver.py`
- `tests/config/test_validation.py`
- `docs/PHASE1C1_RESOLVER_REPORT.md`

Modified:

- `src/config/schema.py`
- `src/config/validation.py`
- `src/config/__init__.py`
- `tests/config/test_schema.py` (closed fallback-condition expectation only)

`src/providers/registry.py` and `tests/providers/test_gateway.py` required no change because the
separate capability view is the narrower abstraction.

## Tests added

The two new test modules add 78 resolver, validation, preflight, readiness, determinism,
independence, retry/fallback, mock-profile, and secret-non-access tests. The full suite passes 206
tests. The original truth-slice module also passes independently.

## Deferred Phase 1C2 work

Configuration canonical/source hashes, resolved hashes, execution snapshots and IDs, snapshot
persistence/verification, state-store helpers, supervisor integration, composition roots,
credential brokering, environment sanitization, and recovery from persisted snapshots remain
deferred. No database migration is needed or added here.

No blocker to beginning a separately authorized Phase 1C2 operation was discovered. Real-provider
independence groups and credential deployment facts remain owner decisions, but they do not block
the mock-only snapshot/hash work.

## Contract clarifications

Two small ambiguities were resolved without changing committed configuration:

1. The request said `project_id` should use alias validation while requiring
   `truth-slice-demo`. Phase 1B already has a distinct project-ID grammar that permits hyphens.
   Routing requests reuse that existing project-ID grammar; engine/provider/model/candidate and
   independence aliases retain the snake-case alias grammar.
2. Candidate-level capabilities can differ, so an exhausted multi-candidate decision has no single
   candidate-specific union. `RouteExhaustedDecision.effective_required_capabilities` records the
   role + exact project/default + request floor. Each selected target records that floor plus its
   selected candidate's additional requirements.

The timeout schema now permits an explicit `null` in typed base data for role/candidate timeout so
the documented candidate -> role -> runtime-default precedence is representable. Existing committed
files retain explicit positive values, and profile null deletion remains forbidden.
