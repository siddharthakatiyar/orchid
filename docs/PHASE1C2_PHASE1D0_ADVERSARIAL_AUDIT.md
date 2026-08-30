# Phase 1C2 / Phase 1D0 Narrow Adversarial Audit

## Scope and method

This audit was performed only after the Phase 1C2 and Phase 1D0 commits passed their full and
truth-slice gates with a clean tree. It reviewed:

- canonical serialization ambiguity and hash stability;
- secret leakage;
- snapshot tampering and strict reconstruction;
- snapshot persistence TOCTOU and duplicate conflicts;
- legacy execution classification;
- configured identity spoofing and registry-order fallback;
- review independence;
- inactive provider construction and credential lookup; and
- provider/model leakage into task and `WorkerInput` contracts.

It did not begin supervisor migration, introduce a provider, change task lifecycle, or alter a
database migration.

## Finding summary

| Severity | Open | Fixed | Total |
|---|---:|---:|---:|
| P0 | 0 | 0 | 0 |
| P1 | 0 | 2 | 2 |
| P2 | 2 deferred design risks | 1 | 3 |

## P0 findings

None.

Canonical bytes remained deterministic across independent interpreters; resolved hashes remained
isolated to final typed configuration; artifact conflicts failed closed; review independence and
configured identity could not be bypassed in the audited APIs; and no real/disabled provider or
credential value was reached.

## P1 findings and fixes

### P1-01 — Rehashed malformed nested snapshot facts

Status: fixed.

The snapshot ID detected an ordinary mutation made under the old ID, but strict reconstruction did
not validate every nested closed enum and required subfield. A writer able to create a different ID
for malformed content could produce, for example, an incomplete shadow-cost record or prior-failure
record that passed the top-level parser. That did not let the writer retain the original trusted
snapshot ID or artifact reference, but it weakened the requirement that malformed snapshots never
be silently accepted.

Hardening applied:

- verify dataclass inputs by round-tripping through the same strict primitive parser;
- validate selected engine/provider/billing enums and all safe aliases;
- validate credential reference-name syntax and uniqueness;
- require exact, closed, sorted capability sets and equality between top-level and selected facts;
- require exact positive shadow-cost records;
- require a contiguous trace ending in exactly one captured selected candidate;
- validate closed candidate reason codes, ordering, and retry times;
- validate all contributor dimension lengths, aliases, snapshot-ID prefixes, and the immutable
  reviewer independence floor;
- bind availability aliases to the selected route and enforce availability record invariants;
- validate exact prior-failure records and selected invocation-count consistency; and
- validate top-level logical role, lifecycle role, risk, and selected profile values.

Adversarial tests recompute a syntactically correct new snapshot ID after nested corruption and
prove that malformed shadow cost, prior failure, logical role, reason code, and availability alias
facts are still rejected with stable codes.

### P1-02 — Snapshot attachment transaction rechecked only artifact hash

Status: fixed.

The high-level attachment helper verified the complete stored artifact before calling the state
store. The state-store write transaction then re-read the artifact row but compared only its
recorded SHA column. An out-of-band database writer could theoretically replace `payload_json`
while retaining the SHA column between those operations, creating a narrow verification/attachment
TOCTOU window.

The state-store transaction now rechecks, in the same write transaction as metadata attachment:

- artifact kind and pre-invocation stage;
- artifact ID and canonical artifact hash reference;
- snapshot hash;
- execution and invocation IDs; and
- the complete snapshot primitive in artifact payload.

A direct-database tamper fixture proves attachment is refused even when the attacker leaves the
artifact SHA column unchanged.

## P2 findings

### P2-01 — Malformed factory identity produced a native attribute exception

Status: fixed.

A custom factory returning an adapter whose `identity()` returned the wrong Python type could let
an `AttributeError` escape construction rather than receive a stable composition error. No provider
could be invoked through that failure and no credential was exposed, so this was P2.

Composition now requires the frozen `AdapterIdentity` type and normalizes malformed identity access
to `COMPOSITION_FACTORY_ERROR` using only the exception type. A test proves the adapter is never
invoked and no native attribute exception escapes.

### P2-02 — Snapshot IDs are integrity checks, not external signatures

Status: deferred by design.

`cfgsnap-v1-<sha256>` proves content identity against a trusted ID/artifact reference. It is not a
MAC or digital signature. A principal with unrestricted direct database write access could replace
the snapshot, artifact ID, hashes, and every reference consistently. Ordinary mutation, stale
reference, artifact-payload replacement, and duplicate-ID conflict are detected; full database
compromise is outside this phase.

Future deployment hardening may put the database behind stricter OS/service authority or add an
external append-only/signing boundary. No credential broker, signing service, or migration was
introduced during this audit.

### P2-03 — Provider-child environment sanitization remains deferred

Status: deferred outside the audited composition path.

The Phase 1D0 deterministic mock is in-process and the factory receives no environment, so the new
composition root cannot leak ambient provider credentials. The pre-existing process runner still
inherits ambient environment for legacy supervisor-owned provider execution. It is unchanged by
explicit restriction and remains a later supervisor/provider-environment migration item.

## Audited boundaries with no finding

### Canonical serialization and hash stability

- Mapping order is sorted; sequence order remains authoritative.
- Strings are deterministic UTF-8 JSON, and numbers have one documented fixed-point form.
- NaN/infinity are rejected and negative zero becomes zero.
- Resolved hashes exclude paths, source hashes, generation, timestamps, availability, and secrets.
- Loader-time raw-byte hashes avoid a second-read source-hash race.
- Candidate/profile changes affect resolved hashes while comment-only changes affect source hashes
  only.

### Secret leakage and credential lookup

- Loader access is limited to profile selection and declared safe override names.
- Credential environment-reference names are never dereferenced by snapshot or composition code.
- Disabled/unused real routes are not constructed or preflighted.
- Errors use safe codes, paths, aliases, and exception type names; no native exception text is
  propagated by the composition root.
- Secret sentinels and values remain absent from canonical bytes, snapshots, artifacts, execution
  metadata, requests, results, composition diagnostics, and exceptions.

### Persistence conflicts and legacy behavior

- Identical snapshot persistence is idempotent.
- Different bytes cannot reuse one verified snapshot identity.
- Retrieval verifies complete canonical bytes and every stored reference.
- Missing historical snapshots remain `legacy-unresolved`, are not backfilled, and cannot be
  automatically redispatched.

### Configured identity and routing order

- Factory identity, active-route identity, selected target, gateway audit, and native model are
  cross-checked.
- Adapter-returned audit identity cannot redefine provider, organization, or model.
- Unknown adapters and missing plans fail explicitly.
- No registry/factory map iteration fallback exists.
- Same-independence-group review remains rejected by the resolver.
- Candidates outside explicit order and all unused real providers remain inert.

### Frozen task/worker boundary

- Provider alias, independence group, model alias, and native model ID are not added to task or
  `WorkerInput` fields.
- The selected native ID remains an adapter/audit fact and snapshot selection fact.
- Legacy `cheap|strong` mapping remains isolated inside the invocation bridge.

## Files changed by hardening

- `src/config/snapshot.py`
- `src/state/store.py`
- `src/providers/composition.py`
- `tests/config/test_snapshot.py`
- `tests/state/test_store.py`
- `tests/providers/test_composition.py`
- `docs/PHASE1C2_PHASE1D0_ADVERSARIAL_AUDIT.md`

## Deferred risks and next boundary

Only the two P2 design risks above remain: protection from a fully authorized/direct database
writer and environment sanitization for future process-backed provider execution. Neither is a
reason to broaden Phase 1C2/1D0 into supervisor integration. The next migration must remain
separately authorized and preserve the now-hardened persisted-snapshot and configured-identity
boundaries.
