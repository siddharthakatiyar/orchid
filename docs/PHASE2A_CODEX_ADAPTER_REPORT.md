# Phase 2A Checkpoint B: Codex CLI Adapter Report

## Result

`codex_cli_v1` is registered as a built-in raw provider adapter. It is process-backed, uses the
generic process runner, passes only argv, sets the execution worktree as the child working
directory, sends the retained prompt artifact on stdin, parses JSONL incrementally, validates an
exact final schema, translates that provider-native report into frozen worker-output v1, and
returns `RawAdapterOutcome` for gateway classification.

No real model call or production truth-slice cutover is part of this checkpoint.

## Adapter API

The public implementation is `CodexCliAdapter` in `src/providers/codex_cli.py`:

```text
identity() -> AdapterIdentity
preflight() -> PreflightResult
invoke_raw(request, cancellation) -> RawAdapterOutcome
invoke_raw_with_environment(request, cancellation, child_environment) -> RawAdapterOutcome
resume_raw_with_environment(..., native_session_id=...) -> RawAdapterOutcome
```

Construction requires an explicit selected target, `CodexEngineConfig`, an immutable installed
`CodexCliCapabilities` record, and `LocalProcessRunner`. Provider, independence group, and native
model come from the selected target; the JSONL stream and final response cannot replace them.

## Command and sandbox policy

`build_codex_command()` is a pure argv builder. New invocations select `codex exec`; explicit
resume selects `codex exec resume <session-id>`. Both pass:

- the selected native model;
- JSONL output;
- JSON Schema final-output constraint;
- final-message artifact path;
- `--ask-for-approval never`;
- the explicit worktree;
- `--ignore-user-config`, `--ignore-rules`, and `--strict-config`;
- explicit feature disables for browser/search/network proxy, apps/MCP elicitation, plugins,
  hooks, skill discovery/dependency installation, multi-agent, image generation, and workspace
  dependency discovery;
- host-skill discovery disabled through the observed feature override.

Implementation and revision require `workspace-write`. Review requires `read-only`. Role/sandbox
mismatch, `danger-full-access`, bypass flags, additional writable roots, missing structured-output
features, interactive approval, missing network isolation, or unsafe resume IDs fail before spawn.

`LocalProcessRunner` now accepts an explicit stdin artifact while retaining `DEVNULL` as its
default. It still uses `subprocess.Popen` with an argv tuple, never a shell, and starts an isolated
process session/group.

## Configuration and authentication isolation

The installed CLI supports the chosen `--ignore-user-config` strategy. Every policy-relevant value
is explicit in argv, and the adapter rejects unreviewed repository `.codex/config.toml`, plugin,
or MCP controls. Repository `AGENTS.md` remains available to Codex but cannot replace the explicit
sandbox, approval, feature, model, or worktree policy.

For `local_account`, the adapter injects no API credential reference or value. Authentication is
left with the existing Codex account store; the control plane does not read, copy, parse, or
snapshot it. For `environment`, only explicitly configured credential names are eligible. API
write execution remains disabled, and all API execution is unavailable unless a stronger boundary
has explicitly proven credential isolation.

The process environment is complete and explicit (`inherit_ambient_environment=False`). Unrelated
key/token/secret variables are removed even if an upstream caller supplies them.

## Prompt and structured final output

The retained prompt contains the immutable ticket, worker role, owned/prohibited files, frozen
interfaces, acceptance criteria, required tests, worktree, base/candidate SHA, context manifest,
and final schema/artifact paths. Its mandatory rules prohibit scope escape, credential inspection,
control-plane configuration changes, test weakening, unauthorized commands, network commands,
sandbox bypass, and repository-authored provider/model rerouting.

The provider-native schema has `additionalProperties: false` and requires:

```text
status, summary, files_changed, commands_run, tests_run, test_results,
assumptions, risks, acceptance_criteria, escalation, input_sha, head_sha,
commit_shas, requirements_addressed, findings, blockers, open_questions
```

Missing fields, extra fields, type errors, invalid JSON, missing final output, or size-limit breach
produce `invalid_output`. The validated payload is translated to worker-output v1 and validated
again by the gateway. Claims that commands/tests passed remain non-authoritative.

## JSONL and process behavior

`CodexJsonlParser` accepts chunks incrementally with separate line and total bounds. It retains
event order and safely extracts thread/session ID, turn ID, command events, bounded/redacted agent
messages, usage, and stable structured error categories. Unknown event types retain only bounded
safe metadata. Malformed or oversized JSONL is invalid output.

Timeout and cancellation are distinct raw statuses. Both terminate the process group through the
generic runner's graceful-then-hard-kill path and retain partial stdout/stderr plus a thread ID
already observed. The adapter never automatically resumes a timeout, cancellation, or uncertain
outcome.

The resume primitive requires an explicit native session ID and a new `ProviderRequest` (therefore
a new control-plane invocation ID/snapshot). It cannot alter the selected target and is not called
by restart recovery or retry policy.

## Preflight

Preflight is record-driven and non-billable. It verifies exact alias/binary agreement, executable
presence, parseable installed version, a small deterministic version-constraint grammar, required
help-observed capabilities, selected-model presence in the safely observed bundled catalog,
billing/auth compatibility, normalized local-account status, API credential-isolation proof, and
network-isolation proof.

The repository's existing real-route native model IDs and version constraint are placeholders.
The installed capability record also has no proven network isolation. Those facts intentionally
make the current real route unavailable/misconfigured; unrelated mock providers are not
preflighted through Codex and remain unaffected.

## Verification

Mandatory fake-CLI tests cover success, schema validation, malformed JSONL/final JSON, missing and
oversized output, nonzero exit, timeout, cancellation, capacity/auth/model failures, thread/turn
and usage capture, unknown events, explicit resume, both safe sandboxes, no broad sandbox, no
shell, no ambient secret inheritance, snapshot-before-start evidence, authoritative identity,
provider-neutral worker contracts, preflight non-mutation, and unused-route isolation.

Checkpoint evidence was `336 passed` in the full suite, `34 passed` in the focused Codex adapter
suite, and `11 passed` in the focused truth slice. `git diff --check` passed.

## Deviations

- The installed CLI exposes no explicit network-denial switch for model-generated commands.
  `supports_network_isolation` is therefore false for the real record and preflight fails closed.
- `codex doctor --json` was supported by help but returned no usable output within 30 seconds; the
  audit processes were stopped and no doctor health result was inferred.
- No real adapter is activated in `ConfiguredMockComposition`; Checkpoint B registers the alias and
  implementation without integrating a real truth slice, as required.
