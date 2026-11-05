# Phase 2D4.1 — read-only review contract correction

## Checkpoint and authority

Starting HEAD and actual D4 report-owning commit: `cb503d9a55fb6fad9ed0694cd43a4a39d95bebe5`, on `integration/mvp-foundation`, initially clean. Ordinary uid 1000; kernel `7.0.0-38-generic`; starting whitespace check passed. This checkpoint authorizes no external provider/API requests, generation, live grant, historical-state mutation, or real integration.

A read-only SQLite connection verified D33-0001 remains BLOCKED, with one successful OpenAI implementation and one invalid DeepSeek review. Candidate: `b8473299e29c34d372f8fa3e859edd4f0b6b922e`. The consumed D4 grant remains non-reusable. The original prompt, provider response hash, native events, managed terminal receipt, original invalid payload, and grant disposition were inspected without reopening the consumed operation. The current parser still rejects the exact preserved response with `opencode_review_revision_invalid`.

Evidence for this checkpoint is retained at `/home/<USER>/.orchid-d41-20261103`; fresh disposable fixtures and qualification are under `/dev/shm/od41`. A before/after content-and-mode index covers 476 original fixture, review, grant, and D4 evidence files. None of those files is an output target of this checkpoint.

## Exact correction

The old prompt supplied an empty-array template but did not distinguish candidate changes from reviewer-produced changes. The model described the implementation's two files and existing commit in fields that the adapter reserves for work performed by the reviewer.

Only the existing review prompt's instruction text changed in production. It now explicitly says:

- Review an existing candidate; do not modify repository files or create commits.
- `changed_files` describes files **YOU changed**, not the implementation candidate's file list.
- `commit_shas` describes commits **YOU created**, not the existing candidate commit.
- Return literal `changed_files: []` and `commit_shas: []`; do not copy candidate context into either field.
- Put the exact supplied full candidate SHA in **both `input_sha` and `head_sha`**, and in each finding's `candidate_sha`.
- Report actual observed defects; do not fabricate findings, test execution, or commits.
- Return the complete existing `worker_output/v1` template without omitting mandatory fields.

The existing instructions to evaluate correctness, scope, edge cases, tests, security, and unintended changes remain. No approval is prescribed. Blocking findings still determine the ordinary supervisor's negative verdict.

The frozen WorkerOutput contract, parser, semantic validator, gateway, native transport, authorization implementation, shared supervisor, state graph, and database schema are unchanged. Nonempty arrays are still rejected, including when accompanied by a favorable summary. No repair request, array clearing, normalization workaround, or historical reclassification was added.

The pinned OpenCode 1.18.34 `run` implementation was inspected from the retained source. Its existing `--format json` selects native event framing, not exact-schema enforcement for the model's content. No already-configured exact JSON-schema mechanism exists on this tool-free invocation route. Introducing provider-specific response-format/tool authority was unnecessary for this narrow correction, so the explicit prompt and existing strict parser remain. No web/API query was made to investigate this.

## Contract and lifecycle regression design

The contract matrix runs deterministic FAKE native events through the actual `OpenCodeReviewAdapter` and `ProviderGateway`. Only job/transport/account observations are test doubles. Production preflight, exact candidate binding, parser, semantic validator, output publication, and normalized classification run unchanged. Cases cover empty arrays, copied files, copied candidate commit, favorable summaries with changes, matching/missing/mismatched head SHA, malformed JSON, omitted mandatory fields, actionable findings, tampered source, and wrong grant/candidate authority. The exact original D4 payload is preserved as `tests/fixtures/opencode_review_invalid_d4.json` and must still fail.

The existing selection suite additionally checks same-group and mock-provider rejection, absent adapter, failed trusted tests, ineligible account, source tampering, and missing/altered/consumed authority. A prompt regression checks the corrected field semantics and exact revision template.

Three new disposable supervisor fixtures exercise the full route with synthetic approval, copied-change invalid output, and a blocking finding. They use the existing offline candidate fixture and contained tests. The reviewer is selected through ordinary configuration and immutable snapshots, uses the production read-only source/prompt preparation, actual installed OpenCode in its managed private-network sandbox, the actual adapter/gateway/parser, ordinary review ingestion, and existing integration machinery. The only upstream is an in-process FAKE SSE exchange; HTTPS construction is explicitly forbidden in the fixture. Account observations and authorization records are synthetic, labelled as such, and live only inside each disposable fixture. No live grant issuer is called.

Selected reviewer metadata remains `deepseek_primary` / `deepseek-flash` / `deepseek_primary_organization`, independently compared against the synthetic implementation group. The report summary and retained fixture evidence explicitly identify FAKE transport. These are simulated review outcomes, never evidence of an additional real DeepSeek review.

## Historical recovery boundary

There is currently **no supported review-only continuation** satisfying the requested D33 constraints.

- `TruthSliceSupervisor.run` returns the existing BLOCKED outcome; it does not dispatch another reviewer.
- `resume()` changes the supervisor control mode, not the task state. It cannot turn BLOCKED into REVIEW.
- The state graph allows BLOCKED → READY/ESCALATED/CANCELLED, but not BLOCKED → REVIEW.
- READY enters `_dispatch_implementation`, claims a new task attempt, and prepares a new implementation/revision execution. It does not preserve the accepted candidate as a review-only continuation.
- Reviewer execution IDs are derived from the task attempt number (`review-<task>-<attempt>`). Reusing the original attempt would reuse the consumed review identity and collide with persisted snapshot/result/retry history.
- The fixed D4 adapter/grant additionally binds the original task, execution, candidate, and single consumed operation. The active-assignment verifier excludes BLOCKED from active candidate completion reopening.

BLOCKED is not one of the state layer's two formally terminal states (DONE and CANCELLED); the limitation is the lack of an authorized review-only path, not a claim that all operator recovery is impossible. No historical task, failed row, disposition, grant, or transition was modified to work around it.

The smallest prospective design is a separately approved operator review-continuation action which binds and revalidates the existing accepted candidate and contributor snapshot, records an auditable legitimate state transition, allocates a fresh review execution identity independently of implementation-attempt numbering, and consumes a fresh execution-specific review authorization. It must preserve the failed review and consumed grant, disable writer dispatch, enforce independence and exact revision checks, and recover without duplicate dispatch after crashes or uncertainty. Existing actions/artifacts may be reusable storage; whether additional schema support is needed belongs to that design review. **No new transition, recovery route, or migration is implemented here.**

A future real review therefore requires both approval/implementation/verification of that controlled continuation and a separate explicit live authorization: the selected DeepSeek/OpenCode model and API account, exact unchanged candidate and original contributor, fresh review execution/snapshot/prompt/source bindings, current runtime and account eligibility, one new single-use grant, bounded deadline, and zero retries/fallback/implementation calls. Historical account eligibility is only a retained fact; it was not refreshed in this non-generating checkpoint. Merely authorizing another API call does not make the existing BLOCKED route safe to replay.

## Results and postflight

Validation completed without skips, xfails, deselection, or weakened production checks:

| Validation | Result | Retained log |
| --- | --- | --- |
| Prompt, adapter, gateway and authority regressions | 63 passed in 3.09s | `contract-final.log` |
| Original truth slice, separately invoked | 11 passed in 5.92s | `truth.log` |
| Configured execution, restricted candidate/grants, cancellation ordering, integration and Git regressions | 61 passed in 235.39s | `regressions.log` |
| Fresh native FAKE supervisor lifecycle fixtures | 3 passed in 506.69s | `offline-lifecycle-final.log` |
| Refreshed non-generating native qualification | 12/12 checks passed | `qualification-nov5.log` |

Logs and matching `*.status.json` files under the evidence directory retain exact commands, environment, timing, exit status and verified log hashes. The full repository suite was not rerun: production changes only one prompt string; shared review validation, lifecycle, transport, authorization and frozen contracts are unchanged. The focused matrix, relevant shared regressions, independent truth slice and actual managed-native lifecycle cover the affected route.

The final fixture results are:

| Fixture under `/dev/shm/od41/native` | Supervisor result | Integration |
| --- | --- | --- |
| `d41-approve-x9t521x9/fixture` | APPROVED → DONE | Exact candidate, contained editable-unit and independent-acceptance checks passed; default head verified |
| `d41-copied_changes-j4f23_rm/fixture` | Invalid output → BLOCKED; no accepted review | None |
| `d41-reject-018t6sbn/fixture` | CHANGES_REQUESTED → BLOCKED | None |

All three used one FAKE exchange, retained the selected DeepSeek independence group, and proved no redispatch on another supervisor run. On blocked fixtures, control resume left the task BLOCKED. The synthetic candidate was `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7`; it is not the historical real candidate. `FAKE-result.json` records zero external API requests and zero live grants for each fixture.

Initial test-development failures are preserved, not hidden: the first contract run had two failures from accessing `result.output` instead of `result.worker_output`; only the test was corrected. The first three native fixtures failed because the test mutated an already-bound authority payload to add a simulation marker (correctly caught by the production integrity guard), or expected that missing marker. Simulation metadata now lives on the synthetic authorization wrapper without changing its bound payload. The final runs above passed with all production checks intact. Test environment defaults were subsequently aligned with existing native tests; the recorded explicit environment values and exercised behavior are unchanged.

The November 3 qualification was refreshed on November 5 because its 24-hour validity expired. The new artifact is `/dev/shm/od41/qualification-nov5/qualification.json`, SHA-256 `5152e80450fcc26dd55880f51ad3427c83a7b9aacd81bc00d05ce1cc67ccb0a7`, expiring `2026-11-06T09:14:03.006648+00:00`. It binds the corrected prompt code and installed OpenCode 1.18.34 (binary SHA-256 `9ca0b9953d49997601655e54f846a3efa464f237e47c6f1b04716d0f2e64c4c2`), Bubblewrap 0.12.0, current kernel, policy and managed launch identities. All twelve checks passed: native JSON, one FAKE upstream, managed completion, retry denial, no redispatch, wrong-scope denial, read-only source, masked home, denied external network, private temporary storage, timeout and cancellation. No credential or API eligibility probe was performed.

`historical-postflight.json` confirms all 476 historical file/symlink entries have identical content, mode and size (or symlink target), with no added or removed files. This includes the original D33 database, original invalid response and consumed historical grants. D33 remains BLOCKED, with its one successful implementation and one invalid review, no accepted review, no real integration and no DONE. The exact original response still rejects. Durable `audit-copies/` contains the final FAKE result proofs and refreshed qualification evidence; copies are audit exports, not replacement execution authority.

Zero real model generations, zero external API requests, zero new live grants, no executable/system-policy changes, and no historical mutation occurred. Synthetic fixture authority records are explicitly simulated and confined to disposable fixtures. The focused code, tests and this report are committed together on `integration/mvp-foundation`; the resulting commit identity and clean-tree check are reported at handoff. No push is authorized or performed.
