# Phase 1A Configuration Contract

## Status and design boundary

This document defines the configuration contract produced in Phase 1A and corrected for Phase 1B.
Phase 1B implements typed schemas, strict loading, and the five configuration layers. Deterministic
candidate resolution, configuration hashes, and execution snapshots remain Phase 1C work; real
provider adapters, benchmark execution, cost routing, dashboard behavior, and state-machine changes
remain out of scope.

The contract separates five identities:

```text
logical role
  + required capabilities and risk
  -> ordered execution candidate
     -> execution engine
     -> provider and independence group
     -> stable model alias -> provider-native model identifier
```

Supervisor lifecycle code asks for a logical role and capabilities. It must not select a provider,
engine, or model. Tasks never contain provider or model assignments. The selected identities are
execution facts and are captured in an immutable, secret-free snapshot.

## Contract principles

1. All aliases are stable internal identifiers matching `^[a-z][a-z0-9_]{0,63}$`.
2. Provider-native model identifiers occur only in the model catalog and execution audit data.
3. Candidate order is an explicit list. Map iteration order and tie-breaking are never routing
   inputs.
4. Configuration is data only: no expressions, scripts, YAML custom tags, YAML merge keys, or
   code imports.
5. Unknown fields are errors for `config_version: 1`.
6. The merged configuration is validated as one atomic set before it can become live.
7. Missing optional providers are a normal condition; an unavailable required route is explicit.
8. Review independence is a non-disableable safety floor. Configuration may strengthen it, never
   weaken it.
9. Secrets are referenced by name and retrieved only for the selected execution. Secret values
   are never part of loaded, resolved, logged, or snapshotted configuration.
10. Version 1 routing is deterministic ordered selection. Benchmark- and expected-cost-based
    routing are reserved but disabled.

## File layout

Use the repository's existing flat layout:

```text
config/
  control-plane.yaml
  profiles/
    codex_heavy.yaml
    claude_max_active.yaml
    deepseek_economy.yaml
    mock_a.yaml
    mock_b.yaml

src/
  config/
    __init__.py
    schema.py
    loader.py
    validation.py
```

`resolver.py` and `snapshot.py` are Phase 1C additions, not Phase 1B files.

Phase 1B pins `ruamel.yaml==0.19.1` in `requirements.txt`; install it with
`python -m pip install -r requirements.txt`. No packaging-system conversion is required.

The older architecture documents project policy into `orchid/policy/`, but no `orchid/` package or
policy directory exists in the implementation. Creating `config/` and `src/config/` is the least
disruptive convention now. A later package-layout migration must not change file schema or aliases.

## Configuration hierarchy and exact precedence

Resolution applies these layers from lowest to highest precedence:

1. **Safe application defaults** compiled into the `src/config` package.
2. **Committed base** at `config/control-plane.yaml`.
3. **One committed named profile** at `config/profiles/<profile>.yaml`.
4. **Declared environment-variable overrides** read from an explicit environment mapping.
5. **Persisted emergency/runtime override** at `var/state/config/runtime-override.json`.

The resulting order is therefore:

```text
runtime override > environment override > named profile > committed base > safe defaults
```

This order is intentional:

- defaults make missing optional fields safe but never synthesize a billable route;
- the committed base is the reviewable system policy;
- the committed profile changes deployment posture without source changes;
- environment overrides handle host-local facts and bounded operations settings;
- the persisted runtime layer must be highest so an operator can immediately disable a provider,
  reduce concurrency, or shorten a timeout during an incident, and have that choice survive a
  restart.

The high-precedence layers are not unrestricted. Environment and runtime layers have path
allowlists. They may never change `config_version`, provider `independence_group`, native model
identity, engine command/adapter kind, credential reference names, review-independence floors, or
widen a project provider allowlist. Version 1 has no privileged authority-widening runtime
operation; widening requires a committed configuration change and a normal review.

### Safe application defaults

Defaults are exact and deliberately non-routable:

| Field | Default |
|---|---:|
| reload enabled | `false` |
| reload failure behavior | `pause_new_dispatch` |
| global/implementation/review concurrency | `1 / 1 / 1` |
| provider timeout default / maximum | `1800 / 7200` seconds |
| integration Git timeout | `60` seconds |
| context maximum | `65536` bytes |
| output maximum | `1048576` bytes |
| cancellation grace | `2` seconds |
| unknown-project provider allowlist | empty (deny all) |
| review independence floor | different `independence_group` required |
| engines/providers/models/candidates | none |
| future routing features | disabled |

The committed base must supply all logical-role records and any usable candidates. Defaults never
guess credentials, enable a real provider, or silently create a mock route.

### Profile selection

The profile is an explicit loader input. A CLI option may supply it; otherwise the loader may read
the dedicated `ORCHID_CONFIG_PROFILE` variable. This variable selects a committed file and is not
itself a field override. Profile names use the stable-alias syntax, path separators are forbidden,
and exactly one profile is selected. There is no profile inheritance or profile chain in version 1.

A profile document has required keys `config_version` and `profile`. Its remaining keys are a
partial subset of the base top-level schema. `configuration_id`, if supplied, must equal the base;
`environment_overrides` is base-only and forbidden in profiles. The `profile` metadata key is
removed before the final typed control-plane mapping is validated.

### Merge semantics

- mappings merge recursively;
- a scalar in a higher layer replaces the lower scalar;
- a sequence in a higher layer replaces the complete lower sequence;
- `null` does not delete a value and is rejected unless the field schema explicitly permits null;
- YAML anchors, aliases, merge keys, and duplicate keys are rejected;
- profiles may add catalog aliases, but may not reuse an alias with a different identity type;
- `config_version` must be present and equal across base and profile;
- environment and runtime patches operate on typed JSON-pointer paths after base/profile merge.

Replacing candidate-order sequences wholesale is deliberate: fallback order must be visible in one
place and must not result from list concatenation.

## Stable enums

### Logical roles

Version 1 recognizes exactly:

```text
parent_orchestrator
domain_orchestrator
implementation_worker
test_worker
standard_reviewer
critical_reviewer
integration_investigator
release_manager
```

These are internal routing roles. The frozen worker-output role remains
`implement|revise|review`. The truth slice maps `implement` and `revise` to
`implementation_worker`, and ordinary `review` to `standard_reviewer`, outside the frozen worker
contract.

### Capabilities

Version 1 recognizes exactly these snake-case tokens:

```text
orchestration_complex
orchestration_standard
backend_standard
backend_complex
frontend_simple
frontend_complex
mechanical
documentation
test_generation
debugging
migration_sensitive
concurrency_sensitive
security_sensitive
infrastructure_standard
infrastructure_sensitive
```

Capabilities describe demonstrated suitability, not provider features or marketing tiers. The
effective required set is the union of:

1. the role policy's `required_capabilities`;
2. project defaults for that role; and
3. capabilities in the internal routing request produced by an authorized deterministic
   classifier.

No task can request a provider or model by disguising it as a capability. Version 1 does not need
to add capability fields to the frozen task schema.

Version 1 has no implicit capability hierarchy. In particular, `backend_complex` does not imply
`backend_standard`, `frontend_complex` does not imply `frontend_simple`,
`infrastructure_sensitive` does not imply `infrastructure_standard`, and
`orchestration_complex` does not imply `orchestration_standard`. A model that supports both lists
both explicitly. Every active candidate's model must explicitly include the complete union required
by the role, candidate, project policy, and authorized routing request.

### Engine kinds

```text
mock
codex_cli
claude_code
opencode
direct_api
```

`direct_api` is schema-reserved for a later adapter. A candidate using an engine without an
installed adapter is unavailable, not silently redirected.

### Risk values

The current frozen task values remain:

```text
ordinary
high_risk
```

Sensitive capabilities may cause the supervisor to request `critical_reviewer` without adding a
new task risk enum. A future risk-enum expansion requires an additive task-contract decision and is
not hidden in configuration.

### Authentication kinds

```text
none
local_account
environment
```

Authentication is declared per provider billing route. `none` and `local_account` require an empty
credential-reference list. `environment` requires one or more syntactically valid environment
variable names. These are references only: Phase 1B never reads, logs, serializes, hashes, or
snapshots their values and does not implement CLI authentication or credential retrieval.

## Top-level schema

`control-plane.yaml` has these required top-level keys:

```yaml
config_version: 1
configuration_id: orchid_control_plane
runtime: {}
environment_overrides: {}
engines: {}
providers: {}
models: {}
projects: {}
review_independence: {}
roles: {}
future_routing: {}
```

The typed Python representation is an immutable `ControlPlaneConfig`. Every nested mapping is
copied and frozen; callers cannot retain references to mutable YAML structures.

## Runtime and concurrency schema

```yaml
runtime:
  reload:
    enabled: false
    failure_behavior: pause_new_dispatch
  limits:
    provider_timeout_seconds_default: 1800
    provider_timeout_seconds_max: 7200
    integration_git_timeout_seconds: 60
    context_max_bytes: 65536
    max_output_bytes: 1048576
    cancellation_grace_seconds: 2
  concurrency:
    global: 1
    implementation: 1
    review: 1
    per_role: {}
    per_engine: {}
    per_provider: {}
```

Rules:

- all counts are positive integers; zero is represented by disabling the relevant provider,
  engine, model, candidate, or role, not by an ambiguous cap;
- role, engine, and provider cap keys must reference declared aliases;
- admission requires capacity under every applicable cap;
- `implementation` includes `implementation_worker` executions and preserves the existing atomic
  store cap;
- `review` includes both reviewer roles;
- candidate timeout overrides default to the role timeout, which defaults to the runtime default;
- no effective provider timeout may exceed `provider_timeout_seconds_max`;
- deterministic test timeouts remain task authority and are not overwritten by model-routing
  configuration;
- safe defaults use concurrency one and do not enable reload.

## Engine schema

Each `engines.<engine_alias>` is:

```yaml
enabled: true
kind: codex_cli
adapter: codex_cli_v1
command: [codex]
supported_provider_families: [openai]
supported_billing_modes: [subscription, api]
max_concurrency: 2
version_constraint: "qualified-version-range"
environment:
  inherit_allowlist: [PATH, LANG, LC_ALL, TMPDIR]
```

Field semantics:

| Field | Contract |
|---|---|
| `enabled` | Static administrative availability. Runtime override may change `true` to `false`. |
| `kind` | One engine-kind enum. Determines an adapter factory, never supervisor branches. |
| `adapter` | Stable registered adapter implementation alias. It is not a Python import path. |
| `command` | Non-empty argv prefix for CLI engines, empty for `mock`/future in-process API. No shell string or interpolation. |
| `supported_provider_families` | Compatibility declaration validated against candidate model providers. |
| `supported_billing_modes` | Billing modes the engine can actually use. |
| `max_concurrency` | Optional stricter cap; must not exceed global hard policy. |
| `version_constraint` | Expected/qualified engine version metadata; preflight reports the observed version. |
| `environment.inherit_allowlist` | Non-secret ambient names allowed into a child. The process environment is constructed from this list, selected credential values, and execution-local variables. It is never `os.environ` wholesale. |

Engine configuration cannot contain provider secrets. Adapter registration must fail clearly when
an enabled candidate references an unavailable adapter implementation.

## Provider schema

Each `providers.<provider_alias>` is:

```yaml
enabled: true
family: openai
display_name: OpenAI primary account
independence_group: openai_primary_organization
optional: true
billing:
  default_mode: subscription
  modes:
    subscription:
      enabled: true
      auth:
        kind: local_account
        credential_env_refs: []
      capacity_shadow_cost:
        basis: per_active_hour
        amount_usd: 1.25
    api:
      enabled: true
      auth:
        kind: environment
        credential_env_refs: [OPENAI_API_KEY]
      capacity_shadow_cost: null
```

Field semantics:

| Field | Contract |
|---|---|
| `family` | Stable provider family token. Version 1 knows `openai`, `anthropic`, `deepseek`, `local_mock`, and `other`; `other` also requires a non-empty `vendor_namespace`. |
| `independence_group` | Authoritative separation-of-duties identity. It maps to frozen `provider_org` and cannot be supplied or overridden by adapter output. Aliases for the same controlling organization/account boundary use the same group. |
| `optional` | Missing credentials or unavailable preflight does not fail global startup unless a `required_at_startup` role has no alternative. |
| `billing.default_mode` | Used only when a candidate does not specify an explicit mode. |
| `billing.modes` | Declares supported `subscription` and/or `api` routes. A candidate must choose an enabled mode supported by both provider and engine. |
| `auth` | Billing-route authentication policy. Version 1 kinds are `none`, `local_account`, and `environment`. This is placed on the billing route so subscription and API access for one provider can differ. |
| `auth.credential_env_refs` | Names only. `none` and `local_account` require an empty list; `environment` requires one or more names. Loading checks syntax but never reads values. Values are not serialized, hashed, logged, or snapshotted. |
| `capacity_shadow_cost` | Optional economic value of consumed subscription capacity. If present, `amount_usd` must be positive. If absent, the shadow cost is unknown—not zero. Allowed bases are `per_execution`, `per_active_minute`, and `per_active_hour`. |

Provider operational availability is obtained by non-billable preflight and may be narrowed by the
runtime override. It is represented as `ready`, `unavailable`, `misconfigured`, `cooldown`, or
`disabled`, with a stable reason code and optional retry time. Credentials are not read while
loading unrelated providers.

Subscription CLI routes such as Codex CLI and Claude Code may use `local_account`; API-backed
routes such as DeepSeek through OpenCode may use `environment`. Configuration loading does not
retrieve either kind of credential or perform CLI authentication.

## Model schema

Each `models.<model_alias>` is:

```yaml
provider: openai_primary
native_model_id: configured-provider-model-id
enabled: true
capabilities: [orchestration_complex, backend_complex, debugging]
allowed_risks: [ordinary, high_risk]
limits:
  context_tokens: 200000
  max_output_tokens: 32000
economics:
  api_input_usd_per_million_tokens: null
  api_output_usd_per_million_tokens: null
qualification:
  status: unassessed
  benchmark_suite: null
  evidence_ref: null
  measured_at: null
  expires_at: null
```

Rules:

- the mapping key is the stable model alias used by policies and snapshots;
- `native_model_id` is data passed to an adapter and never compared in lifecycle logic;
- the referenced provider must exist;
- capabilities and risk values are closed enums;
- model limits must be positive and cannot exceed engine/provider hard limits when those exist;
- API pricing is optional metadata. Missing pricing means unknown cost, not free;
- qualification metadata is passive in version 1. The ordered resolver does not run benchmarks or
  infer qualification;
- `enabled: false` removes the model from eligibility without invalidating profiles that retain it
  as an optional fallback.

## Project provider-allowlist schema

```yaml
projects:
  defaults:
    provider_allowlist: []
    required_capabilities_by_role: {}
  entries:
    truth-slice-demo:
      provider_allowlist: [mock_a_provider, mock_b_provider, mock_c_provider]
      required_capabilities_by_role:
        implementation_worker: [mechanical]
        standard_reviewer: [debugging]
```

Rules:

1. A project entry wins over `defaults` for the whole provider allowlist.
2. An empty allowlist denies every provider; absent never means unrestricted.
3. Every listed provider alias must exist.
4. Profile changes may replace a committed allowlist. Environment and ordinary runtime overrides
   may only remove entries, never add them.
5. A task, repository-local file, provider response, or model output cannot widen the allowlist.
6. Provider family is insufficient: the allowlist uses the exact provider alias/account boundary.
7. Unknown projects use `defaults`; the recommended safe default is empty.

The truth-slice demo receives an explicit committed entry permitting its mock providers.

## Review-independence schema

```yaml
review_independence:
  immutable_floor:
    require_different_independence_group: true
  standard_reviewer:
    compare_against_roles: [implementation_worker, test_worker]
    require_different_provider_alias: false
    require_different_model_alias: false
    require_different_engine_alias: false
  critical_reviewer:
    compare_against_roles: [implementation_worker, test_worker, integration_investigator]
    require_different_provider_alias: true
    require_different_model_alias: true
    require_different_engine_alias: false
```

The immutable floor is compiled into validation and cannot be set false in any layer. For every
contributing execution, the candidate reviewer must have a different configured independence
group. Optional stricter dimensions are also checked against every contributor. The resolver uses
persisted execution snapshots, not the current meaning of an alias and not reviewer-authored data.

If no independent candidate exists, the configured role `on_exhausted` behavior applies. Review
is never self-approved, skipped, or silently assigned to the first registered provider. The
existing state-store organization guard remains in place as defense in depth.

## Role-policy schema

Each `roles.<logical_role>` is:

```yaml
enabled: true
required_at_startup: false
required_capabilities: [backend_standard]
allowed_risks: [ordinary, high_risk]
timeout_seconds: 1800
selection:
  strategy: ordered
  candidate_order: [ordinary_primary, independent_fallback]
  fallback_on:
    - disabled
    - unavailable
    - misconfigured
    - circuit_open
    - transient_failure
    - timeout
  on_exhausted: provider_wait
retries:
  max_invocations_per_candidate: 1
  max_candidate_switches: 1
  max_total_invocations: 2
  retryable_failure_kinds: [provider_transient]
candidates:
  ordinary_primary: {}
  independent_fallback: {}
```

Rules:

- all eight logical roles must exist; a not-yet-used role may be `enabled: false`;
- `required_at_startup` means at least one candidate must be structurally eligible and pass
  configured preflight at startup; optional escalation roles normally set it false;
- effective required capabilities are a set union, never replacement by a weaker layer;
- a role/candidate may narrow `allowed_risks`; eligibility requires membership in both;
- only `strategy: ordered` is supported in version 1;
- `candidate_order` references each enabled candidate at most once; candidates not in the order are
  inert definitions;
- retry limits are positive/bounded and are separate from the task's revision `max_retries`;
- `on_exhausted` is one of `provider_wait`, `block`, or `escalate`;
- no policy can retry an invocation whose outcome is uncertain after restart. Recovery uses the
  original invocation snapshot and fails closed.

## Candidate schema

Each role-local `candidates.<candidate_alias>` is:

```yaml
enabled: true
engine: opencode
model: deepseek_general
billing_mode: api
activation: normal
allowed_risks: [ordinary]
required_capabilities: []
timeout_seconds: 1800
qualification_required: false
```

Field semantics:

| Field | Contract |
|---|---|
| `engine` | Stable engine alias. |
| `model` | Stable model alias; its provider is resolved through the catalog. Candidate does not repeat provider. |
| `billing_mode` | `subscription` or `api`; if omitted, provider default applies. |
| `activation` | `normal`, `fallback_only`, or `escalation_only`. `normal` is eligible immediately; `fallback_only` is eligible only after an earlier ordered candidate was rejected or had an allowed known failure; `escalation_only` additionally requires recorded escalation authorization in the routing request. |
| `allowed_risks` | Optional candidate restriction intersected with role and model restrictions. |
| `required_capabilities` | Additional capability floor for this route; it cannot subtract role/project/request requirements. |
| `timeout_seconds` | Optional override bounded by runtime maximum. |
| `qualification_required` | Reserved gate. It must be `false` while benchmark enforcement is disabled. |

A candidate never embeds credentials, command strings, a provider-native model name, executable
expressions, or task-state behavior.

## Deterministic resolution

The resolver accepts an immutable internal request:

```yaml
routing_request_version: 1
execution_id: exec-opaque
project_id: truth-slice-demo
logical_role: implementation_worker
lifecycle_role: implement
risk: ordinary
required_capabilities: [backend_standard]
contributor_snapshots: []
prior_failures: []
escalation_authorized: false
```

Resolution is pure given the resolved configuration, the request, and a captured availability
view. It executes this order:

1. Load the named role and union required capabilities.
2. Read the exact project provider allowlist.
3. Traverse `candidate_order` from left to right.
4. Reject a candidate with one or more stable reason codes if role/candidate activation, risk,
   capabilities, project allowlist, independence, engine/provider/model enabled status, engine-
   provider compatibility, billing mode, adapter registration, timeout bounds, or preflight fails.
5. Select the first eligible candidate; there is no score or implicit tie-break.
6. Persist the selection snapshot before any billable invocation.
7. After a known terminal failure, retry the same candidate only when its normalized failure kind
   is listed and its per-candidate/total limit permits it.
8. Move forward, never backward, in candidate order only when the stable fallback reason is listed
   and switch limits permit it. Each new invocation gets a new snapshot.
9. If the chain is exhausted, apply `on_exhausted` with the complete rejection trace.

Static policy mismatches (`project_disallowed`, `risk_disallowed`, `capability_mismatch`,
`independence_conflict`) are never made acceptable by retry. They may cause later candidates to be
considered. Operational reason codes include:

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
```

There is no registry-level fallback. The resolver is the only component that advances a chain.

### Subscription-capacity behavior

A subscription/session limit is not assumed to be free or faulty. Preflight/result classification
records `capacity_exhausted` and an optional retry time. A role falls through to another billing
route only if `capacity_exhausted` is in `fallback_on`; otherwise it parks. The snapshot records the
configured subscription shadow-cost metadata so future policy can compare waiting with API spend.
Version 1 does not perform that comparison automatically.

## Environment override and interpolation rules

There is no general `${VAR}` interpolation in YAML. In particular, a model ID, engine command,
provider identity, or arbitrary string cannot be rewritten by ambient environment state.

The committed base declares every readable override:

```yaml
environment_overrides:
  ORCHID_GLOBAL_MAX_CONCURRENCY:
    path: /runtime/concurrency/global
    type: integer
  ORCHID_IMPLEMENTATION_MAX_CONCURRENCY:
    path: /runtime/concurrency/implementation
    type: integer
  ORCHID_DEEPSEEK_ENABLED:
    path: /providers/deepseek_primary/enabled
    type: boolean
```

Rules:

1. Only `ORCHID_CONFIG_PROFILE` and names declared in `environment_overrides` are read.
2. The loader receives an explicit environment mapping for deterministic tests; it never scans or
   snapshots the whole process environment.
3. Supported override types are `string`, `integer`, `number`, `boolean`, and a JSON array of
   strings. Booleans accept only case-insensitive `true` or `false`; numbers reject NaN/infinity.
4. The target must be on the compiled environment-override path allowlist and must already exist
   in the merged base/profile schema.
5. Unknown declared target paths, invalid values, or attempted secret/identity/authority paths are
   fatal validation errors.
6. An environment override may disable but cannot enable an engine/provider/model/candidate that a
   lower layer disabled, and may narrow but cannot widen an allowlist or risk/capability boundary.
7. The snapshot records the variable name, target path, parsed value, and value hash where
   appropriate. It never records an environment secret value.
8. `credential_env_refs` are references, not interpolation. Their values are not read during
   config loading and are fetched only if that provider/billing candidate is selected.

## Persisted runtime override

The version 1 persistence contract is an atomic JSON document, not a committed YAML file:

```json
{
  "override_version": 1,
  "revision": 17,
  "created_at": "2026-08-31T12:00:00Z",
  "expires_at": "2026-08-31T18:00:00Z",
  "actor": "operator-id",
  "reason": "disable provider during incident",
  "patch": {
    "providers": {
      "deepseek_primary": {"enabled": false}
    },
    "runtime": {
      "concurrency": {"global": 1}
    }
  }
}
```

The control-plane writer writes `var/state/config/runtime-override.json` by temporary file, fsync,
and rename, and retains immutable revisions under
`var/state/config/runtime-override-history/<revision>.json`. Revision must increase, actor/reason
are mandatory, and an expired override is ignored with an audit event. The patch follows the same
mapping/scalar/list semantics, but only compiled runtime paths are permitted.

Initially permitted operations are disabling engines/providers/models/candidates, lowering
concurrency, shortening timeouts, narrowing project provider allowlists, and disabling reload/new
dispatch where supported. Version 1 runtime overrides are narrowing-only: they cannot enable a
lower-layer-disabled item, widen risk or allowlist authority, add capabilities, change independence
groups, native model IDs, engine commands, authentication kinds, credential references,
configuration version, or review floors. No privileged widening operation is implemented in this
phase.

This file-based contract avoids a Phase 1 database migration. A future runtime-override table may
replace the file if an API/dashboard needs transactional queries; snapshot hashes preserve history.

## Validation behavior

### Structural validation (fail-fast)

Startup rejects the complete set for:

- unreadable/missing base or selected profile;
- invalid YAML, duplicate keys, tags, aliases, merge keys, or unsupported version;
- unknown fields or enum values;
- invalid aliases, duplicate aliases, or cross-reference failures;
- non-positive/contradictory limits;
- a candidate whose engine/model/provider/billing combination is impossible;
- candidate-order errors;
- a model lacking the capabilities required by every route that names it;
- a role whose `required_at_startup` route has no structurally eligible candidate;
- a project allowlist referencing an unknown provider;
- any attempt to weaken the immutable review floor;
- invalid environment or runtime patches; or
- an enabled future-routing feature unsupported by version 1.

Validation returns stable path-qualified errors, for example:

```text
CFG_ROLE_NO_CANDIDATE roles.standard_reviewer: no candidate is independent of configured implementation routes
CFG_ENGINE_PROVIDER_MISMATCH roles.implementation_worker.candidates.deepseek_cli: engine claude_code does not support provider family deepseek
CFG_SECRET_VALUE_FORBIDDEN providers.openai_primary.billing.modes.api.auth: use credential_env_refs; secret values are forbidden
```

All errors are collected in deterministic path/code order before startup refusal where safe to do
so. Secret values are redacted even from parse/validation exceptions.

### Operational preflight

After structural validation, enabled engines/providers used by active candidates receive
non-billable preflight. Missing optional credentials produce `misconfigured` for that candidate,
not global failure, unless a required-at-startup role then has no route. Disabled and wholly unused
optional providers are not preflighted and their secret references are not read.

### Reload

Current code has no reload. When implemented, reload observes the same five layers and validates a
complete new set. Swap is atomic at a dispatch boundary. Invalid runtime reload keeps the last
known-good set, blocks new dispatch as `pause_new_dispatch`, and emits an error; boot with no known-
good set fails. In-flight executions and uncertain-invocation recovery retain their snapshots.

## Disabled and missing-provider behavior

| Condition | Behavior |
|---|---|
| Provider/model/engine/candidate `enabled: false` | Candidate is rejected as `disabled`; no adapter construction, credential read, or billable call. |
| Optional provider credential missing | Candidate is `misconfigured`; later candidate may be selected if policy permits. Unrelated roles continue normally. |
| Optional provider temporarily unavailable | Candidate is `unavailable` or `cooldown`; explicit fallback/park policy applies. |
| Required-at-startup role has no usable route | Startup fails with the candidate rejection trace. |
| Non-required role has no usable route | Supervisor starts; only that role resolves to configured `provider_wait`, `block`, or `escalate`. |
| Unknown provider alias | Structural error. Never fall back by registry order. |
| Adapter identity disagrees with configured identity | Misconfiguration/policy violation; reject result. Configured independence group remains authoritative. |
| All review candidates conflict with contributors | Block/escalate; never self-review. |

## Resolved configuration representation

Phase 1B returns immutable loaded-layer metadata without hashes: defaults version, base path,
optional profile name/path, applied declared environment-variable names, optional runtime-override
path/revision, and whether that override was applied. It never records ambient variables or
credential values. The canonical hash and richer resolved representation below are Phase 1C work.

`ResolvedControlPlaneConfig` is an immutable, JSON-compatible object containing:

```yaml
config_version: 1
configuration_id: orchid_control_plane
selected_profile: codex_heavy
resolved_config_hash: sha256-of-canonical-secret-free-config
reload_generation: 4
sources:
  defaults_version: config-defaults-v1
  base: {path: config/control-plane.yaml, sha256: "..."}
  profile: {path: config/profiles/codex_heavy.yaml, sha256: "..."}
  environment_overrides: []
  runtime_override: {revision: 17, sha256: "...", expires_at: "..."}
runtime: {}
engines: {}
providers: {}
models: {}
projects: {}
review_independence: {}
roles: {}
future_routing: {}
```

The hash uses canonical UTF-8 JSON with sorted mapping keys, preserved sequence order, normalized
finite numbers, and no timestamps or secret values. Two processes given the same five layer inputs
must produce byte-identical canonical configuration and the same hash.

## Execution snapshot representation

Before invocation, the resolver creates and persists:

```yaml
snapshot_version: 1
snapshot_id: cfgsnap-v1-<sha256>
resolved_config_hash: "..."
selected_profile: mock_a
runtime_override_revision: 0
execution_id: exec-TS-0001-1
invocation_id: invoke-exec-TS-0001-1
project_id: truth-slice-demo
logical_role: implementation_worker
lifecycle_role: implement
risk: ordinary
required_capabilities: [mechanical]
selection:
  candidate_alias: mock_impl_b
  candidate_index: 0
  engine_alias: mock_local
  engine_kind: mock
  adapter_alias: deterministic_mock_v1
  provider_alias: mock_b_provider
  provider_family: local_mock
  independence_group: mock_org_b
  model_alias: mock_model_b
  native_model_id: mock-b
  billing_mode: subscription
  timeout_seconds: 30
  credential_env_refs: []
  subscription_capacity_shadow_cost: null
candidate_evaluation:
  - candidate_alias: mock_impl_b
    outcome: selected
    reason_codes: []
review_constraints:
  contributor_snapshot_ids: []
  compared_independence_groups: []
availability:
  engine: {status: ready, reason_code: null}
  provider: {status: ready, reason_code: null}
  model: {status: ready, reason_code: null}
retry_context:
  candidate_invocation_number: 1
  candidate_switch_number: 0
  prior_failure_kinds: []
source_hashes:
  base: "..."
  profile: "..."
  runtime_override: null
created_at: "2026-08-31T12:34:56Z"
```

The snapshot hash is computed over the snapshot without `snapshot_id`, then stored as:

1. an immutable `configuration_snapshot` supervisor artifact before provider invocation; and
2. the full snapshot under `executions.metadata_json.configuration_snapshot` when the execution
   result is recorded, plus the artifact id/hash.

The invocation artifact also cites the snapshot id/hash. Recovery of that invocation reads and
verifies the persisted snapshot; it never resolves the current profile again. Historical legacy
executions without a snapshot are labeled `legacy-unresolved` and are not guessed or rewritten.

Snapshots contain credential reference names at most, never values. Provider CLI observed version,
actual usage, and final outcome remain execution-result facts rather than mutating the pre-dispatch
snapshot.

## Future routing contract

The base contains explicit disabled reservations:

```yaml
future_routing:
  benchmark_qualification:
    enabled: false
    minimum_samples: null
    maximum_evidence_age_seconds: null
  expected_cost_per_accepted_task:
    enabled: false
    minimum_samples: null
    maximum_evidence_age_seconds: null
```

Version 1 validation rejects either `enabled: true`. The catalogs already carry model qualification,
API price, subscription shadow-cost, usage, and stable candidate identity so a later version can
implement these strategies without changing task or lifecycle schemas. No benchmark is executed
and no expected-cost score affects Phase 1 ordering.

## Illustrative base configuration

The following is compact but complete enough to show the contract. Native IDs are intentionally
opaque illustrative values; role policies use stable aliases only.

```yaml
config_version: 1
configuration_id: orchid_control_plane

runtime:
  reload: {enabled: false, failure_behavior: pause_new_dispatch}
  limits:
    provider_timeout_seconds_default: 1800
    provider_timeout_seconds_max: 7200
    integration_git_timeout_seconds: 60
    context_max_bytes: 65536
    max_output_bytes: 1048576
    cancellation_grace_seconds: 2
  concurrency:
    global: 4
    implementation: 3
    review: 2
    per_role: {}
    per_engine: {mock_local: 4, codex_cli: 2, claude_code: 2, opencode: 3, direct_api: 2}
    per_provider: {openai_primary: 2, anthropic_primary: 2, deepseek_primary: 3}

environment_overrides:
  ORCHID_GLOBAL_MAX_CONCURRENCY:
    path: /runtime/concurrency/global
    type: integer
  ORCHID_IMPLEMENTATION_MAX_CONCURRENCY:
    path: /runtime/concurrency/implementation
    type: integer
  ORCHID_DEEPSEEK_ENABLED:
    path: /providers/deepseek_primary/enabled
    type: boolean

engines:
  mock_local:
    enabled: true
    kind: mock
    adapter: deterministic_mock_v1
    command: []
    supported_provider_families: [local_mock]
    supported_billing_modes: [subscription]
    max_concurrency: 4
    version_constraint: mock-v1
    environment: {inherit_allowlist: [PATH, LANG, TMPDIR]}
  codex_cli:
    enabled: false
    kind: codex_cli
    adapter: codex_cli_v1
    command: [codex]
    supported_provider_families: [openai]
    supported_billing_modes: [subscription, api]
    max_concurrency: 2
    version_constraint: qualified-codex-cli
    environment: {inherit_allowlist: [PATH, LANG, TMPDIR]}
  claude_code:
    enabled: false
    kind: claude_code
    adapter: claude_code_v1
    command: [claude]
    supported_provider_families: [anthropic]
    supported_billing_modes: [subscription, api]
    max_concurrency: 2
    version_constraint: qualified-claude-code
    environment: {inherit_allowlist: [PATH, LANG, TMPDIR]}
  opencode:
    enabled: false
    kind: opencode
    adapter: opencode_v1
    command: [opencode]
    supported_provider_families: [deepseek, openai, anthropic]
    supported_billing_modes: [api]
    max_concurrency: 3
    version_constraint: qualified-opencode
    environment: {inherit_allowlist: [PATH, LANG, TMPDIR]}
  direct_api:
    enabled: false
    kind: direct_api
    adapter: direct_api_future_v1
    command: []
    supported_provider_families: [openai, anthropic, deepseek]
    supported_billing_modes: [api]
    max_concurrency: 2
    version_constraint: future
    environment: {inherit_allowlist: [LANG, TMPDIR]}

providers:
  mock_a_provider:
    enabled: true
    family: local_mock
    display_name: Mock A
    independence_group: mock_org_a
    optional: false
    billing: {default_mode: subscription, modes: {subscription: {enabled: true, auth: {kind: none, credential_env_refs: []}, capacity_shadow_cost: null}}}
  mock_b_provider:
    enabled: true
    family: local_mock
    display_name: Mock B
    independence_group: mock_org_b
    optional: false
    billing: {default_mode: subscription, modes: {subscription: {enabled: true, auth: {kind: none, credential_env_refs: []}, capacity_shadow_cost: null}}}
  mock_c_provider:
    enabled: true
    family: local_mock
    display_name: Mock C
    independence_group: mock_org_c
    optional: false
    billing: {default_mode: subscription, modes: {subscription: {enabled: true, auth: {kind: none, credential_env_refs: []}, capacity_shadow_cost: null}}}
  openai_primary:
    enabled: false
    family: openai
    display_name: OpenAI primary
    independence_group: openai_primary_org
    optional: true
    billing:
      default_mode: subscription
      modes:
        subscription:
          enabled: true
          auth: {kind: local_account, credential_env_refs: []}
          capacity_shadow_cost: {basis: per_active_hour, amount_usd: 1.25}
        api:
          enabled: true
          auth: {kind: environment, credential_env_refs: [OPENAI_API_KEY]}
          capacity_shadow_cost: null
  anthropic_primary:
    enabled: false
    family: anthropic
    display_name: Anthropic primary
    independence_group: anthropic_primary_org
    optional: true
    billing:
      default_mode: subscription
      modes:
        subscription:
          enabled: true
          auth: {kind: local_account, credential_env_refs: []}
          capacity_shadow_cost: {basis: per_active_hour, amount_usd: 1.50}
        api:
          enabled: true
          auth: {kind: environment, credential_env_refs: [ANTHROPIC_API_KEY]}
          capacity_shadow_cost: null
  deepseek_primary:
    enabled: false
    family: deepseek
    display_name: DeepSeek primary
    independence_group: deepseek_primary_org
    optional: true
    billing:
      default_mode: api
      modes:
        api:
          enabled: true
          auth: {kind: environment, credential_env_refs: [DEEPSEEK_API_KEY]}
          capacity_shadow_cost: null

models:
  mock_model_a: {provider: mock_a_provider, native_model_id: mock-a, enabled: true, capabilities: [orchestration_complex, orchestration_standard, backend_standard, backend_complex, frontend_simple, frontend_complex, mechanical, documentation, test_generation, debugging, migration_sensitive, concurrency_sensitive, security_sensitive, infrastructure_standard, infrastructure_sensitive], allowed_risks: [ordinary, high_risk], limits: {context_tokens: 100000, max_output_tokens: 32000}, economics: {api_input_usd_per_million_tokens: null, api_output_usd_per_million_tokens: null}, qualification: {status: unassessed, benchmark_suite: null, evidence_ref: null, measured_at: null, expires_at: null}}
  mock_model_b: {provider: mock_b_provider, native_model_id: mock-b, enabled: true, capabilities: [orchestration_complex, orchestration_standard, backend_standard, backend_complex, frontend_simple, frontend_complex, mechanical, documentation, test_generation, debugging, migration_sensitive, concurrency_sensitive, security_sensitive, infrastructure_standard, infrastructure_sensitive], allowed_risks: [ordinary, high_risk], limits: {context_tokens: 100000, max_output_tokens: 32000}, economics: {api_input_usd_per_million_tokens: null, api_output_usd_per_million_tokens: null}, qualification: {status: unassessed, benchmark_suite: null, evidence_ref: null, measured_at: null, expires_at: null}}
  mock_model_c: {provider: mock_c_provider, native_model_id: mock-c, enabled: true, capabilities: [orchestration_complex, orchestration_standard, backend_standard, backend_complex, frontend_simple, frontend_complex, mechanical, documentation, test_generation, debugging, migration_sensitive, concurrency_sensitive, security_sensitive, infrastructure_standard, infrastructure_sensitive], allowed_risks: [ordinary, high_risk], limits: {context_tokens: 100000, max_output_tokens: 32000}, economics: {api_input_usd_per_million_tokens: null, api_output_usd_per_million_tokens: null}, qualification: {status: unassessed, benchmark_suite: null, evidence_ref: null, measured_at: null, expires_at: null}}
  openai_orchestrator: {provider: openai_primary, native_model_id: configured-openai-orchestrator, enabled: false, capabilities: [orchestration_complex, orchestration_standard, backend_standard, backend_complex, frontend_simple, frontend_complex, mechanical, documentation, test_generation, debugging, migration_sensitive, concurrency_sensitive, security_sensitive, infrastructure_standard, infrastructure_sensitive], allowed_risks: [ordinary, high_risk], limits: {context_tokens: 200000, max_output_tokens: 32000}, economics: {api_input_usd_per_million_tokens: null, api_output_usd_per_million_tokens: null}, qualification: {status: unassessed, benchmark_suite: null, evidence_ref: null, measured_at: null, expires_at: null}}
  openai_general: {provider: openai_primary, native_model_id: configured-openai-general, enabled: false, capabilities: [orchestration_complex, orchestration_standard, backend_standard, backend_complex, frontend_simple, frontend_complex, mechanical, documentation, test_generation, debugging, migration_sensitive, concurrency_sensitive, security_sensitive, infrastructure_standard, infrastructure_sensitive], allowed_risks: [ordinary, high_risk], limits: {context_tokens: 200000, max_output_tokens: 32000}, economics: {api_input_usd_per_million_tokens: null, api_output_usd_per_million_tokens: null}, qualification: {status: unassessed, benchmark_suite: null, evidence_ref: null, measured_at: null, expires_at: null}}
  anthropic_premium: {provider: anthropic_primary, native_model_id: configured-anthropic-premium, enabled: false, capabilities: [orchestration_complex, orchestration_standard, backend_standard, backend_complex, frontend_simple, frontend_complex, mechanical, documentation, test_generation, debugging, migration_sensitive, concurrency_sensitive, security_sensitive, infrastructure_standard, infrastructure_sensitive], allowed_risks: [ordinary, high_risk], limits: {context_tokens: 200000, max_output_tokens: 32000}, economics: {api_input_usd_per_million_tokens: null, api_output_usd_per_million_tokens: null}, qualification: {status: unassessed, benchmark_suite: null, evidence_ref: null, measured_at: null, expires_at: null}}
  deepseek_general: {provider: deepseek_primary, native_model_id: configured-deepseek-general, enabled: false, capabilities: [orchestration_complex, orchestration_standard, backend_standard, backend_complex, frontend_simple, frontend_complex, mechanical, documentation, test_generation, debugging, migration_sensitive, concurrency_sensitive, security_sensitive, infrastructure_standard, infrastructure_sensitive], allowed_risks: [ordinary, high_risk], limits: {context_tokens: 128000, max_output_tokens: 32000}, economics: {api_input_usd_per_million_tokens: null, api_output_usd_per_million_tokens: null}, qualification: {status: unassessed, benchmark_suite: null, evidence_ref: null, measured_at: null, expires_at: null}}

projects:
  defaults: {provider_allowlist: [], required_capabilities_by_role: {}}
  entries:
    truth-slice-demo:
      provider_allowlist: [mock_a_provider, mock_b_provider, mock_c_provider]
      required_capabilities_by_role: {implementation_worker: [mechanical], standard_reviewer: [debugging]}

review_independence:
  immutable_floor: {require_different_independence_group: true}
  standard_reviewer: {compare_against_roles: [implementation_worker, test_worker], require_different_provider_alias: false, require_different_model_alias: false, require_different_engine_alias: false}
  critical_reviewer: {compare_against_roles: [implementation_worker, test_worker, integration_investigator], require_different_provider_alias: true, require_different_model_alias: true, require_different_engine_alias: false}

roles:
  parent_orchestrator:
    enabled: true
    required_at_startup: false
    required_capabilities: [orchestration_complex]
    allowed_risks: [ordinary, high_risk]
    timeout_seconds: 1800
    selection: {strategy: ordered, candidate_order: [mock_parent_a], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: block}
    retries: {max_invocations_per_candidate: 1, max_candidate_switches: 1, max_total_invocations: 2, retryable_failure_kinds: [provider_transient]}
    candidates: {mock_parent_a: {enabled: true, engine: mock_local, model: mock_model_a, billing_mode: subscription, activation: normal, allowed_risks: [ordinary, high_risk], required_capabilities: [], timeout_seconds: 30, qualification_required: false}}
  domain_orchestrator:
    enabled: true
    required_at_startup: false
    required_capabilities: [orchestration_standard]
    allowed_risks: [ordinary, high_risk]
    timeout_seconds: 1800
    selection: {strategy: ordered, candidate_order: [mock_domain_a], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: block}
    retries: {max_invocations_per_candidate: 1, max_candidate_switches: 1, max_total_invocations: 2, retryable_failure_kinds: [provider_transient]}
    candidates: {mock_domain_a: {enabled: true, engine: mock_local, model: mock_model_a, billing_mode: subscription, activation: normal, allowed_risks: [ordinary, high_risk], required_capabilities: [], timeout_seconds: 30, qualification_required: false}}
  implementation_worker:
    enabled: true
    required_at_startup: true
    required_capabilities: [mechanical]
    allowed_risks: [ordinary]
    timeout_seconds: 1800
    selection: {strategy: ordered, candidate_order: [mock_impl_b], fallback_on: [disabled, unavailable, misconfigured, transient_failure, timeout], on_exhausted: provider_wait}
    retries: {max_invocations_per_candidate: 1, max_candidate_switches: 1, max_total_invocations: 2, retryable_failure_kinds: [provider_transient]}
    candidates: {mock_impl_b: {enabled: true, engine: mock_local, model: mock_model_b, billing_mode: subscription, activation: normal, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 30, qualification_required: false}}
  test_worker:
    enabled: true
    required_at_startup: false
    required_capabilities: [test_generation]
    allowed_risks: [ordinary, high_risk]
    timeout_seconds: 1800
    selection: {strategy: ordered, candidate_order: [mock_test_b], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: block}
    retries: {max_invocations_per_candidate: 1, max_candidate_switches: 1, max_total_invocations: 2, retryable_failure_kinds: [provider_transient]}
    candidates: {mock_test_b: {enabled: true, engine: mock_local, model: mock_model_b, billing_mode: subscription, activation: normal, allowed_risks: [ordinary, high_risk], required_capabilities: [], timeout_seconds: 30, qualification_required: false}}
  standard_reviewer:
    enabled: true
    required_at_startup: true
    required_capabilities: [debugging]
    allowed_risks: [ordinary]
    timeout_seconds: 1200
    selection: {strategy: ordered, candidate_order: [mock_review_c], fallback_on: [disabled, unavailable, misconfigured, transient_failure, timeout], on_exhausted: block}
    retries: {max_invocations_per_candidate: 1, max_candidate_switches: 1, max_total_invocations: 2, retryable_failure_kinds: [provider_transient]}
    candidates: {mock_review_c: {enabled: true, engine: mock_local, model: mock_model_c, billing_mode: subscription, activation: normal, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 30, qualification_required: false}}
  critical_reviewer:
    enabled: true
    required_at_startup: false
    required_capabilities: [security_sensitive, concurrency_sensitive]
    allowed_risks: [high_risk]
    timeout_seconds: 1800
    selection: {strategy: ordered, candidate_order: [mock_critical_c], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: escalate}
    retries: {max_invocations_per_candidate: 1, max_candidate_switches: 1, max_total_invocations: 2, retryable_failure_kinds: [provider_transient]}
    candidates: {mock_critical_c: {enabled: true, engine: mock_local, model: mock_model_c, billing_mode: subscription, activation: normal, allowed_risks: [high_risk], required_capabilities: [], timeout_seconds: 30, qualification_required: false}}
  integration_investigator:
    enabled: true
    required_at_startup: false
    required_capabilities: [debugging]
    allowed_risks: [ordinary, high_risk]
    timeout_seconds: 1800
    selection: {strategy: ordered, candidate_order: [mock_investigator_a], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: block}
    retries: {max_invocations_per_candidate: 1, max_candidate_switches: 1, max_total_invocations: 2, retryable_failure_kinds: [provider_transient]}
    candidates: {mock_investigator_a: {enabled: true, engine: mock_local, model: mock_model_a, billing_mode: subscription, activation: normal, allowed_risks: [ordinary, high_risk], required_capabilities: [], timeout_seconds: 30, qualification_required: false}}
  release_manager:
    enabled: true
    required_at_startup: false
    required_capabilities: [orchestration_standard]
    allowed_risks: [ordinary, high_risk]
    timeout_seconds: 1200
    selection: {strategy: ordered, candidate_order: [mock_release_a], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: block}
    retries: {max_invocations_per_candidate: 1, max_candidate_switches: 1, max_total_invocations: 2, retryable_failure_kinds: [provider_transient]}
    candidates: {mock_release_a: {enabled: true, engine: mock_local, model: mock_model_a, billing_mode: subscription, activation: normal, allowed_risks: [ordinary, high_risk], required_capabilities: [], timeout_seconds: 30, qualification_required: false}}

future_routing:
  benchmark_qualification: {enabled: false, minimum_samples: null, maximum_evidence_age_seconds: null}
  expected_cost_per_accepted_task: {enabled: false, minimum_samples: null, maximum_evidence_age_seconds: null}
```

## Illustrative `codex_heavy` profile

Unspecified fields inherit from base. Candidate order is replaced in full.

```yaml
config_version: 1
profile: codex_heavy
roles:
  parent_orchestrator:
    selection: {candidate_order: [codex_parent], fallback_on: [disabled, unavailable, misconfigured, capacity_exhausted], on_exhausted: block}
    candidates:
      codex_parent: {enabled: true, engine: codex_cli, model: openai_orchestrator, billing_mode: subscription, activation: normal, allowed_risks: [ordinary, high_risk], required_capabilities: [], timeout_seconds: 1800, qualification_required: false}
  implementation_worker:
    required_capabilities: [backend_standard]
    selection: {candidate_order: [codex_impl, deepseek_impl], fallback_on: [disabled, unavailable, misconfigured, transient_failure, timeout, capacity_exhausted], on_exhausted: provider_wait}
    candidates:
      codex_impl: {enabled: true, engine: codex_cli, model: openai_general, billing_mode: subscription, activation: normal, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 1800, qualification_required: false}
      deepseek_impl: {enabled: true, engine: opencode, model: deepseek_general, billing_mode: api, activation: fallback_only, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 1800, qualification_required: false}
  standard_reviewer:
    selection: {candidate_order: [anthropic_review, openai_review], fallback_on: [disabled, unavailable, misconfigured, transient_failure, timeout], on_exhausted: block}
    candidates:
      anthropic_review: {enabled: true, engine: claude_code, model: anthropic_premium, billing_mode: subscription, activation: normal, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 1200, qualification_required: false}
      openai_review: {enabled: true, engine: codex_cli, model: openai_general, billing_mode: subscription, activation: fallback_only, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 1200, qualification_required: false}
```

If OpenAI authored the candidate and Anthropic is unavailable, `openai_review` is rejected by the
independence floor and the role blocks. If DeepSeek authored it, the OpenAI fallback is eligible.

## Illustrative `claude_max_active` profile

```yaml
config_version: 1
profile: claude_max_active
roles:
  parent_orchestrator:
    selection: {candidate_order: [claude_parent], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: block}
    candidates:
      claude_parent: {enabled: true, engine: claude_code, model: anthropic_premium, billing_mode: subscription, activation: normal, allowed_risks: [ordinary, high_risk], required_capabilities: [], timeout_seconds: 2400, qualification_required: false}
  implementation_worker:
    required_capabilities: [backend_standard]
    selection: {candidate_order: [deepseek_qualified_impl, claude_difficult_impl], fallback_on: [disabled, unavailable, misconfigured, transient_failure, timeout], on_exhausted: provider_wait}
    candidates:
      deepseek_qualified_impl: {enabled: true, engine: opencode, model: deepseek_general, billing_mode: api, activation: normal, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 1800, qualification_required: false}
      claude_difficult_impl: {enabled: true, engine: claude_code, model: anthropic_premium, billing_mode: subscription, activation: escalation_only, allowed_risks: [ordinary, high_risk], required_capabilities: [backend_complex], timeout_seconds: 2400, qualification_required: false}
  standard_reviewer:
    selection: {candidate_order: [codex_independent_review], fallback_on: [disabled, unavailable, misconfigured, transient_failure, timeout], on_exhausted: block}
    candidates:
      codex_independent_review: {enabled: true, engine: codex_cli, model: openai_general, billing_mode: subscription, activation: normal, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 1200, qualification_required: false}
  critical_reviewer:
    selection: {candidate_order: [codex_critical_review], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: escalate}
    candidates:
      codex_critical_review: {enabled: true, engine: codex_cli, model: openai_general, billing_mode: subscription, activation: normal, allowed_risks: [high_risk], required_capabilities: [security_sensitive], timeout_seconds: 1800, qualification_required: false}
```

“Benchmark-qualified” remains declared evidence, not an active benchmark engine in Phase 1. Until
that feature exists, the profile owner is responsible for the model catalog's qualification data;
the version 1 resolver remains ordered.

## Illustrative `deepseek_economy` profile

```yaml
config_version: 1
profile: deepseek_economy
roles:
  parent_orchestrator:
    selection: {candidate_order: [codex_parent], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: block}
    candidates:
      codex_parent: {enabled: true, engine: codex_cli, model: openai_orchestrator, billing_mode: subscription, activation: normal, allowed_risks: [ordinary, high_risk], required_capabilities: [], timeout_seconds: 1800, qualification_required: false}
  implementation_worker:
    required_capabilities: [backend_standard]
    selection: {candidate_order: [deepseek_economy_impl, anthropic_api_escalation], fallback_on: [disabled, unavailable, misconfigured, transient_failure, timeout], on_exhausted: provider_wait}
    candidates:
      deepseek_economy_impl: {enabled: true, engine: opencode, model: deepseek_general, billing_mode: api, activation: normal, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 1800, qualification_required: false}
      anthropic_api_escalation: {enabled: true, engine: direct_api, model: anthropic_premium, billing_mode: api, activation: escalation_only, allowed_risks: [ordinary, high_risk], required_capabilities: [backend_complex], timeout_seconds: 2400, qualification_required: false}
  standard_reviewer:
    selection: {candidate_order: [codex_independent_review], fallback_on: [disabled, unavailable, misconfigured], on_exhausted: block}
    candidates:
      codex_independent_review: {enabled: true, engine: codex_cli, model: openai_general, billing_mode: subscription, activation: normal, allowed_risks: [ordinary], required_capabilities: [], timeout_seconds: 1200, qualification_required: false}
```

The direct API engine is disabled in the illustrative base because no adapter is part of this
phase. Consequently the Anthropic route is visibly unavailable until that later adapter is
installed and enabled; it cannot silently execute through Claude Code or OpenCode.

## Mandatory mock-only acceptance proof

Two committed test profiles use the same catalogs and differ only in role candidate order:

```text
mock_a profile                       mock_b profile
parent_orchestrator -> mock_model_a  parent_orchestrator -> mock_model_c
implementation_worker -> model_b    implementation_worker -> model_a
standard_reviewer -> mock_model_c    standard_reviewer -> mock_model_b
```

The acceptance test must:

1. Create two independent copies of the existing disposable truth-slice fixture.
2. Run the unchanged ticket and unchanged supervisor/lifecycle code once with `mock_a`, once with
   `mock_b`; only the profile input differs.
3. Assert both state sequences are exactly
   `READY -> RUNNING -> SELF_TEST -> REVIEW -> INTEGRATION -> DONE`.
4. Assert both final diffs, required test evidence, review verdict, and integration properties are
   equivalent.
5. Assert the resolver maps the parent role as shown even though the current human-authored-ticket
   truth slice does not execute a parent orchestrator.
6. Assert Profile A execution snapshots select model B for implementation and model C for review;
   Profile B selects model A and model B respectively.
7. Assert each execution row contains the full redacted snapshot and matching snapshot artifact
   hash, profile, logical role, engine/provider/model aliases, independence group, candidate trace,
   and resolved-config hash.
8. Assert no snapshot, invocation, worker report, log, or process metadata contains any configured
   secret value.
9. Assert a restart after the implementation snapshot was written uses that exact snapshot even if
   the process default profile is changed before recovery, and does not redispatch an uncertain
   invocation.
10. Assert same-independence-group mock review is rejected under both profiles.

No supervisor or task-lifecycle source file may be edited between the profile runs. The test suite
must select profiles as data, not monkeypatch provider names. Passing this proof demonstrates role
rebinding; it does not qualify any real provider.
