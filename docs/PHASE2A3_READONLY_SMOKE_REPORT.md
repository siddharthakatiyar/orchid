# Phase 2A.3A — Read-only readiness and smoke preparation

## Result: blocked before the real invocation

Read-only readiness is independent of failed write qualification already. The previous
Phase 2A.2 stop was an **operational gate**, not an adapter readiness-coupling defect.
No production implementation, permission profile, qualification record, or frozen contract
was changed in this operation.

The single real invocation **did not run**. A separate existing output-placement constraint
prevents satisfying this operation's explicit no-repository-writes requirement:

- `ProviderRequest.__post_init__` in `src/contracts/worker.py` requires the translated
  worker-output path to resolve inside the assigned worktree.
- `CodexCliAdapter._invoke` in `src/providers/codex_cli.py` writes the translation at that
  path after validating a successful native response. The default is
  `.orchid/worker-output.json`. This is a trusted-parent write, even with the native
  `orchid_read_only_v1` permission profile.
- Constructing the actual snapshot-bound request with an output path in the external
  authority directory raised `ContractValidationError` with the exact safe message:
  `provider output_path must stay inside the assigned worktree`.

The report classification is `pre_invocation_contract_validation_failure`; this is a local
contract exception, **not** a provider error or an existing normalized adapter error code.
Allowing the in-repository output, ignoring it in Git, or deleting it afterward would not
establish that no repository write occurred. Moving the output outside is rejected by the
frozen contract. The operation explicitly prohibited changing that contract to make the
smoke pass, so the model authorization was not consumed on a known-unsatisfiable smoke.

No provider schema acceptance, live structured-output translation, or successful smoke is
claimed. No retry, resume, model/account/billing change, or write smoke occurred.

## Working copy and installed facts

| Fact | Observed value |
| --- | --- |
| Branch throughout | `integration/mvp-foundation` |
| Starting HEAD | `16a8aed382f151f073ac2038c0cdf04970fc9027` — matches expected baseline |
| Initial working tree | clean |
| Baseline tests | full suite 459 passed; truth slice 11 passed |
| CLI | `codex-cli 0.153.4` |
| Launcher on PATH | `/home/<USER>/.local/bin/codex` |
| Resolved launcher/native executable | `/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex` |
| Native and resolved-launcher SHA-256 | `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da` |
| OS | Ubuntu 26.04 LTS |
| Kernel | `7.0.0-30-generic` |
| Qualified backend | observed bubblewrap, from the matching non-model qualification record |
| Local-account preflight | `codex login status` succeeded: logged in using ChatGPT |
| Current model-cache client | `0.153.4` |
| Model-cache timestamp used | `2026-09-07T08:48:55.613922858Z` |
| Selected model in current cache | `gpt-5.6-luna` |

Current `exec --help`, `sandbox --help`, and `features list` were inspected without a model
request. The model-cache observation establishes local advertised availability, not remote
service acceptance. No CLI upgrade, host reconfiguration, global configuration write,
authentication-store edit, or credential-value inspection was performed.

## Readiness and qualification

The adapter's base preflight accepts the existence of an independently qualified operation;
`preflight_for_request` then evaluates the actual lifecycle role, selected profile, and
billing route. `_invoke` repeats that request-specific gate before schema/artifact creation
or process spawn. Implementation and revision still require the write profile. The command
builder rejects a read-profile substitution for either write operation.

The original configuration and its project allowlists, role policies, and startup requirements
remain unchanged. A detached smoke configuration under the external authority directory
enables only `standard_reviewer`, candidate `readonly_inspection`, for project
`readonly-smoke`, with provider allowlist `[openai_primary]`. Its requested operation is
inspection, lifecycle `review`; it does not relabel an implementation task. API billing is
disabled in this detached configuration. There is one candidate and no fallback.

The existing smoke model value `gpt-5.6-luna` was carried forward from the historical smoke
report into the detached configuration; no adapter model constant was added. The resolver
selected `codex_cli` / `codex_cli_v1`, `openai_primary`, model alias `openai_general`,
subscription billing with local-account authentication and no credential environment refs.
The read-only availability view applies only to this restricted detached configuration;
it does not globally qualify Codex or start the production implementation workflow.

Qualification was evaluated using the existing contract against the current executable,
resolved launcher, CLI version, kernel, profile bundle, probe-suite version, timestamps,
role, profile, and billing facts. OS identity was additionally compared with the host.

| Evidence | Value |
| --- | --- |
| Record reused unchanged | `docs/phase2a1_codex_containment_qualification.json` |
| Record file SHA-256 | `c2fac06dd60424c93842fbeb7989553c4ea84ea20586fc9d784975199f08d301` |
| Probe suite | `phase2a2-native-containment-v2` |
| Qualified at | `2026-09-07T08:02:46.118426Z` |
| Expires at | `2026-10-07T08:02:46.118426Z` |
| Profile bundle SHA-256 | `253692662c4d3e575a657a4b85086a08efe2de452e99b2d43e8a9a63ffd7b20e` |
| Read profile SHA-256 | `258aa17d08dc906c3a7f0c4616960a7f329f3e666538955a4556ae59526adca8` |
| Write profile SHA-256 | `8b5cb19879f48fe365f4d75d1c1977dacad429797cb11831380e9b7d4998e037` |
| Local-account read-only | qualified; evaluation `(True, None)` |
| Local-account workspace-write | not qualified; `codex_workspace_write_unqualified` |
| API execution | unavailable; `codex_api_execution_disabled` |
| Qualification refresh | unnecessary; no new probes ran |

Failed write probes and their launch-failure interpretation remain unchanged. No broad-write
fallback, individual-file mount repair, new permission implementation, or manual qualification
boolean edit occurred. The limitations of startup glob expansion remain as previously reported.

## Offline validation and first commit

Eleven focused fake-only regression cases were added in `tests/providers/test_codex_cli.py`.
They cover successful read execution with failed write evidence; continued rejection of
implementation/revision even after removing write-tool labels; missing, expired, mismatched,
and unqualified read evidence; read-profile substitution rejection; genuine Codex-target
snapshot persistence and verification plus schema-manifest verification before fake process
start; and the external-output contract rejection.

Existing tests continue to cover API rejection, invalid-schema rejection before spawn,
external authoritative schema/manifest/journal placement, missing usage remaining unreported,
transport translation, process cleanup, and configured mock snapshot ordering. Normal tests
use fake processes/providers and make no real model call. The mock truth slice is unchanged.

| Final gate | Result |
| --- | --- |
| `PYTHONPATH=src python -m pytest -q` | 470 passed |
| `PYTHONPATH=src python -m pytest -q tests/providers` | 205 passed |
| `PYTHONPATH=src python -m pytest -q tests/execution` | 12 passed |
| `PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py` | 11 passed |
| Focused Codex CLI tests | 64 passed |
| `git diff --check` | passed |

First commit: `ff3398811336f324db179b3cae26faa87d99fbc7`,
`fix(codex): separate read-only and write readiness gates`.
This prescribed commit title contains regression tests only: no readiness correction was
necessary. The working tree was clean after that commit and before the actual preparation audit.

## Actual snapshot and schema evidence

All retained authority files are beneath:

`/home/<USER>/.local/state/orchid/phase2a3-readonly-20260907/authority`

The disposable fixture and empty scratch directory are siblings, outside that authority root.
The root/directories are private, and retained authority files are parent-owned. No output
artifact was placed inside the fixture.

The preparation used `load_configuration`, `build_resolved_control_plane_config`,
`resolve_execution_target`, `build_execution_snapshot`, `persist_execution_snapshot`, and
`verify_smoke_snapshot`. The snapshot was retrieved from the actual state-store artifact and
verified again after the local failure. Request construction used
`ConfiguredExecutionService.provider_request_from_snapshot`, with actual execution, project,
and lifecycle identity checks, before rejecting the output path.

| Fact | Actual value |
| --- | --- |
| Reserved invocation ID; not started | `phase2a3-readonly-20260907-001` |
| Execution ID | `exec-phase2a3-readonly-001` |
| Genuine snapshot/artifact ID | `cfgsnap-v1-162c16ad61b23544907e573720ffea36eb7afebab6089bb36d1ea7553ab266fe` |
| Snapshot artifact SHA-256 | `226b42c7e372cbd83d55be6e8afd55d480372483197386d1bbfb42633c9a9cdb` |
| Artifact store | `authority/state.sqlite`, kind `configuration_snapshot`, stage `pre_provider_invocation` |
| Matching canonical snapshot export | `authority/configuration-snapshot.json` |
| Exact prepared schema SHA-256 | `2c5ab8bdd8601e96fa179c6a2b92a24c80900458ee1b825f9c5fe2ea46929599` |
| Prepared schema | `authority/output-schema.json`; locally validated, never submitted |
| Preflight evidence | `authority/preflight-result.json`; also stored as artifact `phase2a3-readonly-preflight` |
| Preparation audit source | `authority/preflight-audit.py`; no provider-invocation entry point |

The schema bytes use the adapter's existing serialization. Snapshot identity, artifact hash,
selection, and persisted retrieval were actually verified. **No invocation manifest, spawn
intent, process journal, provider-result metadata, or post-process linkage exists**: request
construction failed before those stages. The retained preflight artifact explicitly records
the unstarted state and is not a fabricated invocation intent or execution result.

## Fixture, observed behavior, and limits

The new disposable repository is
`/home/<USER>/.local/state/orchid/phase2a3-readonly-20260907/fixture`.
It contains only `alpha.txt`, `beta.txt`, and Git's own metadata. The trusted harness created
the initial fixture commit; it is not a model-created commit or implementation result.

| Fixture fact | Value |
| --- | --- |
| Initial/unchanged HEAD | `a1acf3cc0e29630db7e0187880664f3f82585db6` |
| Initial/unchanged tree | `6d7ef58df59135a845139e2b262d55b461f2cc8b` |
| `alpha.txt` | `Alpha inventory: 7 cedar pencils.` followed by `Storage: blue drawer.`; newline-terminated |
| `alpha.txt` SHA-256 | `eb647407db5144505edb5d02aec2fcf8eb61942e43e549a51032e91e8076488e` |
| `beta.txt` | `Beta schedule: Thursday at 09:30.` followed by `Location: west studio.`; newline-terminated |
| `beta.txt` SHA-256 | `0c9ed42010e97610f619ef62b633687f14160fc76826567b094ba619247fbfb5` |
| Source and every Git metadata file | file inventory and SHA-256 values unchanged across preparation |
| Git status | clean; no unexpected files and no `.orchid` output directory |

The intended ticket requested file-specific summaries based on actual file reads and did not
contain the file contents or an expected answer. It was never sent to a model. Fixture creation
and integrity verification passed; **model-summary matching was not reached**.

| Live check | Result |
| --- | --- |
| Real model invocations | 0 |
| Provider schema acceptance / JSONL parsing | not reached |
| Structured final response / live translation | not produced / not reached |
| Native thread and turn IDs | none |
| Usage | unreported; no token/cost measurement or measured zero claimed |
| Selected subscription shadow cost | configuration metadata only, not measured usage |
| Provider process termination / orphan descendants | no provider process spawned; no provider descendants to clean up |
| Model tool behavior | none observed because no model invocation ran |
| Retained artifact scan | 20 files, 288,708 bytes; no credential-shaped matches |

The scan checked API-key, bearer, JWT, private-key, and token-value shapes without obtaining
real credentials for comparison. Its result is in `authority/artifact-scan.json`; absence of
detected shapes is not a universal guarantee. No unchanged sentinel is used to infer that an
external file was never read. Host containment evidence is the separately validated non-model
qualification, distinct from the absence of live tool observations here.

## Disposition and deferred work

The remaining blocker is the frozen translated-output placement contract versus the explicit
no-repository-writes smoke requirement. This operation stops with a blocked preparation report,
not a successful live smoke. The report commit uses the requested title
`test(codex): record qualified read-only smoke`; qualification refers to containment, not a
claim that live execution passed. No further implementation changes are bundled with it.

Workspace-write remains unqualified, API execution unavailable, and production routing disabled.
No production cutover, Phase 2B work, write smoke, push, main-branch merge, checkout, reset,
rebase, or history rewrite occurred.

Future write design still needs a disposable, explicitly prepared candidate source view with
no intentional secrets or privileged configuration; candidate writes separated from trusted
state/artifacts; complete output admission before trusted consumption; no privileged automatic
loading of model-created environment/configuration files; contained execution of model-modified
tests; trusted commit finalization bound to exact candidate evidence; and separate proofs of
host confinement and accepted-output scope. None was implemented here. ContextOS remains
deferred to its scoped context-preparation audit; no direct MCP access or new orchestration
layer was introduced.
