# Phase 1 Configuration Migration Plan

## Goal and cut line

Introduce typed, layered configuration and then prove profile switching with mock providers while
preserving the existing deterministic truth slice. Phase 1B ends after typed schemas, strict YAML,
profile/environment/runtime layering, and structural validation. Deterministic resolution,
configuration hashes, execution snapshots, and supervisor integration begin in Phase 1C. Do not
add real provider adapters, cost routing, benchmark execution, dashboard behavior, database
migrations, or task-state changes.

Steps 1-4 form one reviewable Phase 1B commit. Later Phase 1C steps should remain separately
reviewable. New behavior remains unused by the supervisor until the later integration step, so the
configuration foundation can be reverted without affecting the current truth slice.

## Frozen boundaries for the whole migration

The migration must not change the meaning or required fields of:

- task contract v1;
- worker input/output v1 and serialized `implement|revise|review` roles;
- evidence references;
- normalized execution-result v1;
- review findings or supervisor-derived verdicts;
- supervisor action kinds/idempotency;
- the truth-slice task state graph;
- atomic `StateStore.claim_task` behavior;
- worktree isolation and exact-SHA verification/integration;
- review organization independence as a mandatory minimum;
- `PAUSE`, `RESUME`, or `STOP_ALL`.

All extensions are internal or optional execution metadata. Unknown historical metadata remains
readable.

## Step 1 — Typed schemas

### Change

Create immutable dataclasses/enums for the contract in `src/config/schema.py` and public exports in
`src/config/__init__.py`. Include all eight logical roles, the fixed capability enum, engine kinds,
providers/billing/authentication, models, projects, role policies, candidates, runtime limits,
future-routing reservations, persisted runtime override input, and loaded-layer metadata. Resolved
configuration, routing-request/decision, hash, and snapshot types are Phase 1C work.

Version 1 has no implicit capability hierarchy: paired simple/complex, standard/complex, and
standard/sensitive capabilities must each be listed explicitly when both are required.

Do not parse files or touch the supervisor. Safe defaults cover bounded numeric behavior and
immutable review safety only; they do not synthesize a billable provider candidate.

### Files/modules affected

```text
src/config/__init__.py                 new
src/config/schema.py                   new
tests/config/__init__.py               new
tests/config/test_schema.py            new
```

### Tests required

- every enum accepts only specified values;
- all dataclasses are deeply immutable;
- aliases reject uppercase, paths, whitespace, and empty values;
- positive bounds and cross-field local invariants;
- review independence cannot be false;
- future features reject `enabled: true` under config version 1;
- serialized dataclasses contain no Python/provider SDK types.

### Rollback

Revert the additive files. No existing import should depend on them yet.

### Database migration

None.

### Frozen MCP contract change

None. These are new internal configuration contracts.

## Step 2 — Base loader

### Change

Implement strict YAML loading of `config/control-plane.yaml` into detached primitive mappings, then
typed schemas. Reject duplicate keys, custom tags, aliases/anchors, merge keys, unknown fields,
non-finite numbers, and unsupported versions. File reads must be explicit UTF-8 and errors must have
stable codes and paths.

Add a committed base configuration whose active required routes are mock-only. Real provider
catalog entries may be declared optional and disabled but must not cause credential reads or
adapter calls. The only executable project entry is `truth-slice-demo`; unknown projects inherit
the empty default provider allowlist.

`src/providers/config.py` remains untouched or becomes a thin deprecated shim only after the new
loader is stable; the new loader must not be hidden inside the provider package.

### Files/modules affected

```text
config/control-plane.yaml              new
src/config/loader.py                    new
src/config/validation.py                new (basic structural validation)
tests/config/test_loader.py             new
tests/fixtures/config/*                 new, if fixtures are useful
requirements.txt                        new; pin ruamel.yaml==0.19.1
```

Install the pinned duplicate-key-safe parser with
`python -m pip install -r requirements.txt`. Do not introduce a packaging-system conversion.

### Tests required

- load the committed base successfully;
- missing/unreadable file and unsupported version errors;
- duplicate keys, tags, aliases, merge keys, unknown fields, and non-finite number rejection;
- secret-looking value in a credential field rejected in favor of `credential_env_refs`;
- deterministic error order and secret redaction;
- canonical round-trip to a primitive, secret-free structure.

### Rollback

Revert loader/base/dependency commits. Supervisor still uses its legacy mock construction.

### Database migration

None.

### Frozen MCP contract change

None.

## Step 3 — Environment override parser and secret references

### Change

Implement the declared environment-override map and typed value parser. This step builds the parser
and validation in isolation; final application order remains profile first, environment second.
There is no general YAML interpolation. Authentication is declared on each provider billing route:
`none` and `local_account` require no references, while `environment` requires one or more names.
No credential value is read, extracted, logged, serialized, hashed, or snapshotted in Phase 1B.

### Files/modules affected

```text
src/config/loader.py
src/config/validation.py
src/config/schema.py
tests/config/test_loader.py
tests/config/test_secrets.py             new
```

### Tests required

- only `ORCHID_CONFIG_PROFILE` and declared override names are inspected;
- explicit environment mapping makes tests deterministic;
- exact boolean/integer/number/string/list parsing rules;
- unknown variables are ignored because they are never read;
- forbidden target paths fail;
- environment cannot change identity, native model, engine command, credential references,
  review floors, or widen a project allowlist;
- unrelated fake credentials never appear in loaded config, logs, errors, diagnostics, or
  serialized typed output;
- authentication-kind/reference invariants are enforced without reading credential values.

### Rollback

Revert the parser. Base loading remains functional with no environment layer.

### Database migration

None.

### Frozen MCP contract change

None.

## Step 4 — Named profile merge and runtime override input

### Change

Implement one-profile selection, deterministic recursive-map/scalar/list replacement, and final
environment application. Add the three requested real-provider illustrative profiles and two mock
acceptance profiles. They are configuration only; no real adapter is registered.

Implement reading/validation of an optional persisted runtime override document and immutable
revision history contract. Do not add an operator API yet. Tests may create the file directly.

Final resolution order at this step is defaults, base, profile, environment, runtime.

### Files/modules affected

```text
config/profiles/codex_heavy.yaml        new
config/profiles/claude_max_active.yaml  new
config/profiles/deepseek_economy.yaml   new
config/profiles/mock_a.yaml             new
config/profiles/mock_b.yaml             new
src/config/loader.py
src/config/validation.py
tests/config/test_loader.py
tests/config/test_profiles.py            new
tests/config/test_runtime_override.py    new
```

### Tests required

- exact five-layer precedence;
- only one profile, safe name validation, no inheritance;
- recursive mapping merge, scalar replace, complete sequence replace, null-delete rejection;
- profile cannot change config version or environment override declarations;
- runtime revision/actor/reason/expiry/path restrictions;
- expired runtime override ignored with a deterministic diagnostic;
- ordinary runtime override narrows authority only;
- all committed profiles parse and structurally validate without constructing real adapters;
- canonical output is identical across repeated loads.

### Rollback

Revert profile/runtime files and loader changes. Base-only typed loading remains. Because no
supervisor uses the loader yet, truth-slice behavior is unchanged.

### Database migration

None. Runtime override uses `var/state/config/` files. No production file is committed.

### Frozen MCP contract change

None.

## Phase boundary

Phase 1B completes after Step 4 and its focused tests pass. Steps 5-10 below are Phase 1C and later
operations; they must not be pulled into the Phase 1B implementation commit.

## Step 5 — Deterministic resolver

### Change

Implement the pure ordered resolver in `src/config/resolver.py`. Its inputs are a resolved config,
an internal `ExecutionRoutingRequest`, and a captured availability view. Its output is either a
selected execution target plus a complete candidate trace, or a typed exhausted-route decision.

The resolver performs logical role, capability, risk, project allowlist, engine/provider/model,
billing, activation, availability, timeout, retry/fallback, and review-independence checks. It never
calls adapters, reads environment values, changes task state, or writes files/DB rows.

### Files/modules affected

```text
src/config/resolver.py                  new
src/config/schema.py
src/config/validation.py
tests/config/test_resolver.py           new
```

### Tests required

- first eligible candidate wins in explicit order;
- map declaration order has no effect;
- capabilities are unioned and cannot be weakened;
- exact project provider allowlist behavior, including empty/unknown project;
- risk intersection across role/candidate/model;
- engine/provider/billing compatibility;
- normal, fallback-only, and escalation-only activation;
- disabled/missing/misconfigured/cooldown behavior;
- no candidate cycling and all retry/switch/total limits;
- exhausted behavior for `provider_wait`, `block`, and `escalate`;
- reviewer independence against every persisted contributor identity;
- same organization with different aliases/models/engines still fails the immutable floor;
- same inputs produce byte-equivalent result/trace;
- no registry-order or provider-name fallback.

### Rollback

Revert the resolver. Loading and validation remain useful but no dispatch behavior changes.

### Database migration

None.

### Frozen MCP contract change

None. `ExecutionRoutingRequest` and the resolved target are internal additive types.

## Step 6 — Complete cross-catalog validation and preflight planning

### Change

Complete `src/config/validation.py` with whole-set referential checks and deterministic diagnostics.
Build a preflight plan listing only enabled adapters/providers used by active candidates. Do not
perform a billable call and do not read credentials for disabled/unused providers.

Adapter availability is supplied through a small registry capability view. The config validator
must not import real provider SDKs.

### Files/modules affected

```text
src/config/validation.py
src/config/schema.py
src/providers/registry.py              additive capability/adapter presence query
tests/config/test_validation.py         new
tests/providers/test_gateway.py         additive identity/preflight coverage
```

### Tests required

- all cross-reference and cap errors from the contract;
- active candidate referencing absent adapter is unavailable with a stable code;
- optional unused provider is neither instantiated nor preflighted;
- required-at-startup role with no ready candidate fails startup;
- non-required role with no route does not fail unrelated roles;
- configured `independence_group` is authoritative and an adapter disagreement fails;
- multiple errors are returned in deterministic code/path order;
- config/profile files remain free of secret values.

### Rollback

Revert registry query and cross-validation changes. Registry `register/get/names` behavior remains
backward compatible throughout.

### Database migration

None.

### Frozen MCP contract change

None. `ProviderGateway` remains the invocation boundary.

## Step 7 — Resolved config and execution snapshot

### Change

Implement canonical secret-free serialization, source hashing, `resolved_config_hash`, immutable
execution snapshot creation, and snapshot verification in `src/config/snapshot.py`.

Add an idempotent state-store helper only if needed to persist a `configuration_snapshot` artifact
before invocation. Use `supervisor_artifacts` and later copy the full snapshot plus artifact hash
into `executions.metadata_json`. Do not add columns or tables.

Legacy execution readers label missing snapshots `legacy-unresolved`. They must not infer old aliases
from current configuration.

### Files/modules affected

```text
src/config/snapshot.py                  new
src/config/schema.py
src/state/store.py                      optional additive helper only
tests/config/test_snapshot.py           new
tests/state/test_store.py               additive snapshot artifact/metadata cases
```

### Tests required

- canonical hash stable across mapping insertion order/process runs;
- candidate order changes alter the resolved hash;
- source hashes and override revision captured;
- complete selected target, rejection trace, constraints, availability, and retry context captured;
- timestamp excluded from resolved-config hash and appropriately included in snapshot hash;
- snapshot id self-verifies and tampering is detected;
- no credential value in snapshot, metadata, error, or canonical bytes;
- idempotent duplicate persistence accepts identical bytes and rejects changed bytes;
- legacy rows remain readable and are not backfilled;
- snapshot can be persisted before a provider call.

### Rollback

Revert the additive module/helper. Existing `metadata_json` and artifacts written during testing are
forward-compatible unknown data; no cleanup or migration rollback is required.

### Database migration

None. Existing `executions.metadata_json` and `supervisor_artifacts` are sufficient.

### Frozen MCP contract change

None. Snapshot is an internal audit artifact and optional execution metadata.

## Step 8 — Adapter for current hard-coded behavior

### Change

Create a compatibility composition root that builds the current two deterministic mock adapters
from resolved engine/provider/model aliases. It maps configured `independence_group` to the existing
frozen `provider_org` and adapts the selected target into the current in-process
`ProviderRequest`/gateway call.

Temporarily retain the existing supervisor constructor shape for tests/callers, but have the demo
factory supply the compatibility resolved config. Do not add Claude, Codex, OpenCode, DeepSeek, or
direct API adapters.

Deprecate `src/providers/config.py` as a forwarding shim only after its two existing tests have an
equivalent new home.

### Files/modules affected

```text
src/providers/config.py                 compatibility shim
src/providers/registry.py               config-driven mock registration
src/providers/gateway.py                authoritative configured identity input/check
src/providers/mock.py                   configured alias/model identity
src/config/resolver.py
tests/providers/test_config.py
tests/providers/test_gateway.py
tests/config/test_validation.py
```

### Tests required

- current default mock worker/reviewer identities and model behavior are reproduced;
- gateway result identity cannot override configured identity;
- unknown selected adapter fails clearly and never falls back;
- configured model alias maps to native ID only at adapter boundary;
- worker input/output and task payload contain no provider-native identity;
- missing optional real providers do not affect mock operation;
- current gateway failure normalization remains unchanged.

### Rollback

Keep the old constructor path until Step 10 passes. Revert the composition-root/shim commit to
restore literal mock registration. No persisted schema changed.

### Database migration

None.

### Frozen MCP contract change

None. This is an adapter into the current boundary. The pre-existing documented-versus-implemented
adapter-protocol discrepancy is not expanded or silently declared resolved.

## Step 9 — Truth-slice migration

### Change

Wire `TruthSliceSupervisor` to request logical roles and consume a resolved execution target:

- `implement`/`revise` -> `implementation_worker`;
- ordinary `review` -> `standard_reviewer`;
- later high-risk/sensitive review -> `critical_reviewer` without enabling high-risk autonomous
  flow now.

Persist the execution snapshot artifact before invoking the gateway, include its id/hash in the
invocation artifact, and attach the full snapshot to execution metadata. Recovery must load the
persisted snapshot. Keep all state transitions, action kinds, worktree behavior, verification,
review gating, integration, and controls unchanged.

Construct provider child environments from the engine allowlist plus only the selected credential
references. The mock profiles use no secrets. Deterministic tests and Git operations retain the
environment they need; provider-worker scoping must not accidentally strip test tool paths.

### Files/modules affected

```text
src/supervisor/supervisor.py
src/supervisor/demo.py
src/providers/registry.py
src/providers/gateway.py
src/execution/process/runner.py           explicit clean/allowlisted child environment
src/state/store.py                        additive snapshot metadata/artifact helper if used
tests/supervisor/test_truth_slice.py
tests/execution/test_process_runner.py
tests/providers/test_gateway.py
```

`src/supervisor/integration.py` may receive resolved integration timeout values in this step, but
its decision logic must not change.

### Tests required

- all existing 41 tests continue to pass before new profile assertions;
- existing successful, failed-test, rejected-review, timeout, restart, `STOP_ALL`, concurrent
  supervisor, unsafe-id, integration cancellation, and pause/resume cases retain their outcomes;
- lifecycle/report role and new logical role are both correct;
- snapshot exists before gateway invoke (adapter test checks visibility);
- restart with a different active profile reuses the original uncertain invocation snapshot;
- reviewer resolution receives actual persisted contributor identities;
- process child receives selected fake credential only, not unrelated fake credentials;
- no config/profile change can skip deterministic verification or review.

### Rollback

Revert the supervisor integration commit and use the retained legacy constructor/composition root.
Artifacts containing snapshots are harmless unknown records. Because task/schema state is unchanged,
in-progress mock fixtures can still be inspected; do not redispatch uncertain invocations during
rollback.

### Database migration

None.

### Frozen MCP contract change

None. This is the key acceptance condition: supervisor lifecycle consumes an internal resolved
target without changing its external/frozen contracts.

## Step 10 — Profile-switching proof and cutover

### Change

Add the mandatory mock-only proof using `mock_a` and `mock_b`. Run two independent disposable
fixtures with the exact same ticket, mock plans, lifecycle source, and supervisor binary. Only the
selected profile differs.

After the proof passes, remove direct provider-name selection from normal supervisor construction.
A compatibility wrapper may remain for tests for one release, marked deprecated. Do not delete the
deterministic mock.

### Files/modules affected

```text
config/profiles/mock_a.yaml
config/profiles/mock_b.yaml
tests/supervisor/test_truth_slice.py      or new test_profile_switching.py
tests/config/test_profiles.py
src/supervisor/demo.py                    profile CLI/input only
src/supervisor/supervisor.py              remove normal hard-coded route
docs/TRUTH_SLICE_REPORT.md                 later evidence update, only after proof
```

### Tests required

Profile A:

```text
parent_orchestrator -> mock_model_a
implementation_worker -> mock_model_b
standard_reviewer -> mock_model_c
```

Profile B:

```text
parent_orchestrator -> mock_model_c
implementation_worker -> mock_model_a
standard_reviewer -> mock_model_b
```

Assertions:

- both reach `DONE` through the identical six-state truth-slice sequence;
- final diff/test/review/integration evidence is equivalent;
- parent resolution differs as specified even though current truth slice has no parent run;
- implementation and review execution rows contain complete profile-specific snapshots;
- snapshot artifact hashes equal metadata references;
- implementer and reviewer independence groups differ;
- configuration/profile switching requires no supervisor/lifecycle edit between runs;
- mock provider call counts prove exactly one implementation and one review call per run;
- restart/profile-change and secret-absence proofs from the contract pass;
- full suite and `git diff --check` pass.

### Rollback

If either profile fails, keep the legacy constructor as the default and revert only the Step 9/10
cutover. Typed configuration remains dormant and independently tested. Do not partially fall back
inside the resolver or rewrite task/execution history.

### Database migration

None.

### Frozen MCP contract change

None.

## Acceptance gates for the migration as a whole

The migration is complete only when:

1. every committed base/profile file passes the real strict loader;
2. identical inputs yield identical resolved hashes and candidate decisions;
3. a task/profile cannot name a provider or native model;
4. unavailable optional providers do not prevent unrelated work;
5. disabled providers receive no credential access or invocation;
6. organizationally dependent review cannot reach integration;
7. every new invocation has a persisted pre-call snapshot and execution metadata copy;
8. crash recovery uses the persisted snapshot, not current configuration;
9. the two-profile mock truth slice passes without lifecycle edits; and
10. the complete existing regression suite remains green.

## Database and data migration summary

No database migration is required for Steps 1-10. Specifically:

- do not modify `migrations/0001_persistent_state.sql` or `0002_truth_slice.sql`;
- store snapshots in existing artifact and execution metadata fields;
- leave historical executions untouched and label them at read time;
- use atomic state files for the initial persisted runtime override.

Consider a future additive migration only if indexed config history, provider cooldown state, or a
dashboard/API for override management becomes an actual requirement. That decision is outside this
phase.

## Recommended next implementation operation

Implement Steps 1-4 as the Phase 1B configuration-foundation operation with no supervisor
integration:

```text
add requirements.txt with ruamel.yaml==0.19.1
add src/config/{schema,loader,validation}.py
add config/control-plane.yaml and the five profile files
add focused tests for schemas, strict parsing, layers, structural validation, and secret non-access
leave TruthSliceSupervisor and migrations untouched
```

The operation ends when the new configuration package and committed profiles validate and all old
tests still pass. Phase 1C should begin with the deterministic resolver and snapshot contract as a
separate operation so it is easy to review and roll back.

## Owner decisions still required

These do not block the contract documents, but some block real implementation/deployment:

1. **Real provider independence groups.** The owner must identify which subscription/API accounts
   share a controlling organization. Different aliases or billing modes are not automatically
   independent.
2. **Credential reference names and billing modes.** Exact host variable names and whether each CLI
   consumes subscription or API capacity are deployment facts and cannot be inferred safely.
3. **Subscription shadow-cost policy.** The owner must choose basis and positive values, or explicitly
   leave them unknown. The router must never substitute zero.
4. **Project capability classification.** Real projects need committed capability defaults and the
   deterministic triggers for migration, concurrency, security, and infrastructure sensitivity.
   Model output must not self-classify into a weaker route.
5. **Capacity fallback posture per profile.** The samples illustrate both park and fallback. The owner
   must decide when exhausted subscription capacity justifies API spend for each deployed profile.

Version 1 emergency/runtime authority is settled as narrowing-only. Any future widening mechanism
requires a new contract/version and is not a Phase 1B or Phase 1C shortcut.

Benchmark suite ownership, qualification expiry, and expected-cost sample thresholds are
intentionally deferred until those features are implemented; they do not block the mock-only
configuration foundation.
