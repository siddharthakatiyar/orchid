# Orchid Control Plane MVP

## Status and decision rule

This document narrows the architecture in `docs/architecture.md`, `docs/process-model.md`,
`docs/security-model.md`, `docs/repository-layout.md`, `docs/task-state-machine.md`, and
`docs/implementation-plan.md`. It preserves those documents as design inventory. Where they
conflict with this document about what must be built before the first autonomous truth slice,
this document controls the P0 cut.

The MVP has one purpose: prove that Orchid can take one complete, human-authored ticket through
an autonomous engineering loop and produce a correctly integrated commit with inspectable
evidence. It is not an operations platform, a planning system, or a user interface.

The proof is:

```text
valid ticket
  -> isolated implementation worktree and branch
  -> provider-neutral worker execution
  -> deterministic scope and test verification
  -> independent review of the exact tested commit
  -> supervisor integration decision
  -> rebase and deterministic integration verification
  -> fast-forward main
  -> DONE
```

The first milestone is complete only when this sequence succeeds with a real model-authored
change. A synthetic `dry_run` trace is a required test of the machinery, but is not the truth
slice.

## Truth-slice boundary

The first slice intentionally has these constraints:

| Dimension | P0 decision |
|---|---|
| Project count | One registered repository with one default branch. |
| Ticket source | One ticket supplied by a human or fixture; no autonomous planner. |
| Risk | Ordinary, reversible source change only. High-risk changes stop for a human and do not prove P0. |
| Implementation concurrency | At most three implementation workers globally; start with one. |
| Work isolation | Every model worker, including a reviewer, receives its own branch and Git worktree. |
| Providers | All calls pass through one in-process, provider-neutral gateway. At least one implementation adapter and an organizationally independent review adapter are configured. |
| Model routing | The cheapest qualified model starts ordinary implementation and review work. A stronger model is eligible only after a recorded concrete failure or an explicit high-risk classification. |
| State | Durable local state outside model sessions, with one control-plane writer. |
| Integration | One serialized integration operation; no merge queue service or distributed lease. |
| Interface | CLI and files only. No dashboard or HTTP API. |
| Deployment | None. `DONE` means integrated to the repository's default branch, not deployed. |

The three-worker value is a ceiling, not a throughput target. P0 need not demonstrate parallel
execution. It must make a fourth simultaneous implementation dispatch impossible.

## Minimum components

P0 contains seven logical components. They may live in one package and one supervisor process;
they are not independently deployed services.

### 1. Ticket loader and validator

The loader accepts the frozen task contract in `docs/FROZEN_CONTRACTS.md`. It rejects a ticket
before any model call if a required field is absent, the pinned base commit is unknown, owned and
prohibited paths are contradictory, required tests are empty, or the requested paths cannot be
represented safely.

The MVP does not generate, decompose, prioritize, or infer tickets.

### 2. Durable state store

Use the useful existing SQLite decision, but keep the first schema small. P0 needs durable rows
for tasks, executions, reviews, supervisor actions, and integration results. Artifacts and logs
may remain files whose paths and hashes are recorded in those rows.

One supervisor is the only state writer. Model sessions, terminal scrollback, provider session
ids, and in-memory queues are never authoritative. A restart may require an operator to resume
the command in P0, but it must not erase what ran, what commit was produced, or what evidence
was accepted.

P0 does not need the complete Operation 1 schema, an event hash chain, leases, budgets at every
scope, views for a dashboard, or a replay engine.

### 3. Worktree manager

For each worker execution, the manager:

1. pins an immutable `base_sha`;
2. creates a uniquely named branch;
3. creates a dedicated worktree for that branch;
4. records branch, path, base, role, and execution id before invocation;
5. never lets two workers share a writable worktree; and
6. retains failed worktrees until the supervisor records their disposition.

An implementation branch uses `task/<task-id>/<execution-id>`. A reviewer branch uses
`review/<task-id>/<execution-id>` and points at the candidate `head_sha`. The reviewer worktree
is configured read-only at the control-plane policy boundary; the branch exists to preserve the
one-worker/one-branch invariant and exact review input.

A revision is a new worker execution with a new branch and worktree. It receives the previous
candidate diff and accepted findings as explicit context. It never resumes a provider session.

### 4. Provider-neutral gateway and runner

The gateway is the only code allowed to invoke a model or provider CLI. It accepts a normalized
request, selects a configured adapter, records the actual provider/model, invokes the process,
and returns the frozen execution result. Provider-specific flags, authentication, streaming
formats, usage parsing, and error signatures stay inside adapters.

The gateway is a library boundary in P0, not a daemon or network proxy. This meets the
provider-neutral requirement without introducing another service or durability domain.

The runner uses a fresh model session, a fixed working directory, a timeout, and a
schema-constrained report. The worker may edit only its worktree. Its statement that tests pass
is never accepted as test evidence.

### 5. Dynamic context builder

The builder produces a task-specific manifest containing only:

- the complete ticket contract;
- the relevant repository instructions;
- files named by owned scope or selected from direct code/test dependencies;
- frozen-interface definitions relevant to those files;
- exact required test commands; and
- for revisions, prior deterministic failures and accepted review findings.

Every included item has a source path and content hash. The manifest records omissions caused by
the byte budget. The full repository, all architecture documents, old worker transcripts, and
unrelated tickets are not loaded by default. Workers may inspect additional files through normal
repository search, subject to the ticket's path rules.

### 6. Deterministic verifier

The verifier operates on the exact candidate `head_sha` and records command, exit code, duration,
and log hash. P0 verification is:

1. candidate commit exists and descends from the recorded base;
2. at least one required commit exists and required trailers are present;
3. every changed path is owned and no changed path is prohibited;
4. frozen interfaces named by the ticket are unchanged unless the ticket explicitly permits the
   named change;
5. every required test command exits zero; and
6. the worker report is schema-valid and identifies the same `head_sha`.

Checks 1–5 are control-plane evidence. The report in check 6 is attribution and handoff evidence,
not proof of correctness.

P0 does not require generic secret scanners, AST-based test-tamper detection, flaky-test
quarantine, coverage trend analysis, affected-test prediction, or a sandbox matrix. Those are
hardening work after the loop exists.

### 7. Independent reviewer and integrator

After deterministic verification, an independent review worker receives the ticket, the exact
`base_sha..head_sha` diff, and verifier results. It does not receive the implementer's rationale
or self-assessment. Its provider organization must differ from the organization that authored
the candidate. Ordinary review starts on the cheapest qualified independent model; strong review
is reserved for high-risk classification or a prior concrete review/verification failure.

The supervisor validates the review artifact, examines the exact diff summary and findings, and
records one explicit action: request revision, block, fail, or approve integration. This action is
the required supervisor review of every diff. A reviewer verdict alone cannot advance the task.

For approval, the supervisor requires:

- review and deterministic evidence reference the current `head_sha`;
- reviewer independence is proven from gateway-recorded identity, not self-report;
- no accepted finding is blocking; and
- no new commit has invalidated prior evidence.

Integration is serialized. The integrator rebases the approved candidate onto the current default
branch in a clean integration worktree, reruns all required tests on the rebased head, and
fast-forwards the default branch only if it has not moved. A conflict, red test, or moved branch
returns the task to revision or blocks it; it never force-pushes or guesses.

Because the same rebased commit is fast-forwarded, a second identical post-merge test run is not
needed for P0. `DONE` records and verifies that the default branch equals the tested integrated
head.

## End-to-end control flow

| Step | State | Required durable evidence | Failure action |
|---|---|---|---|
| 1 | `DRAFT -> READY` | Valid frozen ticket contract and pinned `base_sha`. | Reject ticket as `BLOCKED`. |
| 2 | `READY -> EXECUTING` | Worktree/branch record plus persisted dispatch action. | Remain `READY` or become `BLOCKED`; no model call without the record. |
| 3 | `EXECUTING -> VERIFYING` | Gateway execution result, schema-valid worker report, candidate commits and `head_sha`. | Retry under policy or become `BLOCKED`/`FAILED`. |
| 4 | `VERIFYING -> REVIEWING` | Scope/frozen-interface checks and all required tests green on `head_sha`. | `REVISING` when actionable; otherwise `BLOCKED`/`FAILED`. |
| 5 | `REVIEWING -> INTEGRATING` | Independent review, zero blocking findings, and explicit supervisor `APPROVE_INTEGRATION`. | `REVISING` or `BLOCKED`. |
| 6 | `INTEGRATING -> DONE` | Rebase result, green tests on integrated head, fast-forward result, and default branch equal to that head. | `REVISING` for conflict/test failure; `BLOCKED` for unsafe repository state. |

No step trusts a worker's prose in place of the listed evidence. No state transition is inferred
from terminal output alone.

## Model escalation policy

Model choice is a control-plane policy, not a ticket request.

1. Classify the ticket before dispatch as `ordinary` or `high_risk` using fixed rules. P0 truth
   slices must be `ordinary`.
2. Dispatch ordinary implementation and ordinary independent review to the cheapest model that
   has passed the role's qualification fixture.
3. Record concrete failure by kind: invalid output, deterministic test failure, blocking review
   finding, timeout with partial progress, or repeated provider failure.
4. A stronger model becomes eligible only when the recorded failure is plausibly capability
   related, or the ticket was classified high-risk before execution.
5. Authentication, quota, network, and harness failures retry or block through the same model
   class; they do not justify a stronger model.
6. Every escalation records the triggering evidence and selected model class.

This policy deliberately replaces the Operation 1 default in which Opus starts ordinary child
implementation.

## P0 acceptance demonstration

The truth slice is accepted only when all of the following are archived and independently
checked:

- a valid ticket containing every required ticket section;
- an implementation worker started through the gateway in its own worktree and branch;
- a schema-valid report and one or more correctly trailered commits;
- deterministic scope, frozen-interface, and required-test results for the candidate SHA;
- an independent reviewer in a separate review worktree and branch;
- a schema-valid set of findings for the same candidate SHA;
- a supervisor action explicitly approving integration;
- a clean integration worktree, rebase result, and green required tests on the rebased SHA;
- a fast-forward of the default branch to that exact SHA;
- a durable task record in `DONE`; and
- a second reviewer, not the implementer, confirming the evidence bundle satisfies these rules.

The acceptance suite also proves four negative cases: a fourth implementation worker is refused,
an out-of-scope edit cannot reach review, a blocking finding cannot reach integration, and a red
integration test cannot advance the default branch.

## Explicit contradictions and resolutions

The existing documentation contains useful decisions, but it does not currently describe this
minimum slice consistently.

| Existing statement or plan | Contradiction | MVP resolution |
|---|---|---|
| `architecture.md` and `implementation-plan.md` reject a custom LLM gateway/proxy and call adapters directly. | The binding workflow requires every provider call to pass through one provider-neutral gateway. | Freeze one in-process gateway API over the existing adapters. Do not build a network proxy or gateway service. |
| M0 declares success when a synthetic `dry_run` ticket reaches `done`, while git, processes, gates, review, and merge are explicitly out of scope. | That state cannot satisfy the architecture's own completion contract or prove an autonomous engineering loop. | Treat `dry_run` completion as a machinery test only. The first milestone is the real vertical slice defined here. |
| M3 permits a real LLM-authored merge before independent review arrives in M4. | Binding completion requires deterministic verification and independent review. | Move the minimal independent review and revision path into P0. No real model-authored change is `DONE` before it exists. |
| Current defaults use concurrency 4, M1 drills raise it to 20, and provider-internal fan-out is tracked separately. | Initial implementation concurrency is capped at three and hidden fan-out can exceed the intended limit. | Set one global cap of three implementation workers, counting provider subagents. Start the truth slice at one. Load/soak concurrency is not P0. |
| `models.yaml` starts `child_impl` on Opus and uses Sonnet workers. | Ordinary work must start cheap; strong models follow concrete failure or high risk. | Route ordinary implementation and review to qualified cheap models. Opus-class/strong models are escalation targets. |
| Operation 1 sequences roughly 30 deterministic infrastructure days before the first real model, and 49 days before independent review. | The first milestone must prove a complete vertical truth slice, not infrastructure breadth. | Build thin state, worktree, gateway, verification, review, and integration paths together; harden each after the slice. |
| Review runs are described as reading the implementation attempt's worktree/diff and are not assigned an isolated review branch. | Every worker must use an isolated Git worktree and branch. | Create a read-only reviewer branch/worktree at the candidate SHA for every review execution. |
| The existing supervisor is said to decide transitions but semantic diff review is delegated entirely to G2. | The binding workflow requires the supervisor to review every diff before integration. | Add an explicit, durable supervisor action that validates the exact diff, evidence, independence, and findings before integration. It does not add another model call. |
| `orchid-api` is described as read-only while also inserting `control_requests`. | This weakens the simple one-writer statement and creates an API before the first proof needs one. | Omit the API from P0. The CLI submits through the supervisor's local state boundary. Revisit an intent inbox in P2. |
| G4 reruns the full suite after fast-forward even when G3 tested the exact commit under an exclusive merge lane. | This duplicates expensive deterministic work before value is proven. | P0 tests the rebased head immediately before fast-forward and verifies `main` equals it. Post-merge reruns/auto-revert are later hardening. |
| Parent and domain orchestration are designed before task evidence exists, and the appended provider note fixes parent/domain orchestration to Opus. | The MVP is one supplied ticket, and the request forbids one orchestrator per service in P0. | No planner or domain orchestrator in P0. If planning is later justified, begin with one planner and retain provider-neutral routing. |

## P0 non-goals

P0 does not include a dashboard, HTTP API, phone controls, notifications, systemd deployment,
tmux durability, a planner, domain orchestrators, contract-ticket generation, multi-project
support, distributed infrastructure, a message broker, vector search, full security tiers,
capability tokens, off-box audit export, Prometheus, SLOs, autonomy levels, deploy gates, or
automatic production rollback.

These omissions do not relax the worktree boundary, provider gateway, persistent evidence,
deterministic verification, independent review, supervisor approval, or integration safety.

## Integration order for the next three workers

1. **Worker 1 — contracts and durable core:** implement the frozen schemas, minimal SQLite state,
   state transitions, concurrency refusal, and supervisor action ledger.
2. **Worker 2 — execution slice:** implement the worktree manager, provider-neutral gateway,
   runner, dynamic context manifest, and cheap-first routing using Worker 1's frozen contracts.
3. **Worker 3 — truth gates:** implement deterministic verification, isolated independent review,
   supervisor approval checks, serialized integration, and the positive/negative truth-slice
   acceptance tests.

Run at most three implementation workers. Each ticket must assign disjoint owned files, list
prohibited files, and freeze the contracts in `docs/FROZEN_CONTRACTS.md`; integration order is
1, then 2, then 3, with supervisor diff review before each merge.
