# Phase 1C2 Canonical Configuration and Execution Snapshot Report

## Scope

Phase 1C2 adds deterministic configuration hashes, raw source hashes, immutable pre-invocation
execution snapshots, snapshot verification, existing-table persistence, and legacy classification.
It does not connect the resolver to `TruthSliceSupervisor`, instantiate a provider, retrieve a
credential, change a task lifecycle, or add a database migration.

## Public APIs

The following APIs are exported from `config`:

```python
canonical_json_bytes(value) -> bytes
sha256_hex(data) -> str

build_resolved_control_plane_config(
    loaded,
    *,
    reload_generation,
    repository_root=None,
) -> ResolvedControlPlaneConfig
resolved_config_to_primitive(resolved) -> dict

build_execution_snapshot(
    resolved,
    routing_request,
    selected_target,
    availability,
    *,
    invocation_id,
    created_at,
    retry_context=None,
    contributors=None,
) -> ExecutionConfigurationSnapshot
snapshot_to_primitive(snapshot) -> dict
snapshot_from_primitive(value) -> ExecutionConfigurationSnapshot
verify_execution_snapshot(snapshot) -> ExecutionConfigurationSnapshot
contributor_identity_from_snapshot(snapshot) -> ContributorIdentity

persist_execution_snapshot(store, *, task_id, snapshot) -> dict
load_persisted_execution_snapshot(store, snapshot_id) -> ExecutionConfigurationSnapshot
attach_execution_snapshot_to_metadata(
    store,
    *,
    execution_record_id,
    snapshot,
    artifact,
) -> dict
read_execution_snapshot_metadata(metadata) -> ExecutionSnapshotReadResult
```

`StateStore.attach_execution_configuration_snapshot(...)` is an additive persistence primitive.
Every pre-existing store method and call shape is unchanged.

## Canonical encoding rules

Canonical encoding is UTF-8 JSON with:

- mapping keys required to be strings (enum keys use their string value) and sorted by Unicode
  code-point order;
- sequence order preserved exactly;
- dataclasses and enums converted by fields and enum values, never by `repr`;
- deterministic JSON string escaping with non-ASCII text encoded directly as UTF-8;
- lowercase JSON literals for booleans and null;
- no insignificant whitespace;
- deterministic set/frozenset ordering for immutable typed-schema collections; and
- rejection of unsupported values, duplicate canonical keys, NaN, and positive or negative
  infinity.

The implementation does not use pickle, marshal, Python object representations, or mapping
insertion order. Independent-interpreter tests compare both bytes and SHA-256 output.

### Numeric normalization

Canonical numbers have one fixed-point spelling. Integers are encoded in base ten. Finite Python
floats first use their shortest stable decimal value and are converted to `Decimal`; explicit
`Decimal` inputs use their exact value. The decimal is normalized, exponent notation is expanded,
trailing fractional zeroes and an empty decimal point are removed, and all positive or negative
zero values become `0`.

Consequently `1`, `1.0`, and `Decimal("1.000")` all encode as `1`; `1e-7` encodes as
`0.0000001`; and `-0.0` encodes as `0`. Non-finite float and decimal values are rejected before
serialization.

## Resolved configuration hash

`ResolvedControlPlaneConfig` is frozen and records:

- configuration version and configuration ID;
- selected profile;
- explicitly supplied reload generation;
- final immutable `ControlPlaneConfig`;
- resolved configuration hash;
- normalized logical source metadata;
- safely parsed declared environment override facts and deterministic value hashes;
- applied runtime override revision and redacted metadata; and
- defaults version.

`resolved_config_hash` is exactly SHA-256 of the canonical primitive form of the final typed
`ControlPlaneConfig`. It includes ordered candidate lists and all final typed policy/catalog
content. It excludes source formatting, raw source hashes, source paths, reload generation,
timestamps, ambient environment, credential values, availability, provider results, usage, and
runtime model observations.

Reload generation remains operational metadata: changing it alone does not change the resolved
hash. Different YAML bytes that produce the same typed configuration have the same resolved hash.
An effective profile or candidate-order change changes it.

No source path is part of resolved-hash input. Paths exposed in resolved source metadata are
normalized to repository-relative POSIX paths where possible and otherwise to a non-absolute
logical suffix.

## Source hashes and override metadata

The strict loader captures SHA-256 while reading each source, avoiding a second-read race:

- `base`: committed base YAML raw bytes;
- `profile`: selected profile YAML raw bytes; and
- `runtime_override`: applied runtime override JSON raw bytes.

Source hashes are distinct audit facts and are never substituted for `resolved_config_hash`.
Comment or whitespace changes can therefore change a source hash without changing the resolved
hash.

Only declared environment override names are inspected. For an applied override the loader records
its declared name, target JSON pointer, typed safe value, and later a canonical safe-value hash.
Credential environment-reference names remain configuration references. Their values, unrelated
environment names, ambient variables, and local authentication tokens are never read or captured.

Runtime metadata records revision, actor, creation/expiry timestamps, and a reason hash rather than
the free-form reason. An ignored or expired override is not included as an applied source.

## Execution snapshot fields

Every `ExecutionConfigurationSnapshot` contains:

- snapshot version and self-verifying ID;
- resolved hash, selected profile, and applied runtime override revision;
- execution, invocation, project, logical-role, lifecycle-role, and risk facts;
- effective required capabilities;
- complete selected candidate, engine, adapter, provider, independence, model, billing, timeout,
  credential-reference-name, shadow-cost, and effective-capability facts;
- the complete resolver candidate evaluation trace;
- contributor snapshot IDs, compared independence groups/aliases, and all configured stricter
  review dimensions;
- selected engine/provider/model/adapter availability records;
- invocation counts, switch/total counts, selected-candidate invocation number, prior failures,
  and escalation authorization;
- base/profile/runtime source hashes; and
- the caller-supplied creation timestamp.

The native model ID appears in the snapshot only under `selection.native_model_id`. Credential
reference names may appear under the selected route; credential values cannot.

The builder is pure. It accepts the timestamp, invocation ID, availability, retry facts, and
contributors explicitly and calls no clock, resolver, adapter, provider, file loader, environment,
or database. Explicit retry/contributor arguments must equal the authoritative routing request and
cannot replace it.

## Snapshot identity and verification

The ID algorithm is:

```text
content = canonical JSON of every snapshot field except snapshot_id
snapshot_id = "cfgsnap-v1-" + sha256(content)
```

`created_at` is included because the snapshot represents one concrete invocation-preparation
event. The strict reader rejects missing/unknown fields, invalid types, malformed source hashes,
and unsupported versions. Verification recomputes the ID without reading current configuration or
resolving aliases.

Stable error codes include:

```text
SNAPSHOT_MISSING_FIELD
SNAPSHOT_UNKNOWN_FIELD
SNAPSHOT_INVALID_FIELD
SNAPSHOT_UNSUPPORTED_VERSION
SNAPSHOT_INPUT_MISMATCH
SNAPSHOT_ID_MISMATCH
SNAPSHOT_SOURCE_UNREADABLE
SNAPSHOT_ARTIFACT_NOT_FOUND
SNAPSHOT_ARTIFACT_MISMATCH
```

Tests cover modifications to the selected target, trace, independence group, source hash, retry
context, timestamp, and snapshot ID. Malformed input is never silently repaired.

## Contributor identity conversion

`contributor_identity_from_snapshot` first verifies the persisted snapshot, then copies exactly:

```text
snapshot_id
logical_role
selection.engine_alias
selection.provider_alias
selection.independence_group
selection.model_alias
```

It does not consult current catalogs, reinterpret renamed aliases, or accept a reviewer-authored
replacement.

## Persistence design

Snapshots use the existing `supervisor_artifacts` table. The artifact ID is the snapshot ID, the
artifact stage is `pre_provider_invocation`, and the payload stores the complete reconstructable
snapshot plus snapshot hash, full-artifact canonical hash, execution ID, and invocation ID.
Identical persistence is idempotent. Reusing an identity with changed content is rejected. Retrieval
verifies the artifact row, canonical artifact hash, references, and snapshot self-identity.

After an execution result row exists, the additive state-store helper merges the full snapshot and
artifact reference into `executions.metadata_json`. It preserves every unrelated metadata key,
accepts an identical repeat, and rejects conflicting snapshot metadata. It does not create an
execution, transition a task, invoke a provider, or mutate an execution result.

## Legacy behavior

Metadata without `configuration_snapshot` is classified as `legacy-unresolved`. The reader returns
no manufactured snapshot and marks automatic redispatch as disallowed. It does not infer a historic
engine, provider, model alias, or independence group from current configuration and does not write
or backfill the row. Malformed new snapshot metadata is an error rather than being misclassified as
legacy.

## Files changed

Created:

- `src/config/snapshot.py`
- `tests/config/test_snapshot.py`
- `docs/PHASE1C2_SNAPSHOT_REPORT.md`

Modified:

- `src/config/schema.py`
- `src/config/loader.py`
- `src/config/__init__.py`
- `src/state/store.py`
- `tests/config/test_loader.py`
- `tests/state/test_store.py`

No provider, supervisor, task contract, worker contract, state model, process runner, or migration
file changed.

## Tests added

Coverage includes canonical mapping/sequence behavior, UTF-8 escaping, number normalization,
negative zero, non-finite rejection, independent interpreter stability, source formatting versus
resolved hashes, candidate/profile/reload behavior, runtime/environment metadata, absolute-path and
secret exclusion, complete snapshots, review constraints, contributor conversion, all required
tamper cases, strict field/version handling, legacy classification, pre-call persistence,
idempotency/conflict rejection, verified retrieval, and metadata preservation.

## Security and deferred work

Phase 1C2 performs no credential lookup or provider invocation. Secret sentinels are asserted absent
from canonical bytes, resolved representations, snapshots, artifacts, execution metadata, and
errors. No database migration was added or modified.

Supervisor integration, provider composition, uncertain-invocation recovery wiring, credential
brokering, environment sanitization, and hot reload remain deferred. `TruthSliceSupervisor` is
untouched.
