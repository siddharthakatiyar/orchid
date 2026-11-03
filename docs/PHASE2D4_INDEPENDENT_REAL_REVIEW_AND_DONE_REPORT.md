# Phase 2D4 — independent real review and trusted integration

**Result: REVIEW BLOCKED — one real review returned output rejected by the read-only adapter. No accepted approval, no integration, and no DONE.** The provider and account were available; the concrete blocker is invalid review output, not missing provider eligibility. The phase’s listed outcome categories do not explicitly name this terminal invalid-output case. It is neither a valid review rejection nor an uncertain invocation.

## Scope and starting checkpoint

Branch: `integration/mvp-foundation`. Starting HEAD and locally resolved D3.3 report-owning commit: `d35d961c4167307d9f6e01aa56238d886b5006f2`. Ordinary uid 1000, kernel `7.0.0-38-generic`. The owner approved preserving the accidental D3.3 report edit and restoring its committed wording. The original edit and patch are retained under `/home/<USER>/.orchid-d4-20261029`; the starting tree was then clean.

The original fixture `/dev/shm/od33-29/trial` remains present with its inode-bound authority. The existing completion bridge reopened its accepted candidate twice, using a read-only StateStore connection, without recreating success records:

- Task `D33-0001`, implementation `exec-D33-0001-1`.
- Candidate `b8473299e29c34d372f8fa3e859edd4f0b6b922e`.
- Base `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`.
- Implementation snapshot `cfgsnap-v1-e94ea49dee4c8cf5b05e9c4022c0a1f645ed92f3da566444f28419ee65312f63`.
- WorkerOutput SHA-256 `b1a68b1ded6fd1da739b9158df1b2702e3ee75ddf152d405dd28834bbfc9d723`.
- Original contributor group `openai_primary_organization`.
- Starting state RUNNING, one successful implementation, zero reviews, no integration result.

Original contained editable tests, independent behavioral acceptance, assigned branch, source/base, native completion and retirement were verified through the existing APIs. The consumed D3.3 grant was neither reset nor reused. A pre-dispatch comparison found all 1,727 indexed original files unchanged; older evidence and previous native sessions are also indexed independently.

## Owner-approved reviewer and billing

The owner selected “deepseek-flash via opencode,” then explicitly approved “use the API billed one. no problem. deepseek is api billed only.” That later instruction authorizes this selected API route despite the original phase prompt's prohibition on API fallback. No alternate route was selected.

The configured reviewer is `standard_reviewer:deepseek_exact_review`, provider `deepseek_primary`, genuine provider family DeepSeek, independence group `deepseek_primary_organization`, model ID `deepseek-flash`, through installed OpenCode `deepseek/deepseek-flash`. The existing OpenCode DeepSeek API account is used; no credential value is included in this report or copied to the native child.

Non-generating authenticated GETs to DeepSeek's documented `/user/balance` and `/models` returned HTTP 200, available balance, and the exact model ID. They generated no model output. See [DeepSeek account eligibility](https://api-docs.deepseek.com/api/get-user-balance/) and [model listing](https://api-docs.deepseek.com/api/list-models/). The sanitized, expiring observation and account-file hash are retained in `account-status.json`.

Installed OpenCode version `1.18.34`, SHA-256 `9ca0b9953d49997601655e54f846a3efa464f237e47c6f1b04716d0f2e64c4c2`, is unchanged. Group/other-write permission was removed from `.local`, `.local/share/opencode`, `.opencode`, and `.opencode/bin`; file bytes and the account file were unchanged. These directory permission changes are recorded separately.

## Narrow adapter and authority

New opt-in modules implement this one fixed review; existing supervisor, schema, gateway, candidate completion, integration, and native Codex modules are unchanged. `tools/run_independent_review.py` defaults to non-generating preflight. Its `--execute` mode calls the existing `TruthSliceSupervisor.run` for the original task. The configured composition contains only the review route and no writer adapter. A writer factory rejects any new implementation/revision operation.

The supervisor prepares the ordinary immutable reviewer snapshot and read-only worktree. The new route reopens the original implementation, checks contributor independence and trusted acceptance, reads exact Git blobs, compares them with the reviewer worktree, and supplies all three authorized files, a unified base-to-candidate diff, task requirements, trusted test evidence, and the frozen WorkerOutput/finding schema. The model cannot write source, publish Git refs, change task state, or authorize integration.

A fixed grant at `~/.local/state/orchid/restricted-trials/phase2d4-review-D33-0001` is issued only after the actual snapshot, candidate, account, prompt, source view, runtime qualification, and reviewer identities are bound. It permits one review invocation and one upstream generation request; zero retries, fallback, switching, implementation calls, or automatic refunds. Exclusive persisted reservations prevent reuse after failure or restart.

OpenCode's native retry policy can retry even with provider `maxRetries: 0`: an isolated fake-503 diagnostic observed two requests. Therefore the native child runs inside the managed Bubblewrap private-network namespace and can reach only a one-use Unix-socket transport gate. The trusted parent owns the existing API key and makes at most one HTTPS request to the fixed DeepSeek endpoint. The child receives an ephemeral local capability, never the real API key. Repeat requests are denied, failed upstream responses become non-retryable native errors, and redirects/fallbacks are absent.

Source is mounted read-only; host HOME, account paths, control database, Git authority, host IPC, and external networking are unavailable to the child. Native title/summary/compaction agents, tools, plugins, updates, and sharing are disabled. The native manager deadline is 150 seconds; upstream work is bounded more tightly, including a socket shutdown timer. The ordinary worker deadline remains 180 seconds. Managed whole-cgroup retirement is verified before accepting output.

Integration additionally reopens the ordinary review/result artifacts, exact candidate, independent snapshot identity, consumed grant, native session/turn and structured output, provider response model/hash, managed completion receipt, unchanged source, and applied ordinary approval action. It then uses the existing exact-candidate integration authorization and publication machinery.

## Non-generating qualification and regressions

Final native qualification is retained at `/dev/shm/od4/qualification-nov3/qualification.json`, digest `8d65bbca91d43248020f9df7819a04a82ff1c3c7fcf2544a6de3ce74b286a0b2`. All 12 checks passed: native JSON, exactly one upstream, retry denial, wrong-scope denial, source read-only, host HOME masking, external network denial, private temporary storage, managed completion, cancellation, timeout, and no redispatch. Five actual managed jobs exercised synthetic native success/failure, isolation, timeout, and cancellation. These use fake local responses and do not constitute real AI review. Qualification binds runtime/code identities, evidence-file hashes, and independently reopened managed receipts.

Account eligibility and all 12 native checks were refreshed on November 3 before the real run; the October 30 observations remain retained.

Completed tests:

- Original truth slice independently: **11 passed** (6.13 seconds).
- Existing resolver/snapshot/configured-execution/restricted-candidate gates: **136 passed** (229.84 seconds).
- Broader supervisor/integration/Git regressions: **90 passed** (948.30 seconds), including restart, tampered evidence, rejection, cancellation, publication, and DONE gates.
- Final new adapter and selection tests: **49 passed**. These cover malformed streams, exact SHA, forbidden source changes, independent selection, same-group/mock rejection, absent adapter, failed trusted checks, account ineligibility, missing/altered/consumed grants, one-use upstream, and restart denial.

First failures and corrections are preserved in the evidence directory: the first historical audit incorrectly rejected an existing idempotent artifact verification; its corrected version retained SQLite read-only enforcement. The first gate run had 30 failures and 106 passes because the new temporary root was group-writable; making only the owned test root private yielded all 136 passing. Native qualification first applied success-only receipt validation to an expected timeout, then found writable OpenCode parent directories; both were corrected without weakening terminal or isolation assertions. Eleven new selection tests initially had an incomplete routing-request fixture; the fixture was corrected. One broader test command named a nonexistent `tests/contracts` directory and ran no tests; the corrected command is recorded separately. No tests were skipped, xfailed, or deselected to obtain passing results.

## Retained evidence

Primary evidence directory: `/home/<USER>/.orchid-d4-20261029`. It contains clean preflight, original-candidate reopening, owner authorization, API eligibility, native retry diagnostic, qualification/test command logs with timings and hashes, exact release-file hashes, and postflight records. Original authority remains in `/dev/shm/od33-29/trial`; new native evidence remains under `/dev/shm/od4`. A 131-file durable audit export and hash manifest are retained in `durable-final` and `durable-final-manifest.json`, including a consistent SQLite backup. Durable exports are audit copies, not replacements for inode-bound originals.


## Actual real outcome — November 3

The authorized command was:

```sh
PYTHONPATH=src:. python tools/run_independent_review.py \
  --qualification /dev/shm/od4/qualification-nov3/qualification.json --execute
```

The tracked run used the controlled environment recorded in `real-review.status.json`. It completed in 45.65 seconds through the ordinary supervisor. It recovered the original implementation and advanced RUNNING → SELF_TEST → REVIEW → BLOCKED. No implementation model was invoked again.

- **Exactly one real reviewer invocation and one upstream generation request**, zero retries, fallback, switching, or revisions.
- Actual provider/model: DeepSeek `deepseek-flash`, via installed OpenCode, group `deepseek_primary_organization`, approved existing API account.
- Reviewer snapshot: `cfgsnap-v1-63f37b7eff356a21949dc733b4d9b3434759ef42c6ef700974346b2acdc95593`.
- Invocation: `review-D33-0001-1`.
- Native session: `<OPENCODE_SESSION_ID>`; native turn: `<OPENCODE_MESSAGE_ID>`.
- HTTP 200; raw provider chunks identify `deepseek-flash`; terminal finish reason `stop`; native exit code 0; managed whole-cgroup retirement verified.
- DeepSeek-reported usage: **2,352 prompt tokens, 410 completion tokens, 2,762 total**. Completion includes 138 reasoning tokens. OpenCode separates the completion into 272 output and 138 reasoning tokens. OpenCode reports estimated cost USD 0.0005988; actual billed cost was not independently verified.
- Exact reviewed candidate: `b8473299e29c34d372f8fa3e859edd4f0b6b922e`.

The response is valid JSON and reports no findings. However, it populated `changed_files` with `greeting.py` and `test_greeting.py`, and `commit_shas` with the existing candidate commit. This adapter explicitly requires both arrays to be empty for a read-only review. The preserved failure is `opencode_review_revision_invalid`, normalized as `invalid_output`. The prompt supplied an empty-array template but did not explicitly explain that these fields must remain empty rather than describe the candidate being reviewed. That ambiguity is a concrete limitation of this trial.

The model's favorable opinion is **not accepted review authority**. No output was rewritten, arrays were not cleared, and no result was reclassified to obtain success. The adapter did not actually edit files or create commits; this is an output-contract failure. The normal gateway result retains zero/unreported normalized usage because parsing rejected the result before returning usage; the actual usage above comes directly from retained provider/native streams, not those placeholder zeros.

The fixed reviewer grant is consumed and non-reusable. `completion.json`, upstream reservation/result/response, native JSON, managed receipts, and grant disposition are retained. The adapter completion has null accepted session/turn/output references following parse rejection; `final-outcome.json` independently extracts the observed native identifiers without altering completion records.

## Integration, recovery, and postflight

No review was accepted; `list_reviews` is empty. There is no integration result and no MARK_DONE action. No integration command or contained integration test was run on the real fixture. The exact default ref remains base `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`; the accepted implementation branch still identifies candidate `b8473299e29c34d372f8fa3e859edd4f0b6b922e`. **Actual final state: BLOCKED. DONE was not reached.**

Two subsequent calls to the normal supervisor retained BLOCKED, the same two execution records (one successful implementation and one invalid review), the same two provider invocation records, and the consumed review disposition. No redispatch occurred. The original completion was independently reverified before dispatch. After blocking, the existing active-assignment verifier deliberately refuses BLOCKED state (`handoff_completed_assignment_changed`); the audit records that restriction rather than bypassing it or claiming an active completion reopen succeeded. Immutable implementation evidence and branch identity were checked separately.

Final postflight found only the control database changed among the original 1,727 indexed paths, as expected from normal lifecycle persistence. Original implementation evidence/code, all 1,700 older indexed historical entries, original consumed grant, official/reviewed Codex binaries, OpenCode binary, Bubblewrap, and AppArmor policy remained unchanged. The source projection and account file match their grant bindings. The bridge socket was removed; no real account key was found in trial evidence. Credential-shape scans covered 31 new review files and 77 original authority files with no findings.

One older Codex session path had been compressed to `.jsonl.zst` between the historical index and this postflight. The first path-based audit failed on its absence; the follow-up decompressed it in memory and verified the exact original 65,794 bytes and SHA-256 `a5238c18629c25da68e2f76f1e6e7c734457535b937a27da24c0e604a4c1b3f4`. No session was restored or modified. Historical logical content is preserved, although that storage path changed. The first post-BLOCKED completion audit also failed on the active-state restriction described above; the corrected audit tests BLOCKED recovery without claiming active-assignment eligibility.

The final code is additive; shared supervisor/review/integration implementations and frozen schemas are unchanged. The full historical 1,402-test suite was not rerun in this phase. The independent truth slice, 136 existing gates, 90 broader lifecycle tests, 49 new focused tests, and current 12-check native qualification passed. Their counts overlap and are not a unique-test total. `git diff --cached --check` passed. All ten released code/configuration/test files still match the pre-dispatch release hashes.

## Remaining boundary and commit

The remaining blocker is the consumed trial's invalid read-only review output. Completing this candidate's lifecycle would require a separately authorized future trial and a clear prompt/contract treatment of candidate-description fields. This phase does not authorize retrying, reusing the grant, retroactively changing the response, resetting BLOCKED, or manually recording approval/integration/DONE.

The final HEAD is the commit containing this report, with subject `feat(orchid): record bounded independent review blocked on output contract`; its exact hash is returned with the final response and can be resolved with `git log -1 --format=%H -- docs/PHASE2D4_INDEPENDENT_REAL_REVIEW_AND_DONE_REPORT.md`. Finish on `integration/mvp-foundation`, clean, with no push.
