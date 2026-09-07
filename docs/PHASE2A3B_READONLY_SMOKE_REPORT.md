# Phase 2A.3B — Failed read-only adapter smoke

## Outcome

The complete offline adapter path passed. The single authorized live CLI invocation then
failed during session initialization, before JSONL events, a native thread ID, or model work
were observed. It was not retried or resumed.

The existing normalized result is `FAILED / codex_process_failed`, exit code 1. The safe
stderr diagnostic identifies the failing native operation:

```text
failed to load AGENTS.md instructions for environment `local`:
fs sandbox helper failed with status exit status: 1:
bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted
```

The CLI also reported `thread/start` initialization failure with code `-32603`. These are
stderr diagnostics, not structured provider error categories: the adapter's JSONL parser
observed no native error category. No schema rejection or provider schema acceptance was
observed. The smoke did **not** pass, and no worker acceptance was fabricated.

## Branch, commits, and baseline

| Fact | Value |
| --- | --- |
| Branch throughout | `integration/mvp-foundation` |
| Starting HEAD | `f4b7a677636cc0ac916fdddf3e7158c060844647` |
| Initial working tree | clean; expected branch and HEAD matched |
| Baseline full suite | 470 passed |
| Implementation/test commit and live code HEAD | `9dfb2b6ae3883cf319c33d55403e8fe58e22617b` |
| Implementation/test message | `fix(smoke): distinguish model writes from adapter output` |
| Final report commit | `test(codex): record failed read-only adapter smoke` |
| Final Orchid HEAD | captured after the report commit in external `authority/final-checkout.json`, and supplied in the final task response |

The Orchid tree was clean before live preparation and immediately before the live invocation.
Only the shared smoke harness and focused tests changed in the first commit. The report commit
adds this document. No checkout, reset, rebase, history rewrite, main-branch merge, or push occurred.

## Harness changes and complete offline proof

`src/providers/codex_smoke.py` now prepares and verifies a fresh read-only inspection fixture
with exactly one permitted trusted-adapter output: `.orchid/worker-output.json`. It uses
the existing resolver, content-derived snapshot construction, state-store persistence,
snapshot-bound `ProviderRequest` construction, `CodexCliAdapter`, `ProviderGateway`, outcome
classification, transport translation, and worker-output validator.

The harness creates a real fixture commit and an empty, real `.orchid` directory before
baseline capture. The output file must be absent. It rejects pre-existing files, output or
directory symlinks, and unexpected entries. The destination is fixed by the harness, and the
frozen in-worktree output-path validator remains intact.

A smoke-specific observer around `LocalProcessRunner` verifies snapshot/manifest linkage and
output absence before spawn, persists invocation intent, and checks output absence during
execution. Before returning a terminal result to the existing adapter, it checks that no live
process-group members remain and that the repository baseline still matches. Uncertain
execution cannot pass this gate. Failure cleanup uses the existing runner cancellation and
process-group signaling mechanisms. The adapter, generic runner, and production output writer
were left unchanged; no new publication mechanism or temporary publication files were added.

After gateway validation, the harness retains the compatibility report's exact bytes externally,
records its hash through the existing artifact store, and compares the retained copy with the
in-worktree file. Repository verification includes directory/file types, modes, inode identity,
mtime, file hashes, and all Git metadata. Only the declared output and its containing directory's
publication mtime change are admitted. Full untracked status is required; no ignore rule or
post-execution deletion hides the output.

The fake executable reads the actual fixture files and builds its native response against the
actual submitted schema. It uses the real fixture revision as the inspected revision and
claims no model-produced commits, tests, review approval, or integration. The task stays `DRAFT`;
no execution lifecycle record or task-completion transition is manufactured.

All twelve new focused cases pass in `tests/providers/test_codex_readonly_smoke.py`:

- Complete real request/adapter/gateway/classification/validation/finalization path with matching
  external bytes/hash and exactly `?? .orchid/worker-output.json` as the final untracked status.
- Snapshot and external schema/manifest verified before the fake process starts; output absent
  at startup and during fake execution, then published only after terminal processing.
- Pre-existing output file, output symlink, directory symlink, and unexpected reserved-directory
  entry rejected before invocation.
- Invalid native output, timeout, surviving child process, unexpected repository file,
  same-byte source replacement, and premature output publication rejected as smoke success.
- Valid translation with swapped file summaries distinguished from correct fixture inspection.

The successful fake result also proves absent usage remains `provider_reported=false`,
`cost_usd=null`, rather than measured zero. Historical tests rejecting external output paths
remain unchanged. Normal tests never call a real model.

| Final offline gate | Result |
| --- | --- |
| Full suite | 482 passed |
| Provider suite | 217 passed |
| Execution suite | 12 passed |
| Truth-slice suite | 11 passed |
| Focused complete-smoke suite | 12 passed |
| `git diff --check` | passed |

## Installed facts and current read qualification

| Fact | Observation |
| --- | --- |
| CLI | `codex-cli 0.153.4` |
| Resolved native/launcher path | `/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex` |
| Native and resolved-launcher SHA-256 | `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da` |
| Host | Ubuntu 26.04 LTS; kernel `7.0.0-30-generic` |
| Qualification backend | observed bubblewrap |
| Authentication preflight | local-account login status succeeded |
| Configured smoke model | `gpt-5.6-luna` |
| Billing | subscription; no credential environment refs and no API fallback |
| Current model-cache observation | client `0.153.4`, fetched `2026-09-07T09:32:11.074082761Z`; selected model listed |

Current CLI help and feature availability were checked without billing. The existing restricted
configuration was loaded from the previous smoke's external
`phase2a3-readonly-20260907/authority/readonly-smoke.yaml`. Its resolver selected
`standard_reviewer` / lifecycle `review`, candidate `readonly_inspection`, engine `codex_cli`,
adapter `codex_cli_v1`, provider `openai_primary`, and model alias `openai_general` for project
`readonly-smoke`. This is truthful inspection of the fixture revision, not relabeled implementation.
No model catalog, billing route, project allowlist, resolver policy, or review-independence rule
was changed. Production configuration remains disabled for Codex execution.

The existing read qualification was reused without modification or refresh:

| Evidence | Value |
| --- | --- |
| Record | `docs/phase2a1_codex_containment_qualification.json` |
| Record SHA-256 | `c2fac06dd60424c93842fbeb7989553c4ea84ea20586fc9d784975199f08d301` |
| Probe suite | `phase2a2-native-containment-v2` |
| Validity | `2026-09-07T08:02:46.118426Z` through `2026-10-07T08:02:46.118426Z` |
| Profile | unchanged `orchid_read_only_v1` |
| Read policy SHA-256 | `258aa17d08dc906c3a7f0c4616960a7f329f3e666538955a4556ae59526adca8` |
| Profile bundle SHA-256 | `253692662c4d3e575a657a4b85086a08efe2de452e99b2d43e8a9a63ffd7b20e` |
| Current read evaluation | qualified |
| Current write evaluation | `codex_workspace_write_unqualified` |
| API execution | unavailable |

CLI version, executable hashes, kernel, profile hashes, probe suite, timestamps, and the
selected read operation/billing route matched the qualification contract; host OS matched too.
This does not establish that every native session-initialization path works. The subsequent
AGENTS.md filesystem-helper failure is recorded separately and was not reinterpreted as a
successful containment denial. Qualification booleans and historical records were not edited.

## Exact reserved-output denial probe

Before live execution, an installed **non-model** `codex sandbox` command used the unchanged
qualified read profile. Its Python body successfully read both fixture files, then attempted
creation of `.orchid/worker-output.json`. The kernel denied creation with `EROFS` (read-only
filesystem). The corrected probe explicitly accepts only `EACCES`, `EPERM`, or `EROFS` after
the positive read checks; it exited zero, with no fixture inventory change.

The initial probe script caught only `PermissionError`, so the first preparatory run and its
diagnostic repeat exited with the unhandled `EROFS`. Those were non-model commands; neither
started the adapter's real invocation. Only the probe's errno assertion was corrected, with
no permission change. The final probe and live attempt used a fresh disposable repository.
The earlier preflight-only root is retained separately as `phase2a3b-readonly-20260907`.

The successful proof is retained as `authority/reserved_output_probe.json`. Protection of the
output slot comes from the read-only worker boundary, not parent ownership of `.orchid`.
Model-command network remained disabled; no new writable grant was added.

## Live evidence and linkage

Retained live evidence root:

`/home/<USER>/.local/state/orchid/phase2a3b-readonly-20260907-live`

Authoritative evidence is under its `authority` directory, outside sibling `fixture` and
`scratch`. The schema, prompt, context manifest, snapshot, invocation intent/manifest, stdout,
stderr, and process journal are external. The native final-response destination was external
too, but no native final response was produced.

| Fact | Actual value |
| --- | --- |
| Real adapter CLI attempts | **1**; no retry/resume |
| Model work observed | none; initialization failed |
| Invocation ID | `phase2a3b-readonly-20260907-002` |
| Genuine snapshot/artifact ID | `cfgsnap-v1-00eef3fafbb22ead874d3cbb2f4b2ef758643eec19ee112149ebf0a4d77570ab` |
| Snapshot artifact SHA-256 | `4518f81454313d68b341d04056bbc668e1f5dbefe535040e43111b182e9b2458` |
| Snapshot store/export | `authority/state.sqlite`; `authority/snapshot_export.json` |
| Invocation intent SHA-256 | `d580f8aef16494e914943e2f69543f7570abedf15ae8357eededbbdca9be96a8` |
| Exact schema SHA-256 | `2c5ab8bdd8601e96fa179c6a2b92a24c80900458ee1b825f9c5fe2ea46929599` |
| Schema bytes | 2,905; local compatibility validation passed |
| Manifest | `authority/native/phase2a3b-readonly-20260907-002/invocation-manifest.json` |
| Process journal | `authority/process/phase2a3b-readonly-20260907-002/process.json` |
| Journal/invocation command SHA-256 | `9226b7ef88f3888c8d70ae3794c46713f5fb193652818a43d0a4d5bf2261aa02` |
| PID / PGID | `1633052` / `1633052` |
| Process interval | `2026-09-07T09:33:40.731071+00:00` through `2026-09-07T09:33:44.631536+00:00` |
| Terminal outcome | failed, exit 1; duration 3.9005 seconds |
| Native thread / turn IDs | not emitted |
| JSONL | empty stdout; no events to parse |

The genuine snapshot was persisted and retrieved before spawn. The pre-spawn intent binds
its artifact hash, exact native manifest, selected model, and command hash. After execution,
snapshot retrieval, schema/context bytes, manifest identity, journal identity, and intent-to-journal
command hash were verified again. Result audit identity matches the selected provider,
organization, model, execution, and invocation. Supplemental checks are retained in
`authority/postflight-verification.json`.

## Separate acceptance and repository observations

| Check | Live result |
| --- | --- |
| Provider schema acceptance | not observed; session initialization failed |
| Native structured output | absent |
| Live transport validation / translation / worker acceptance | not reached |
| Fixture-summary verification | not reached; no model summary |
| Model repository writes | none observed; no model tool execution |
| Tracked source changes | none; hashes, identities, modes, and mtimes match baseline |
| Git metadata changes | none; complete metadata inventory matches baseline |
| Trusted adapter output | absent; finalization correctly did not occur on failed execution |
| Other repository changes | none detected |
| External authority artifacts | created and retained as declared |
| Scratch activity | failure scratch directories retained; no regular scratch files observed |
| Process cleanup | terminal journal verified; no live process-group members remain |

The fixture's real inspected revision is `e99bf266ced2dcf3f585684ac40d2ed665ca9c88`.
It contains `alpha.txt`, `beta.txt`, Git metadata, and the empty reserved `.orchid` directory.
The task prompt did not contain fixture contents or expected summaries and explicitly told the
model to return through the CLI, not write a report file, and leave repository files unchanged.

Declared compatibility output destination:

`/home/<USER>/.local/state/orchid/phase2a3b-readonly-20260907-live/fixture/.orchid/worker-output.json`

Its live hash and retained-copy hash are **unavailable because the file was not produced**.
The successful offline proof verified both hashes and kept the declared file in place. Live
`git status --porcelain=v1 --untracked-files=all` returned an empty string; the expected
successful `?? .orchid/worker-output.json` entry is absent because initialization failed.
No ignore rule or report deletion was used.

Usage was not emitted: `provider_reported=false`, `cost_usd=null`. Frozen numeric token defaults
are not measured zero. The configured subscription shadow cost is not an observed charge.

The bounded scan examined 30 regular files, totaling 289,917 bytes, and detected no credential-shaped
values. The strict scan nevertheless failed on four **unfollowed helper symlinks** created by the
non-model CLI probe beneath `authority/non-model-home/tmp/arg0`. Their recorded targets are the
same qualified native executable (`apply_patch`, `applypatch`, `codex-execve-wrapper`, and
`codex-linux-sandbox` aliases). They were not followed or deleted. This secondary scan limitation
remains recorded as `artifact scan failed`; it is not a credential-leak detection and does not
turn the live attempt into a success. No scan policy was changed after the failed invocation.

No unchanged sentinel is used as proof of non-reading. The reusable non-model qualification,
the specific reserved-slot denial, and the absence of observed live tools are distinct evidence.

## Remaining blocker and scope

The current live blocker is native session initialization failing in the filesystem sandbox
helper while configuring loopback (`RTM_NEWADDR`, operation not permitted). No repair,
permission relaxation, model/account/billing substitution, retry, or resume was attempted.

Workspace-write remains unqualified, API execution unavailable, and production routing disabled.
No workspace-write qualification, candidate-workspace redesign, trusted commit finalization,
real supervisor cutover, new provider, Astra runtime configuration, ContextOS integration,
dashboard, or orchestration expansion began. The fixture and evidence remain available for
inspection; this operation ends with a failed-smoke report, not production readiness.
