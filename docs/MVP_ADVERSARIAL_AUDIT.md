# Autonomous Control-Plane MVP Adversarial Audit

Date: 2026-08-31

Audit target: `4173821` (`integration/mvp-foundation`)

Scope: only state corruption, duplicate execution, invalid transitions, worktree loss, restart
recovery, cancellation, timeout handling, shell injection, unsafe paths, races, `STOP_ALL`,
provider-result validation, test bypass, integration without review, and assumptions blocking
future Claude/OpenCode/Codex adapters.

## Decision

The audited baseline was not safe for unattended use. Five P0 finding classes could cause an
unreviewed integration, duplicate provider execution, or mutation outside the managed worktree.
They were corrected without changing a frozen serialized field, enum, or state name. The fixes
fail closed when an invocation outcome is uncertain, make configured gateway identity
authoritative, add a process-level single-writer lease, constrain path-bearing identities and
provider output, avoid following symlinks during review hardening, and tighten exact-candidate,
test, review, and integration evidence.

No known contract-preserving P0 remains after these fixes. The MVP is still not ready for a real
Claude, OpenCode, or Codex adapter or for unattended recovery. The open P1 findings require the
adapter/process boundary and control/evidence transaction boundaries to be resolved before a real
provider receives repository access.

Severity means:

- **P0:** can duplicate authorized work, integrate without the required authority, corrupt the
  authoritative state, or mutate data outside the assigned worktree.
- **P1:** fails closed in common cases but has a serious race, recovery, confinement, or adapter
  boundary that becomes unsafe under a real provider or crash.
- **P2:** bounded hardening gap or denial-of-service path that does not currently bypass the main
  integration gates by itself.

The adversary model treats ticket contents as human-authorized but potentially malformed,
provider/model output as untrusted, worker code as capable of arbitrary repository operations,
the process as crashable at every persistence boundary, and a second supervisor as possible even
though the design calls for one writer.

## P0 findings

### P0-01 — Adapter-returned identity could forge independent review — fixed

The baseline gateway constructed a configured audit identity, then replaced it with
`raw.audit`. A same-organization review adapter could return a different `provider_org`; the
supervisor used that forged value for the independence check and could advance to integration.
This violated the frozen rule that independence comes from gateway-recorded control-plane
identity.

The gateway now replaces every adapter-returned audit identity with the identity captured before
invocation. It also rejects a qualified model class with no configured model mapping. Regression:
`test_gateway_uses_configured_identity_not_adapter_result_identity`.

### P0-02 — A second supervisor or crash recovery could execute one invocation twice — fixed

The atomic task claim protected only `READY -> RUNNING`. A second supervisor that observed the
already durable `RUNNING` state entered `_execute_implementation` and could call the same provider
again before an execution-result artifact existed. After a crash, the presence of an invocation
intent did not prevent redispatch either. This contradicted the frozen idempotency rule that an
action may not dispatch a second worker.

`TruthSliceSupervisor.run` now holds a non-blocking OS file lease for the database for the entire
drive loop. A restart that finds durable invocation intent but no authoritative execution result
records `unknown_provider_failure` and does not call the adapter. A report file by itself is not
success. Regression:
`test_second_supervisor_cannot_duplicate_a_live_invocation` and
`test_restart_does_not_treat_report_or_invocation_intent_as_success`.

### P0-03 — Unsafe identifiers and symlinks escaped control-plane paths — fixed

Three independent baseline paths crossed the worktree boundary:

- `task_id="../escaped-task"` passed task validation, and `_task_artifacts` wrote `ticket.json`
  outside `artifact_root` before the worktree manager rejected the identifier. This was reproduced
  during the audit.
- `ProviderRequest.output_path` was resolved but not required to remain under the assigned
  worktree. A configured report path traversing a checked-out symlink could therefore write an
  authoritative report outside the worktree.
- `make_execution_read_only` called `stat` and `chmod` on candidate symlinks. On supported
  platforms that follows the link and removed write bits from an arbitrary external target.

Task IDs are now rejected before any side effect unless representable by the required branch and
worktree naming rules. Provider output must resolve strictly below the assigned worktree. Review
hardening skips symlinks. Regressions:
`test_unsafe_task_id_is_rejected_before_artifact_write`,
`test_provider_output_path_cannot_escape_assigned_worktree`, and
`test_review_read_only_policy_does_not_chmod_symlink_targets`.

### P0-04 — Provider success and recovered results were insufficiently validated — fixed

The baseline accepted `SUCCESS` with a non-zero process exit, accepted a `blocked` or `failed`
worker report as a successful provider result, trusted arbitrary adapter result objects, and read
recovered execution/report JSON without verifying the stored content hashes or identities. These
paths could crash a durable stage or turn a non-successful execution into candidate evidence.

The gateway now validates the result type and normalized outcome, rejects non-zero success,
normalizes blocked/failed reports to `worker_blocked`/`worker_failed`, and keeps configured audit
identity. Recovery verifies the expected path, SHA-256, invocation, execution, task, role, report
path, and report hash before accepting an existing result. Regression:
`test_gateway_rejects_nonzero_success_and_normalizes_blocked_report`.

### P0-05 — Stale review and aliased test/integration evidence could satisfy later gates — fixed

The state store allowed an approved review whose execution was not successful or whose input and
output did not equal the reviewed SHA. `REVIEW -> INTEGRATION` did not compare that SHA with the
current successful implementation execution. A caller could also provide a `blocking_count` that
disagreed with findings, and integration-result booleans were coerced with `bool(...)`, so the
string `"false"` persisted as true.

Test result IDs used only the first 12 hexadecimal characters of the candidate and an existing ID
was returned without comparing its contents. A colliding candidate could therefore receive an
older successful row. Recovered test rows were reused without checking the ticket command or log
hashes.

Reviews are now bound to a successful review execution at the exact current implementation SHA;
blocking counts and critical/major semantics are enforced. Integration fields require actual
booleans and idempotent re-recording must match. Test IDs include the full SHA, an existing row
must be byte-for-byte equivalent at the contract level, and recovered commands/log hashes are
checked. Regressions:
`test_review_of_stale_candidate_cannot_approve_current_candidate` and
`test_test_result_id_cannot_be_reused_for_different_evidence`.

## P1 findings

### P1-01 — Timeout is classification, not termination

On timeout, `ProviderGateway.invoke` cancels an in-memory token, calls
`executor.shutdown(wait=False)`, and returns immediately (`src/providers/gateway.py:65-72`). Python
cannot stop the adapter thread. A non-cooperative adapter can continue mutating its worktree or
shared Git directory after the task is `RETRYABLE` or `CANCELLED`. The process runner terminates
process groups correctly when it owns the process, but the adapter protocol does not require the
provider process to be created through that runner.

This is safe only for the cooperative mock. A real CLI adapter must own a durable process handle,
map deadline/cancellation to process-group termination, and not return a terminal result until the
provider can no longer mutate state.

### P1-02 — `STOP_ALL` does not establish a completed global stop barrier

`stop_all` persists `STOPPED`, signals current in-memory tokens, transitions a snapshot of tasks,
and returns (`src/supervisor/supervisor.py:196-228`). It does not wait for adapters or orphaned
processes to exit, cannot signal tokens owned by a prior process, and can miss a task created after
its snapshot. The integration path now checks cancellation/control mode before the deterministic
fast-forward and polls/cancels the active-branch merge; the integration cancellation regression
proves the normal path leaves the default branch unchanged.

A residual check-to-update race remains between the last cancellation check and `git update-ref`,
and the non-cooperative-adapter issue in P1-01 remains. `STOP_ALL` therefore means “stop requested
and durable task states cancelled,” not “no managed process can perform another mutation after this
call returns.”

### P1-03 — Worker and reviewer confinement is advisory

`permitted_tools` is a tuple interpreted only by the mock provider. Review read-only policy is
implemented with Unix mode bits, which a process running as the same owner can restore. Every Git
worktree also points into the repository's shared writable Git directory, so a worker can update
the default ref or another worker branch directly. Working-directory selection is not a sandbox.

This blocks safe real-provider integration: Claude/OpenCode/Codex must not receive ambient access
to the primary checkout, control database/artifacts, credentials, or shared refs merely because
their `cwd` is an isolated worktree.

### P1-04 — The implemented adapter interface contradicts the frozen adapter contract

The frozen contract requires `invoke(GatewayRequest) -> RawProviderResult` followed by a pure
`classify(RawProviderResult) -> AdapterOutcome`. The implemented protocol instead requires
`invoke(ProviderRequest, CancellationToken) -> ProviderExecutionResult` and has no raw-result or
classification type (`src/providers/base.py:21-26`). The request is nested around `WorkerInput`
and lacks the frozen `prompt_path` and `context_manifest_path` gateway fields.

A Claude/OpenCode/Codex adapter would have to classify native output inside `invoke`, bypassing the
frozen deterministic classification seam, or force a second incompatible contract change. This
must be reconciled before adapter code is written.

### P1-05 — Provider organization is still adapter-supplied configuration

P0-01 prevents a raw invocation result from changing identity, but the gateway still obtains the
authoritative identity from `adapter.identity()`. `ProviderConfig.provider_org` exists but the
config loader is not connected to `ProviderRegistry`, `ProviderGateway`, or the supervisor. A
misconfigured adapter can therefore declare whatever organization makes a review appear
independent.

The registry/gateway identity used for independence must be built from control-plane
configuration and checked against, rather than sourced from, adapter code.

### P1-06 — Verification is not a state-store transition invariant

`StateStore.transition_task` has special guards for `REVIEW -> INTEGRATION` and
`INTEGRATION -> DONE`, but `SELF_TEST -> REVIEW` does not require an applied verification action,
all required successful test rows, or a verification artifact at the same SHA
(`src/state/store.py:409-447`). The normal supervisor orders these operations correctly, but a bug
in the only writer can create a legal-looking state history without deterministic verification.

The state boundary must reject `SELF_TEST -> REVIEW` unless the current candidate, complete
required-test set, and applied verification action agree. The same invariant should be checked
again when approving integration so later candidate changes cannot reuse earlier evidence.

### P1-07 — Integration finalization is not one cancellation/CAS transaction

When the primary checkout is on the default branch, integration uses `git merge --ff-only` after a
separate ref observation (`src/supervisor/integration.py:190-225`); only the off-branch path uses
`git update-ref <new> <expected>` CAS. Neither the Git ref mutation, integration-result row, and
`DONE` transition nor the last `STOP_ALL` check are one recoverable transaction. A crash after ref
mutation is reconciled by rerunning and normally reaches `DONE`, but cancellation concurrent with
that boundary can leave an integrated ref and a cancelled/incomplete task record.

The final ref update needs one serialized recovery protocol with a durable pre-image, CAS on every
path, and a deterministic rule that either completes `DONE` for an already-applied ref or proves
the ref did not move before cancellation completes.

### P1-08 — Crash recovery cannot adopt or terminate orphaned provider processes or locks

The process runner records PID/PGID only in artifact JSON and has no restart reconciliation API.
The supervisor deliberately fails closed on uncertain invocation intent after the P0 fix, but it
cannot prove the old process stopped. A process killed after acquiring `integration_lock` but
before `finally` can also leave the singleton row permanently owned; cancelling that task does not
release or reconcile it (`migrations/0002_truth_slice.sql:108-113`,
`src/state/store.py:1422-1453`).

Recovery must inspect durable process identity before any retry and must distinguish a live owner,
a dead owner whose worktree is retained, and an integration lock whose recorded Git side effect
must be reconciled.

### P1-09 — Artifact durability is fail-closed but not crash-atomic

Context, verification, and supervisor JSON artifacts are written directly to their final paths;
they are not created as fsynced temporary files followed by atomic rename and parent-directory
fsync (`src/supervisor/context.py:101-109`, `src/supervisor/verification.py:247-255`, and
`src/supervisor/supervisor.py:1347-1355`). A crash can leave a partial file that later recovery
rejects, permanently wedging the durable stage. Hashes are now checked for recovered execution and
test artifacts, but review/context/verification artifacts are not uniformly revalidated at every
downstream gate.

All authoritative file artifacts need the same atomic-write and verified-read primitive already
used conceptually by the process metadata path.

## P2 findings

### P2-01 — Review finding validation is partial

The supervisor checks required keys, identity, severity/category, blocking type, and a non-empty
file. It does not validate finding IDs for uniqueness, line type/range, evidence shape, summary,
required change, or acceptance-test content. Malformed nested fields can be persisted; other
malformations raise an uncaught exception and repeatedly wedge `REVIEW` on restart. This does not
currently bypass blocking severity because critical/major findings are forced blocking.

### P2-02 — Test tampering is an explicit but real bypass class

The verifier runs exactly the ticket command, but a ticket may authorize the worker to change the
test files that command executes. A candidate can weaken those tests and obtain a green result.
The MVP document explicitly excludes generic test-tamper detection, so this is recorded as an
accepted P2 cut rather than a P0 contract violation. Frozen-interface/prohibited-file policy must
be used for any tests whose integrity is required for the acceptance decision.

### P2-03 — Long safe identifiers can still exceed filesystem component limits

Task validation and worktree validation allow up to 128 characters. The execution worktree name
concatenates task and execution IDs into one component, which can exceed common 255-byte component
limits. Failure occurs after the task claim and can leave the task `RUNNING` until operator repair.
Execution worktree directory names should use a bounded encoding or digest while retaining the
opaque IDs in durable metadata.

### P2-04 — Migration identity has no checksum

Migration recovery records only version and filename. If an already-applied SQL file changes, the
store silently skips it rather than detecting schema drift. This is a state-corruption diagnostic
gap, although it does not create a direct task-transition bypass in the current two migrations.

### P2-05 — Cancellation reason is not retained in current task state

`transition_task` stores `state_reason` only for `BLOCKED`, `ESCALATED`, and `PROVIDER_WAIT`.
`CANCELLED` and `RETRYABLE` reasons survive in events but are absent from the current task row, so
a restart outcome can lose the immediate reason. The append-only event remains authoritative, so
this is audit degradation rather than state loss.

## Shell-injection result

No direct shell-injection path was found in the implemented process, Git, or tmux calls. Process
and Git execution use argv arrays without `shell=True`; tmux shell commands are constructed with
`shlex.join`. A ticket can explicitly authorize `['sh', '-c', ...]`, but that is direct test-command
authority rather than interpolation injection. This conclusion does not cover future adapters;
P1-04 requires their native CLI construction and raw-output parsing to remain behind the corrected
gateway boundary.

## Test evidence

Baseline before fixes:

```text
PYTHONPATH=src python -m pytest -q
31 passed in 4.19s
```

The added adversarial regressions cover:

- configured identity overriding forged adapter result identity;
- non-zero success and blocked worker output normalization;
- provider output-path containment;
- symlink-safe review hardening;
- concurrent supervisor refusal;
- uncertain invocation restart without redispatch;
- unsafe task-ID rejection before artifact writes;
- stale-candidate review refusal;
- immutable full-SHA test evidence; and
- `STOP_ALL` during integration before fast-forward.

Final verification after fixes:

```text
PYTHONPATH=src python -m pytest -q
41 passed in 4.56s

PYTHONPATH=src python -m unittest discover -v
Ran 41 tests in 4.490s — OK

PYTHONPATH=src python -m supervisor.demo
state=DONE; candidate_sha=integrated_sha

python -m compileall -q src tests
passed

git diff --check
passed
```
