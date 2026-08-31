# Deterministic Control-Plane Truth Slice Report

## Result

The first deterministic vertical slice is complete. A human-authored frozen-v1 ticket was
claimed atomically, implemented by the mock worker in an execution-scoped worktree, verified on
its exact commit, reviewed by an organization-independent mock reviewer in a separate read-only
worktree, retested in a clean integration worktree, and fast-forwarded to `main`. The task became
`DONE` only after the state store found a successful integration result and a persisted
`MARK_DONE` action for the integrated SHA.

This is the requested mock-provider slice, not the real-model P0 acceptance run described in
`CONTROL_PLANE_MVP.md`.

## Phase 1D2 profile cutover

The normal demo/factory path is now configuration-driven. The same complete truth slice is proven
under both safe mock profiles with no lifecycle source change:

| Profile | Implementation | Review |
|---|---|---|
| `mock_a` | `mock_b_provider` / `mock_model_b` / `mock_group_b` | `mock_c_provider` / `mock_model_c` / `mock_group_c` |
| `mock_b` | `mock_a_provider` / `mock_model_a` / `mock_group_a` | `mock_b_provider` / `mock_model_b` / `mock_group_b` |

Both runs have the exact `READY -> RUNNING -> SELF_TEST -> REVIEW -> INTEGRATION -> DONE`
sequence, equivalent source/test/review/integration/final-tree evidence, one implementation call,
one review call, and verified pre-invocation configuration snapshots. A profile-changing restart
does not redispatch an uncertain invocation or replace its original snapshot. See
`PHASE1D2_PROFILE_CUTOVER_REPORT.md` for the complete proof.

## Exact scenario

The disposable fixture is built by `supervisor.demo.create_demo_fixture` in a temporary Git
repository. It contains:

- `greeting.py`, initially returning `Hello <name>`;
- `test_greeting.py`, initially checking the baseline behavior;
- a frozen `README.md`; and
- `main` pinned to the fixture base while the primary checkout remains on `fixture-control`, so
  the integration ref can be advanced atomically.

Ticket `TS-0001` authorizes changes only to `greeting.py` and `test_greeting.py`, prohibits
`README.md` and `.gitignore`, and requires the exact unit command plus a commit with subject
`Punctuate greeting` and these trailers:

```text
Orchid-Task: TS-0001
Orchid-Execution: exec-TS-0001-1
```

The deterministic mock worker:

1. changes `greeting.py` to return `Hello, <name>!`;
2. updates the original test and adds a name-preservation test;
3. runs the ticket's unit tests;
4. stages only those two files; and
5. creates the required commit and worker report.

The implementation context packet was 3,848 bytes in the evidence run, within the 65,536-byte
limit. Its manifest included the complete ticket, the two owned files, the frozen interface, the
test command, source hashes, and no omissions. The review request contained the complete ticket,
the exact base-to-candidate patch, and deterministic verification evidence; it excluded the
implementer's rationale and self-assessment.

Run the disposable demo with:

```bash
PYTHONPATH=src python -m supervisor.demo
```

The safe default is explicitly `mock_a`. Select the other proven mock profile with
`--profile mock_b`; real profiles are not accepted by this demo entry point.

Use `--keep <directory>` to inspect its SQLite database, worktrees, logs, reports, and review
artifacts instead of disposing them at process exit.

## Evidence run

The report evidence run occurred on 2026-08-31 IST in a disposable repository. Its exact Git
identities were:

| Purpose | Commit |
|---|---|
| Pinned fixture base / previous `main` | `c5408603404af858ca058b802863ef09bf70c9c3` |
| Mock-worker candidate | `dcc2872f81053850d2c331d61c0cb757a77678f3` |
| Rebased and integration-tested head | `dcc2872f81053850d2c331d61c0cb757a77678f3` |
| Final `main` | `dcc2872f81053850d2c331d61c0cb757a77678f3` |

No rebase rewrite was necessary because `main` had not moved. The diff was exactly two files,
seven insertions, and four deletions. All required commit subject and trailer checks passed.

Three distinct durable worktree records were present:

| Role | Branch |
|---|---|
| Implementation | `task/TS-0001/exec-TS-0001-1` |
| Review | `review/TS-0001/review-TS-0001-1` |
| Integration | `integration/TS-0001/integrate-TS-0001-dcc2872f8105` |

The implementation execution recorded `mock-worker-org`; the review execution recorded
`mock-review-org`. The reviewer returned `APPROVED` with zero findings for the exact candidate
SHA. Every one of the seven material supervisor actions was persisted before its effect and
ended as `applied`: `ACCEPT_TASK`, `DISPATCH_IMPLEMENTER`, `RUN_VERIFICATION`,
`DISPATCH_REVIEWER`, `APPROVE_INTEGRATION`, `INTEGRATE`, and `MARK_DONE`.

## Task events

The immutable event ledger for the evidence run contained 24 events:

| Sequence | Durable event |
|---:|---|
| 1 | Ticket created in `DRAFT` with pinned base evidence. |
| 2–4 | `ACCEPT_TASK` planned; `DRAFT -> READY`; action applied. |
| 5–7 | `DISPATCH_IMPLEMENTER` planned; atomic claim performed `READY -> RUNNING`; isolated worktree/context recorded; action applied. |
| 8 | Normalized mock implementation result recorded as `succeeded` at candidate `dcc2872f81053850d2c331d61c0cb757a77678f3`. |
| 9–11 | `RUN_VERIFICATION` planned; `RUNNING -> SELF_TEST`; exact-SHA verification and candidate test recorded; action applied. |
| 12–14 | Review worktree and request recorded; `DISPATCH_REVIEWER` planned; `SELF_TEST -> REVIEW`; action applied. |
| 15–16 | Independent mock review execution and `APPROVED`/zero-blocking review recorded. |
| 17–19 | `APPROVE_INTEGRATION` planned; `REVIEW -> INTEGRATION`; explicit supervisor diff approval applied. |
| 20–21 | `INTEGRATE` planned; rebase, integration test, atomic fast-forward, and final-head check completed; action applied. |
| 22–24 | `MARK_DONE` planned for the integrated SHA; `INTEGRATION -> DONE`; action applied. |

The externally required state sequence was therefore exactly:

```text
READY -> RUNNING -> SELF_TEST -> REVIEW -> INTEGRATION -> DONE
```

The existing store uses those requested phase names. They correspond to the frozen document's
`READY -> EXECUTING -> VERIFYING -> REVIEWING -> INTEGRATING -> DONE` vocabulary; reconciling the
serialized names is listed below as pre-real-provider compatibility work.

## Tests

The worker first ran the fixture's tests inside its implementation worktree. The supervisor did
not trust that claim and ran the ticket command independently twice on exact Git commits:

| Stage | Command | SHA | Result |
|---|---|---|---|
| Candidate | `/home/<USER>/hack/tools/python/bin/python -m unittest -v` | `dcc2872f81053850d2c331d61c0cb757a77678f3` | Exit 0; `succeeded` |
| Integration | `/home/<USER>/hack/tools/python/bin/python -m unittest -v` | `dcc2872f81053850d2c331d61c0cb757a77678f3` | Exit 0; `succeeded` |

The candidate verifier also passed commit ancestry, minimum commit count, exact subject/trailers,
owned/prohibited scope, frozen-interface preservation, absence of unexpected untracked files,
and worker-report identity/head/file checks.

The complete Orchid repository suite passed after the Phase 1D2 cutover:

```text
PYTHONPATH=src python -m pytest -q             # 284 passed
git diff --check                              # passed
```

## Negative and recovery results

| Scenario | Durable result | Safety result |
|---|---|---|
| Failed candidate test | `RETRYABLE` after `SELF_TEST` | No review, no integration result, and `main` remained at the base. |
| Reviewer rejection | `RETRYABLE` with `CHANGES_REQUESTED` and one blocking `major` finding | No integration result and `main` remained at the base. |
| Mock-worker process timeout | Execution normalized to `timed_out` with `failure_kind: timeout`; configured route moved to `PROVIDER_WAIT` | Timed-out process group was terminated; no candidate or integration, and no task revision retry was consumed. |
| Supervisor restart | First supervisor terminated immediately after durable `SELF_TEST`; a fresh supervisor loaded the database and worktree journals and reached `DONE` | Exactly one implementation execution existed; the provider was not redispatched. |
| `STOP_ALL` during execution | Global mode became `STOPPED`; task became terminal `CANCELLED`; live cancellation token stopped the mock invocation | Worker write did not occur, no integration result existed, and `main` remained at the base. |
| `PAUSE` / `RESUME` | `PAUSED` held the ticket in durable `DRAFT`; `RUNNING` resumed the same supervisor loop | The resumed ticket completed normally and both control events remained recorded. |

These are automated by `tests/supervisor/test_truth_slice.py`, with the two-profile proof in
`tests/supervisor/test_profile_cutover.py`. Failed implementation and review
worktrees are retained for inspection. Idempotent action keys, execution-scoped worktree journals,
content-addressed artifacts, exact-SHA test rows, and the persisted integration intent allow a
fresh supervisor to reconcile completed side effects instead of duplicating them.

## Remaining work before real provider integration

1. Implement real adapters only after the frozen gateway boundary is corrected to the explicit
   `invoke raw result -> classify AdapterOutcome` interface. The current gateway/mock foundation
   still has its earlier cooperative-cancellation adapter shape; the supervisor compensates by
   emitting the frozen normalized execution result.
2. Reconcile the state enum names with `FROZEN_CONTRACTS.md` through an explicit compatibility
   migration. This slice intentionally preserves the user-required and existing
   `RUNNING`/`SELF_TEST`/`REVIEW`/`INTEGRATION` scenario.
3. Add provider qualification fixtures, cheap-first configuration, organization policy, real
   preflight/auth/quota handling, usage/cost capture, and evidence-backed strong-model escalation.
4. Harden process recovery across an operating-system `SIGKILL`: reconcile durable PIDs/tmux
   panes, terminate or adopt orphaned process groups, and preserve partial uncommitted output
   before any clean retry. Stage-boundary restart and in-process `STOP_ALL` are proven here.
5. Replace the mock review decision with a genuinely independent provider and run the separate
   acceptance-evidence reviewer required by the MVP document.
6. Add the revision worker loop that consumes accepted findings and prior deterministic failures;
   this slice safely stops at `RETRYABLE` for failed tests and rejected reviews.
7. Add production-grade sandboxing, credential isolation, secret scanning, symlink/race hardening,
   repository corruption recovery, and broader contract serialization fixtures before granting a
   real provider write authority.
8. Run the same fixture with a real model-authored change. Per `CONTROL_PLANE_MVP.md`, the mock
   trace proves the control machinery but does not by itself complete real-model P0 acceptance.

No Claude, DeepSeek, OpenCode, Codex, dashboard, HTTP API, or deployment behavior was added.
