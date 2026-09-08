# Phase 2B2 — B1 managed invocation boundary (non-model only)

## Outcome and scope

Implemented an **optional, non-production systemd user managed-job backend** and
exercised its lifetime boundary with generated processes and the actual pinned
Codex candidate sandbox. The manager kept detached writers in the invocation's
cgroup, including the previously retained `CLONE_UNTRACED` counterexample.
Normal completion, timeout, cancellation, and loss of the original controller
were exercised. Recovery preserved uncertainty after controller loss. The
existing capture/admission path accepted a generated editor only with a bound
managed-job completion record. A fake proposal regression rejects capture when
that required record is missing.

**This is not full Checkpoint B qualification. No model/API calls occurred, and
Checkpoint C did not run.** `CodexCliAdapter.qualify_proposal` still returns
`codex_candidate_proposal_unqualified`. The full proposal adapter has not been
wired to or qualified with this backend. Runtime inventory remains a separate
failed gate. No production routing, completed WorkerOutput, review, assigned
worker branch, main advance, or DONE transition was enabled.

Starting branch/HEAD matched the request, with a clean tree:
`integration/mvp-foundation`,
`62c7390bf9d528ed614522a7e91b78078461b0e5`.
Baseline: **688 full-suite tests passed**; `git diff --check` passed. Both prior
B2 reports were read. Proposal parsing, finalization, the passing read-only
model smoke, and ContextProvider boundaries were not redesigned or repeated.

## Existing user-manager capability

The actual user-manager interface was accessible for UID 1000. It reported
`Version=259.5-0ubuntu3.4` and
`ControlGroup=/user.slice/user-1000.slice/user@1000.service`.
`/sys/fs/cgroup` is unified `cgroup2fs`. Installed executables:

- `/usr/lib/systemd/systemd`
- `/usr/bin/systemd-run`
- `/usr/bin/systemctl`

All three report systemd 259, package `259.5-0ubuntu3.4`. `systemd` was not on the
shell PATH; the installed daemon executable was inspected by its exact path.
Installed help, the local `systemd.service(5)` / `systemd.kill(5)` manuals, and
manager introspection for `RefUnit` / `UnrefUnit` were used. No manager environment,
broad unit inventory, real auth store, or broad process inventory was dumped.

The authorized prerequisite transient service was accepted with Type=exec,
ExitType=cgroup, KillMode=control-group, Restart=no, SendSIGKILL=yes, a 10-second
runtime limit and 2-second stop limit. Its invocation ID was
`ff6cd19653b6463fbabe22e985039cc2`. Its retained final properties were saved before
stopping that exact unit. The non-writable login-session cgroup from the previous
attempt did not prevent use of this existing user manager.

`tools/diagnose_user_manager.py OUTPUT` is the reproducible read-only prerequisite
check. It uses one normal user-manager channel, bounded commands, and no alternate
connection attempts. No missing deployment capability was found here. It reports
an inaccessible existing user manager as a prerequisite failure without changing
permissions, starting daemons, or enabling linger.

## Implementation and creation-before-target proof

`src/execution/process/managed.py` adds `ManagedJob`, the narrow `UserManager`
interface, immutable private records, completion validation and exact-job
recovery. It reuses canonical JSON, trusted file reads, process identity helpers,
`ProcessResult` and existing process-journal conventions. The ordinary
`LocalProcessRunner` is unchanged. The backend is imported explicitly; it is not
a replacement runner installed in the provider route.

Before asking systemd to create a unit, Orchid persists the launch intent and an
exclusive operation reservation in the controller's artifact namespace. The intent
binds operation ID, nonce, exact requested unit name, argv/environment/cwd hash,
trusted launcher hash, snapshot/source references when supplied, creation time,
relative manager runtime/stop deadlines, and stop-without-redispatch recovery
policy. The optional trusted `on_intent` callback persists the candidate-side
immutable artifact before service creation. A second start, including changing
only the output directory in the same namespace, cannot reuse that reservation.

The transient `.service` starts a trusted launcher, which publishes its PID and
cgroup and waits for an external release record. Orchid acquires a persistent
sd-bus `RefUnit` reference and verifies the actual unit's properties, InvocationID,
ControlGroup, ExecMainPID and start timestamp before releasing the target. It
records UID, boot ID, cgroup device/inode, PID/PGID and process start ticks. The
launcher then uses `execve`; its PID becomes the target PID. This is never the
PID of the short-lived `systemd-run` client. The target is born inside the managed
boundary, rather than moved into it after it could fork.

Effective required properties are checked, including:

| Property | Required effective value |
| --- | --- |
| Type | exec |
| ExitType | cgroup |
| KillMode | control-group |
| Restart / NRestarts | no / 0 |
| SendSIGKILL | yes |
| Delegate | no |
| RuntimeMaxSec / TimeoutStopSec | exact bounded requested durations |
| RuntimeRandomizedExtraSec | 0 |
| RemainAfterExit | yes, to retain normal completion evidence |

The installed command-line assignment uses `RuntimeRandomizedExtraSec`; the
observed property is `RuntimeRandomizedExtraUSec`. The initial spelling mistake
was rejected by systemd and retained as a failed launch attempt. No ignored
property was treated as supported.

## Environment and native authority

Systemd launches `/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/python3 -I` with the
trusted launcher as an argv entry. The launcher closes extra inherited file
descriptors, opens designated stdin/stdout/stderr, and calls `execve` with the
exact explicit target environment. Manager activation variables and sockets
are not supplied to the target. No shell command string or `shell=True` is used.
The normal host fixture checked exact target environment equality and inherited
FDs; its locale was explicitly supplied because Python can add `LC_CTYPE` itself.

The existing parent environment builder, candidate permission profile and native
sandbox command builder were reused without broadening policy. Native probes used
fresh private HOME/CODEX_HOME directories and generated fake auth only. The pinned
Codex CLI remained 0.153.4 at:
`/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex`,
SHA-256 `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`.
Parent PATH remained `/usr/bin:/bin`; `/usr/bin/bwrap` remained the approved helper.
No systemd setting disabled native sandboxing or globally disabled networking for
the Codex parent.

Actual managed native observations included the pinned Codex executable,
`/usr/bin/bwrap`, native helper processes and `/usr/bin/python3.14` command
processes in the same owned invocation cgroup. Only that cgroup's process files
and the exact resulting PIDs were inspected.

| Actual native probe | Result |
| --- | --- |
| Existing candidate source read/write | allowed |
| Controller authority file read | denied, sentinel preserved |
| Generated host-home/fake-auth read | denied |
| User-manager private socket and session bus socket | denied |
| Root and user-manager cgroup migration control files | denied |
| Ambient manager variables / socket descriptors in command | absent |
| Active generated host loopback endpoint | denied |
| Native command timeout | whole outer job terminated; timed_out retained |
| Native command cancellation | whole outer job terminated; cancelled retained |

Denied cases reached a source-read/start positive control, returned the designated
77 denial code for a permitted errno, and printed the expected denial marker.
Their process outcome is deliberately `failed`, not a claimed successful edit.
Startup failure or arbitrary nonzero exit never counted as denial. For additional
short-command observations, a bounded generated scratch-file gate kept the command
alive while its owned process membership was sampled. That gate is probe-only;
it grants no controller authority. Observed owned identities were checked after
teardown. The actual execution was `codex sandbox`, never a generation turn.

## Lifetime results and completion semantics

The generated lifetime fixtures included ordinary background children, setsid,
double-fork/reparenting, closed stdout/stderr, and the existing x86-64
`clone(CLONE_UNTRACED | SIGCHLD)` regression. No tracer enforced these jobs.
Each recorded generated leader/intermediate/child belonged to the invocation's
managed cgroup. The retained running observations include main exit with
`cgroup.events populated=1` and `SubState=running`: the pending child prevented a
completion receipt. Delayed writes completed before successful whole-job return.
They were not misclassified as late writes merely because the leader had exited.

| Case | Actual job result |
| --- | --- |
| Normal target completion | succeeded |
| Background, setsid, double-fork, closed streams | succeeded after child completion |
| CLONE_UNTRACED regression | succeeded after child completion; no lifetime escape |
| Manager-enforced timeout | timed_out; delayed sentinel absent |
| Explicit exact-unit cancellation | cancelled; delayed sentinel absent |
| Original controller exits after dispatch | manager deadline still enforced; recovered uncertain |
| Abrupt target/launcher PID loss after fork (SIGKILL) | failed; detached child removed; delayed sentinel absent |

The abrupt-loss case killed the service main PID after its generated detached child
started; the trusted launcher and target share that PID across exec. It retained
ExecMainStatus=9 and a failed outcome. This is distinct from loss of the external
Orchid controller.

The unrelated owned control process remained alive during lifetime probes.
Designated timeout/cancellation/controller-loss sentinels were checked beyond
their scheduled write times and stayed absent. Cleanup used only the manager's
stop interface for exact owned unit names; no session scope, slice, unrelated
process or direct `cgroup.kill` was targeted.

Three facts remain separate: the target's terminal exit facts, the whole-job
lifetime outcome, and capture eligibility. `ExecMainCode`, `ExecMainStatus` and
its terminal timestamp are retained even when a zero-exit leader leaves a child
and the eventual job times out. Only a successful whole-job outcome can authorize
capture. A launch that does not establish target identity is uncertain and has
no capture-eligible completion record.

The completion record binds the externally expected intent/identity/initial
observation digests, unit/InvocationID, UID/boot/cgroup, target identity, effective
properties, terminal target facts, teardown basis and original outcome. A live
cgroup must report populated=0 before acceptance. This host usually removed the
empty cgroup immediately; the fallback was the **previously verified, still
referenced unit's manager-observed terminal state with ExitType=cgroup**. The
allowed pairs are active/exited, inactive/dead or failed/failed, with terminal
ExecMain evidence. A missing unit or cgroup path alone is never sufficient.
The reference is released only after completion and process artifacts are durable.
Systemd can retain failed-unit metadata after stop; this is not a populated job.
The host-probe postflight saved those exact-unit failure observations, then used
`reset-failed` for only the 29 owned failed units, after evidence was durable.
No global reset or premature inference from unit disappearance occurred.

Recovery requires the expected intent and identity digests, verifies the exact
known unit and boot, and stops that job without replacement dispatch. It records
`uncertain` after controller interruption; eventual cleanup does not turn that
into successful code production. Partial launch with missing identity remains
unrecoverable as success. A retained partial-start unit from a short-deadline
harness attempt was observed and stopped by exact reserved name, without issuing
a successful receipt. The service-managed deadline also bounded that attempt.

## Capture and regression coverage

`CandidateInputs._terminal` has an additive requirement when a trusted
`managed-job-intent` artifact exists. It requires the immutable matching completion
artifact, validates its receipt, and binds operation, genuine snapshot or existing
offline source identity, source manifest, cwd, target PID, command hash and journal
receipt digest. The normal legacy path remains unchanged; a managed journal cannot
fall back to PGID-only evidence by omitting its managed intent.

The real generated-editor proof used the existing greeting fixture and recorded
the managed intent before launch. Its process journal used the actual target PID;
only after whole-job completion did existing capture/admission accept the two
expected edits. No candidate finalizer or contained test runner was redesigned or
rerun in that proof. It was a generated editor with actual managed lifetime, not
model production and not a claim that this particular editor ran in Codex sandbox.

The fake proposal regression independently proves that a successful fake CLI,
terminal proposal and empty original process group cannot bypass a required
missing managed receipt. Unit tests use fake manager observations for ineffective
properties, identity/restart mismatch, still-populated jobs, absent terminal
facts, stale/borrowed/missing receipts, changed boot, PGID-only evidence,
no-redispatch reservation, partial launch, explicit environment argv,
cancellation/timeout outcome preservation and controller recovery. No host service
or model is started by those pytest regressions.

## Runtime inventory remains separate

The historical B attempt remains unchanged: **93 ownership/mode findings and four
unaccepted runtime references**. Nothing was chmodded, deleted, followed or relaxed
to turn that attempt into a pass.

Fresh native runtime inventory also failed: **three ownership/mode findings and
four unexpected helper references**. In the final additional probe root, the mode
findings were `tmp`, `tmp/arg0/codex-arg00dF7TT`, and its `.lock`. The unaccepted
references were `apply_patch`, `applypatch`, `codex-execve-wrapper`, and
`codex-linux-sandbox` under that same generated arg0 directory. The current
validator did not accept those references; the backend does not override it.

The controller's observed initial umask was **0002**, retained in launch facts. This operation
did not globally alter model/source umask or source admission modes. Controller
records/logs are private regular-file artifacts; native runtime directories and
helper references were scanned separately; generated source/scratch remained
separate from controller authority. The final additional authority credential-shape
scan covered **79 files / 159,615 bytes**, with **zero findings**; native runtime
inventory retained its seven findings. This is not a disclosure claim.

## Evidence, limitations and final gates

Evidence root:
`/home/<USER>/.local/state/orchid/p2b2-b1-20260908`.
`docs/phase2b2_managed_job_evidence.json` indexes exact files, sizes and SHA-256s.
All **367 indexed file hashes and sizes** were verified before commit.
Its groups distinguish generated lifetime fixtures, native sandbox jobs, the
controller-loss proof and generated capture. Earlier successful `lifetime3`
running/populated observations are retained alongside the latest job records.

Preparatory failures remain visible: rejected property spelling; a locale/FD
assertion that was corrected after establishing that importing ctypes itself
opened a libffi FD; a controller fixture initially using the system Python without
repository dependencies; short-deadline starts that did not reach command/child
markers; and a short command that completed before membership sampling. None was
counted as a passing denial or successful lifetime proof. Fresh bounded probes
resolved those observation gaps; no model retry or account fallback occurred.

This backend does not yet implement the full asynchronous proposal adapter's
stdin/JSONL/native-session integration. The exact full provider invocation,
authenticated parent behavior and full qualification composition remain unproven.
The next bounded work is to resolve the fresh runtime mode/reference inventory
under the existing policy, then integrate and qualify the managed receipt in the
complete proposal adapter. That requires separate authorization; this operation
stops here with live qualification closed.

| Gate | Result |
| --- | --- |
| Full suite | 737 passed |
| Providers | 345 passed |
| Execution | 139 passed |
| Truth slice | 11 passed |
| `git diff --check` | passed |

Commit subject: `feat(execution): add opt-in managed invocation lifetime boundary`.
The final commit hash is reported after committing, avoiding a self-referential
hash here. No push, rebase, merge, software installation/upgrade, privilege change,
authentication change, persistent unit installation or global configuration change
was performed. Zero real model/API calls. No Checkpoint C. No full B qualification.
