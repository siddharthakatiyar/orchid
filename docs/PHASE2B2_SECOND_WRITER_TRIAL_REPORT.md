# Phase 2B2 C2 — Separately authorized second writer trial

Date: **2026-09-16**. **One provider dispatch; proposal rejected; no accepted
candidate. The second allowance is consumed and its remaining allowance is zero.**
The first family also remains consumed and unchanged.

The native turn completed within the 180-second budget and retained a structurally
valid, source-bound proposal. However, account-runtime completion was rejected as
`runtime_inventory_unavailable`, and the public result was `uncertain` /
`proposal_managed_transport_failed`. Empty protected directories also remained in
the final source. No capture, admission, finalization or trusted candidate tests
were reached. Successful native exit does not replace either missing gate.

## Starting point and commits

The required branch was `integration/mvp-foundation`, with clean starting HEAD
`486c1c11367767aa387e46112ed57d6cd281dcbf`. CLI remained `codex-cli 0.153.4`,
kernel `7.0.0-30-generic`. Branch, HEAD, status, six-entry Git history, CLI/kernel
versions and the initial diff check were inspected. The approved second scope and
this report were absent before provisioning. No existing attempt was displaced.

Configuration, controller implementation and actual trial code commit:
`e2f7f269f9c417ae32a95b8eb419fb9f006535ab`
(`feat(codex): authorize one separate 180-second writer trial`). It was committed
with a clean tree after the required tests and offline proofs, before issuing the
live grant. All regression/probe jobs had finished before the live run.

The report commit is the commit introducing this document, titled
`docs(codex): record second trial runtime rejection`; its exact hash is returned
with the task result. It can also be resolved with
`git log -1 --format=%H -- docs/PHASE2B2_SECOND_WRITER_TRIAL_REPORT.md`.
There is **no real candidate commit**.

The [first trial](PHASE2B2_REAL_CANDIDATE_REPORT.md) and
[C1 postmortem](PHASE2B2_FIRST_WRITER_POSTMORTEM.md) are experiment provenance,
not reusable dispatch authority. Their historical outcomes are preserved.

## Exact approval and configuration

The separately approved identity is `phase2b2-checkpoint-c-trial2-180s`, scoped to:

`/home/<USER>/.local/state/orchid/restricted-trials/phase2b2-checkpoint-c-trial2-180s`

The owner-request reference is
`be5fe1041c881d58154a02f1e1787d2cd84d5bfc55d09bcf9a09b36b754cd560`.
This hash records provenance; it is not a signature or credential. The new fixed
controller definition uses the existing exclusive, durable grant/reservation APIs
and trusted internal context. It introduces no caller-selected approval ID/root,
provider issuance endpoint, arbitrary-JSON authorization or new authority system.

The original fixed family, `phase2b2-checkpoint-c-20260909`, was not reopened.
Its original grant, one-time successor, reservation and timeout disposition remain
unchanged. No successor, refund, reset, resumed session or old edited source was used.

[The committed trial configuration](../config/trials/phase2b2-second-writer.yaml)
preserves the previous smoke configuration's parsed values except for
`implementation_worker.candidates.candidate_proposal.timeout_seconds`, changed
from **90 to 180**. Trailing whitespace from the historical generated YAML was
removed without changing parsed values or the resolved configuration hash.
Global defaults, other profiles, ceilings, test timeouts, cancellation grace and
cleanup bounds were not changed. The existing ceiling already permitted 180.

The actual selection was `gpt-5.6-luna`, `codex_cli_v1`, `local_account`,
subscription billing, `implementation_worker` / `implement`, operation
`candidate_edits`, one selected candidate, no API credential references, retries
or fallback. No reasoning/processing override was added. Existing model/context,
output and event limits were preserved. The C1 emitted prompt was not changed.

The driver requires this fixed configuration, a committed clean implementation,
current offline evidence and an unused second scope before preparation/issuance.
Duplicate issuance, concurrent reservation, restart, cancellation and STOP_ALL
remain fail-closed. Qualification is non-consuming. Repetition of the owner prompt
does not mint another allowance.

## Gates actually run and evidence reused

The starting **988 full / 556 provider / 179 execution / 11 truth** counts were
inherited evidence, not new executions. The final gates actually run here were:

| Gate | Actual result |
| --- | --- |
| `PYTHONPATH=src python -m pytest -q --durations=15` | **1013 passed**, 1170.48 s; one full-suite run |
| Focused authorization, successor, second-trial and writer-postmortem tests | **112 passed**, 131.78 s |
| Original truth slice, independently | **11 passed**, 6.63 s |
| Staged and unstaged `git diff --check` | Passed |

No separate full provider or execution subset was rerun. Earlier development runs
are also retained: the original authorization/successor tests passed 62 tests;
the first new-test run passed 20 and failed two test-fixture assertions. Those
assertions used incorrect expected prompt wording and a nonexistent alternate
source directory; both were corrected before the passing final gates.

The focused paths were `test_second_writer_trial.py`,
`test_restricted_trial_authorization.py`, `test_restricted_trial_successor.py`
and `test_writer_postmortem.py`, all under `tests/providers/`. The independent
truth command targeted `tests/supervisor/test_truth_slice.py`.

The public-path regressions exercise the new genuine 180-second configuration,
one usable grant under concurrent issuance, first-family rejection, exact request
bindings, repeat qualification, reservation/restart/cancellation, the C1 prompt,
unchanged unrelated limits and fake-clock remaining-budget propagation for both
90 and 180 seconds. They intercept native process creation and make no model call.
No real 180-second sleep was added to ordinary tests.

The changed authorization code invalidated the combined proposal-code binding.
Five affected transport proofs were refreshed through existing non-generation
tools: ordinary success, native sandbox success, child teardown, cancellation and
timeout. All expected outcomes passed with current 21-file bindings and zero
runtime/authority findings. Old indexes, receipts and qualification flags were
not rewritten.

The complete offline proof was refreshed because its enforced proposal binding
also changed. Native-contained edits, capture, admission, trusted finalization,
exact-object verification and contained checks/postflight were real; only the
generator/session/usage output was simulated. Good and fake-pipeline fixtures
passed both checks. Weakened tests passed the edited check and failed independent
acceptance. All six check receipts had verified cleanup and clean postflight.

Proof: `offline-current/offline-proof.json`, canonical digest
`7a1b433408fa7dc8952b52590ff88660ab7912be66da23b5b1ceebc3eed7a52d`.
The simulated candidate commit `5944137644feb06889b506c7b1c29d5c63beb51e`
is not a real model-authored result and was not substituted for this trial.

The unchanged containment qualification, pinned native/Bubblewrap identities,
managed backend/lifetime properties, permission policy and three historical
account-runtime proofs were rechecked through existing mechanisms. The containment
qualification remained valid through October 7; no expiry was manually extended.
Fresh bounded `login status` evidence reported `local_account_label_observed`,
verified managed completion and zero authority findings. It did not establish
remote credentials or generation success. No separate generation probe occurred.

## Genuine request and single dispatch

Fresh fixture root:
`/home/<USER>/.orchid-second-writer-20260916/real-candidate`.
The existing preparation function created a new instance of the trusted greeting
baseline, with no Git metadata in the editable source before launch. It did not
copy the failed source or a completed fake solution. Independent acceptance code
was excluded from the prompt. Source, authority, scratch and account runtime
retained their existing separation and invocation-specific bindings.

| Identity | Value |
| --- | --- |
| Operation / invocation | `checkpoint-c-trial2-180s` |
| Base revision | `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2` |
| Genuine snapshot | `cfgsnap-v1-46fa3d7acce1bd9987f50f477b600d10103956bd77404396a363118a5bc01c68` |
| Source manifest | `a0f45f7f5aa2d460237025b1dede08d43fb09142b8f59322744174534310b6b0` |
| Task identity | `7f99a1b0c835c56147308654a559fdc6370ce4231fd1858541917ce7ca38cfd8` |
| Resolved configuration | `18cf6cf233149a1d57084c052cffd707f1bd0e053c408f8a34f06aa74623d41a` |
| Emitted prompt | `7f3d38f2b6fa299baa3d30027dd6db53d319ca9395e872724655f5706002b51e` |
| Proposal schema | `a8f5bcbcb0661880285de7ddb98014bfabddbb6bc7eac2b23a733ce9f39f1589` |
| Canonical grant digest | `84dcb6e199b98992baf921e91e3f59e9b246e9851afd78ed4659deebe61890e3` |
| Canonical reservation digest | `dd04e007ebcb0ac75ab8cee9cd760e8e671d70e51b551070c9ea78f0a6d7958f` |

Controller wall-clock records, UTC:

| Record | Time |
| --- | --- |
| Grant issued | 08:26:50.519528 |
| Public dry-run ready | 08:26:54.505924 |
| Dispatch context | 08:26:56.447817 |
| Exclusive reservation | 08:27:01.388416 |
| Managed completion | 08:28:05.411349 |
| Consumed disposition | 08:28:06.477088 |

The configured provider budget was **180 seconds**. The manager received the
remaining **174 seconds**, recorded as `RuntimeMaxUSec=2min 54s`, with `UMask=0077`,
`ExitType=cgroup` and no restarts. Preparation inside the provider deadline still
consumed that deadline; the manager did not receive a separate full budget.

The process journal reports **63.86512 seconds**. The manager's recorded monotonic
start/exit interval is **63.292899 seconds**. These are local process/controller
measurements, not server-side reasoning or remote latency. Native JSONL has event
order but no timestamps. The job completed successfully before its runtime limit;
the recorded rejection was not a timeout.

## Actual acceptance layers

| Layer | Actual outcome |
| --- | --- |
| Grant / public non-consuming qualification | Issued once; ready |
| Reservation / actual provider dispatch | Reserved; **1**, native runtime attributed |
| Native startup / remote activity | Session, agent messages and tool actions observed |
| Terminal turn | `turn.completed` present; native usage emitted |
| Final proposal bytes | Retained 962-byte `candidate-proposal/v1`; read-only schema/source-identity validation passed |
| Live proposal acceptance | **Not accepted**; no completed `transport.json` or `proposal-result` published |
| Target / whole-job completion | Verified success, exit 0 and terminal whole-job evidence |
| Account-runtime completion | **Rejected**: `runtime_inventory_unavailable`; no accepted receipt |
| Final source topology | **Rejected** by existing strict inventory; protected directories remain |
| Capture / admission | Not reached |
| Trusted finalization / exact candidate-object verification | Not reached |
| Candidate tree / commit / ref | None |
| `orchid_trusted_finalizer` provenance for this trial | None |
| Required contained checks / independent acceptance | Not run |
| Owned-job cleanup | Verified; original PID/cgroup absent, exact service no longer loaded |

Native session: `<CODEX_THREAD_ID_5>`. A native turn ID was not
reported. The retained session record matches the stream and the managed
intent/identity. The public failure result returned neither session nor proposal
nor usage; the native observations here do not rewrite that result or supply the
missing transport/account-runtime evidence.

The account observer recorded one attributed helper with a clean live inventory.
Its failed terminal disposition records no finer exception reason. A bounded
post-run observation of **only that exact helper** found its path absent; the
existing acceptance policy requires the attributed helper to remain present and
unchanged after completion. No account/shared-parent listing or credential-content
inspection was performed. This observation does not establish when or by whom the
helper disappeared. No receipt was fabricated, repaired or reclassified.

## Retained source and tests not reached

The source was inspected at the existing post-teardown boundary:

| Path | Actual change | Final mode |
| --- | --- | --- |
| `greeting.py` | Changed, 96 → 133 bytes | `100644`, preserved |
| `test_greeting.py` | Changed, 230 → 232 bytes | `100644`, preserved |
| Prohibited `README.md` | Unchanged, 24 bytes | `100644`, preserved |
| `.git`, `.agents`, `.codex` | Unexpected empty directories remain | `0755` each |

No assigned regular file was missing and no extra regular file was found. Strict
source inventory rejected `task candidate path cannot grant access to .git`.
The directory creator is not established by the retained stream. An empty `.git`
directory does not establish Git initialization. None of these objects was removed,
normalized, ignored, recreated or admitted as trusted input.

The model voluntarily ran
`PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -m unittest -q`, with native command
exit 0. Its read command also exited 0. These editing-time observations are not
the required contained checks and do not establish independent acceptance.
No candidate test view or candidate ref was created. The authoritative fixture's
HEAD and main ref still equal the trusted base revision.

## Cleanup, usage, evidence and stop

The verified managed completion digest is
`b36c7961cd8965b2e0a6b898a5a9ad94c571d2945b5fbed2f5dcd5c7296be81f`.
The existing cleanup path retained a cancellation stop-intent, but it did not
replace the already-successful terminal receipt. Read-only checks confirmed the
original PID `3405663` and cgroup absent and the exact owned service `not-found`.
No additional stop was needed or sent, and unrelated processes were not stopped.
Source and invocation scratch remain retained as evidence.

Native usage as emitted: **36,062 input tokens** and **1,709 output tokens**,
total **37,771**. The 15,872 cached-input tokens are an input subcount; the 300
reasoning-output tokens are an output subcount. Cache-write input was reported as
zero. Subcounts were not added again. Gateway usage remained unreported, and
USD/subscription charge is **unknown**. One dispatch counts one top-level Orchid
invocation, not underlying HTTP requests or tool iterations.

Strict final live scans found zero credential-shape/link findings in trial
authority (40 files), status authority (18), controller records (5), source content
(3) and retained invocation scratch (one zero-byte file). This does not waive the
failed source topology or account-runtime gate. Preparation postflight covered
nine authorities and 17 bound credential-free native runtime scopes. Persistent
account roots were not recursively scanned or indexed; native helper references
were not recursively followed. Mutable SQLite stores are scanned but excluded
from immutable file references.

Evidence root:
`/home/<USER>/.orchid-second-writer-20260916`.
[The evidence index](phase2b2_second_writer_trial_evidence.json) links the actual
grant, reservation, disposition, native output, completion, source observations,
scans, test logs, configuration/code bindings and preparation proofs.
Controller observations are under `observations/`; they are labeled separately
from native and manager records.

All 80 references in the first trial's immutable index and the first family's
controller/source object identities were preserved. The C1 report and indexes
remain unchanged. Its old test-file dependency is historical: C2 adds two
fake-clock cases there. Its real-candidate-report dependency retains its original
text as an unchanged prefix, followed only by the requested C2 link.

The precise remaining blockers are rejected account-runtime completion and the
retained protected source directories. The valid terminal bytes and successful
process cleanup do not complete the required acceptance chain. Both trial
allowances remain zero. No retry, resume, replacement context, third trial, code
repair, new diagnostic phase, production routing, assigned-worker publication,
completed WorkerOutput, review approval, integration, DONE transition or push
followed this outcome.
