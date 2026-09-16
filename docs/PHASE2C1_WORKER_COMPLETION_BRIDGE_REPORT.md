# Phase 2C1 — prospective candidate worker completion

Implemented and validated the prospective offline handoff from an accepted
candidate to its assigned branch, truthful WorkerOutput and existing configured
completion ingestion. The single final full-suite run passed all 1,121 tests.

Starting branch: `integration/mvp-foundation`.
Starting HEAD: `b426d0d3fb5ad2513eb674657c49f9935af7ccaa`, independently resolved
from both `HEAD` and `b426d0d^{commit}`. The initial tree was clean and required
ancestor `e5c5750cf606c7f85507f015fef5b8de9e975f89` was present.

## Contract and evidence mapping

The frozen contract requires completed implementation `head_sha` and
`commit_shas` to resolve on the assigned branch. It does not require the model
process to execute Git. Existing trusted adapter processing already publishes
worker reports. This checkpoint does not change the worker schema.

| Output fact | Authority and verification |
| --- | --- |
| Task, execution, role, attempt, input SHA | Accepted task, atomic claim, stored worktree and immutable prospective assignment; rechecked before side effects |
| Generation identity | Genuine persisted selected snapshot; local mock provider, explicit deterministic fixture model and independence group |
| Native summary | Preserved proposal, explicitly attributed as a simulated native generator summary |
| Head and commit list | Actual trusted finalization receipt, exact commit parent/tree/message and object inventory; exact assigned-ref publication |
| Changed files | Admission plus independently read Git objects, never the proposal inventory alone |
| Model test claims | Empty for this fixture; free-form native command claims remain in the original proposal |
| Orchid tests | Exact task check programs, contained process completion, runtime/authority postflight and separately authored behavioral acceptance |
| Process, session, usage | Retained native stream, original process journal and managed completion; original adapter transport facts are persisted and reparsed |
| Worker report | Trusted completion layer; immutable external report bytes and hash plus exact in-worktree compatibility artifact |
| Normalized result | Existing adapter classifier, worker schema validator, configured result persistence and snapshot attachment |
| Future reviewer independence | Original generation snapshot, never the trusted finalizer identity |

`tests_claimed` is not populated with controller test runs. Separate behavioral
acceptance is not independent provider review. No completed report rewrites the
native `candidate-proposal/v1` response or adds a future SHA to it.

## Boundary and ordering

`CandidateCompletionBridge.bind` records an actual implementation assignment
before proposal invocation. `prepare_candidate_proposal` accepts an explicit
execution ID; the offline fixture uses that same ID as its proposal operation so
approved commit trailers are correct before the candidate exists. The proposal
intent binds the assignment hash. Only explicit `local_mock` snapshots enter
this checkpoint's bridge; production routing is unchanged.

`complete` reopens original evidence, records a handoff intent, materializes exact
Git object bytes in the separately assigned worktree, updates its index through
isolated plumbing, CAS-publishes the exact candidate, publishes the report, then
uses existing configured completion ingestion. The supervisor ownership lock
serializes competing callers. Claim/STOP_ALL checks run at mutation boundaries;
the execution insert also checks ownership and global mode inside its SQLite
transaction. Git/filesystem/database effects are recoverable, not one atomic
transaction.

The finalizer accepts an explicit hash of a retained handoff intent when
reopening. It verifies exactly one authorized assigned ref's base-to-candidate
transition; original protected state and finalization receipts remain unchanged.
Other refs, primary checkout and index must retain their original identities.

The assigned worktree is separate from both the model's no-Git source and the
primary checkout. Only `.orchid/worker-output.json` is an allowed compatibility
artifact. Its directory is bound prospectively, its exact external bytes are
retained, and its publication identity is recorded. Other untracked content is
rejected. No extra commit, blanket ignore rule, filters, hooks or repository code
is used for materialization.

The completion result leaves the task at `RUNNING` with one implementation
execution. Advancing supervisor verification, independent reviewer dispatch,
integration and DONE remain outside this checkpoint.

## Retained prospective proof

Root: `/home/<USER>/.orchid-worker-completion-20260916/prospective`.
`tools.probe_candidate_completion` uses the existing fake proposal path and
normal fixture qualification, with a freshly generated account directory. The
installed native commands perform containment, edits and zero-turn runtime
initialization/shutdown; they do not invoke a model. Both applicable policies
are enabled: `account-native-retirement/v2` and
`candidate-empty-mount-scaffolds/v1`.

| Identity | Retained value |
| --- | --- |
| Task / execution / invocation | `TS-0001` / `exec-TS-0001-1` / `exec-TS-0001-1` |
| Claimed | `2026-09-16T15:31:04.814129Z` |
| Assignment recorded | `2026-09-16T15:31:06.717857Z` |
| Proposal intent recorded | `2026-09-16T15:31:08.758546Z` |
| Source manifest SHA-256 | `1675d7a8c5e91aac38303f1f3a06710036948ce6ae56733e969bf75a5023fbea` |
| Selected snapshot | `cfgsnap-v1-0bc1d1112f8e0f650646a05791a59ee7866c4e42b649f6aeb13f3bbc88f5cab8` |
| Generator / model / independence group | `fixture_generator` / `deterministic-greeting-fixture` / `fixture_generator_group` |
| Assigned branch | `refs/heads/task/TS-0001/exec-TS-0001-1` |
| Assigned before | `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2` |
| Exact candidate and assigned after | `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7` |
| Candidate ref | `refs/orchid/candidates/TS-0001/exec-TS-0001-1` |
| Report SHA-256 | `8ffa551648d1496472dee31ddf0fb754a32e1a1650a9787bcfa913f732083c30` |
| Normalized result SHA-256 | `d597d8d963d4af6b9ac3130646d841d1012447bf6b9a304c278aebdb1b5d97e5` |

The real commit retains `Punctuate greeting`, `Orchid-Task: TS-0001` and
`Orchid-Execution: exec-TS-0001-1`. Its fixed fixture author/committer timestamps
come from the existing deterministic finalizer; no commit was amended to pass
assignment validation. Native process timestamps remain the actually observed
`15:31:10.108079`–`15:31:24.665202` UTC. Assignment and execution rows were not
backdated.

The exact report is in
`assigned/TS-0001-exec-TS-0001-1/.orchid/worker-output.json`; its matching immutable
external bytes are in `candidate/authority/worker-reports/exec-TS-0001-1.json`.
The report has `status: completed`, one actual commit, exactly `greeting.py` and
`test_greeting.py`, an attributed proposal summary, and empty `tests_claimed`,
findings, blockers and open questions. The report is untracked and not part of
the candidate commit. The final source/capture never contains it.

The original native proposal remains byte-preserved, SHA-256
`c41af4d8106873f93f59528a11013c093ff4649800f80f2d3a86dc02aef565e7`.
Session and 20-input/10-output token observations are explicitly simulated;
`provider_reported: true` retains the original fake transport's usage claim,
not a claim that an actual provider was billed. Cost remains null. The separate
provenance artifact records the generator snapshot, original proposal, transport,
Orchid checks, trusted finalizer and trusted report origin.

Both actual contained checks passed with exit 0 and eligible completion evidence.
The editable unit suite and separately authored six-case greeting acceptance
were real sandbox executions. The v2 runtime receipt has no findings and records
two attributed retired helpers. Layout projection excludes only the three bound
empty scaffolds. Git objects, assignment CAS, materialization/index, report
validation, normalized classification, SQLite ingestion and reopening are real.

`worker-completion-proof.json` retains the complete result and stage observations.
`independent-reopen.json` records a fresh-process verification from retained paths.
`configured-reopen.json` additionally proves the existing
`TruthSliceSupervisor._recover_configured_result` path accepts the same result,
keeps the original snapshot, and leaves exactly one execution. Neither reopening
prepares a new invocation or calls an adapter.

## Recovery and stopping state

| Interruption | Assigned ref | Persisted executions |
| --- | --- | --- |
| Before assigned-ref publication | Base | 0 |
| After ref publication, before report | Exact candidate | 0 |
| After report publication, before ingestion | Exact candidate | 0 |
| After completion persistence, before return | Exact candidate | 1 |
| Reopen/repeat/concurrent completion | Same candidate | 1 |

The negative tests reject missing or consistently rehashed foreign assignment,
source/base/snapshot/task/commit evidence; wrong commit metadata and unsupported
minimum commit count; missing runtime, projection, admission or finalization;
failed, wrong or simulated check observations; conflicting/symbolic/physical
ref aliases; premature/substituted/changed reports; unexpected untracked files;
and cancellation/STOP_ALL. An injected ref rollback is checked before acceptance.
A STOP_ALL injected at the execution insert is rejected inside the store
transaction, after which only valid recovery can persist a result. Identical
report bytes in a replacement inode are still detected as substitution.

Final fixture state: **RUNNING, one claimed attempt, one succeeded implementation
execution, zero reviews, no integration result**. `main` and primary
`fixture-control` stay at the base. A completed implementation result is not
review approval, integrated code, or task DONE.

## Historical preservation and limits

C4 remains read-only at candidate
`3f9c7f7ae1549caf2d1ac53fe6c83a3e818739c8` and its original candidate ref.
All 488 indexed immutable files and nine dependency files matched their recorded
hashes. Read-only SQLite queries confirmed **DRAFT and zero attempts**; refs
remain only the original `main`, `fixture-control`, and C4 candidate ref.
No historical assignment, worker report, native response, trailers, grant or
allowance was changed. All three live-trial allowances remain consumed.
The 23 original proposal code bindings, four contained-completion bindings,
six preparation files and six probe tools were also verified against their
original `e5c5750` Git objects. Changed current code was not substituted into
those historical records. `historical-preservation.json` retains these checks.

Only affected non-generation proofs were refreshed in the new proof root:
native retirement, scaffold/positive-edit containment, and the five existing
transport cases (ordinary/native success, child containment, cancellation and
timeout). Old proof hashes and expiry were not rewritten. The existing read-only
contained-check qualification was reused. No real-account qualification was run
to reopen history, and no model/API invocation, live supervisor cutover, review,
integration, schema migration or production provider configuration change occurred.

Remaining work is an explicit future supervisor dispatch integration for this
proposal/completion route, supporting the chosen assigned-worktree topology and
normal verification/reviewer progression. This bridge currently accepts only
prospective offline `local_mock` implementation assignments with one required
commit and an external assigned worktree. It does not retrofit historical DRAFT
candidates or independently authorize real generation. The existing reviewer
independence and native review-SHA guard remain required and unchanged.

## Changed APIs and final checkpoint

- `CandidateCompletionBridge.bind`, `complete`, `verify_completion`: explicit
  prospective offline handoff and independent reopening.
- `prepare_candidate_proposal(execution_id=...)` and returned configured service:
  preserve one selected assignment/execution identity.
- Proposal intent's optional assignment hash and retained original transport
  artifact: additive provenance, with unchanged native proposal semantics.
- `CandidateFinalizer.verify(handoff_intent_sha256=...)`: narrowly verify the
  exact authorized ref transition without modifying its original receipt.
- `CandidateGit.text_with_index`: isolated plumbing for the verified assigned index.
- Configured result persistence's optional completion provenance, and
  `StateStore.record_execution(expected_claim_owner=...)`: additive metadata and
  transactional claim/STOP_ALL validation, with no table or state migration.
- Fixture helpers and `tools.probe_candidate_completion`: reproducible offline
  proof; no production route is connected to the bridge.

Final HEAD is the commit containing this report, resolved by
`git log -1 --format=%H -- docs/PHASE2C1_WORKER_COMPLETION_BRIDGE_REPORT.md`.
Its actual hash is returned in the completion message; the report cannot embed
its own enclosing commit hash. The checkpoint is committed on
`integration/mvp-foundation` without pushing.

## Gates

- Full suite, run once at the final gate: `PYTHONPATH=src python -m pytest -q --durations=15` — **1,121 passed in 1,204.07 seconds**.
- Focused changed-area regression gate — **178 passed in 297.14 seconds**.
- Final recovery/source-projection supplement — **2 passed, 38 deselected in 174.64 seconds**; this repeats the principal completion test and is not two additional unique tests beyond the focused gate.
- Independent original truth slice — **11 passed in 6.26 seconds**.
- `git diff --check` — passed.

Logs are retained under the proof root as `full-suite.log`, `focused-final.log`,
`focused-recovery-final.log` and `truth-slice.log`. The checked-in
[artifact index](phase2c1_worker_completion_evidence.json) binds 286 retained
proof files, four final test logs, 33 current code files and the existing
contained-check qualification dependency. Mutable database and lock paths are
explicitly excluded from immutable hashing; their observed state is retained in
`state-at-handoff.json` and independently reopened through the normal result path.
All indexed bytes and code bindings were checked again before committing.

An earlier combined regression run had 116 passes
and one timing failure in the unchanged STOP_ALL integration path
(`CANCELLED -> RETRYABLE`); the independent truth-slice run then passed without
changing that lifecycle path.
