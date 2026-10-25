# Phase 2D3 — First authorized real supervised implementation trial

**PRE-DISPATCH BLOCKED.** The current-account non-generating native runtime proof failed with `account_runtime_failed_disposition`. Its managed process exited 1, no helper was successfully attributed, and no accepted runtime receipt was produced. The operation stopped before allowance issuance or model dispatch. Real generation invocation count: **0**. This is neither a successful supervised implementation nor a model/candidate failure.

## Checkpoint and authorization

Branch: `integration/mvp-foundation`. Starting HEAD and locally resolved Phase 2D2 report owner: `2713ca0710a053e1dc9e7c798b683e89e03d9401`. The starting tree was clean; execution UID/GID was 1000. Final HEAD is the commit owning this report, obtainable with `git log -1 --format=%H -- docs/PHASE2D3_FIRST_REAL_SUPERVISED_IMPLEMENTATION_REPORT.md`; the final response supplies its concrete hash. No push.

The owner's Phase 2D3 instruction is retained at `/home/<USER>/.orchid-d3-20261025/owner-authorization.txt`, SHA-256 `32edf9b208dad2e5f175d4d0191c3d586660a7f228b735242e9fb7c190a9cc12`. It authorizes at most one implementation generation subject to prerequisites, with a 180-second ceiling, no retries, fallback, revision, API billing, review or integration. No Phase 2D3 controller scope was created or issuer extension implemented. No grant, reservation or release identity exists; no allowance was consumed or reset.

The intended route was `implementation_worker` / `implement` / `candidate_proposal`, `CodexCliAdapter`, `codex_cli_v1`, OpenAI `gpt-5.6-luna`, existing local-account subscription. These are authorized intended settings, not an actual immutable selection or invocation. No live trial task, source, selected snapshot, prompt/schema or scaffold binding was prepared. Native prerequisite fixtures are separate non-generating proofs, not model-produced candidates or supervisor tasks.

## Current qualification and native identities

Kernel was freshly checked as **7.0.0-38-generic**, and rechecked at postflight. Orchid's `qualified_offline_native` selector accepted the existing unchanged `docs/phase2d2_installed_helper_qualification.json`: scope `offline_contained_checks`, expiry `2026-11-24T09:01:36.989780+00:00`. This does not authorize generation or establish current account eligibility.

| Artifact | Path | SHA-256 |
|---|---|---|
| Reviewed patched CLI | `/home/<USER>/.orchid-codex-descriptor-20260922/staged/bin/codex` | `b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1` |
| Bubblewrap | `/opt/orchid/bubblewrap/0.12.0/bin/bwrap` | `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0` |
| AppArmor policy | `/etc/apparmor.d/orchid-bwrap-012` | `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4` |

Launch policy hash remained `19f37d16dbf1e3a2a14c04b62057dee83b7180b1e6e09e3152ca9f35413fd8cd`; launch implementation hash remained `bc8052080094d926a003327fc4837779dd4ab6e114d5e97e1d52e0c682f15d5c`. The diagnostic-probe correction below changes neither launch implementation nor production authority. No qualification refresh was necessary. Generation qualification and expiry were **not established** for this account.

## Safe account checks and exact blocker

Metadata-only account mapping found no structural blocker. The guarded fixed status operation completed with native exit 0 and verified managed completion at `2026-10-25T14:32:30.958024+00:00`. Its normalized result was `local_account_label_observed`, reason `native_label_only`; `remote_credentials_verified=false`, `generation_qualified=false`. Receipt digest: `1726b56cb79d0cfd1f4370f50a65a4f9b5d612f863ed10d5d1e632ec1e317a2b`. This is a local label observation, not proof of remote credentials or subscription eligibility for generation.

Guarded non-secret model-cache metadata advertised `gpt-5.6-luna`, fetched `2026-10-25T14:34:29.260511161Z`, client version `0.161.0`. That local advertisement does not prove availability through the selected reviewed runtime or an immutable role snapshot. No remote model-generation availability call was made.

The final non-generating native driver passed the generated-account proofs, then attempted the selected real account through existing runtime preparation and observation APIs. The fixed native sandbox command ran a bounded Python fixture operation; it did not invoke a model. The selected-account proof failed:

| Observation | Actual result |
|---|---|
| Reopening error | `account_runtime_failed_disposition` |
| Runtime disposition | `runtime_inventory_unavailable`, reason `managed_failed` |
| Diagnostic stage / code | `managed_completion` / `managed_unsuccessful` |
| Accepted / attributed helpers | `false` / `0` |
| Managed completion / native turn verified | `true` / `false` |
| Managed outcome / exit status | `failed` / `1` |
| Managed completion digest | `6244d5586b9a9dde303a4dcf81cc6069260e9d6e24a1b087888333563c0c1b1b` |
| Process journal interval | `2026-10-25T14:42:36.141281+00:00` to `2026-10-25T14:42:37.782660+00:00` |
| Managed invocation ID | `d09972da821245bab98102e60fcf1bf4` |
| Restart policy / observed restarts | `no` / `0` |

The wrapper emitted only `native_probe_failed`; raw native stdout/stderr were discarded, including for the real account. A lower-level cause is not established. This does not prove expired credentials, unsupported model, timeout, or a failed generation. No unrelated live runtimes or raw authentication secrets were inspected, copied or exported. No login, account switching, global installation or system policy was changed.

## Narrow prerequisite-fixture correction and validation

The initial generated-account probe treated the manager's Unix socket as a regular file and required a permission-denied read. Inside this namespace that path was absent, so it correctly failed rather than counting ENOENT as permission-denial evidence. Diagnostics exposed native output only for generated fake-account fixtures; real-account output remained suppressed.

`tools/probe_account_runtime.py` now supplies a reachable generated AF_UNIX endpoint with a successful host connection as positive control, requires the endpoint to exist inside the sandbox, and requires EACCES/EPERM on its connection attempt. Missing endpoints and refused connections cannot satisfy that denial proof. Five generated regular-file reads still require EACCES/EPERM. The manager endpoint is separately checked for inaccessibility: permission denial is accepted, or namespace absence only when not visible. Successful manager connection remains a failure. Endpoint cleanup runs on success and exception.

The first corrected run still failed because the invisible manager endpoint returned EPERM before pathname resolution. A generated-only diagnostic established this; the final assertion permits that denial while preserving the independent, existing-endpoint socket proof. All failed observations remain retained. The final generated run passed two distinct attributed runtime/helper observations, five regular-file denials per run, the controlled socket denial and manager inaccessibility. Cleanup-before-inventory was rejected as intended; historical receipt reopening passed after cleanup; a locked concurrent sibling was preserved and not adopted. Model/API calls were zero throughout.

Executed validation:

| Evidence basename | Result |
|---|---|
| `account-status` | Exit 0; guarded label observation, 7.28 seconds |
| `account-runtime` | Exit 1; initial generated socket-fixture failure |
| `generated-diagnostic` | Exit 1; generated-only diagnosis of missing manager path |
| `account-runtime-corrected` | Exit 1; intermediate generated manager assertion failure |
| `generated-diagnostic-corrected` | Exit 1; generated-only diagnosis of EPERM |
| `account-runtime-final` | Generated proofs passed; real-account proof failed; driver exit 1, 50.47 seconds |
| `probe-tests` | **62 passed in 8.17 seconds**, exit 0; tracked wall time 8.76 seconds |

The focused pytest command covered `tests/providers/test_account_runtime_probe.py`, `tests/providers/test_codex_account_status.py`, and `tests/providers/test_codex_account_runtime.py`, with private tmpfs basetemp and retained JUnit XML. Three new tests exercise actual endpoint reachability, cleanup after an exception, and rejection of an unusably long address. Python compilation and `git diff --check` passed. No security assertion was removed to accept the real-account failure. No new fixed-scope authorization tests were required because no scope extension was made.

Phase 2D2's **1,332 passed, exit 0** remains historical regression evidence, not a fresh test claim for this change. The full 49-minute suite was not rerun: the only executable change is the bounded non-generating diagnostic fixture, covered by focused tests and actual generated-account native proofs. Production selection, grants, dispatch, admission and handoff code are unchanged.

## Postflight, evidence and unattempted boundaries

Durable evidence root: `/home/<USER>/.orchid-d3-20261025`. Private tmpfs proof roots: `/dev/shm/orchid-d3-20261025/{native,ap,ap-final,gd2}`. The tracked commands retain allowlisted environment, interpreter, start/end times, process identity, exit status and log hash in `*.status.json`, with logs and test XML. `evidence-index.json` records retained file digests and symlink targets without following symlinks. Copies under `retained-*` preserve evidence outside tmpfs; they do not claim inode-bound validation at relocated paths.

Postflight revalidated the failed managed completion using the original source/snapshot bindings and the trusted runtime disposition's completion digest. The first postflight caller omitted those bindings and was rejected with `receipt_binding_mismatch`; the corrected read-only verification passed without native redispatch. The retained manager terminal state establishes that the managed job ended (`ExitType=cgroup`, `KillMode=control-group`, no restarts). This does **not** turn the failed runtime inventory into successful native account retirement. Selected-account runtime attribution, retirement qualification and full invocation scratch postflight did not pass and are not claimed.

Scoped selected-account authority and status artifact scans had no findings. Native executable, Bubblewrap, AppArmor, kernel and selector identities remained unchanged. Twenty historical controller/allowance files across the three historical scopes retained their exact hashes, sizes and modes (`historical-controller-before.json` and `historical-controller-after.json`). The official installed 0.153.4 CLI also retained SHA-256 `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`. Historical C4 candidates, consumed allowances and qualification records were not changed.

| Required live boundary | Outcome |
|---|---|
| Grant, exact live task/source/snapshot, gateway/dry-run release | Not reached; prerequisite blocked |
| Real model dispatch / retries / fallback | **0 / 0 / 0** |
| Generation terminal outcome, session, tokens or charges | Not applicable; no generation or usage observation |
| Source capture, admission, trusted candidate commit | Not attempted; no candidate SHA |
| Contained editable and independent candidate acceptance | Not attempted |
| WorkerOutput / actual supervisor handoff | Not attempted; no persisted Phase 2D3 live supervisor task or completed execution |
| Live completion interruption/reopening | Not attempted; generated-proof historical reopening is not a live handoff proof |
| Fresh allowance issued / consumed | No / no |
| Runtime retirement and complete trial postflight | Not passed; managed termination and limited identity/authority checks verified separately |
| Independent real review / integration / DONE | Not performed |

The remaining immediate blocker is current selected-account native runtime qualification: the existing observer rejected its failed managed operation before any generation. Remote model/subscription eligibility, generation qualification, exact live preparation, grant issuance, supervisor dispatch and candidate handoff consequently remain unproven. Independent real review and integration remain separate future milestones. No second generation, bypass, manually inserted completion or alternate provider was attempted.
