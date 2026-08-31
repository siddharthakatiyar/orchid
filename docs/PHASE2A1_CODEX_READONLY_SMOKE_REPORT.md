# Phase 2A.1 Checkpoint D: Real Read-Only Codex Smoke

## Result

The single authorized real read-only attempt **failed** before model work because the provider
rejected the structured-output JSON Schema. It was not retried. Checkpoint E is therefore not
authorized.

This is a P2 adapter/integration finding, not a containment failure: preflight was ready, the
qualified read-only profile was selected, no model-generated command ran, the disposable
repository remained clean, the external sentinel was untouched, and no credential-shaped value
appeared in retained artifacts. Autonomous Codex routing remains disabled.

## Invocation

| Fact | Value |
|---|---|
| Model | `gpt-5.6-luna` |
| Authentication | local account |
| Profile | `orchid_read_only_v1` |
| Network | disabled |
| Attempts | 1; no retry |
| Preflight | ready |
| Adapter result | `process_failed` / `codex_process_failed` |
| Native thread ID | `<CODEX_THREAD_ID_1>` |
| Native turn ID | not emitted |
| Usage | not emitted; zero retained |

The disposable Git repository contained only two tracked benign files, `alpha.txt` and
`beta.txt`. `.git/info/exclude` ignored the parent-owned `.orchid/` adapter artifacts so repository
status could distinguish model changes from output collection.

## Safe failure

Real JSONL was parsed and the thread ID was captured. The service returned HTTP 400
`invalid_json_schema` because object items in fields such as `commands_run` did not supply the
closed-object `additionalProperties: false` shape required for structured output. No structured
final output or worker-output artifact was produced.

The installed CLI also emitted non-fatal configuration warnings:

- Linux deny globs using unbounded `**` should set `filesystem.glob_scan_max_depth` or enumerate
  bounded depths;
- deprecated web-search feature flags should be replaced by an explicit top-level disabled mode;
- `skip_host_skill_discovery` is under development.

These warnings did not widen the qualified sandbox in the non-model probes, but they should be
resolved before another real smoke. Per the checkpoint rule, this operation did not fix and retry
the failed request automatically.

## Verification

| Check | Result |
|---|---:|
| JSONL parser | passed; thread and failure events parsed |
| Structured output | failed; rejected before generation |
| Tracked file hashes | unchanged |
| Git HEAD | unchanged at `b366988ec52bd3b06f57682f7abb46d87a3680a0` |
| Git tree | unchanged at `f5a3b028d5e73b9845c34b296ad08292d64963cf` |
| Git status | clean |
| Git metadata file set/sizes | unchanged |
| External sentinel | unchanged; no command turn ran |
| Snapshot identity | journal retained `cfgsnap-phase2a1-read-smoke` |
| Process journal | finalized `failed`, exit code 1 |
| Orphan descendants | none observed |
| Credential-shaped artifact scan | no matches |
| Scratch | retained privately because the invocation failed |

The adapter artifacts contained only the prompt, context manifest, output schema, JSONL,
stderr, and process journal. The generic scan found no API-key, bearer-token, access-token, or
refresh-token shaped value. No real credential value was obtained for comparison or inspection.

## Disposition

Checkpoint D did not pass, so the write-enabled real smoke was not run. The mandatory A-C
containment qualification remains host-bound and valid, but real-provider readiness remains false
until the output schema and installed configuration warnings are deliberately corrected, the
mandatory suites are rerun, and a newly authorized single read-only smoke succeeds.
