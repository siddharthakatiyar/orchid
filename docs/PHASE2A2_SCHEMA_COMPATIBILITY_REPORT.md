# Phase 2A.2 Checkpoint A: Structured-Output and Smoke-Evidence Repair

## Result

Orchid now emits a locally validated, closed Codex transport schema before process spawn, binds
the exact schema bytes to a parent-owned invocation manifest, validates the final response against
those same bytes, and deterministically translates it into the unchanged worker-output v1
contract. This checkpoint made no model request.

## Incompatibilities found

The Phase 2A.1 schema contained five independently open object-bearing sites:

1. `$.properties.commands_run.items`
2. `$.properties.tests_run.items`
3. `$.properties.test_results.items`
4. `$.properties.findings.items`
5. `$.properties.escalation` when the nullable value selected its object type

Each omitted `additionalProperties: false`, a complete property definition, and a matching
`required` list. The remote service stopped at the first reported location, but all five had the
same incompatibility.

## Transport boundary

Every object in `orchid-codex-transport-v1` is closed and requires every declared property.
Dynamic internal mappings are represented as a closed `dynamic_record` containing an array of
closed `{key, value_json}` entries. Values are deterministic JSON text, so nested mappings, lists,
booleans, numbers, strings, and null retain their meaning. Translation parses each value and
rejects duplicate keys explicitly.

`head_sha` remains deliberately nullable. `escalation` is an explicit union of a closed dynamic
record and null. The transport-only `tests_run`, `acceptance_criteria`, and `escalation` values are
fully validated and decoded even though worker-output v1 has no corresponding published fields.
Existing mappings for commands, test results, findings, files, assumptions, risks, SHAs,
requirements, blockers, and questions are unchanged semantically. No task or worker contract was
modified, and translation does not manufacture status, test success, acceptance, commits, or
evidence.

## Local compatibility gate

The bounded validator runs before scratch creation or process spawn. It checks the object root,
closure, exact required/property agreement, array items, nullable union branches, local `$defs`
references, unresolved and recursive references, the adapter's supported keyword/type subset,
and fixed 64-KiB/24-level schema limits. Diagnostics use stable path-qualified codes. A failure
returns `codex_output_schema_incompatible`; Codex is not started, so the same invalid request
cannot consume a provider invocation.

This only means Orchid's known local compatibility checks passed. It is not a guarantee of remote
acceptance.

## Invocation evidence and artifact boundary

For each invocation, the adapter creates a fresh private directory under an explicitly configured
control-plane artifact root outside the assigned worktree and writable scratch root. It stores the
prompt, context manifest, exact output schema, invocation manifest, safe diagnostic, and native
final message there. Process stdout, stderr, and the process journal remain under the separately
injected private `LocalProcessRunner.log_root`, which preflight also requires outside worker
authority.

The invocation manifest is written before spawn and binds invocation ID, selected snapshot ID,
permission profile and policy hash, schema path/hash/byte count, context path/hash/byte count, and
final-message path. The `--output-schema` path points to those exact bytes. Before translation, the
adapter re-reads and compares the schema bytes; a change is invalid output.

The qualified permission profile's root deny makes these external parent-owned locations
unavailable to model-controlled commands. Checkpoint B adds the behavior to the regenerated host
qualification suite.

## Failure and usage semantics

A structured provider error whose code is exactly `invalid_json_schema` becomes
`MISCONFIGURED / codex_invalid_json_schema`. It is neither transient nor capacity exhaustion, and
therefore does not enter the configured retry/escalation categories. Structured `param`, `path`,
or `schema_path` is retained only in a bounded sanitized diagnostic; arbitrary message text is not
used for classification.

Absent usage remains `provider_reported=false`, `cost_usd=null`, with the frozen numeric defaults.
Those defaults are not measured zero and must not enter measured-cost totals.

## Historical snapshot correction

`cfgsnap-phase2a1-read-smoke` was a directly supplied process-journal marker, not a persisted
content-addressed snapshot. The historical report now says so. The new smoke verifier requires a
real `cfgsnap-v1-<sha256>` identity, reloads its existing state-store artifact, and checks artifact
identity, hash, stage, invocation, and complete snapshot equality before accepting evidence.
