# Phase 2B2 — Restricted-trial authorization activation

Date: **2026-09-09**. This is the implementation checkpoint before the conditional
single candidate trial. It does not report a completed model invocation.

## Starting state and corrected scope

Branch `integration/mvp-foundation`, starting HEAD
`45790d84403f306519fb02c15a7390fd7e16cab9`, clean tree. The preceding implementation
`c305f1769079e493968498d29a96fa641e5a54fa` was verified as an ancestor.
Codex remained `0.153.4`; kernel remained `7.0.0-30-generic`.
The requested initial full suite passed **879 tests in 116.41 seconds** and the
initial diff check passed. The current candidate report, account-runtime report,
evidence indexes and public qualification/execution paths were inspected.
The preceding blocked Checkpoint C had **0** provider dispatches; its report and
`phase2b2_checkpoint_c_evidence.json` remain unchanged in this implementation commit.

The owner explicitly authorized the previously missing qualification/authorization
branch, supporting tests and evidence refresh, followed by the one conditional
trial. Earlier approvals do not stack. The original approval reference is
`f8a9eb58765ad69f9dccb54065f75d53dc6ceadec58a7a51ec7aa91f3f8c0f51`.
That public hash records provenance; it is neither a signature nor a credential.

## Trusted authorization and public path

`providers.codex_trial_authorization` adds a small immutable internal context and
one fixed controller-owned grant scope:

`/home/<USER>/.local/state/orchid/restricted-trials/phase2b2-checkpoint-c-20260909`

The authorization ID is `phase2b2-checkpoint-c-20260909`. The trusted controller's
explicit `provision_restricted_trial` action writes `authorization.json` using the
existing exclusive, fsynced `execution.process.managed.write_record` utility.
Neither request data nor a new fixture root can select a different issuer or
approval ID. Reissuing an existing grant fails. Loading a grant only reads the
already-issued record; it never provisions, resets or refunds an attempt.

Acceptance requires the controller-issued context, the fixed private directory and
0600 regular record, its matching reference, and the immutable CandidateInputs
artifact linkage. A caller-authored JSON object, a copied approval hash or a
constructed reference object is insufficient. The provider boundary has no grant
issuance endpoint. The trust boundary is the existing controller/worker boundary:
model commands cannot access the controller grant; hostile code already executing
inside the trusted controller is outside the existing CandidateInputs threat model.
No signing infrastructure, authorization server, database migration or policy
framework was introduced.

The grant binds the prepared project/task/operation/execution, genuine snapshot,
source and task identities, resolved configuration, selected provider/model and
subscription/local-account route, native executable, qualification artifact,
account runtime binding, three historical proof references, prompt/schema hashes,
permission policy, source/scratch/authority/job topology, current implementation
hashes and limits. Maximum invocations is one, with no retry or fallback.
Expiration is bounded by the current proposal qualification, saved-status freshness
and a two-hour grant ceiling. No future runtime receipt is required to issue it.

`ProposalRequest.authorization` carries this trusted internal context through the
existing gateway and adapter. It is not task text, supplementary model context,
proposal schema or native output. `CodexCliAdapter.qualify_proposal` passes it
explicitly to `evaluate_candidate_proposal`. Every existing pre-spawn and
pre-release qualification check uses the same context.

The normal evaluator still performs all host, native/Bubblewrap, managed lifetime,
UMask, permission policy, account/bootstrap/status, source/topology and transport
proof checks. The native branch additionally requires the exact native executable,
account mode, a fresh `account_restricted_trial_prerequisites` record with no
`fixture_executable` grant, and matching trusted authorization. It verifies the
existing account prerequisite proofs through their original receipt APIs.
The separate `eligibility_only` path still only evaluates non-generation
prerequisites. It never grants dispatch by itself. Deterministic fixture dispatch
remains a separate branch, and cannot carry the native authorization context.

Absent authorization still returns
`codex_candidate_restricted_trial_authorization_required`. Authorization cannot
make an invalid route, model, snapshot, source, account, qualification, limit or
stopped control mode valid. Cancellation and STOP_ALL are checked before release.
The schema, output validators, runtime observer, scanner, admission, finalizer,
contained runner and native review SHA validation remain unchanged.

## Reservation, repeated checks and terminal linkage

Qualification and the new `ProviderGateway.qualify_proposal` /
`dry_run_candidate_proposal` APIs are non-consuming. They create no provider job.
The prepared-request diagnostic now reports denial without authorization and can
report eligibility with a valid attached authorization, without reserving it.

The writer retains its existing ordering and adds the fixed-scope reservation:

1. Persist the immutable proposal intent, including the external grant reference.
2. Acquire the existing exclusive invocation `spawn-claim`.
3. Exclusively publish the fixed controller `reservation.json` and its local
   CandidateInputs artifact before any provider-capable managed launch.
4. Let the existing ManagedJob acquire its own exclusive operation directory;
   bind its actual intent/root/unit to `managed-reservation.json` before manager
   creation.
5. Recheck cancellation, source, qualification, authorization and reservation
   linkage, then record `release-authorized.json` before the existing release.
6. Retain an observed disposition separately from permission to release.

Repeated qualification for the same active reservation does not consume again.
Reservation publication itself is never idempotent launch permission: a collision
fails, including for the same invocation. Competing roots cannot match the grant,
and competing callers cannot launch a second managed job. Replay/restart inspects
the recorded operation; it does not create a replacement. Missing or altered
linkage fails closed. No interrupted reservation is automatically refunded.

The disposition distinguishes an unreserved approval, a reserved attempt, observed
native dispatch, and uncertain dispatch. Native target output/session evidence or
an invocation-specific native runtime observation establishes startup. A release
without confirmation remains uncertain and unavailable for reuse. The counter is
for top-level candidate dispatches, not HTTP requests or native tool iterations.

Capture additionally verifies the grant/prompt/schema/native/source/snapshot link
and the reserved managed job. Historical terminal verification does not reapply a
later grant expiry to invalidate an already-linked receipt. Authorization alone
never satisfies native completion, runtime evidence, proposal validity, admission,
trusted commit verification or independent acceptance.

## Driver and offline proofs

`tools/run_restricted_candidate.py` wraps the existing source preparation,
configuration loader/resolver, account-aware proposal preparation, gateway,
CandidateInputs pipeline and QualifiedFixtureRunner. It loads the existing smoke
configuration rather than replacing model selection. The fresh editable source
has no Git metadata, retains edits-only scope and original modes, and excludes the
independent acceptance program from the prompt. Only the approved greeting task
is eligible for this grant.

The driver verifies current contained-runner qualification and the unchanged exact
required checks before issuing the grant. A controller commit barrier can retain
that exact prepared request while the implementation is committed. Execution then
requires the expected implementation HEAD, clean integration branch, unchanged
code bindings and repeated current qualification. EOF or interruption stops it;
starting the driver again with an issued grant cannot prepare a replacement.
This barrier is not another request for owner permission.

The **39 new tests** use generated private controller/authority records, simulated
host/status/managed observations and an explicitly intercepted managed process
creation boundary. The production native qualifier, gateway, adapter, historical
receipt verifier, manifest and reservation APIs run. No test replaces
`qualify_proposal` with a success result.

Coverage includes missing/stale/tampered prerequisites; absent/hash-only/arbitrary
JSON/constructed authorization; task/source/snapshot/model/account/billing/path
and limit mismatch; repeated non-consuming checks; concurrent public callers and
an atomic reservation race with one winner; another genuinely prepared root;
restart after reservation; pre-cancellation and cancellation before release;
STOP_ALL; authorization, reservation and managed linkage removal/alteration;
fixture/native separation; and the driver commit barrier and outcome reporting.
The positive test reaches the existing managed-dispatch boundary, with reservation
and repeated pre-release validation, while creating no native model process.
These observations are explicitly simulated and are not the live trial.

The complete existing fake-generator/account-aware pipeline also passed through
real native sandbox editing, runtime attribution and final inventory, managed
completion, capture/admission, trusted finalization, exact-object/protected-ref
verification and both real contained checks. Its disposable offline candidate was
`5944137644feb06889b506c7b1c29d5c63beb51e`, tree
`48b6f51b1e41658ca51fb930351c1530b8479dbd`, with provenance
`orchid_trusted_finalizer`. This was a simulated generator, **0 model calls**, and
its result will not be substituted for the live candidate. Both owned files were
admitted with no violations. The two historical generated runtime receipts and the
historical selected-account native receipt also verified under the current APIs.

## Evidence refresh

The changed qualification/proposal/context/gateway code and new authorization module
are included in `managed_proposal_code_binding`. Historical indexes were not edited.
Five affected transport proofs were regenerated in the new private evidence root:

| Proof | Observed result | Runtime / artifact findings |
| --- | --- | --- |
| Transport success | Succeeded | 0 / 0 |
| Native sandbox transport | Succeeded | 0 / 0 |
| Target exit with child | Whole-job success after child teardown | 0 / 0 |
| Cancellation | Cancelled | 0 / 0 |
| Timeout | Timed out | 0 / 0 |

All five bind the current implementation. Their generated JSONL/session/usage are
simulations; the native proof runs only the existing sandbox helper. Unaffected
historical account-runtime receipts remain evidence of their original executions.
They are reverified through the existing historical verifier, not relabeled with
new source hashes. Current saved-status and contained qualification are reused only
while valid. No full host sandbox/lifetime/account investigation was repeated.

Evidence root: `/home/<USER>/.orchid-activation-20260909`.
The implementation evidence index is `docs/phase2b2_restricted_trial_activation_evidence.json`.
It records **202 files / 265,762 bytes** and **16 source/report dependencies**, all
verified before commit. Real-request preflight and controller artifact scans had
zero findings; the rejected offline post-test runtime inventory remains separate.
It binds explicit safe proof, qualification, dry-run and regression records, with
account homes and mutable live source/database paths excluded from traversal.

## Current prepared dry-run

At `2026-09-09T13:33:22.772117+00:00`, the genuine prepared native request returned **ready** through
both the public dry-run and prepared-account diagnostic. It resolved
`gpt-5.6-luna`, `local_account`, subscription billing and a **90-second** configured
proposal timeout. Model availability and remote credentials remain unverified.

- Invocation: `checkpoint-c-20260909-001`.
- Snapshot: `cfgsnap-v1-dafaaa6bf4223a412e4c466e8a700b50da3916edc7afec6a2fbcac6d14dc516e`.
- Source manifest: `99ab018ddfeb2d8265c4a3b247b521b2dce5e1bdd0ea0c707398471a4370029a`.
- Canonical authorization record SHA-256: `4c2a2bcebe103f1ffe7ebc79f0f8f79e2924b431acd6e8961d9031c04f558de6`.
- Grant expiry: `2026-09-09T15:33:18.576975+00:00`.
- Schema SHA-256: `a8f5bcbcb0661880285de7ddb98014bfabddbb6bc7eac2b23a733ce9f39f1589`.
- Provider dispatch count: **0**; reservation created: **false**.

The controller was subsequently stopped without crossing its commit barrier.
Its issued context was closed with an explicit controller-authored
`disposition.json`: **blocked_before_reservation**, dispatch **0**, allowance
unconsumed. This is not a native receipt. The closed context cannot pass another
qualification check, and the driver cannot prepare a replacement root.

The reason is the additional scoped post-test artifact finding below; successful
dry-run eligibility is not substituted for that missing postflight condition.

## Mandatory implementation regressions

| Command | Result |
| --- | --- |
| `PYTHONPATH=src python -m pytest -q` | **918 passed**, 164.54 s |
| `PYTHONPATH=src python -m pytest -q tests/providers` | **508 passed**, 100.81 s |
| `PYTHONPATH=src python -m pytest -q tests/execution` | **157 passed**, 33.17 s |
| `PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py` | **11 passed**, 6.12 s |
| `git diff --check` | Passed |

## Conditional-run blocker: contained-test runtime postflight

The existing offline pipeline returned `candidate_produced` and both contained
behavioral checks passed, but an additional scoped post-test artifact verification
was **rejected**. `QualifiedFixtureRunner` cleans up its processes and retains its
credential-free native runtime directories. In this run, both test runtimes had:

| Object | Observed mode | Existing strict inventory result |
| --- | --- | --- |
| Enclosing runtime, HOME and CODEX_HOME | `0700` | Private outer boundary |
| `codex/tmp` | `0775` | `runtime_ownership_or_mode` |
| Exact `codex-arg0...` helper directory | `0775` | `runtime_ownership_or_mode` |
| Helper `.lock` | `0664` | `runtime_ownership_or_mode` |
| Four helper aliases per runtime | Symlinks | `unexpected_runtime_link` because strict parent-mode checks fail |

The unchanged authority scanner reports **8** `symlink_not_scanned` findings.
The existing `inventory_codex_runtime` rejects **7 findings per runtime**: the
three mode findings and four helper references. The source of this additional
failure is the retained native helper footprint of the contained test runner,
not the managed writer's service-local `UMask=0077`, the saved account, the new
authorization branch or failed behavioral assertions. The private enclosing roots
remain 0700; this observation does not establish credential exposure.

The failed verification is retained in `offline-postflight-scan.json`, including
raw scanner findings, strict inventories and bounded metadata. The private runtime
objects were not chmodded, normalized, deleted or reclassified as accepted.
No scanner rule was weakened. The runner currently has process cleanup, but no
corresponding strict runtime inventory/cleanup completion in its result path.
Consequently the conditional trial could not claim complete scoped post-test
artifact verification using the unchanged runner. Per the instruction to stop on
a prerequisite failure, no real model invocation was reserved or launched.
No contained-runner/runtime redesign was undertaken in this activation operation.

## Live uncertainty and scope

Remote credentials, current model availability, remote schema behavior and actual
model-authored candidate compliance remain untested by this implementation
checkpoint. The subsequent trial/disposition is recorded separately in
`PHASE2B2_REAL_CANDIDATE_REPORT.md`; only that result can establish restricted
candidate production.

Production routing, assigned-worker-branch publication, completed WorkerOutput v1,
review, integration approval and DONE remain disabled. No runtime/lifetime/scanner/
finalizer redesign, global host/security/authentication change, software upgrade,
account permission repair, model/billing switch or push occurred.
