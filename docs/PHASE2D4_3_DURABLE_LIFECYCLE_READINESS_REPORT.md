# Phase 2D4.3 — durable supervisor lifecycle readiness

The starting tree was clean on `integration/mvp-foundation` at `4eb303a1959f702314f2faaffca9d491804eac0e`, also the locally resolved revision introducing the D4.2 report. The ending revision is the commit introducing this report (`git log -1 --diff-filter=A --format=%H -- docs/PHASE2D4_3_DURABLE_LIFECYCLE_READINESS_REPORT.md`).

## What was lost and what can be reopened

D33's experimental runner placed **originals** under `/dev/shm/od33-29/trial` and `/dev/shm/od4/real-review`. A reboot destroyed the tmpfs files, including the SQLite database, source directory inodes and managed receipts. The repository's StateStore and worktree manager already accept persistent directories. SQLite uses WAL, FULL synchronous mode, foreign keys and transactional journal writes. Moving future trials to a private persistent filesystem requires no database migration or production dispatcher change.

There is a separate limit to reboot recovery. Even with all original files present, `validate_completion` verifies the recorded managed identity against the current kernel boot ID. A retained receipt from another boot cannot authorize continuation through that check. Kernel, executable or code identity changes can also invalidate qualification. This report distinguishes process restart on the same boot from recovery after a machine reboot. A fault probe first verified an original terminal native receipt on this boot, then changed only the observed boot ID. The same receipt rejected with `job_identity_mismatch`. Cross-boot continuation would require a supported way to verify already-retired jobs across boots while retaining the existing identity checks for live or uncertain jobs. No machine reboot was performed.

## Durable layout and lifecycle

The authoritative root is `/home/<USER>/.orchid43/v1`, on the local ext4 root filesystem, `/dev/sda2`. The controller ran as UID 1000. The starting filesystem had 343 GiB available and 31,500,807 free inodes. Trial and authority directories are private. The harness walks directory identities without following symlinks, checks the native ownership policy on the path and records original device, inode, owner and mode. Source identity is bound before writer dispatch. Missing or substituted directories reject reopening. The renderer and sandbox use their existing scoped mounts.

The first choice, `~/.local/state/orchid/43`, exposed an actual host configuration issue. Its `~/.local/state` ancestor is group-writable. The native reviewer rejected both draft lineages before dispatch. An earlier setup also attempted to enumerate executions before task acceptance. Draft files and logs were retained separately. The successful layout uses new task and invocation identities under a protected ancestor, without changing any existing directory's permissions.

| Classification | Original location and lifetime |
|---|---|
| Durable authoritative state | Each lineage's `fixture/control/orchid.db` and SQLite sidecars while open. The DB holds tasks, execution identity, event/action journals, immutable configuration snapshot artifacts, worktree registrations, verdicts and integration results. Preserve the database consistently as a unit. |
| Durable authoritative state | `fixture/product/.git` contains base and candidate objects, refs and worktree administration. `candidate/assigned` contains the registered checkouts. Keep them at their original paths. |
| Durable authoritative state | `candidate/<writer-id>/editable`, captured source, authority/manifests, trusted admission, test projections and check results, handoff, generated worker output, process observations and terminal receipts. The assigned worktree alone cannot prove acceptance. |
| Durable authoritative state | `supervisor` holds execution/request/result artifacts, including reviewer output references. The files, DB hashes, immutable snapshots, contributor identities and Git objects are checked together. |
| Durable authoritative state | `first` holds the initial native review source, binding, prompt, raw transport, native stdout and terminal receipt. `v1/r/<continuation-execution>` holds the subsequent review. Per-lineage `grants/<execution>` contains the synthetic authorization, reservation and consumed disposition. Never refund an uncertain reservation. |
| Durable audit evidence | `v1/log` contains process logs, exit codes and independent verification results. Copied reports, stdout exports and database copies can corroborate history but cannot establish the original source inode or a new permission to dispatch. |
| Ephemeral invocation state | Private per-process TMPDIR, bridge socket and reviewer scratch HOME after retirement. Only explicitly identified reviewer scratch is removed by the harness, after verifying the job completion. Keep terminal receipts, referenced output, source views and transport records. Loss of active scratch cannot confer permission to retry. |
| Renewable qualification | The repository's pinned helper qualification and `v1/q/qualification.json` for the native reviewer. The latter references original managed jobs and transport evidence in `v1/q`. Fresh durable writer transport observations reside in `v1/transport`. Expiry or binding changes require new probes. |
| External owner authority | Real accounts stay in their existing owner-controlled stores. Applicable account/runtime observations and future one-use grant bindings must be verified for the precise live route. The trial contains only synthetic account and grant files. |

`tools/probe_durable_lifecycle.py` configures the established greeting fixture and calls the ordinary supervisor. The writer uses the deterministic managed CLI fixture and the installed helper for contained acceptance checks. Review runs installed OpenCode in its ordinary containment with a deterministic local SSE response. The synthetic provider boundary disables external HTTPS and never reads a real account. The two runs use distinct Git repositories, databases, source identities, snapshots and grants. Neither uses D33 data. The owner retains the root until explicitly retiring these fixtures. Do not move it, prune its worktrees or discard its journals while it must remain verifiable.

The default command, `PYTHONPATH=src:. python -m tools.probe_durable_lifecycle`, is a dry run. Explicit synthetic stages are `qualify` (fresh private root only), `create`, `continue --lineage recovery`, `clear-scratch` and `verify`. Use `--lineage recovery` for every operation on the second lineage. Qualifications and evidence are created at their final addresses. The startup helper gained an optional task ID for fresh fixtures. No shared production persistence, supervisor, provider, grant, or sandbox code changed.

## Historical evidence and future operation

The historical postflight compared the November inventory with the last verified December disposition. All 260 surviving entries matched and the same 216 original tmpfs entries were absent. It checked the complete persistent historical grant and evidence directory listings. The D4 response copy matched the original native stdout hash and the actual parser again rejected it. The immutable historical database copy still reports implementation SHA `b8473299e29c34d372f8fa3e859edd4f0b6b922e`. No original D33 database exists at the live path. No history was restored, replayed, or rewritten. Installed OpenCode, Bubblewrap and AppArmor identities were checked against prior evidence. No installation or system policy was changed.

A fresh real trial requires its own private durable project, source, task, snapshots and execution identities. The proposed routes are OpenAI `gpt-5.6-luna` through `codex_cli_v1` on the local subscription, then independent DeepSeek `deepseek-flash` through OpenCode on the owner's API-billed route. The dry run checks routing configuration and limits. Before live work, establish task-scoped live bindings for those routes, recheck both account eligibilities and current qualifications, and obtain separate one-use authorizations. Limit the writer to one call. Only trusted acceptance of its exact candidate permits issuance of the single reviewer grant. Failure stops the trial. Zero automatic retries, fallback, provider switching, revisions or deployment. Integration requires an independent approval, contained checks and exact Git publication. The synthetic task IDs and grants cannot be promoted to live authority.

## Host and qualification

The ordinary controller used system Python 3.14.4 through its private virtual environment on kernel `7.0.0-43-generic`. Installed OpenCode 1.18.34 SHA-256 `9ca0b9953d49997601655e54f846a3efa464f237e47c6f1b04716d0f2e64c4c2`, Bubblewrap bubblewrap 0.12.0 SHA-256 `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0`, and AppArmor policy SHA-256 `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4` matched the prior observations. The reviewed Codex CLI 0.153.4 digest is `b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1`; its Code Mode host digest is `4811033bfe264a66c641bb813a8bd472e408070819418046692349d6ef330283`.

The existing 39/39 helper qualification passed current applicability checks. Its validity ends January 2, 2027 at 18:59:43 UTC subject to unchanged bindings. It was not rerun. D4.2’s reviewer qualification was still within its 24-hour window at the start, but its original evidence files and managed jobs were on tmpfs. A new 12/12 non-generating qualification and five writer transport probes were created directly at their durable destinations so that the trial does not depend on that tmpfs. Reviewer qualification at `v1/q/qualification.json` expires `2026-12-05T09:29:54.741553+00:00`. The qualifications cover offline runtime behavior. Synthetic account observations establish no real account entitlement.

## Independently reopened trial identities

Trial root device 2050, inode 3706389, mode 0700. The table uses paths relative to that root. Both databases have UID 1000 and mode 0600. The independently created repositories share the greeting fixture’s deterministic base commit.

| Task | Lineage | DB inode | Editable source inode | Exact accepted and integrated object | Recorded transitions |
|---|---|---:|---:|---|---|
| D43-0011 | `d/` | 4081155 | 4081301 | `d10de16455871f746203aa1d5461301e5bfc9e39` | DRAFT → READY → RUNNING → SELF_TEST → REVIEW → INTEGRATION → DONE |
| D43-0012 | `b/` | 4081218 | 4081308 | `c8901487bf3ef5c8b41f7e6b9f45d58f23f488e8` | DRAFT → READY → RUNNING → SELF_TEST → REVIEW → BLOCKED → REVIEW → INTEGRATION → DONE |

**D43-0011** used base `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`, writer `exec-D43-0011-1`, and reviewer(s) `review-D43-0011-1`. Its immutable snapshots, in execution order, are `cfgsnap-v1-0bed80fef345b24dd336e98f00d5eb30b273dc8557a1d5440a8cd339ebac5b09`, `cfgsnap-v1-28ca218e18edbf833e811e64fad8bb8039165be74412b8d5ad9bad3ced0a82fb`.

**D43-0012** used base `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`, writer `exec-D43-0012-1`, and reviewer(s) `review-D43-0012-1`, `review-cont-1497261f6deb45768b509f6c7798abe4`. Its immutable snapshots, in execution order, are `cfgsnap-v1-4cde947965ffc1d9788930fc8754591fa9da283000a083f37ff66fcf9b39e996`, `cfgsnap-v1-4488098ca3133db17327e454380ddc8f010d2dff69506f8ed0d0885bef41441e`, `cfgsnap-v1-93b9fa203258f4034f358b67ef0b4c27892db29c2c383850a283b9d05f33cbe7`.

The direct creator, PID 227453, exited after DONE. PID 237118 verified the managed terminal receipt and removed the known reviewer scratch. PID 237659 then reopened the same candidate, source identity, snapshots, WorkerOutput, native transport and retirement evidence, editable and independent test results, approved verdict, grant disposition, integration ref and DONE journal. A repeated supervisor run left execution and dispatch counts unchanged.

The recovery creator, PID 227543, exited at BLOCKED. PID 233704 reopened the original database and candidate, checked the preserved malformed review and consumed grant against their original hashes, and applied the review-only operator action. The separately authorized synthetic review used the original candidate and contributor snapshot. After integration, PID 238071 verified retirement and removed both reviewer scratch directories. PID 238362 then independently verified DONE, prior failure and grant history, one implementation dispatch, two distinct review calls, and no additional call after rerunning the supervisor. Original per-process TMPDIRs had been deleted after each process exit. All execution and qualification authority for these runs is on persistent storage.

The dry-run record in `log/preflight-final` reopens the source, exact Git object and configured independent routes. Both offline qualifications were current. Real writer and reviewer account eligibility remained unverified, no live grant existed for either, and both candidate production and integration reported unready. The live preflight cannot treat the hard-coded historical writer allowances or the initial D4 reviewer scope as a fresh task authorization.

A further independent recovery verifier (PID 239029) ran under `strace -f -e trace=%file` after scratch removal. It exited 0. The file trace, including its child Git processes, contained zero absolute paths under `/dev/shm`. The reviewer qualification digest verified by the preflight was `93f65b474e4f3d1377427421711455a578d5290c4f00e5f70250adb94ad1e589`.

## Regression and fault results

| Run | Terminal result |
|---|---|
| StateStore, candidate source, reviewer continuation, grants, native transport, managed jobs and scratch contracts | 214 passed |
| Original supervisor truth slice, run independently | 11 passed |
| Immutable snapshots and read-only reviewer contract | 48 passed |
| Durable source identity, missing active scratch, expired qualification, wrong account/runtime, reviewer output and worktree checks (overlaps the preceding contract run) | 24 passed |
| Substituted loose Git blob at the expected object path | 1 passed |
| Candidate completion, including missing receipts, altered acceptance, conflicting refs and independent tests | 40 passed in 599.77 seconds |
| Native reviewer crash/recovery, including terminal-before-ingestion and interruption during Git publication | 1 parameterized approval lifecycle passed in 442.13 seconds |
| Positive durable run, malformed durable run, continuation, two scratch removals, two fresh verification runs, traced verification and final dry run | All exited 0 |

Missing source, an equal-looking replacement directory, and a symlink to the original all failed source reopening. Altered immutable snapshots and rehashed foreign acceptance records were rejected. An active managed launcher lost access to its bound scratch before release; it recorded uncertainty, did not execute the payload and refused to reserve the same operation again. Changed operator authorization, grant reuse, duplicate reviewer dispatch and writer regeneration were exercised through the existing continuation tests. The crash run verified recovery around review ingestion, publication and DONE without inferring provider success. Its initial disposable run under a different temporary layout failed before it had an implementation result; it is retained as a failed development run. The passing fault run used the established private tmpfs layout for its disposable tests, separate from the two successful ext4 lineages.

The successful phase logs are under `~/.orchid43/v1/log`, with the earlier focused and truth results under `~/.local/state/orchid/43/log`. The full suite was not repeated because the changes are confined to the experiment and tests. D4.2's 1,500-test result remains the preceding baseline. All phase model responses were synthetic, with zero real provider requests, live grants, account probes, or deployments.
