# Phase 2B2 — B3 managed proposal transport and combined qualification

## Scope and starting state

Starting branch and HEAD matched the request:
`integration/mvp-foundation`,
`f176556efb0dfc29e5dd7670735f5a16908010eb`, with a clean tree.
The required baseline full suite passed **753 tests**. Installed observations
remained Codex CLI **0.153.4**, kernel **7.0.0-30-generic**, systemd user manager
**259.5-0ubuntu3.4**, and the approved `/usr/bin/bwrap` **0.11.1**.
The A, B1 and B2 reports were read. Their reports and failed observations remain
unchanged; all 367 B1 and 139 B2 indexed files were hash/size verified unchanged.

This checkpoint connects the existing managed job to the complete internal
candidate-proposal path. The demonstrated generator is a deterministic fake CLI.
Installed native probes invoke only the pinned sandbox helper. **Real model/API
calls: zero. Checkpoint C: not authorized or run.** No live read-only smoke,
account-store inspection, production profile, supervisor cutover, assigned worker
branch, completed WorkerOutput, review or DONE transition is introduced.

Combined eligibility is limited to an explicitly designated deterministic fixture
executable. Authenticated generation remains blocked because the account/runtime
mapping has not been established. Native remote schema acceptance and model-written
edits remain untested. Qualification does not supply permission for a live call.

## Exact integration

`prepare_candidate_proposal(..., managed=True)` preserves the existing genuine
configuration loader, resolver, selected target, environment builder, snapshot
persistence, gateway and proposal request. It creates a `ManagedProcessRunner`
under candidate authority and requires a separately supplied fresh runtime path.
The existing `prepare_codex_runtime` creates and binds that root. The ordinary
offline caller remains available under its historical semantics; its default
candidate qualification still refuses dispatch. No required managed invocation
falls back to `LocalProcessRunner`.

The new facade implements only the operations consumed by the shared CLI
transport: start, poll, cancel, native-session recording, terminal result and
transport-evidence publication. It uses `ManagedJob` for service creation,
reservation, release, identity, effective properties, observation and teardown.
There is no second spawn outside or inside an outer wrapper. The existing trusted
launcher executes the target with `execve`, retaining the launcher's verified PID
as the actual target PID. The systemd-run client's result is not the target result.

The proposal adapter continues to construct the existing `codex exec` argv and
candidate-proposal schema. In the fake demonstration that argv reaches only the
hash-bound generated fixture executable. The installed Codex binary is used only
with the native sandbox helper and contained exact-candidate checks. There is no
turn/start, resume, replacement invocation, API fallback or model retry.

## Input, streams and native identity

`ManagedJob.start(..., stdin_path=...)` binds a protected regular prompt file of
at most 65,536 bytes by absolute path, device/inode, owner, mode, size and SHA-256.
The launcher independently verifies those facts, opens the file once, retains
that descriptor across the release gate, and presents it as stdin. It receives
the exact persisted prompt, with regular-file EOF and no unrelated pipe writer.
The controller verifies the binding again before release. No shell text is used;
input metadata contains no credential values.

The manager/launcher diagnostic channel stays separate from target stdout and
stderr, including an exec failure. Only target stdout feeds the existing
`CodexJsonlParser`. The native final-response file remains a separate artifact.
The launcher records stdout/stderr device/inode identities before release.

The managed branch of `_execute_cli` reads protected logs in at most 64-KiB
chunks, tracks offsets, checks both streams against the existing output limit,
and detects replacement, truncation and changes to already consumed content.
The existing parser retains partial UTF-8 and partial JSONL lines, bounds records
and total parsed bytes, preserves unknown-event behavior and validates native
terminal-turn semantics. A final drain includes a final line without a newline.
Progress events do not need to satisfy the terminal proposal schema.

Malformed/oversized output or an evidence callback failure stops the exact
managed job. Failed raw output is retained, including a triggering write beyond
the monitored limit; the file monitor is not described as a kernel file-size
quota. Earlier successful-looking events cannot repair the failure. Replacement,
truncation and rewritten-prefix regressions reject the resulting transport.

Native thread identity is published additively in `native-session.json`, bound
to managed intent, target PID and managed identity digests. It is visible while
the target/job still runs. The terminal process journal and transport record retain
that identity; the immutable configuration snapshot is not modified. These IDs
are evidence only, never permission to resume.

## Completion and evidence ordering

Before service creation, the immutable proposal intent binds the genuine
snapshot, source/task hashes, selected target, exact command, prompt/schema/
context/policy/qualification artifacts, topology, required managed execution and
runtime-root binding. The exclusive provider spawn claim and managed operation
reservation prevent another start. The existing `on_intent` callback persists
candidate-side managed authority before the launcher can be released.

Release rechecks assigned source bytes, snapshot/artifact links, cancellation and
request-specific qualification. The manager verifies UMask=0077, Type=exec,
ExitType=cgroup, KillMode=control-group, Restart=no/NRestarts=0, Delegate=no,
SendSIGKILL=yes, and the exact requested runtime/stop limits. Initial and terminal
observations retain boot, UID, InvocationID, cgroup identity, actual PID and start
identity. Raw launch observations are retained even when validation rejects them.

Target exit, a successful native terminal turn and whole-job completion remain
separate. A detached child keeps the managed job pending after the main target
exits. A retained `target-exited-job-running.json` observation demonstrates that
state; neither a zero target exit nor PGID emptiness releases capture.

The adapter carries the remaining invocation budget into managed launch and
polling. Waiting does not restart a full runtime budget. Manager duration text is
compared exactly using its minute/second representation: 90 seconds is
`1min 30s`. On gateway timeout, rejection is persisted before a bounded cleanup
wait; late adapter completion cannot publish an accepted proposal over it.
Cancellation is checked again before proposal publication.

Only a known successful target exit, successful verified managed completion,
successful native terminal turn, final stream drain, valid proposal, matching
authority artifacts and clean bound-runtime postflight permit capture. Receipt,
transport and native-session artifact hashes are linked in the proposal result.
Target logs and the final response are synchronized, and the proposal owner keeps
the manager reference until the proposal-result artifact is durable (or the
invocation has failed). The real proof records the reference still held at that
publication boundary before releasing it.
The existing capture/admission/finalizer/check gates independently verify them.
The immutable proposal's managed requirement prevents fallback even if both
candidate-side managed records and the journal's managed marker are removed.

Known-identity failure before release attempts an exact-job terminal receipt and
retains uncertainty. Missing identity/unit information is never successful
teardown. Controller recovery uses only the B1 exact recorded job and expected
intent/identity hashes, stops without redispatch, and preserves uncertain outcome.
The completion validator can inspect negative probe receipts explicitly; capture
continues to require its default successful-completion validation.

## Runtime and account-home mapping

The parent PATH remains exactly `/usr/bin:/bin`; the pinned native executable and
approved Bubblewrap identities are checked. The service requests and verifies
creation_mask=`0077`. No controller/global umask or login configuration changes.
The B2 runtime policy and strict helper-reference validator are reused unchanged.
Postflight inventory runs only after verified job termination, and capture checks
the same runtime binding again. Failed output is not chmodded, deleted or repaired.

The demonstrated parent HOME is a generated private fixture home. Parent
CODEX_HOME is a different, fresh designated native runtime root. Model-command
HOME/TMPDIR/XDG values remain the existing scratch locations from the candidate
permission profile. Source, scratch, runtime and authority remain separate.
The native helper generated the same four approved arg0 aliases and one regular
lock file, with zero inventory findings. The fake CLI's runtime is empty, as
expected; its empty runtime is not evidence about native bootstrap behavior.

The future authenticated parent policy normally uses the account home. The current
supported CODEX_HOME mechanism also determines where native bootstrap runtime
and account state are found. No independently supported authenticated runtime
placement has been demonstrated here. Setting CODEX_HOME to this empty probe root
does not prove account availability. No real auth store was copied, opened,
hashed, printed or scanned, and the entire account home was not inventoried.
The evaluator therefore refuses authenticated/native generation. Resolving this
mapping and qualifying the corresponding actual account/topology policy is a
prerequisite for any separately authorized live writer.

The real proposal instructions now require preservation of each assigned file's
mode, including atomic replacement. In-place and explicitly mode-preserving
atomic fixture edits pass. A default atomic replacement remains 0600 and fails
capture; a 0644-to-0755 change fails admission. A new 0644 unowned file also fails
admission. Orchid does not normalize any of these candidates.

## Evidence levels and demonstrated candidate

Ordinary pytest regressions use labelled fake manager/stream observations. They
test parser boundaries, finite input, callback cleanup, evidence mismatch,
runtime substitution, minute-formatted deadlines and default refusal. They are
not host qualification.

Actual managed transport probes use real transient user services with generated
JSONL. Native probes use the pinned sandbox helper through that same transport,
runtime preparation, parent environment and evidence path. Source editing and
generated authority/home read denials execute inside the unchanged candidate
permission policy. Cancellation and timeout after native events retain verified
negative receipts and clean native runtime inventories. The complete B1 process
evasion catalogue and B2 scanner architecture audit were not repeated.

The principal complete proof uses genuine configuration/snapshot preparation,
gateway, proposal entry point, managed transport, parser/session journaling,
managed receipt, runtime/authority checks, capture/admission, trusted Git
finalization, exact-object verification and real contained required/independent
checks. Neither admission nor finalization nor those checks is mocked. Only
fixture availability/account observations and generator/session/usage/model output
are simulated. Fake token counts are not real measured consumption or cost.
The fake CLI is not used as evidence of native filesystem isolation; those
observations come from the separate installed sandbox-helper probes.

The demonstrated candidate is
`5944137644feb06889b506c7b1c29d5c63beb51e`, tree
`48b6f51b1e41658ca51fb930351c1530b8479dbd`, based on
`fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`, at
`refs/orchid/candidates/TS-0001/proposal-test` in the disposable proof repository.
The two changed files are `greeting.py` and `test_greeting.py`. Orchid's finalizer
created the commit. Exact parent/tree/blobs/modes/ref/protected-checkout checks
passed. The existing QualifiedFixtureRunner passed both the required editable
unit suite and the independently authored six-case acceptance check on that exact
candidate; `tests_passed` is true for these contained observations.

Principal final proof:
`/home/<USER>/.local/state/orchid/p2b2-b3-20260908/final3/full-good/run/authority`.
Its `managed-proposal-proof.json` retains the candidate receipt, exact-object
verification, contained check observations and reference-release observation.

| Principal identity / observation | Value |
| --- | --- |
| Genuine snapshot | `cfgsnap-v1-cd0aac1fe016d6080f33ad684eb2f83284ad4fbb7e4a989507021bbb5a000a31` |
| Source manifest | `03db99b11578636118ba883c05472f394d65e38bf80512fb9af5bcb7bac08d81` |
| Actual target PID | `2111970` |
| Managed InvocationID | `3597b8ce6cc843dd85014eab4d1c24a8` |
| Managed completion digest | `6ef08194986e7fe0c5691ca67d8a7d1171815bb07065bfb7f2d1b79d15b0f06e` |
| Exact prompt | 1,895 bytes; SHA-256 `5f85339b61776594804e73f54fd531066a2256b4bafae336b19d216d433d2ee3` |
| Native session | `fake-proposal-नमस्ते`, explicitly simulated and retained before completion |
| Provider authority postflight | 34 files / 319,125 bytes / zero findings |
| Fake runtime postflight | Empty, zero findings |
| Reference-release observation | Completion, transport and proposal result recorded while reference still held |

The unchanged candidate policy digest is
`f9797f12758168b19a8ba0a9bedfc3eecab2120a53c449674cf77f7df3d47230`.
The B2 private-runtime policy digest remains
`f72b4c098732799e4174dba4d265c50710c89161d786f4378bd0c421f6a84e8c`.
The pinned native binary digest is
`56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`;
approved Bubblewrap remains
`0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0`.

## Failure coverage and retained observations

All paths below are under
`/home/<USER>/.local/state/orchid/p2b2-b3-20260908`.
The five current qualification inputs are `final3/transport-good-final`,
`final3/native-good-final`, `final3/transport-child`, `final3/transport-cancel`,
and `final3/transport-timeout`. Their recorded implementation bindings match the
committed implementation. The full failure matrix is retained under `final2`;
the affected durability/receipt cases and positive path were rerun under `final3`.

| Exercised case | Actual disposition |
| --- | --- |
| Empty, Unicode and maximum-size stdin | Trusted-launcher regressions delivered exact bytes and EOF; FIFO/link/unsafe/oversized sources rejected. |
| Split UTF-8/JSONL, unknown progress, final line without newline | Existing parser handled incremental input and final drain without duplicate terminal events. |
| Large stdout and stderr | `final3/transport-large-both` succeeded with roughly 100 KiB on each separate stream. |
| Malformed JSONL / excessive stdout / excessive stderr | Final transport probes stopped their exact jobs and retained cancelled receipts and failure evidence. |
| Successful-looking terminal event followed by target exit 7 | Full proposal rejected with process failure; no candidate ref. |
| Zero-exit target with detached child | Managed transport recorded target exit while populated=1; successful completion/capture waited for the whole job. Full candidate case then passed contained checks. |
| Cancellation after terminal event | Proposal/transport cancelled, with no accepted candidate. Native-helper cancellation was also observed with clean runtime inventory. |
| Cancellation before release | Exact known job stopped; release absent, no native target execution, verified uncertain receipt retained. |
| Deadline | Managed timeout receipts retained; native-helper timeout inventory also passed. Earlier successful-looking output was not accepted. |
| Controller interruption | `final3/controller-loss`: generated controller exited 23 after early session evidence; exact-job B1 recovery recorded uncertain. Repeated recovery refused with `terminal_already_recorded_no_redispatch`. |
| Missing / borrowed / altered / stale receipt | Full proposal rejected. Intentional tamper fixtures retain the original receipt separately. |
| Runtime-root substitution / unsupported runtime link | Postflight rejected `runtime_binding_changed` / `unexpected_runtime_link`; no repair or normalization. |
| Prompt, schema, source manifest, native final output tampering | Full proposal rejected; no candidate ref. |
| Completion callback failure | Exact job teardown retained; proposal remained uncertain/rejected. A valid-looking receipt did not authorize capture. |
| Remove both managed records and strip journal marker | Current full gateway path still rejected capture with `candidate_managed_intent_missing`, from the immutable proposal requirement. |
| Default 0600 atomic replacement | `candidate_mode_unsupported`; no candidate. |
| Unauthorized executable-bit change | Admission rejected `mode_change_unsupported:greeting.py`. |
| New 0644 file | Admission rejected addition, outside-owned-scope and claim mismatch violations. |
| Replay | Every full matrix case refused a second invocation. |

The full matrix included 20 cases, followed by five final durability cases.
Read-only postflight checked all **25** fixture tasks: DRAFT, zero reviews,
zero supervisor actions, unchanged main/HEAD at the pinned base. All **20**
negative cases had no candidate ref. The five positive demonstrations retained
only their trusted candidate refs. No assigned worker branch was published.

Postflight used only unit names from this checkpoint's recorded intents:
**61 owned units were non-running**. Four owned failed-unit metadata entries were
cleared only after durable non-running observations. Unit absence/non-running
postflight is not substituted for a qualification or capture receipt.

Preparatory observations remain retained: a generated fixture import-path error;
a qualification check before scratch materialization; short deadlines exhausted
under filesystem-sync latency; a target/child job that completed but whose old
30-second gateway budget expired during evidence publication; pre-release timeout;
and the 90-second manager-duration text mismatch. The short/partial attempts were
not counted as successful containment observations. Fixes used fresh bounded
non-model fixtures. No failed runtime output was repaired, and no model attempt
was retried. Historical A/B1/B2 reports and their failed observations are intact.

`docs/phase2b2_managed_proposal_integration_evidence.json` indexes **2,207** retained
files by exact size/SHA-256 (**5,068,716 bytes** total), including preliminary and
intentional-failure artifacts, final probe receipts, candidate manifests, output
logs, principal persisted database, lifecycle checks and owned-unit postflight.
Every indexed hash/size was verified. Runtime symlinks were not followed and the
native executable was not recursively scanned through helper references.

Reproduction entry points are `tools/probe_managed_transport.py` and
`tools/probe_managed_proposal.py`, with `PYTHONPATH=src:.` and fresh absolute output
roots. The latter consumes the five matching non-model probe records and creates
an exact-executable fixture grant; it does not issue a production grant. The
retained grant expires after one day and current invocation paths are checked
separately rather than reusing an old runtime identity.

Changed production files are `execution/process/managed.py`,
`execution/process/managed_launcher.py`, new `execution/process/managed_transport.py`,
`execution/candidate_proposal.py`, `execution/candidate.py`, and provider modules
`codex_cli.py`, `codex_proposal.py`, `codex_qualification.py`, `gateway.py`, and
`proposal.py`. Five test files cover the new and preserved boundaries; the two
probe tools and this report/evidence index complete the checkpoint. Existing
permission rendering, runtime scanner, finalizer and contained check runner were
reused, not replaced.

## Qualification and stopping point

The request-specific evaluator requires the candidate operation and subscription/
local-account/no-API-credentials policy; current native/Bubblewrap identities;
manager version, effective properties and transport/launcher implementation
hashes; UMask/runtime/candidate policy; each materialized runtime identity and
source/authority/scratch/home topology; probe-suite identity and expiry; and
matching real transport, native, detached-child, cancellation and timeout receipts.
The successful scope binds one generated fixture executable by exact path/hash.
Absent, expired, mismatched, historical read-only or incomplete evidence refuses
dispatch. A native executable cannot borrow that fixture grant.

Non-model fixture qualification and the complete candidate path are demonstrated.
Authenticated account/runtime prerequisites remain unproven; live proposal
schema/model behavior remains untested; Checkpoint C authorization is not granted
by this checkpoint. No production routing or automatic real-provider entry point
is enabled.

| Final gate | Result |
| --- | --- |
| `PYTHONPATH=src python -m pytest -q` | **803 passed** |
| `PYTHONPATH=src python -m pytest -q tests/providers` | **393 passed** |
| `PYTHONPATH=src python -m pytest -q tests/execution` | **157 passed** |
| `PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py` | **11 passed** |
| `git diff --check` | passed |

Commit subject: `feat(codex): integrate managed candidate proposal transport`.
The commit hash is reported after committing, avoiding a self-referential hash
here. No push, reset, rebase, main merge, software upgrade/install, host-security
change, frozen-contract change or database migration. Zero real model/API calls.
