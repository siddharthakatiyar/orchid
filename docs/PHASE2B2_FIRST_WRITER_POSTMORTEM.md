# Phase 2B2 C1 — First writer postmortem and offline corrections

Date: 2026-09-15. **No additional real provider/model dispatch. The consumed
family allowance remains zero.** This checkpoint explains the retained failure,
adds a narrow prompt correction and diagnostic linkage, and exercises offline
regressions. It does not salvage the failed source or authorize another attempt.

## Verified starting point and historical evidence

Branch `integration/mvp-foundation`, starting HEAD
`9e48af2d4a6942e85c37f2a598a1c4049104c668`, required implementation ancestor
`9c9b1929c89f7ebdb810f6eaf1d57e317aa5e42a`. The initial tree was clean.
Installed CLI: `codex-cli 0.153.4`; kernel: `7.0.0-30-generic`.
The baseline passed **961 tests in 820.52 seconds**. The original implementation
files remained unchanged while the baseline ran.

All 77 immutable files and three dependencies in
[the successor-trial index](phase2b2_restricted_successor_trial_evidence.json)
were hash/size-verified before analysis. This includes the emitted prompt, schema,
snapshot, permission configuration, managed launch/identity/transport/session and
completion evidence, original source observations, and closed family records.
The indexed source and unexpected directories were inspected without edits,
removal, mode normalization, capture, execution or finalization.

The retained outcome remains: operation `checkpoint-c-20260912-001`, one dispatch,
`proposal_gateway_timeout`, no completed turn or final `candidate-proposal/v1`,
known timeout teardown and failed account-runtime disposition. No candidate tree,
commit, ref, trusted-finalizer provenance or real candidate test result exists.
The original report and all authorization/reservation records remain unchanged.

New evidence root:
`/home/<USER>/.orchid-writer-postmortem-20260915`.
Controller logs and observations are under `observations/`. See
`observations/historical-timeline.json` and
`observations/historical-publication-times.json`. The latter
is a new read-only observation of the retained SQLite artifact publication table;
the database was not represented as an original immutable indexed file. Its
current bytes are hashed in that observation. No database write was made.

## Timeline and clock limits

Controller times below are UTC wall-clock values from retained records or their
publication table. Native JSONL carries sequence but **no event timestamps**.
Manager monotonic microseconds are kept separate. Filesystem mtimes are not used
to infer precise ordering or phase durations.

| Phase | Observable fact |
| --- | --- |
| Snapshot | Created 12:45:40.725479 |
| Public dry-run | Record time 12:45:54.790854; publication 12:45:54.846262 |
| Dispatch context | Record time 12:45:56.772677; publication 12:45:56.960478 |
| Gateway/adapter deadline creation | Exact timestamps unrecorded; code starts the gateway wait around adapter submission and the adapter's monotonic 90-second deadline at invocation entry |
| Proposal intent publication | 12:45:58.748780; includes exact prompt/schema/configuration and command hashes |
| Family reservation | Reserved 12:46:01.967785; publication 12:46:02.062688 |
| Managed intent | Created 12:46:02.119250; publication 12:46:02.277474; runtime limit 84 seconds |
| Service start | Manager monotonic `1043147525066` microseconds; no invented UTC conversion |
| Release authorization | 12:46:04.528990; the actual target release follows this check, but its exact timestamp was not recorded |
| First native/session event | Stream line 1: `thread.started`, session `<CODEX_THREAD_ID_4>`; time unmeasured |
| Native bootstrap/turn | Lines 2–3: feature warning and `turn.started`; not terminal failure |
| First observed remote progress | Line 4: structured-looking `agent_message`; still progress, not final output |
| Source read command | Lines 5–6: `stat` and `sed` for the three assigned/readable files, exit 0 |
| Further progress and edits | Lines 7–9: progress then start/completion of updates to `greeting.py` and `test_greeting.py` |
| Voluntary test command | Lines 10–11: shell command beginning `PYTHONDONTWRITEBYTECODE=1 python -m unittest -v`; `python: command not found`, exit 127 |
| Last observed native activity | Completion of that failed command; no later event, final proposal or usage |
| Target exit | Manager monotonic `1043231740261`; `Result=timeout`, SIGTERM status 15; 84.215195 seconds after service start |
| Verified whole-job completion | Receipt finished 12:47:26.696949; publication 12:47:26.840011 |
| Account-runtime failure publication | 12:47:26.964320; `runtime_inventory_unavailable` / `managed_timed_out` |
| Gateway durable rejection | Published 12:47:27.122431; exact deadline-expiry instant was not recorded |
| Successor disposition/outcome | Disposition time 12:47:27.133294; outcome publication 12:47:27.260287 |
| Later forensic publication | Original topology observation 13:01:52.513321; conditional outcome 13:02:42.023118; these are later observations, not native event times |

## What caused rejection, and what remains unknown

The manager's configured hard runtime **did expire**, and its terminal timeout
and cleanup were recorded before the gateway's durable rejection publication.
The externally returned reason was the outer gateway timeout. Exact clock samples
of both timer decisions are absent, so their firing instants cannot be ordered
more finely than the retained evidence permits. A complete proposal was genuinely
absent from the retained final-output location and stream; the two structured
progress messages are not a missed terminal response.

The adapter starts its 90-second deadline before request verification, preflight,
source inventory, qualification, durable input/intent writes, revalidation and
reservation. It passes the remaining duration to `ManagedProcessRunner`, which
floors it to whole seconds for the manager's runtime property. An 84-second launch
limit therefore reflects approximately five to six seconds already spent in the
adapter plus subsecond rounding; it is not a second independent 90-second budget.
The exact subphase breakdown is unmeasured. The 2.409740 seconds between managed
intent creation and release authorization includes further launch/revalidation
work inside the manager's running interval; it is not measured remote latency.

The retained code has synchronous bounded stream reads, evidence verification,
account-helper observation and durable publication. These execute while the outer
deadline runs. The live evidence cannot assign a duration to any particular scan,
fsync or poll, nor show a blocking polling defect. The new scaled replay verifies
remaining-budget propagation and prelaunch expiry without waiting 90 seconds.
Cancellation observed during stream/session processing is handled before the next
poll. No demonstrated timer defect justified changing deadline semantics.

The last command had finished, but no later native event says whether the model
was thinking, waiting on a remote response or preparing another action when the
job ended. Unmeasured remote delay remains possible. No particular extra duration
can be claimed sufficient. The optional failed test consumed some work, with
unmeasured latency, but is not established as the sole timeout cause.

Account-runtime rejection is the expected failed-outcome branch: a verified
`managed_timed_out` receipt does not enter successful inventory acceptance. The
retained attributed live helper inventory had zero findings. There is no separate
observed unsafe-runtime finding in that disposition. Successful cleanup never
substitutes for successful proposal/account-runtime completion.

## Installed native directory lifecycle reproduction

Pinned executable:
`/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex`.
SHA-256: `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`.
No upgrade, rebuild, patch or real-account scan occurred.

`tools/probe_writer_metadata.py` uses the existing managed runner and native
`sandbox` entrypoint, fresh private HOME/CODEX_HOME, a fresh no-Git source, exact
candidate permission-profile construction and generated sentinels. Each proof
retains command/configuration hashes, runtime binding, host and in-sandbox
observations, managed identity/completion and strict runtime/authority/scratch
postflight. The command does no mkdir, Git or configuration operation.

Positive controls verify source reading, scratch writing, denial of generated
private-home and authority reads, and execution of `/usr/bin/python3 -I -B -S`.
It observes metadata and only waits on a bounded controller gate. `/usr/bin/python3`
works; `python` is absent from the explicit PATH. In-sandbox mountinfo shows three
read-only tmpfs mounts at mode 0555 on different devices from the host directories.

| Fresh case | During execution on host | After verified teardown |
| --- | --- | --- |
| Prepared, no native launch | All three paths absent | Absent |
| Normal gated completion | Three empty 0755 directories | All removed; succeeded |
| Cancellation after positive controls | Three empty 0755 directories | All removed; cancelled |
| 20-second managed timeout | Three empty 0755 directories | All removed; timed out |
| Normal completion, command ignores SIGTERM | Same | All removed; succeeded |
| Timeout, command ignores SIGTERM | Same | All removed; timed out |

A separate first six-second timeout fixture expired in pre-release checks and
never reached the command. It is retained as a failed startup with known teardown,
not counted as a successful containment/lifecycle observation. The later probe
used a fresh root and a 20-second non-model limit; no existing limit was extended
while running. Future regressions use that bounded limit. The command exit and
verified whole-job terminal state were observed together after polling; no false
claim of a separately timed intermediate cleanup observation is made.

Thus **native sandbox setup creates the three paths during these commands**, and
normal completion removes them. The tested timeout/cancellation paths also removed
them, even with the additional termination-resistant command control. The
historical persistent leftovers were **not reproduced**. No successful-path source
compatibility problem was demonstrated. These standalone sandbox probes differ
from the historical generation session's internal tool path; they do not prove
who left the historical directories or that the model authored them.

The upstream [issue #31599](https://github.com/openai/codex/issues/31599) reports a
related killed-helper leak on 0.143.0. Current
[bwrap source](https://github.com/openai/codex/blob/main/codex-rs/linux-sandbox/src/bwrap.rs)
and [synthetic-target cleanup](https://github.com/openai/codex/blob/main/codex-rs/linux-sandbox/src/linux_run_main.rs)
provided investigation leads, not evidence of installed 0.153.4 behavior. No source
exemption, directory-ignore rule, cleanup service or permission relaxation was
implemented. Original directory attribution remains unknown.

## Prompt and timeout diagnostic corrections

The actual old emitted prompt allowed optional editing-time tests but did not name
the available interpreter. The new **emitted** proposal prompt identifies
`/usr/bin/python3` and the absence of `python`, states that Orchid performs required
checks after trusted finalization, and directs a structured proposal after the
authorized edits when no editing-time command is explicitly required. Explicit
mandatory command obligations are preserved. It still requires existing modes,
no report/cache/control files, and truthful reporting of commands/tests actually
run. No solution or independent acceptance program was added. Required test argv
and independent acceptance remain unchanged. The emitted-artifact regression
checks the actual adapter path and the existing interpreter capability fact.

The native session already existed in `native-session.json`, the process journal
and `transport.json`. The gateway's timeout path discarded the late adapter return
and constructed an empty failure result. It now obtains only verified diagnostic
fields through the adapter after bounded teardown finishes. The new read-only
helper verifies the existing managed-intent and completion records, exact operation,
snapshot/source, job identity, session record and hashed stdout/stderr. Re-parsing
the bounded actual stdout must produce the same session ID. It reuses the existing
session artifact as the diagnostic reference; no new resume primitive is added.

Missing, borrowed, malformed, oversized, linked or changed evidence leaves the
session unavailable. A late success or cleanup receipt cannot change durable
rejection, return a proposal, enable capture or infer usage. If teardown does not
finish within the existing bound, status remains uncertain and the helper is not
used against a running stream. No historical outcome or receipt was rewritten.
No future instrumentation is presented as a measurement of the September 12 run.

## Future budget recommendation — not applied

Recommend a **180-second end-to-end proposal limit** for one separately authorized
future trial, with the existing finite cleanup bounds, single invocation and no
progress-based extension. This is a conservative experimental allowance, not an
optimal timeout inferred from one run and not a promise of completion. The prior
90-second limit included repeated controller checks and publication; optional
model test work can now be avoided. Remote latency and the final proposal latency
remain unmeasured. No timer implementation defect was established, and increasing
the allowance does not resolve unknown historical directory attribution.

The smallest justified next action is review of this checkpoint and an explicit
owner decision on a **separate second-trial authorization**, including its budget
and controller authorization mechanism. The current consumed family and its
one-time successor cannot be reused, refunded or reset; choosing another path or
invocation ID is not authorization. Before any future dispatch, the proposed limit
must be committed and bound to the new request/snapshot, with current non-consuming
native/account prerequisites and code-bound offline proof. That future request is
not prepared or authorized here. The original configured 90-second limit is
unchanged. No model/provider/reasoning-effort change or benchmark is proposed.

## Offline proof and regressions

Five affected combined transport proofs were refreshed through the existing
non-generation tool: transport success, native sandbox success, target exit with
child teardown, cancellation and timeout. All expected dispositions passed with
zero runtime/authority findings and the current **21-file** proposal code binding,
including the new diagnostic helper. Historical proof hashes/expiry were not
rewritten. Unaffected account, writer-lifetime and authorization mechanisms were
not reopened; the pipeline below uses its existing generated account fixture.

The full fake-generator pipeline was rebuilt and successfully reopened. Only
generator/session/usage output is simulated. Native-contained edits, capture,
admission, trusted finalization, exact-object verification, required contained
checks, independent acceptance and integrated postflight are real and fresh.
Proof: `final-offline/offline-proof.json`, canonical digest
`747e9e948b938a7e8293ac47818bbb8e8950969c56453ecf42714957b3d1b999`.

| Fresh case | Required check | Independent acceptance | Per-check HOME/CODEX_HOME inventories | Acceptance |
| --- | --- | --- | --- | --- |
| Good greeting | Passed, exit 0 | Passed, exit 0 | Zero findings for both checks | Accepted |
| Weakened tests | Passed, exit 0 | Failed, exit 1 | Zero findings for both checks | Rejected |
| Complete fake-generator pipeline | Passed, exit 0 | Passed, exit 0 | Zero findings for both checks | Accepted |

All six checks retained verified cleanup, unchanged test-view identities, clean
authority/scratch scans and linked completion evidence. The final reopening scans
covered 147 files across the three offline authority roots and generated safe
status authority. The separate reproduction/transport scans covered 225 files
across 12 explicit authority roots, including the failed-start fixture. No helper
reference was recursively followed or treated as an ordinary authority file.

The fresh fake pipeline candidate is commit
`5944137644feb06889b506c7b1c29d5c63beb51e`, tree
`48b6f51b1e41658ca51fb930351c1530b8479dbd`, ref
`refs/orchid/candidates/TS-0001/proposal-test`, provenance
`orchid_trusted_finalizer`. These deterministic object IDs may match earlier fake
fixtures; the fresh test-view digest is
`a935c2d69659454edd2283f97f2ea0d0b0c22e60ec5ce4999b3b80244043616a`.
They are not a model-authored result and do not salvage the failed live candidate.

New regressions cover partial edits without a final proposal; progress that looks
complete but is not terminal; remaining deadline and elapsed prelaunch work;
cancellation during stream processing; valid/missing/borrowed/tampered session
linkage; late completion after rejection; cleanup without capture authority;
unreported usage; repeated invocation rejection; actual emitted prompt/capability
facts; strict rejection of each empty metadata directory; and actual normal versus
timed-out native metadata cleanup. Existing family single-use tests remain in the
provider gate. The focused new/provider-transport tests passed **38 tests in
10.58 seconds**. New native regression fixtures remain available for inspection.

## Final gates, preservation and checkpoint

| Gate actually run | Result |
| --- | --- |
| Full suite | 988 passed in 1306.69 s |
| Providers | 556 passed in 132.60 s |
| Execution | 179 passed in 1171.82 s |
| Truth slice | 11 passed in 5.72 s |
| `git diff --check` | Passed |

The longer full/execution wall times include observed filesystem journal waits
in these verification runs; they are not retroactive timing measurements of the
failed writer. No implementation changed after these gates and fresh proofs began.

Final preservation checks verified all 80 original indexed references, the exact
controller record set, and the failed source's bytes, modes, device/inode identities
and directory entries. The three historical empty directories remain untouched.
The new [C1 evidence index](phase2b2_first_writer_postmortem_evidence.json) binds
the new observations, test logs, authority records, current code and proof references.
Controller observations/logs are a separate strict regular-file scan scope; native
runtime roots retain their existing inventory rules. Mutable SQLite files are
included in the authority scans but excluded from immutable file references.
Source/test-view and Git-object handling remains with the existing candidate
protocol. No persistent real account state was traversed.

The implementation/report checkpoint is the commit introducing this report, with
subject `fix(codex): preserve failed proposal diagnostics and clarify toolchain`;
its exact hash is returned with the task result. Finish clean on
`integration/mvp-foundation`, with no push. **Zero additional real provider
dispatches; allowance still zero.** No live grant, successor, refund, reservation
reset, resume, salvage, assigned-branch publication, completed WorkerOutput, review,
integration, DONE or next phase was performed.
