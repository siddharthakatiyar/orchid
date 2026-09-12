# Phase 2B2 — Contained-test runtime completion and one successor

Date: **2026-09-12**. This report describes the tested correction and offline
prerequisites before issuing the live successor. The subsequent actual trial
outcome is appended separately to `PHASE2B2_REAL_CANDIDATE_REPORT.md`.

## Baseline and unchanged historical evidence

Branch: `integration/mvp-foundation`. Starting HEAD and locally resolved expected
report commit: `f028e7e8c7c36fdd06e33bcbdf7272bcc2ab1ebf`.
Required ancestor `ea08fbce5de371537ee88712a389ae2f3a709e28` was present.
The tree was clean, Codex remained `0.153.4`, and the kernel remained
`7.0.0-30-generic`. Baseline: **918 passed in 159.39 seconds**;
`git diff --check` passed.

The previous activation, candidate and runtime-inventory reports and actual
implementation paths were read. The retained `offline-postflight-scan.json`
was inspected without mutation. All seven files in the predecessor disposition
index were verified against their original byte counts and SHA-256 hashes.
The old failed runtimes, grant, closure and reports remain unchanged. No historical
check received a fabricated completion receipt or a replacement code hash.

## Actual launch correction

`QualifiedFixtureRunner` uses `LocalProcessRunner`, which launches through
`subprocess.Popen`; it does not use the writer's managed service. The new optional
`creation_mask=0o077` parameter passes the supported child-local `umask` argument
to Popen before native bootstrap. The parameter is restricted to this explicit
policy; omission preserves existing callers and journal shape. The selected
`0077` policy is recorded in the actual process journal and hashed check intent.
The trusted native `--version` subprocess also receives `umask=0o077`.

No controller `os.umask`, `preexec_fn`, mask environment variable, global setting,
account chmod, post-execution normalization or runner migration was introduced.
The regression runs a separate parent with inherited `0002`: the default runner
produces 0775/0664 objects, while the opted-in child produces 0700/0600 objects.
The controller's mask and environment remain unchanged. Actual native helper
modes, not the requested setting alone, are retained in the fresh proof receipts.

The pinned native executable, approved PATH and Bubblewrap route remain explicit.
The check argv remains `/usr/bin/python3 -I -B -S -c <exact trusted program>`, with
its unchanged resource prelude, completion sentinel, 10-second wall timeout,
5-second CPU limit and 1 MiB per-file/output bound. Task-plan validation, source
modes and the independently authored greeting assertions are unchanged.

## Complete scope partition

Each check exclusively creates this sibling of its existing authority directory:

`contained-<operation-id>-<check-id>/`

Its exact children are `home`, `codex` and `scratch`. HOME and CODEX_HOME are fresh,
credential-free, checked private runtimes prepared by `prepare_codex_runtime`.
Bindings retain root device/inode/ownership/mode, exact native executable/hash
and the unchanged private-runtime policy. Scratch uses the existing checked
creation mechanism. No test uses the real account HOME or CODEX_HOME.

The complete designated runtime roots use `inventory_codex_runtime`, including
all nested objects. Authority and scratch use the unchanged strict regular-file
artifact scanner. The exact partition rejects extra siblings and substituted or
linked roots. Directories named `tmp` or `runtime` receive no general exemption.
Known helper links still require the existing layout, private parents, ownership,
exact target and matching trusted executable identity. Links are never traversed
recursively. Additional bounded metadata and regular-file hashes bind the retained
objects; they do not replace the existing inventory's acceptance rules.

The test view retains its committed files and filesystem identity. Its existing
before/after source inventory checks remain, and completion now also binds that
identity. New native directories are 0700 and helper locks are 0600. Helper link
metadata is validated as a reference, not interpreted as ordinary-file mode.
The earlier eight helper links are not treated as ordinary authority files.

## Integrated check acceptance

Each immutable `contained-result-<check-id>` receipt separately records:

- Actual command exit and completion-sentinel behavior.
- Known process-group cleanup, observed surviving writers and uncertainty.
- Exact candidate commit, test-view manifest and check/program identity.
- Native runtime bindings, final inventories and retained object references.
- Strict authority/scratch scans and source/test-view integrity.
- Overall verification eligibility, including launch or bounded-log limitations.

The receipt binds the immutable intent, actual process journal, stdout/stderr
hashes, selected creation policy and current contained-runner implementation.
`run_candidate_checks` verifies this linkage before accepting each observation
and again after all checks. Reopening offline evidence performs the same checks.
`CandidateTestDisposition.tests_passed` requires this verified completion;
`run_candidate_proposal` exposes `candidate_accepted` only after final verification.

An exit-zero check with invalid inventory remains **behaviorally passed** with
its real exit code, but cannot contribute accepted verification. Timeout, startup
failure, uncertain cleanup and bounded-log failures retain the original process
facts plus postflight limitations. Inventory observations under uncertain cleanup
do not establish stable completion. A missing, borrowed or altered receipt cannot
be replaced by a caller's success flag. Historical observations lacking this new
linkage remain historical.

## One explicit successor within the same family

The fixed controller scope remains:

`/home/<USER>/.local/state/orchid/restricted-trials/phase2b2-checkpoint-c-20260909`

The explicit continuation prompt reference is
`6e23098ce2437ae21d7f3b8a25eaf37b90fd9af9e79ada55b5914516b27d35ef`.
This hash records owner-instruction provenance, not a cryptographic credential.
The existing controller/worker trust boundary is unchanged.

The predecessor grant's canonical hash is
`4c2a2bcebe103f1ffe7ebc79f0f8f79e2924b431acd6e8961d9031c04f558de6`;
its closed disposition and preflight record are separately pinned. Successor
eligibility checks that closure against the original source, runtime binding and
stored public dry-run, and checks for current launch artifacts, managed roots,
reservations, release evidence and a surviving predecessor controller. Missing
reservation files alone are insufficient. Unknown fixed-scope records or partial
native artifact directories also reject succession.

Issuance writes an exclusive `successor-selection.json`, then a fresh
`successor-authorization.json`, and finally the authoritative `successor.json`
publication. Selection cannot be adopted or retried after a partial publication.
Only one caller can win; a prepared grant without final publication is unusable.
The successor refers to the immutable predecessor and closure and preserves the
same account, native executable, route and limits while binding fresh invocation,
source, snapshot, evidence and expiry. The predecessor remains closed forever.

Both contexts use the same exclusive family `reservation.json` and existing
managed reservation/release primitives. New roots, IDs or approval strings cannot
create another budget. The successor has a separate terminal disposition, so no
predecessor bytes are overwritten. Reservation, uncertainty, cancellation or
completion never causes automatic succession, retry or refund.

The driver requires the committed implementation HEAD and a clean expected branch
before preparing a successor. It reopens the current complete offline proof before
issuance, performs the actual non-consuming public native qualification, then
executes the same prepared request. The successor path has no development/commit
wait. A failed preflight is closed without automatic reissuance.

## Fresh offline proof and affected evidence refresh

Evidence root:
`/home/<USER>/.orchid-contained-runtime-20260912`.

Five affected transport proofs were refreshed using the existing non-model tool:
transport success, native sandbox success, target exit with child teardown,
cancellation and timeout. All expected outcomes passed with zero runtime and
authority findings. The current proposal binding includes the contained runner,
completion verifier, check acceptance and local process runner. Unaffected account,
writer-lifetime and finalizer audits were not repeated or relabeled.

`tools.contained_runtime_evidence` prepares fresh good and weakened greeting
fixtures and runs the existing complete fake-generator account-aware pipeline.
Only generation/session/usage output is simulated in that pipeline. Managed native
sandbox execution, account-runtime completion, capture/admission, trusted commit
creation, exact-object verification, required checks, independent acceptance and
integrated scoped postflight are real. The verifier reopens every check receipt
and rejects stale code bindings before any live successor can be issued.

The complete fresh proof passed and was reopened successfully. The proof digest
is `be2882e80b44a1d6fade9e3149e2ea620404538c1aa594fa80cbc9f3ee753999`.

| Fresh case | Required / independent behavior | Runtime findings | Helper references | Overall candidate acceptance |
| --- | --- | --- | --- | --- |
| Good greeting | passed (0) / passed (0) | 0 / 0 | 4 / 4 | accepted |
| Weakened tests | passed (0) / failed (1) | 0 / 0 | 4 / 4 | rejected |
| Complete fake-generator pipeline | passed (0) / passed (0) | 0 / 0 | 4 / 4 | accepted |

All six checks recorded known cleanup, unchanged test-view identities and zero
authority/scratch findings. Each corresponding HOME inventory was also clean.
Authority scans at check completion covered 22/28 files for each standalone
fixture and 55/61 files for the fake-generator pipeline. The reopening gate scans
the complete current authority again, including later trusted receipts.

The fresh fake candidate is commit
`5944137644feb06889b506c7b1c29d5c63beb51e`, tree
`48b6f51b1e41658ca51fb930351c1530b8479dbd`, under
`refs/orchid/candidates/TS-0001/proposal-test`, with
`orchid_trusted_finalizer` provenance. These deterministic Git object IDs can match
an earlier fixture; this run has fresh processes, runtime roots, source/admission
records and a new test-view digest
`980a7d4fc1dcd669f357c1f61686249e8928ae9d00b1977b18e62f209ac60be2`.
No earlier check or inventory was substituted. Both assigned files were admitted
with preserved 100644 modes. This is still an offline simulated generator, **not**
a live-model candidate. Its evidence will not satisfy the real trial's checks.

See `final-offline/offline-proof.json`, `offline-summary.json` and
`phase2b2_contained_test_runtime_evidence.json` for the retained references.

## Regression and final gates

Regressions cover permissive inherited masks with unchanged default/controller
behavior; actual native helper modes/references; unsafe modes and targets; root,
source and scope substitutions; nested and authority links; missing/borrowed/
altered completion records; exit-zero inventory rejection; weakened-test failure;
actual timeout and uncertain/startup cleanup; single successor selection, duplicate
and concurrent issuance, partial publication, reserved/uncertain/live predecessor,
continued predecessor rejection and shared public-path reservation.

Development proofs exposed an unsuitable `/tmp` test fixture: native bootstrap
rejects CODEX_HOME there and the qualified sandbox mounts a private `/tmp`.
Fresh regressions use supported private owner-home paths. That failed fixture was
not normalized into success. A generated successor fixture's missing configured
scratch directory and a canonical JSON tuple/list comparison were corrected before
the final gates. No scanner or qualification check was relaxed.

| Gate | Result |
| --- | --- |
| full-suite | 961 passed in 1811.62 s |
| provider-tests | 531 passed in 121.52 s |
| execution-tests | 177 passed in 1667.52 s |
| truth-tests | 11 passed in 5.47 s |
| git diff --check | passed |

All 20 new runtime cases and 23 successor/driver cases passed in the final
suites. Native regressions ran on fresh private fixtures. The long full/execution
wall times reflect observed filesystem journal-commit waits; sampled native
checks completed in under one second. No durability or inventory check was
disabled to shorten the gates. No implementation code changed after these proofs
and final tests. The evidence index binds their retained logs.


## Commit boundary and remaining uncertainty

The implementation and current offline evidence are committed before preparing
or issuing the real successor. The implementation hash is reported after commit.
At this checkpoint no live successor has been issued, no family reservation has
been created and **zero candidate model/provider dispatches** have occurred.
The previous context is closed and cannot be reused; authorizations do not stack.

The configured conditional trial remains `gpt-5.6-luna`, local account,
subscription, `implementation_worker` / `implement`, one candidate-proposal
invocation, no retries or fallback. A fresh safe account-status observation is
required because the previous observation's 24-hour freshness window has elapsed.
A local account label is not remote credential proof. Remote authentication,
model/schema acceptance, native proposal semantics and actual candidate acceptance
remain unobserved until the one conditional invocation.

Assigned-branch publication, completed WorkerOutput, review, integration and DONE
remain disabled. No production cutover, model/account/billing/CLI switch, database
or frozen-contract change, global host/security change, push or next phase occurs.
