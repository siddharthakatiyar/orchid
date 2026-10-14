# Phase 2C2 supervisor-owned offline candidate completion

**The fresh supervisor-owned offline candidate task reached DONE.** The actual
loop completed READY → RUNNING → SELF_TEST → REVIEW → INTEGRATION → DONE,
and independent evidence reopening passed. The full final suite passed **1,306
tests**, with zero failures, errors, skips or xfails. The new route is explicitly
opt-in and uses deterministic mock implementation and review. Candidate admission,
Git publication, behavioral checks and state transitions use existing trusted
machinery.

Starting branch: `integration/mvp-foundation`.
Starting HEAD and locally resolved owner of the combined qualification report:
`52ee204644a3a43369d491f009fe279cb4a1b88d`.
Final HEAD: the commit owning the completed version of this report, resolvable
with `git log -1 --format=%H -- docs/PHASE2C2_SUPERVISOR_CANDIDATE_COMPLETION_REPORT.md`.
The initial tree was clean. The operation is committed locally without pushing.

## Environment and qualification

The authoritative record remains `docs/phase2c2_installed_helper_qualification.json`,
scoped to `offline_contained_checks`, expiring exactly
`2026-10-23T14:31:27.573930+00:00`. It has 38 successful checks. Qualification was
validated through the existing selector, without rebuilding or refreshing it.
The previously completed checkpoint recorded 1,301 full-suite passes, 333
changed-area passes and 11 original truth-slice passes.

The exact identities remain:

- Native: `/home/<USER>/.orchid-codex-descriptor-20260922/staged/bin/codex`,
  SHA-256 `b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1`.
- Bubblewrap: `/opt/orchid/bubblewrap/0.12.0/bin/bwrap`, SHA-256
  `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0`.
- AppArmor policy: `/etc/apparmor.d/orchid-bwrap-012`, SHA-256
  `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4`.
- Launch implementation:
  `2fdbe4176f240c8b7d529f11b167da0102c76d5b0593289b45c94d368fad65d6`.

Evidence root: `/home/<USER>/.orchid-supervisor-completion-20261013`.
`preflight-runtime.json` retains the selector result and authoritative record.
`test-preflight.json` records UID 1000, mode 0700 private roots and initial tmpfs
capacity of 4,340,846,592 available bytes and 1,760,195 free inodes.
Every filesystem-sensitive test uses `TMPDIR=/dev/shm/orchid-c2-20261013/tmp`,
`ORCHID_NATIVE_TEST_ROOT=/dev/shm/orchid-c2-20261013/native` and an explicit pytest
`--basetemp` under `/dev/shm/orchid-c2-20261013/pytest`. No filesystem switch was
used to turn a failure into a pass.

## Interfaces and ownership

`TruthSliceSupervisor(..., offline_candidate=...)` is the explicit composition
seam. The default mock demo is unchanged. `OfflineCandidateExecution` connects
the existing configured service, candidate proposal pipeline, C1 completion
bridge, verifier and integrator. It accepts only a local-mock first implementation,
one required commit and no automatic revision retries. Real-provider selections
are rejected before invocation, including reviewer selections.

The supervisor accepts and claims the task, assigns its external branch/worktree,
selects implementation and persists its snapshot before source preparation.
Preparation consumes that exact `PreparedInvocation` and configured service.
Candidate source is a separate editable projection with no Git authority.
The mock generator runs through the configured gateway and managed proposal
machinery. Admission and commit creation belong to the trusted finalizer.

C1's original exact-commit publication and trusted worker-report publisher are
reused. The bridge recognizes the supervisor's held writer lock and validates the
same assignment, attempt, invocation and snapshot throughout. Its completed
handoff can be independently reopened after RUNNING; mutations still require
the active original claim. The supervisor recognizes the already ingested result
and does not insert a second successful execution.

`DeterministicVerifier` has an explicit contained-test callback for this route.
SELF_TEST uses the ordinary `RUN_VERIFICATION` action and validates the actual
assigned worktree HEAD and report. It explicitly reuses the original candidate's
real contained check receipts, including check, view, command and completion
identities. Integration creates a fresh Git-object projection and runs new
contained checks. Recovery records any reuse of those integration receipts.
Candidate Python and tests never execute in the host pytest process or an
unrestricted supervisor subprocess.

Review uses the normal `standard_reviewer` resolver, gateway, persisted snapshot,
mock adapter, worker-output/finding validation and supervisor-derived verdict.
The mock reads the pinned files with `cat` from the normal separate read-only
review worktree. Contributor independence comes from verified historical
implementation snapshots. A persisted review is reused only after validating
its execution, candidate, findings, verdict and organization; this closes the
review-row-before-approval restart boundary. The native review-SHA guard is
unchanged.

Integration uses ordinary `APPROVE_INTEGRATION`, `INTEGRATE` and `MARK_DONE`
actions. This route preserves the exact candidate instead of rebasing it. The
primary fixture checkout stays detached at its base; the existing trusted CAS
advances main. Protected-ref validation admits only exact persisted supervisor
review/integration refs and the exact authorized main transition. All other
protected checkout checks remain active. The immutable integration authorization
binds review, both snapshots, candidate and expected old main. Contained receipts
and integration test-result linkage are checked before the existing DONE guard.

There is no frozen-contract change, schema migration, provider registry,
replacement state machine or new sandbox framework.

## Fresh principal proof

The final fresh fixture is `/dev/shm/orchid-c2-20261013/native/final-proof`.
The command was:

```sh
TMPDIR=/dev/shm/orchid-c2-20261013/tmp \
ORCHID_NATIVE_TEST_ROOT=/dev/shm/orchid-c2-20261013/native \
PYTHONPATH=src:. python -u -m tools.probe_supervisor_candidate \
  /dev/shm/orchid-c2-20261013/native/final-proof \
  /home/<USER>/.orchid-combined-20260923/final/ordinary/transport
```

The transport argument supplies unchanged, previously qualified non-generation
transport receipts for the deterministic executable's fixture-only eligibility.
This is not a live provider grant. The tool creates a fresh ticket and repository,
then invokes `TruthSliceSupervisor.run`; it does not manually advance task state.

Actual persisted history:
`DRAFT → READY → RUNNING → SELF_TEST → REVIEW → INTEGRATION → DONE`.
The final outcome has 24 events, one task attempt, two provider invocation intents,
two successful execution rows, one review, one integration action and one DONE
action. Actual implementation/reviewer invocation counts are **1 / 1**. Both are
explicitly mock, with simulated session/usage facts. Model/API calls: **0 / 0**.

Base: `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`.
Implementation candidate, assigned branch, reviewed commit, integrated commit
and final main are all **`ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7`**.
The commit range contains exactly one commit. No cherry-pick, amendment or
recreated integration commit is used. The primary HEAD stays detached at the base.

| Final ref | Object |
| --- | --- |
| `refs/heads/fixture-control` | `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2` |
| `refs/heads/integration/TS-0001/integrate-TS-0001-ed239aeb0ff6` | `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7` |
| `refs/heads/main` | `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7` |
| `refs/heads/review/TS-0001/review-TS-0001-1` | `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7` |
| `refs/heads/task/TS-0001/exec-TS-0001-1` | `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7` |
| `refs/orchid/candidates/TS-0001/exec-TS-0001-1` | `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7` |

Implementation execution: `exec-TS-0001-1`, provider `fixture_generator`, group
`fixture_generator_group`. Its original snapshot is
`cfgsnap-v1-febfefc4ac5fc7a2fadc80ba7df45a1beddd5e381ea0f94b6789dcf622cc52c6`.
The assigned worktree is `candidate/assigned/TS-0001-exec-TS-0001-1` under the
fixture; editable source is separately at `candidate/exec-TS-0001-1/editable`.

The trusted compatibility report's exact SHA-256 is
`8ffa551648d1496472dee31ddf0fb754a32e1a1650a9787bcfa913f732083c30`.
The C1 bridge checks its bytes, inode/directory linkage, external report artifact,
assignment, native proposal, contained receipts and normalized result. The Git
candidate does not contain `.orchid/worker-output.json`. Generator, trusted
finalizer, contained runner and trusted report publisher retain separate evidence.

Reviewer execution: `review-TS-0001-1`, provider `mock_c_provider`, group
`mock_group_c`; snapshot
`cfgsnap-v1-fda05ab3be6a0176dc56c9a67532438b3dd3f953aced34467b7b80ede2230fb5`.
Its validated review row is `review_0646ea2aaa03403d878ee71ee4c2ccf9`, with zero findings
and a supervisor-derived APPROVED verdict. Review artifact SHA-256:
`f81bad264b43e5bc2acca4f8385c2f3ada5677db49a6d71ac1d40598f18674db`.
A separate audit verifies the real mock `cat` process journal and confirms its
stdout equals the exact two Git blobs; stdout SHA-256 is
`04980d8a0a005053efacce4bfe9c9604df9be6c2a504d6cbd1b0e83797599ac4`. This is mock model review, separate from
the independently authored behavioral acceptance check.

Two real contained checks (`editable-unit` and `independent-acceptance`) ran on
the candidate before handoff. SELF_TEST explicitly reused those two verified
receipts; it did not claim two new executions. Integration ran both checks again
on its fresh exact-object view: **four real contained check executions total**,
all successful. All four command/view/check/completion identities and log hashes
are reopened and compared with the normal persisted test rows.

`final-proof.json`, `final-proof.log` and `final-proof-supplement.json` in the
evidence root record the full census, immutable snapshot references, exact final
refs, test receipts and DONE evidence. The demonstration invokes a fresh Python
process with `--verify`; it independently reopens the database, Git objects,
assignment, snapshots, report, candidate/review/integration evidence and receipts,
and compares the resulting proof with the original. It passed. The supplemental
read-only census also passed. Its initial script expected an adapter audit field
in normalized `worker_output/v1`; that KeyError is retained in
`supplement-initial-failure.txt`. The corrected census checks the actual process
journal. No fixture evidence was changed.

The live disposable fixture remains on the explicitly selected tmpfs. The proof
JSON, census and logs are additionally retained under the home evidence root;
copying the JSON is not represented as relocating the inode-bound live fixture.

## Recovery, rejection and cancellation

The restart test drives the actual supervisor loop across assignment, published
worker report, ingested implementation before SELF_TEST, SELF_TEST before review,
review persistence before approval and main publication before integration/DONE
persistence. Known completed side effects reconcile through their original
intents. An uncertain invocation escalates through the existing policy and is
not dispatched again.

Negative checks reopen a newly owned disposable fixture with a changed assignment,
worker report, contained result or disposition; stale review candidate, blocking
review or same-group identity; and an assigned-ref mismatch. Separate actual
supervisor runs reject corrupted SELF_TEST evidence and conflicting main movement.
The existing configured reviewer test also rejects same-group selection before
invocation. Cancellation tests retain valid retry behavior without STOP_ALL and
force STOP_ALL to interleave with implementation, verification and review failure
handlers. A new transactional verification-result check prevents late success
persistence after cancellation. Positive state transitions also preserve terminal
CANCELLED. Candidate mutation after cancellation is rejected by the C1 bridge.

## Retained development results

The first development run stopped during integration on
`candidate_protected_checkout_changed`; implementation, SELF_TEST and review had
completed. Narrow authorization for persisted lifecycle refs was then added, and
the same development fixture recovered to DONE. Its original failure and recovery
logs are retained. It is not substituted for the fresh principal proof.

The second development run stopped at review with
`route_exhausted:standard_reviewer:block`: its file-reading mock command had no
process runner. The opt-in fixture factory now supplies that runner. This runner
only reads candidate text; all behavioral checks remain contained.

The initial uncertain-invocation test expected BLOCKED, but the existing policy
correctly returned ESCALATED. The assertion was corrected to that documented
policy while retaining the no-redispatch and no-success requirements.

Initial focused checks: 32 passed, followed by 33 passed after adding the late
verification-result cancellation test. The first complete restart test passed
in 333.13 seconds. The original truth-slice module passed independently:
11 passed in 6.12 seconds. The final focused configuration/cancellation run passed 33 tests in 13.78
seconds. Expanded restart, tamper and uncertainty checks passed 2 tests in 436.44
seconds; actual rejected-verification/ref-conflict runs passed 2 tests in 286.32
seconds: **37 focused passes** total. Logs are `focused-final.log`, `offline-2.log`
and `rejected-1.log`. The full-suite result is recorded below.

## Final regression gate

Focused coverage consists of `tests/supervisor/test_cancellation_ordering.py`,
`tests/supervisor/test_configured_execution.py`,
`tests/execution/test_selected_candidate_preparation.py` and the new
`tests/supervisor/test_offline_candidate.py`. The original
`tests/supervisor/test_truth_slice.py` was run separately. The new offline module
has four tests: one multi-boundary restart/tamper proof, uncertain invocation, and
two parametrized actual rejection/cancellation runs. No test is skipped, xfailed,
deselected or weakened to obtain a green result.

The complete suite is run once against the final implementation:

```sh
TMPDIR=/dev/shm/orchid-c2-20261013/tmp \
ORCHID_NATIVE_TEST_ROOT=/dev/shm/orchid-c2-20261013/native \
PYTHONPATH=src:. python -m pytest -q --durations=15 \
  --basetemp=/dev/shm/orchid-c2-20261013/pytest/full-final
```

`full-preflight.json` records 4,274,229,248 available bytes and 1,746,948 free
inodes immediately before that run, with every selected root still UID 1000 and
mode 0700. `tested-implementation.json` binds all ten changed implementation and
test files. `full-final.log` retains the complete output and duration report.
The single full-suite run passed **1,306 tests in 2,770.28 seconds (46:10)**,
with zero failures, errors, skips or xfails. It includes the four new candidate
lifecycle tests and the new transactional cancellation test. `git diff --check`
passed. The final runtime selector recheck passed; `postflight-runtime.json`
confirms unchanged qualification, native/helper/policy identities and tested
implementation files. No qualification refresh was needed.

## Remaining authorization boundary

This completes only an offline mock-provider workflow. Real-provider end-to-end
work still requires separate authorization and applicable generation/credential
qualification, fresh permitted provider authority and live provider review evidence.
No inference grant, consumed allowance, real model/API call, production routing,
model/billing strategy, host policy, dependency or historical fixture was changed.
