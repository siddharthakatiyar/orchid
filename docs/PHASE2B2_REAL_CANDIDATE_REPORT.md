# Phase 2B2 — Checkpoint C restricted real candidate trial

Date: **2026-09-09**. Disposition: **BLOCKED BEFORE DISPATCH**.

The user supplied explicit authorization for at most one real candidate-proposal
invocation. That authorization is present and remains unconsumed. No Checkpoint C
provider dispatch or native model invocation occurred. The implementation has no
public path that consumes this authorization and qualifies the real native writer.
Section 2 of the request prohibits changing safety gates and requires stopping
before generation on a substantive implementation gap. This report records that
stop; it does not claim a failed remote attempt or a passing candidate trial.

## Repository and handoff verification

Branch: `integration/mvp-foundation`.
Starting code HEAD: `c305f1769079e493968498d29a96fa641e5a54fa`.
The initial tree was clean, recent history matched the completed account-runtime
checkpoint, Codex was `0.153.4`, and the kernel was `7.0.0-30-generic`.
The requested initial full suite passed **879 tests in 116.09 seconds** and
`git diff --check` passed.

The current committed `PHASE2B2_ACCOUNT_RUNTIME_BINDING_REPORT.md` and its
`phase2b2_account_runtime_binding_evidence.json` were inspected. All **471** indexed
files and **2** dependencies matched their recorded sizes/hashes. All **5** transport
proof code bindings matched the current managed proposal implementation. The two
historical generated runtime receipts and existing-account real-native receipt
verified through the existing historical verifier. The selected live binding's
metadata, exact native executable, approved Bubblewrap, account/shared-parent roots
and bounded saved-account status verified through the existing live validator.
The inspected proposal qualification was issued at
`2026-09-09T09:22:35.575892+00:00`, expiring at
`2026-09-10T09:22:35.575892+00:00`, and was unexpired during inspection.

These are current checks of retained prerequisite evidence, including managed
launcher/lifetime and `UMask=0077` evidence; they are not a new writer qualification
or future completion proof. The previous contained required checks and independent
acceptance belong to B4.2's offline candidate. Current-trial source/scratch/authority
topology and contained-runner readiness were not fully assessed after the blocking
entry-point discrepancy. No historical result is substituted for Checkpoint C.

## Exact implementation discrepancy

The handoff establishes offline eligibility, but not an accepting native dispatch
path. Its final section explicitly still calls for a narrow activation. Inspection
of the actual public call chain shows why a thin driver cannot complete that step:

- `src/providers/codex_qualification.py:154` permits the separate
  `eligibility_only` branch to return success. The public prerequisite evaluator
  uses that branch; it does not authorize dispatch.
- `src/providers/codex_qualification.py:159` requires deterministic-fixture evidence
  for normal dispatch. Lines 162–164 reject the native executable (including its
  resolved equivalent) with
  `codex_candidate_restricted_trial_authorization_required` in account mode.
- `evaluate_candidate_proposal` at line 173 exposes no operation-authorization
  argument and calls the normal, closed evaluator.
- `src/providers/codex_cli.py:1091` routes `qualify_proposal` through that evaluator.
  `src/providers/codex_proposal.py:132` requires qualification before proposal
  artifacts/spawn, repeats it at line 173, and checks it again before release at
  line 191. A wrapper cannot bypass these gates while using the supported path.
- `tools/evaluate_account_trial.py:48` checks the same dispatch qualification;
  lines 49–53 require no managed handle and a `misconfigured` dispatch result even
  when separate offline eligibility succeeds. Its retained record explicitly
  records `proposal_invocation_started: false`.

The blocker is an absent authorization-consuming implementation, **not missing user
permission**, remote credential proof, or an expired account-status observation.
No prior successful generation is demanded. No readiness flag, fixture hash,
qualification scope, expiry, validator, or gate was changed. No driver was added or
committed because invoking the native writer would require a substantive gate
change outside this request's scope. No new qualification framework is proposed.

## Layer-by-layer disposition

| Layer | Status | Observation |
| --- | --- | --- |
| Repository preflight | Passed | Expected clean branch/HEAD and baseline verified. |
| Full live preflight | Blocked | Public native-writer qualification path remains closed; new topology and contained runner readiness not reached. |
| Explicit authorization | Passed | One restricted invocation authorized; no stacking or retry. |
| Actual provider dispatch | Not reached | **0** top-level Orchid provider dispatches; **0** native model invocations. This is not an HTTP-request counter. |
| Model/authentication/billing | Not reached for new selection | Requested existing configuration remains `gpt-5.6-luna` / `local_account` / `subscription`, with no API credential references; no new genuine resolved snapshot was created. |
| Native startup | Not reached | No candidate CLI process launched. The requested version check was non-generation. |
| Remote response/credentials | Not reached | No remote response; saved-account detection does not verify remote credential usability. |
| Proposal-schema acceptance | Not reached | No native response or provider error establishes schema acceptance/rejection. |
| Native proposal semantics | Not reached | No terminal proposal or model-authored edits. |
| Managed target/whole-job completion | Not reached | No Checkpoint C reservation, target, job or completion receipt. Historical B4.2 receipts verified separately. |
| Account-runtime attribution/inventory | Not reached for C | Retained B4.2 receipts and current binding prerequisites verified; no new native helper attribution or final runtime inventory. |
| Capture/admission | Not reached | No captured candidate, claimed/actual change comparison, or admission decision. |
| Trusted commit creation | Not reached | No candidate tree, commit, ref or trusted-finalizer execution. |
| Exact-object/protected-state verification | Not reached for candidate | No candidate objects to verify. Only checkpoint documentation is committed to the existing integration branch. |
| Required contained tests | Not reached | No actual finalized candidate; host repository regression tests are not candidate checks. |
| Independent acceptance | Not reached | No Checkpoint C acceptance result; prior fake/offline results are not reused. |
| Artifact verification/cleanup | Passed for retained/report scope; live scope not reached | Prior evidence hashes and receipt links verified; new report evidence indexed. No new writer source/scratch/job/helper to clean up. |

## Identities, usage and retained evidence

No new task, operation, invocation, configuration snapshot (`cfgsnap-v1-*`), source
manifest, schema/prompt artifact, runtime receipt, admission identity, native
session or native turn identifier was created. Effective real-proposal execution
limits were not materialized because preparation stopped before a new operation.
No exclusive spawn claim or managed reservation was acquired. There are no actual
candidate changed paths or file modes, no candidate tree/commit, and no
`refs/orchid/candidates/<task-id>/<operation-id>` ref for Checkpoint C.
`orchid_trusted_finalizer` is the required provenance, but no such commit exists
for this checkpoint. This documentation commit is not a candidate commit.

Provider-reported usage is **unreported**. USD/subscription charge is **unknown**;
no zero-cost inference is made. There was no retry, resume, model/account/billing
switch or second attempt. No current coding-session or sibling runtime was changed.
No generation artifacts exist to scan or sanitize. No persistent account home was
recursively scanned, and no credentials were copied, inspected, hashed or exported.
Unchanged sentinel contents are not used as proof of absence of reads.

New private evidence directory:
`/home/<USER>/.orchid-checkpoint-c-20260909`.
It contains `pre-dispatch-disposition.json` and the four final regression logs.
`docs/phase2b2_checkpoint_c_evidence.json` binds these records, the authorization
attachment hash, relevant gate source files, and the prior committed evidence index.
The disposition record is a controller-authored pre-dispatch report, not a native
receipt, invocation claim, authorization-service record or model result.
Historical evidence remains at its indexed locations under
`/home/<USER>/.orchid-b42-20260909` and its referenced dependencies;
all earlier reports and attempts are preserved.

## Final regression gates

| Command | Result |
| --- | --- |
| `PYTHONPATH=src python -m pytest -q` | **879 passed**, 114.59 s |
| `PYTHONPATH=src python -m pytest -q tests/providers` | **469 passed**, 52.38 s |
| `PYTHONPATH=src python -m pytest -q tests/execution` | **157 passed**, 34.05 s |
| `PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py` | **11 passed**, 6.18 s |
| `git diff --check` | Passed |

All four final commands completed successfully without a rerun. These are repository
regressions; they do not execute or establish an actual Checkpoint C candidate.

## Remaining blocker and scope

Checkpoint C did not demonstrate restricted candidate production. Its exact
remaining blocker is the public native-proposal qualifier's unconditional rejection
of the real executable despite separately satisfied offline prerequisites and the
user's explicit authorization. Resolving that gate would require implementation
work that this request explicitly excludes; this checkpoint stops here without
spending the invocation or beginning another preparation phase.

Production routing, assigned-worker-branch publication, completed WorkerOutput v1,
model review, integration approval and DONE remain disabled. The disposable fixture
was not advanced through lifecycle approvals. No protected main/control checkout,
global host/security/authentication configuration, CLI installation or account
permissions were changed. No reset, rebase, merge, push or additional trial occurred.
