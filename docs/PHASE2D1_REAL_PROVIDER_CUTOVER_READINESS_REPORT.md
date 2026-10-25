# Phase 2D1 — Real-provider supervisor cutover readiness

## Decision and checkpoint

**Neither a restricted live implementation-only trial nor a real implementation-to-DONE trial is currently ready.** On October 25, final verification also found a host kernel change that invalidates the October 23 offline qualification; the single full-suite run has no terminal result. This checkpoint adds an opt-in restricted writer connection and tests it with FAKE transports. It does not activate production providers, issue a live grant, dispatch a real model, or claim independent real review.

The initial branch was `integration/mvp-foundation`, with a clean working tree. Starting HEAD and the owner of `docs/PHASE2C2_SUPERVISOR_CANDIDATE_COMPLETION_REPORT.md` were both `1706de0579097541a0bc3de66c069df1adfd55dc`. The final commit is the commit owning this report, resolved with `git log -1 --format=%H -- docs/PHASE2D1_REAL_PROVIDER_CUTOVER_READINESS_REPORT.md`; its concrete hash is returned with the completion message. No push is part of this checkpoint.

Evidence root: `/home/<USER>/.orchid-cutover-readiness-20261023`. The starting identities, qualification, clean Git state and private-root capacity are retained in `preflight.json`. Validation uses explicit UID 1000, mode 0700 roots under `/dev/shm/orchid-d1-20261023/{tmp,pytest,native}`. Historical fixture and allowance records are retained unchanged.

## Implemented connection

`RestrictedCandidateExecution` reuses the supervisor's existing explicit `offline_candidate` composition seam and `OfflineCandidateExecution` lifecycle methods. No second dispatcher, provider adapter, state machine, task contract or database migration was added. The default configuration remains unchanged and its real engines/providers remain disabled.

The restricted selection accepts only an implementation operation through `codex_cli_v1`, the OpenAI provider family, subscription billing, no environment credential references and a deadline of at most 180 seconds. The existing proposal preparation still requires one configured candidate, one invocation, no fallback, no candidate switching and no retryable failures. The existing resolver checks role/model capabilities and project policy; the adapter and request-specific qualification check the actual CLI capabilities and permission profile.

Selected proposal preparation now accepts the genuine persisted real-provider snapshot, with the same execution/invocation/source/task/service checks used by offline composition. There is no second selection and no replacement of contributor identity with the trusted finalizer. Native source preparation selects the existing edits-only mount-scaffold projection. The trusted operation factory must supply its applicable layout/runtime/account evidence and an authorized prepared operation; alternatively a supplied existing authorization reference is checked against the selected task/snapshot before runtime preparation and attached afterward. **The route contains no issuing function.** A grant binds a prepared source and snapshot, so authorization cannot be manufactured merely by constructing the route.

Before assignment and again immediately before dispatch, the route requires the real `CodexCliAdapter`, exact selected identity, pinned native executable, persistent account runtime, an existing linked grant and a successful public `dry_run_candidate_proposal` decision. The gateway and native proposal path retain their independent validation, exclusive reservation, pre-release authorization and no-redispatch claim. Authorized proposal dispatch removes only the supervisor-local `ORCHID_EXECUTION_ID` and `ORCHID_INVOCATION_ROLE` environment fields; identity remains in the immutable snapshot and managed intent, and the native account environment allowlist is unchanged. Offline qualification alone, fixture-only qualification, missing or changed authority, and stale generation/account evidence cannot pass these gates.

The C1 bridge accepts a restricted native assignment only with the existing trusted authorization link. Assignment includes the exact snapshot and authorization reference before proposal intent. Completion reopens the proposal, native account/managed completion, source capture, admission, trusted commit, contained checks and exact assigned branch. It requires the native intent's command and account binding to agree with the authorized assignment. Session and usage come from the retained parsed transport. The generated report is ingested through ordinary WorkerOutput completion; the implementation adapter is not invoked a second time. Existing offline assignment fields and simulated provenance remain unchanged.

## Actual provider and qualification inventory

| Contract | Current evidence and limit |
| --- | --- |
| Resolver and immutable snapshots | Existing configured execution service persists selection, capabilities, project policy and contributor identity. Native proposal preparation now preserves that selected snapshot. |
| Real adapter | `CodexCliAdapter` implements implementation, revision and review transport. Restricted candidate routing deliberately allows only the first implementation attempt; it does not enable revision loops. |
| Other real providers | `claude_code_v1`, `opencode_v1` and `direct_api_v1` are catalog placeholders, not available real reviewer adapters in this composition. API execution remains disabled. |
| Historical generation | [C4 report](PHASE2B2_THIRD_WRITER_TRIAL_REPORT.md) and [immutable index](phase2b2_third_writer_trial_evidence.json): one restricted `gpt-5.6-luna` writer produced `3f9c7f7ae1549caf2d1ac53fe6c83a3e818739c8`, passed admission, native retirement and contained checks. Its task stayed DRAFT; it was not a supervisor/review/integration/DONE proof. |
| Offline qualification recorded October 23 | [Phase 2D1 qualification](phase2d1_installed_helper_qualification.json), refreshed using the existing 38-probe, non-generating suite. It authorizes only `offline_contained_checks`, not model dispatch. Qualified at `2026-10-23T05:48:54.138783+00:00`, expiring `2026-11-22T05:48:54.138783+00:00`; the exact runtime binding is in that record. It passed on kernel `7.0.0-30-generic`; the current `7.0.0-38-generic` host is rejected with `codex_qualification_kernel_mismatch`. Expiry alone does not establish applicability. |
| Current generation qualification | No fresh, applicable real-account/native generation qualification was established. C4 evidence is historical; old code bindings, expiry and consumed allowances cannot authorize this implementation. |
| Current local account | Not inspected in this operation. No real account eligibility or remote usability claim is made. |
| Owner budget | All three historical trial families are consumed. Existing issuers name fixed historical scopes; a newly authorized future scope must be added explicitly. No grant was issued, reset, reused or refunded here. |

The native identity remains `/home/<USER>/.orchid-codex-descriptor-20260922/staged/bin/codex`, SHA-256 `b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1`. Bubblewrap remains `/opt/orchid/bubblewrap/0.12.0/bin/bwrap`, SHA-256 `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0`; its policy remains `/etc/apparmor.d/orchid-bwrap-012`, SHA-256 `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4`. No native build, global CLI installation, dependency, helper or system-policy change was made.

The old Phase 2C2 qualification was valid at entry, expiring `2026-10-23T14:31:27.573930+00:00`. Changing bound proposal code caused the expected `codex_qualification_launch_mismatch` on the first transport-refresh attempt. The old qualification file was preserved. The selector now points to the new Phase 2D1 record, published only after the existing full non-generating qualification suite passes. Earlier refreshes are retained as development evidence; preparation-order work and the subsequently observed supervisor/native environment mismatch each required fresh qualification of the changed code. There was no relabeling of old receipts or expansion to generation scope.

## Independent real review is blocked

`real_reviewer_readiness` resolves a distinct reviewer role from the persisted implementation contributor. A resolver exhaustion, mock selection, missing real adapter, mismatched selected adapter or absent review-specific authorization contract produces BLOCKED. Default full-trial mode checks this before writer preparation/dispatch. Explicit implementation-only mode can complete the writer and contained checks, but cannot proceed into real review or DONE.

Only the OpenAI real adapter is implemented here. Giving another OpenAI alias an invented independence group would not establish an independent real reviewer. The existing proposal grants authorize `candidate_proposal`; they do not authorize review. No candidate grant is repurposed and no mock reviewer is substituted. The existing native review-SHA guard, reviewer independence floor and exact-candidate integration rules remain intact.

A future fully live route therefore needs an actually available independent real reviewer, its capability/profile qualification and a separate bounded review authorization contract. This checkpoint deliberately does not add a new provider adapter or pretend those prerequisites exist.

## FAKE transport validation

All simulated native/account/manager/grant records are test-only and are **not evidence of real native generation or model review**. The synthetic grant is bound to a private file containing the inert text `simulated native bytes`, never the reviewed Codex executable. The test transport refuses any other target and runs only a pinned generated Python program that implements the proposal CLI/JSONL/output protocol. It does not execute the supplied native command. The actual parser, gateway, trial validation/reservation/pre-release checks, capture/admission, Git finalization, C1 handoff and completion ingestion remain active. Manager and account observations are explicitly simulated; behavioral acceptance runs through the real qualified contained runner.

Coverage includes valid selected native preparation; exact source/snapshot/assignment/proposal linkage; missing/expired/consumed/wrong-task/wrong-model authorization; unsupported engine, adapter, billing, credentials and deadline; missing/expired/offline generation evidence; wrong executable/policy; absent, same-group and incapable reviewer selection; mock-substitution rejection; cancellation before and at the lower dispatch boundary; exclusive reservation/restart behavior; and refusal to publish completion from an uncertain native attempt. Existing adapter/qualification tests cover helper identity, permission capability and native review-SHA failures. Existing offline lifecycle tests exercise full DONE, exact review/integration identity, stale/tampered evidence, cancellation and restart boundaries.

Final validation outcomes, including the FAKE native-protocol supervisor proof, are recorded below.

## Readiness for one future live operation

| Area | Status | Evidence / remaining prerequisite |
| --- | --- | --- |
| Restricted real implementation writer | BLOCKED | Opt-in wiring is implemented and tested with FAKE protocol transport. Fresh generation/account qualification and a newly authorized grant are absent. |
| Native local-account eligibility | NOT TESTED | Real credential stores were not accessed. Historical C4 status cannot establish current eligibility. |
| Execution lifetime / retirement | BLOCKED on current host | October 23 non-generating qualification passed initialization/retirement, managed completion, cancellation, timeout and recovery. The subsequent kernel change requires fresh host qualification; future generation also needs its own current account/runtime proof. |
| Current qualification and expiry | BLOCKED | The 38-probe record expires November 22 but is now inapplicable because the host kernel changed. It also retains offline-only scope; no real generation scope was issued. |
| Candidate capture and admission | READY in tested simulation | Real capture, edits-only admission, trusted finalization and behavioral checks consume FAKE protocol output; C4 separately demonstrates historical real generation. |
| Exact Git handoff | READY in tested simulation | Restricted assignment and retained authorization are tied to the original snapshot and exact candidate; ordinary WorkerOutput ingestion preserves contributor identity. |
| Contained tests | BLOCKED on current host | Exact-candidate contained checks passed on the previously qualified kernel. Current-host use requires a new non-generating qualification; no model-generated approval substitutes for these checks. |
| Independent REAL reviewer | BLOCKED | No available independent real adapter/group and no review-specific live authorization contract. Mock alternatives are rejected. |
| Integration / DONE | BLOCKED for a fully live trial | Existing offline path remains tested; live review prerequisites are absent. No live candidate was integrated or marked DONE. |
| Owner authorization / trial budget | BLOCKED | Historical allowances are consumed and unchanged; no new allowance exists. |

There is therefore no claim of “ready for a separately authorized restricted implementation-only trial,” and no claim of “ready for a real implementation-to-DONE trial.” Passing offline tests and historical C4 success establish neither current generation qualification nor fresh invocation authority.

## Minimum future owner authorization and preparation

Before further contained execution on the changed host, the existing non-generating qualification must be rerun and bound to the actual kernel; old receipts must not be relabeled. Before any new live dispatch, the owner would need to authorize a new, distinct fixed controller scope and bounded current account/native preparation. The resulting grant must bind the **actual future** task/source/snapshot/configuration hashes, selected account/runtime identity and status proof, exact native/helper/policy identities, generation qualification and expiry, prompt/schema, source scaffold and retirement policies, and output/permission bounds. Those future values are not available in this checkpoint and must not be invented or copied from C4.

The smallest next live operation would be an explicitly implementation-only trial: one `implementation_worker` / `implement` / `candidate_proposal` call using `codex_cli_v1`, `gpt-5.6-luna`, local-account subscription billing, no API credentials, a maximum 180-second generation deadline, one invocation, zero retries, zero fallback and zero automatic revisions. Task scope would be the pinned greeting fixture's existing `greeting.py` and `test_greeting.py` edits, with README prohibited, no creation/deletion, model Git authority or model-owned completion records. It would retain the existing source/admission/trusted commit/contained-test/handoff limits and stop without real review, integration or DONE. This describes the required authorization; it does not create it.

Before a fully live implementation-to-DONE trial could be authorized, the independent real reviewer adapter/group and its distinct review authorization must first be implemented and qualified. That grant would need its own selected snapshot, model/account/billing identity, one-call budget/deadline and exact candidate SHA, with read-only authority and no borrowed writer allowance. A separate approval of real integration would have to retain the normal review and exact-SHA rules.

## Final validation

Final independent truth slice: **11 passed in 5.92 seconds** (`truth-final.log`). Final selected-operation preparation: **8 passed in 4.78 seconds** (`selected-final.log`). The stable offline qualification passed all **38 probes** (`qualification-stable.log`). `full-suite-preflight.json` verifies private-root identity, 3,501,486,080 bytes available, current qualification, and exact runtime/helper/policy identities before the full suite.

Final focused route/preparation run: **34 passed in 203.35 seconds** (`route-stable.log`), including the actual configured-supervisor FAKE transport, exact handoff, crash/restart without redispatch and refusal to enter real review/DONE. The complete suite was started **once** using:

```sh
TMPDIR=/dev/shm/orchid-d1-20261023/tmp \
ORCHID_NATIVE_TEST_ROOT=/dev/shm/orchid-d1-20261023/native \
ORCHID_TRANSPORT_EVIDENCE_ROOT=/home/<USER>/.orchid-cutover-readiness-20261023/stable-qualification/transport \
PYTHONPATH=src:. python -m pytest -q --durations=15 \
  --basetemp=/dev/shm/orchid-d1-20261023/pytest/full-final
```

**Full suite: INCOMPLETE, not a pass.** On resumption on October 25, the process was absent and `full-final.log` ended with 334 passing progress dots, after the 21% checkpoint, without a pytest summary, traceback or recorded exit status. The cause of termination is unverified. The run was not silently repeated, and no skip, xfail or weakened assertion was introduced to obtain green. Focused validation is complete; regression coverage beyond the recorded progress remains unverified. Development failures are retained, not silently retried or turned into skips/xfails:

- `restricted-first.log`: 1 failed, 19 passed; fixed canonical JSON comparison of persisted lists versus immutable snapshot tuples. `restricted-second.log`: 20 passed.
- `restricted-third.log`: 1 failed, 23 passed; the new test's legacy supervisor construction lacked its required explicit empty implementation plan.
- `restricted-fourth.log`: 1 failed, 23 passed; uncertain completion correctly raised `account_runtime_evidence_missing`, while the test expected the narrower CandidateError subclass. The corrected test asserts that exact ValueError reason. `restricted-fifth.log`: 24 passed.
- `transport-refresh.log`: refused stale launch binding before any transport ran. Full offline qualification was refreshed rather than weakening the gate.
- `fake-completion-first.log`: the FAKE candidate completed capture, checks and worker handoff; the test then looked for session identity in the wrong artifact. It now checks the retained native transport, which the bridge independently reparses.
- `qualification-refresh.log` and `development-qualification.json`: successful development 38-probe qualification, retained separately from the final refresh after the preparation-order correction.
- `truth.log`: original mock truth slice, 11 passed in 6.25 seconds, independently executed.
- `route-final-first.log`: 2 failed, 32 passed. A standalone C1 fixture attempted to resume a legacy-created context after changing its configuration; the immutable context guard correctly refused it. That fixture now remains a standalone completion proof, while the separate actual configured-supervisor test covers lifecycle continuation. The latter test exposed the supervisor-local environment mismatch before native release; authorized proposal dispatch now removes those two controller metadata fields without relaxing the account boundary.
- `focused-gates.log`: 197 passed in 67.95 seconds before the narrow environment fix; final validation includes that fix.

- `route-final.log`: 1 failed, 33 passed in 206.35 seconds. The supervisor had already completed handoff and entered SELF_TEST; a redundant `bridge.complete` correctly refused the released worker claim. The test now asserts `handoff_assignment_not_owned` while retaining evidence verification and the restart/no-redispatch checks. No production ownership guard changed.
- `route-final-corrected.log`: interrupted explicitly after the first test edit matched the standalone completion assertion instead of the supervisor assertion. The standalone idempotence assertion was restored and the supervisor assertion corrected before the next focused run. This interrupted run is not counted as passing evidence.

Final verification: all **20 historical allowance files across three controller roots** match the entry hashes, sizes and modes (`historical-controller-final.json`). The final qualification check failed closed with `codex_qualification_kernel_mismatch`: the qualified kernel was `7.0.0-30-generic`, while the current kernel is `7.0.0-38-generic` (`final-identity-verification.json`). This environment change was not performed by this checkpoint. The October 23 qualification and passing test evidence are retained with their original binding; no current-host qualification success is claimed. This final check is recorded as a failure, and the full suite was not rerun. `git diff --check` passed before commit.

Zero real model/API calls were made. Native probes remained non-generating; no real credential store was read or modified, no live grant was issued, and no consumed allowance was reused, reset or refunded. Synthetic grants and simulated account observations were confined to disposable test fixtures. Production activation, global installation, system policy, historical fixtures and dependencies remain unchanged.

This checkpoint is committed locally on `integration/mvp-foundation`; its final commit is the owner commit of this report as described above. No push is performed. The final response records the concrete commit and post-commit working-tree status. The incomplete full-suite run and current-host qualification mismatch remain explicit validation limitations, in addition to the live-readiness blockers.

## Follow-up

[Phase 2D2 current-host qualification and live readiness](PHASE2D2_CURRENT_HOST_QUALIFICATION_AND_LIVE_READINESS_REPORT.md) records the subsequent recovery attempt and its terminal validation results. The Phase 2D1 outcomes above remain historical and unchanged.
