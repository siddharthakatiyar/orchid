# Phase 2D3.1 — Selected-account runtime correction and live-trial readiness

**PRE-DISPATCH BLOCKED, with the selected-account native runtime defect resolved.** The fixed native command now succeeds, its helper is attributed, its runtime receipt is accepted and independently reopened, and a separate selected-account zero-turn shutdown verifies owned-helper retirement. The remaining prerequisite is current account/model eligibility: the existing guarded APIs provide local-label and structural evidence, not current `gpt-5.6-luna` subscription eligibility or generation qualification. Section 6 of this operation requires that distinction before allowance issuance. No grant was issued and no model was invoked.

## Checkpoint and evidence

Starting HEAD and locally resolved Phase 2D3 report owner: `03bc32ae4a453dbaa5b9af805533317a8bd0a956`. Branch: `integration/mvp-foundation`; clean starting tree, UID/GID 1000, freshly checked kernel `7.0.0-38-generic`. Final HEAD is the commit owning this report, resolved with `git log -1 --format=%H -- docs/PHASE2D3_1_SELECTED_ACCOUNT_RUNTIME_AND_LIVE_TRIAL_REPORT.md`; the final response provides the concrete hash. No push.

New evidence is isolated under `/home/<USER>/.orchid-d3-20261025/d31-20261026`, with fresh native working directories under `/dev/shm/od31`. The previous Phase 2D3 evidence and all historical controller records are preserved. `owner-authorization.txt` retains this operation's instruction, with its digest in `preflight.json`. Tracked commands record explicit environment, interpreter, controller/child identity, timestamps, elapsed time, exit code and complete-log digest. The evidence index covers retained files without following runtime symlinks into an installation or account store.

## Demonstrated cause

The retained Phase 2D3 selected-account operation ended with `account_runtime_failed_disposition`, managed outcome `failed`, exit 1, zero attributed helpers and `native_turn_verified=false`. Its completion digest was `6244d5586b9a9dde303a4dcf81cc6069260e9d6e24a1b087888333563c0c1b1b`. That evidence did not identify a credential or model problem.

Fresh diagnostics classified the failure as **`bubblewrap_exec_reviewed_native_eacces`**. The fixed command's entrypoint marker was absent, so failure occurred before the Python fixture command executed. Account-runtime preparation and managed launch had succeeded; Bubblewrap reached executable launch but could not execute the reviewed native binary inside its mount projection. No credential-expiry inference was made.

The generated-account control passed with the same binary and command builder. Adding the selected HOME as a protected root to that fake-account control reproduced the identical executable-access failure, with no real account involved. This isolates the relevant difference: the reviewed binary lives beneath `/home/<USER>`, while the selected-account profile explicitly denied that entire HOME. The pinned renderer mounts readable roots first and applies rootless unreadable masks afterward. The later HOME mask hid the previously permitted native executable. Its read-only rule was present but ineffective beneath that mask.

The trusted source inspection was confined to that mount-order behavior in the already-pinned `codex-rs/linux-sandbox/src/bwrap.rs`, plus the existing Orchid profile builder and managed/account path. There was no descriptor, Cargo, installation or broad sandbox investigation.

## Correction and security impact

`codex_permissions.py` now keeps a protected ancestor **unmounted under `:root=deny`** when it contains an already-authorized individual runtime file. It projects only that exact file, without adding HOME or any runtime directory as a readable root. It rejects directory runtime exceptions, broader overlapping runtime roots, system-root overlaps and overlapping Git reads. The original protected-root topology remains bound to private scratch/TMPDIR validation.

`codex_proposal.py` retains the account and authority roots in preparation even when they are nested under HOME. The renderer keeps their explicit deny masks when HOME itself must remain unmounted to expose the exact native file. When a parent deny mask is retained, redundant descendant masks are omitted: a second mask cannot be installed beneath the already-sealed parent. This preserves the covering denial rather than reopening any descendant. An intermediate generated test exposed this redundant-mask case; its failure and the preceding qualification are retained separately.

The prepared-temp policy hash now names `root-deny-exact-files-v1`; changed launch/code bindings require fresh qualification. No native executable, executable mode, Bubblewrap, AppArmor, network restriction, protected source scaffold, account file, credential access, global environment or process-wide umask was changed. No account directory was made generally readable. The selected native proof additionally checked a generated host sentinel outside the account/authority projections: it was absent inside the sandbox. That is explicitly an **unmounted-path check**, not an ENOENT result counted as permission-denial evidence. Existing generated regular-file and reachable-socket checks still require EACCES/EPERM.

## Secret-safe diagnostics

`tools/probe_native_diagnostics.py` captures native streams only in bounded memory, with a combined 65,536-byte limit and 30-second deadline inside the existing 40-second managed job. Core dumps remain disabled. Logs receive only a closed category, numeric exit status and optional errno. Raw stdout/stderr, exception values, arbitrary paths, output hashes, credentials and authentication responses are not emitted. Unknown output remains unclassified and cannot authorize success.

The exact selected executable is compared in memory when classifying its exec failure; another similarly named path cannot be labeled the selected native. Entrypoint/completion markers, original profile booleans, the observer's existing safe attribution diagnostic and managed outcome are retained separately. A diagnostic never creates an accepted receipt: successful fixed-command output, attribution, inventory, whole-job completion and historical receipt verification are still required.

The initial structured observations narrowed the failure from Bubblewrap to exec to the exact selected native's EACCES. These were fresh, non-generating sandbox operations, not retries of a dispatched model. The old failed operation was never reinterpreted as success.

## Final runtime and retirement results

The final differential driver (`runtime-verified`) exited 0 in 64.18 seconds:

| Proof | Result |
|---|---|
| Two generated-account commands | Both `runtime_bound`, distinct attributed helpers; five regular-file permission denials per command, reachable generated socket denied, manager inaccessible |
| Generated cleanup-before-inventory | Rejected as required; no accepted receipt |
| Generated historical reopening | Passed after subsequent native bootstrap cleanup; locked sibling preserved |
| Formerly failing HOME/native topology | Passed; four generated regular-file permission denials, socket denial and one unmounted host sentinel |
| Selected-account fixed command | Native exit 0; entrypoint and completion reached; one helper attributed; accepted runtime receipt |
| Selected-account historical reopening | Passed through the existing loader and verifier against original source/snapshot bindings |

Selected-account runtime receipt digest: `a77ac1ec7b5b77fbe25c27651e3e855a9a4efd76b9f3f60bcc5812d4ead44017`. Managed completion digest: `277915b0e4688ab1304f3ada91c6e71447dbe12c60d14939338ed5c68ef080a5`. `probe-diagnostic.json` records `native_read_rule_present=true`, `native_under_explicit_deny=false`, `root_deny=true`, successful fixed entrypoint/completion and no attribution diagnostic. The authority scan had zero findings. No raw real authentication file was used as a denial sentinel.

A separate selected-account **exec-server initialization/stdio-EOF shutdown**, using the existing managed native-retirement proof path, completed with zero turns and exit 0 (`selected-retirement`, 11.74 seconds). It attributed exactly one owned helper, verified managed completion, observed that exact helper absent after shutdown, revalidated the live binding, and reopened the previous fixed-command receipt. Its completion digest is `51a404774412599be116921bf7f2babadbe69e9fd992790cc5713f0d552e984e`; its scoped authority scan had zero findings. The generated `account-native-retirement/v2` qualification also passed on the final implementation. This is non-generating retirement evidence, not a fabricated model-terminal or live candidate v2 receipt.

## Current qualification and eligibility

The original Phase 2D2 offline qualification was applicable at entry. Repository-side permission/launch changes invalidated its applicability to the new implementation; the historical record was preserved. The selector now points to `docs/phase2d3_1_installed_helper_qualification.json`.

The final qualification passed **38/38 probes**, exit 0, in 171.48 seconds. Scope remains `offline_contained_checks`. Qualified at `2026-10-25T18:59:26.285847+00:00` (October 26, 00:29 IST); expiry `2026-11-24T18:59:26.285847+00:00`. The record matches the final `q2/authority/qualification.json` byte-for-byte. Its launch implementation digest is `747cfed3598da473bec9a3d4cb8649204bfa012fd789003f1c32dc361a4280f8`; launch policy digest remains `19f37d16dbf1e3a2a14c04b62057dee83b7180b1e6e09e3152ca9f35413fd8cd`.

| Native artifact | Unchanged SHA-256 |
|---|---|
| Reviewed patched CLI | `b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1` |
| Bubblewrap 0.12.0 | `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0` |
| AppArmor policy | `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4` |
| Official installed 0.153.4 CLI | `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da` |

Fresh guarded status returned `local_account_label_observed`, reason `native_label_only`, native exit 0 and verified managed completion at `2026-10-25T18:44:24.737098+00:00`. Receipt digest: `0834c7487452ab2482d495a2e524a6b1a4667046b5b21639920b92b588fb19ff`. Its fields remain `remote_credentials_verified=false` and `generation_qualified=false`.

The remaining limitation is concrete:

- `codex_account_status._validate_normalized` requires both readiness fields to remain false. The read-only readiness check confirmed that attempting to promote either field is rejected.
- `evaluate_account_trial_prerequisites` can establish structural eligibility for a separately authorized trial, but explicitly leaves remote credentials and schema/model behavior unverified.
- The historical writer preparation deliberately supplies `available_model_ids=()` and leaves model availability to the actual remote turn. An empty list passing adapter preflight is not positive current model availability evidence.
- The earlier local model advertisement and historical capabilities are not a current guarded model/subscription observation for this reviewed runtime. No account-aware app-server eligibility boundary exists in the established fixed-status contract; its documented exception is confined to `login status`.

`readiness-decision.json` therefore records the operation's Section 6 stop: **current required-model/account eligibility unverified by the existing guarded contract**. This is an operation readiness decision, not a newly invented native error or evidence that authentication is broken. No extra qualifier generation was attempted. Establishing a suitable guarded non-generating eligibility mechanism remains necessary before this operation's stricter pre-dispatch requirement can be met; the present evidence does not assert that such a mechanism is impossible.

## Live trial boundaries

| Required live result | Actual outcome |
|---|---|
| Intended model/provider/billing | `gpt-5.6-luna` / OpenAI / local-account subscription; no actual live selection |
| Live task/source/snapshot preparation | Not reached; only disposable non-generating proof fixtures were prepared |
| Phase 2D3.1 fixed scope/issuer extension | Not created; current readiness is required first |
| New allowance / reservation / release | None / none / none |
| Real generation invocations / retries / fallback | **0 / 0 / 0** |
| Generation terminal status, session and usage | Not applicable; no generation and no observed token/charge figures |
| Candidate capture/admission/trusted SHA | Not attempted; no live candidate SHA |
| Contained editable and independent acceptance | Not attempted for a real candidate |
| WorkerOutput and persisted live supervisor state | No live task or handoff; no completed Phase 2D3.1 implementation execution |
| Live restart/no-redispatch proof | Not reached; focused tests exercise the existing no-redispatch gates without real generation |
| Review / integration / DONE | Not performed |

The original native runtime blocker is resolved. The operation remains pre-dispatch blocked solely at the stronger current account/model eligibility prerequisite, with no allowance consumed and no uncertain native generation.

## Regression and final integrity

The final focused regression passed **374 tests in 282.81 seconds**, exit 0 (tracked wall time 283.43 seconds). JUnit independently confirms 374 cases with no failures, errors or skips. Coverage includes the new secret-safe diagnostic/output-limit/timeout tests; account status, attribution, receipt failure/reopening and retirement; private TMPDIR and permission rendering; qualification; candidate proposal; one-use authorization; and the FAKE-protocol ordinary supervisor completion/restart tests. Those supervisor tests remain explicitly simulated provider evidence, not a live handoff.

The independent original truth slice passed **11 tests**, exit 0, on the final implementation (`truth-final`, tracked wall time 6.95 seconds). Compilation and `git diff --check` passed.

All intermediate test/proof runs remain recorded:

| Evidence basename | Terminal result |
|---|---|
| `selected-diagnostic`, `selected-diagnostic2`, `selected-diagnostic3` | Exit 1; progressively narrowed the same selected-account pre-command native failure; zero generation |
| `generated-diagnostic` | Exit 0; original generated-account positive control, 41.88 seconds |
| `overlap-control` | Exit 1; same native exec EACCES reproduced using only a generated account |
| `focused` | Exit 4; incorrect test filename, no tests collected |
| `focused-corrected` | 164 passed, exit 0, before final projection changes |
| `projection-unit` | 45 passed, exit 0 |
| `qualification` | Initial projection: 38/38 passed, exit 0; superseded after the additional native differential exposed redundant masks |
| `runtime-final` | Exit 1 in generated control; intermediate redundant-mask failure, selected account not reached |
| `focused-final` | 188 passed / 3 failed, exit 1; the run overlapped replacement of this operation's provisional qualification and the three failures reported its temporarily absent file |
| `projection-unit-final` | 46 passed, exit 0; final regression additionally includes the directory/system-root rejection test added afterward |
| `qualification-final` | Final implementation: 38/38 passed, exit 0 |
| `runtime-verified` | Final generated/selected differential and receipt reopening passed, exit 0 |
| `selected-retirement` | Selected-account zero-turn shutdown/retirement passed, exit 0 |
| `readiness` | Read-only eligibility decision completed, exit 0; decision is PRE-DISPATCH BLOCKED, not generation-qualified |
| `truth`, `truth-final` | Each 11 passed, exit 0; final run is the final-implementation evidence |
| `regression` | Final implementation: 374 passed, exit 0 |
| `postflight` | Integrity, scoped scans, termination/retirement reopening and successful worker scratch cleanup passed, exit 0 |

No failures were skipped or reclassified as passes. Final regression ran after the final qualification was published and was independently counted from its JUnit result. The diagnostic-only intermediate passes are not claimed as validation of later code.

The full 1,332-test Phase 2D2 suite remains historical evidence and was not repeated. The changed prepared-temp projection branches are covered directly by the final permission/qualification/account/candidate/supervisor regression set, the complete 38-probe native qualification, and fresh generated and selected-account native differential proofs. There are no changes to managed process lifetime, transport parsing, task/database contracts, grant semantics, admission or worker ingestion beyond that covered scope. No fresh full-suite result is claimed.

`postflight.json` revalidated the final offline selector, kernel, exact native/Bubblewrap/AppArmor identities and unchanged official CLI. All **568 previously indexed Phase 2D3 artifacts** retained their recorded file digests or symlink targets. All **20 historical controller/allowance files** retained hashes, sizes and modes. Prior qualification records and failed observations were preserved.

Six scoped status/authority scans had zero findings. Successful worker scratch from the two generated proofs, the corrected overlap proof and the selected-account proof was inventoried, retained for evidence and removed. Failed diagnostic scratch was preserved. Bound parent-TMPDIR directories remain empty and retain their original identities for historical verification. The selected-account receipt reopened again after retirement and scratch cleanup. Copies under `retained-native` preserve raw proof artifacts without asserting that inode-bound evidence can be reopened at a relocated path.

No live scope, grant, reservation, candidate, WorkerOutput, review, integration or DONE state was fabricated. Real model-generation count remains **zero**. The final focused checkpoint and report are committed on `integration/mvp-foundation`, with a clean tree and no push.
