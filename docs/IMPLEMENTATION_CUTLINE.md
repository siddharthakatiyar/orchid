# Orchid Implementation Cutline

## Purpose

This document classifies the components planned in Operation 1 by when evidence justifies their
construction. It does not delete the existing architecture or authorize implementation. The
existing documents remain a useful catalog of later mechanisms; this cutline prevents that
catalog from becoming the entry cost for one autonomous engineering loop.

The classifications are:

| Class | Decision test |
|---|---|
| `P0` | The first real ticket cannot travel from contract to tested, independently reviewed, safely integrated `DONE` without it. |
| `P1` | The truth slice can run without it on a controlled fixture, but real project code should not be entrusted to the system without it. |
| `P2` | Build only after real task evidence identifies the operational or throughput problem it solves. |
| `DEFER` | Unnecessary for this single-host, single-project control plane, or explicitly outside its purpose. |

Priority applies to the minimum capability described here, not to every feature currently grouped
under the same Operation 1 milestone.

## Cutline rules

1. P0 proves one vertical truth slice before horizontal infrastructure.
2. No more than three implementation workers may be live, including provider-internal subagents.
3. Every model worker gets a unique branch and worktree. No shared writable workspaces.
4. Every provider call goes through the frozen provider-neutral gateway.
5. Ordinary tasks start with the cheapest qualified model. Strong models require recorded failure
   or prior high-risk classification.
6. State and evidence are durable outside model sessions.
7. Deterministic verification, independent review, and explicit supervisor diff acceptance are
   all required before integration.
8. P0 is one process boundary where possible. A logical component does not imply a service.
9. No distributed system, dashboard, or planner hierarchy may be pulled into P0 to make a later
   feature easier.
10. A P2 component needs a written trigger based on observed real-task data before implementation.

## P0 — required before the truth slice

| Existing planned component | Minimum P0 scope | Preserve from Operation 1 | Explicitly exclude from P0 |
|---|---|---|---|
| Task/ticket model | Validate the complete task contract in `FROZEN_CONTRACTS.md`; pin one project, base SHA, owned/prohibited paths, frozen interfaces, acceptance criteria, tests, commit, and report rules. | Bounded tickets, immutable base identity, scope ownership, machine-checkable acceptance. | Objectives, dependency DAGs, contract tickets, autonomous decomposition, priorities, domains. |
| SQLite state store | Minimal durable tables/records for task state, executions, reviews, supervisor actions, and integration result; one writer. | SQLite, external durable state, immutable execution history, idempotency keys. | Full Operation 1 table inventory, read views, budget ledgers, decisions/capabilities, provider circuits, hash chain. |
| Task state machine | The ten-state machine and action preconditions frozen in `FROZEN_CONTRACTS.md`. | Explicit states, evidence-backed transitions, no model-driven completion, immutable `DONE`. | Fourteen-state production machine, pause/resume modes, elaborate failure taxonomy, exhaustive totality engine. |
| Supervisor | One deterministic coordinator that validates contracts, persists actions, dispatches work, checks evidence, reviews every exact diff, and serializes integration. It may initially be a foreground CLI process. | One decision authority, one state writer, deterministic control logic. | Nine-phase 2-second reconciler, systemd watchdog, HTTP intent inbox, scheduling fairness, notification logic. |
| Concurrency guard | Globally refuse a fourth live implementation worker and one live implementation/revision execution per task. Count provider subagents. | Bounded concurrency and explicit admission. | Domain/provider slot graphs, resource prediction, load tests at 20 workers, dynamic scaling. |
| Worktree/branch manager | Unique branch and worktree for every implement, revise, and review worker; record before invocation; retain failures for inspection. | Git as code truth, immutable attempt identity, path isolation, no force push. | Worktree leases, fence tokens, elaborate GC/retention, mirror-side hook matrix, quarantine automation. |
| Provider gateway | One in-process neutral `invoke` boundary plus adapters. It records actual provider/model/org and normalized outcomes. | Existing adapter isolation, versioned classification, fresh sessions. | Network proxy, gateway daemon, provider-specific fields in task logic, circuit breakers. |
| Provider adapters | A qualified cheap implementation path, a qualified organizationally independent cheap review path, and a deterministic fake/dry path for orchestration tests. | CLI-specific argv/env/usage/error handling confined to adapters; permanent dry fixture. | Optional DeepSeek adapter, fallback chains, price optimization, broad signature corpus. |
| Worker runner | Invoke one worker in its worktree with timeout, fixed input, fresh session, and schema-validated output; record stdout/stderr/report hashes. | Short-lived bounded execution, artifacts rather than session memory. | tmux process host, heartbeats, cgroups, signal ladders beyond a basic timeout/cancel, remote callbacks. |
| Dynamic context builder | Hash-manifested task-specific context: full ticket, relevant repo instructions, directly relevant owned code/tests/interfaces, and prior accepted evidence for revisions. | Deterministic, byte-budgeted, task-specific packs. | World State Pack, all docs/repo preload, vector database, journals as conversational memory, global knowledge retrieval. |
| Deterministic verifier | Commit ancestry/trailers, authoritative changed-path scope, prohibited paths, declared frozen interfaces, and every ticket-required command on the exact candidate SHA. | Deterministic gates decide progression; worker test claims are non-authoritative. | Generic security/secret scan, AST tamper analysis, coverage trends, flaky quarantine, affected-test optimization. |
| Independent review | Separate provider organization, separate review branch/worktree, exact tested SHA, frozen finding schema, no implementer rationale, zero blocking findings to proceed. | Separation of duties, anti-anchoring, review tied to SHA. | `codex_testgen`, large bad-change benchmark, review precision metrics, review service. |
| Revision loop | New execution/branch/worktree with prior deterministic failures and accepted findings as explicit input; bounded attempts. | Fresh sessions and explicit carry-forward evidence. | Provider session continuation, automatic ticket splitting, semantic deadlock heuristics. |
| Integration | Clean integration worktree, serialized rebase, rerun required tests on rebased head, compare-and-fast-forward default branch, verify resulting head. | Single merge lane concept, no force push, tests on rebased commit. | Lease service, queue API, tags, post-merge duplicate suite, automatic revert, deploy gate. |
| Artifacts and logs | File-backed prompts/manifests/reports/logs/test/review/integration evidence with hashes referenced from durable state. | Inspectable forensic bundle and schema validation. | Hash-chained global audit, off-box export, tiered retention, dashboards over artifacts. |
| Local CLI | Submit/validate one ticket, run/resume the loop, inspect status/evidence, and return a non-zero exit on non-`DONE`. | Scriptable control and status. | REST API, SSE, phone UI, bearer roles, TOTP, shell completion. |
| P0 test fixtures | Positive truth-slice test plus refusal of fourth worker, scope violation, blocking review, red integration test, malformed worker output, and same-org review. | `dry_run` philosophy, exact negative acceptance cases. | Full chaos registry, model-based 30-day simulations, performance/SLO suite. |

P0 is not complete when only the dry adapter reaches `DONE`. It is complete when one real,
ordinary model-authored change reaches `DONE` and the evidence bundle passes independent audit.

## P1 — required before a real project

P1 turns a controlled proof into a system safe enough for valuable source code and unattended
runs. It should be driven by the already-working P0 contracts rather than replacing them.

| Existing planned component | P1 cut | Reason it is not P0 |
|---|---|---|
| Process supervision | Run the supervisor reliably under systemd; adopt or safely fail in-flight executions after restart; preserve idempotency. | A foreground process is enough to prove the first loop. |
| Kill, timeout, and stop controls | Process-group containment, hard timeouts, operator stop, and safe cleanup that never deletes evidence. | P0 needs a basic invocation timeout, not a full operational mode system. |
| Basic sandbox and OS separation | Separate control and worker users; restrict worktree/artifact paths; prevent worker access to DB/default-branch credentials; deny arbitrary push and privilege escalation. | The truth slice runs in a disposable, credential-poor environment. Valuable code needs a real boundary. |
| Egress and secret floor | Inject only provider credentials at execution, redact known values, restrict egress to providers and required package registries. | P0 may run on a dedicated fixture host without project or production secrets. |
| Protected-path and change-risk policy | Fixed protected paths, human approval for high-risk work, and refusal of destructive/default-branch operations by workers. | P0 accepts only ordinary reversible tickets. |
| Provider reliability | Bounded retries for transient failures, explicit auth/quota blocking, provider usage recording, and no strong-model escalation for infrastructure faults. | One supervised proof can be rerun manually; real unattended work cannot loop or disappear. |
| Spend guard | Per-run and per-ticket cost record plus a simple daily hard cap. | Cost recording is useful in P0, but multi-scope budgets are not required to establish correctness. |
| Durable recovery and backup | SQLite backup/restore check, artifact retention floor, stale worktree cleanup after supervisor approval, disk-space refusal. | Fixture loss is acceptable during P0; valuable task history is not. |
| Stronger deterministic preflight | Secret scan, dependency/lockfile policy, test-deletion detection, and project-specific build checks where the real repository needs them. | The exact controls depend on the real repository's language and failure modes. |
| Project registry and commands | One reviewed project configuration containing authoritative test/build commands and protected paths. | P0 can use a single fixed fixture configuration. |
| Audit log | Append-only ordinary event/action history with actor, reason, and evidence; verification for missing references. | A global tamper-evident chain is not necessary to prove the loop. |
| Independent launch review | A human other than the P0 implementer checks the truth-slice evidence and negative tests before valuable repository access. | This is the gate from experiment to real project, not machinery in the loop. |

P1 still has no dashboard requirement. A CLI, logs, and status report are sufficient until
operator experience shows that interface friction is blocking real work.

## P2 — build after real tasks prove the need

Each row has an evidence trigger. Without the trigger, it remains documentation inventory.

| Existing planned component | Trigger to build | Smallest justified version |
|---|---|---|
| Long-running level-triggered reconciler | Restarts or concurrent runs repeatedly require manual recovery, or scheduled unattended work is approved. | Reconcile durable desired state to process/worktree reality; no general workflow engine. |
| Leases and fence tokens | Real overlapping actions produce an ownership race that the single supervisor and unique paths cannot prevent. | Local SQLite lease for the specific contested resource, beginning with integration. |
| tmux hosting and attach workflow | Operators need persistent live inspection or supervisor restarts regularly interrupt direct child processes. | One tmux session as process host; never a source of truth. |
| Full retry/circuit-breaker policy | Recorded provider failures cause repeated wasted dispatch or provider-wide thrash. | Per-provider cooldown and bounded circuit state based on observed signatures. |
| Multi-scope budgets and economics | Per-ticket/daily caps fail to explain or control observed spend. | Add only the domain/provider windows supported by real attribution questions. |
| Metrics and SLOs | CLI evidence cannot answer a recurring operational decision. | Emit the few measures needed for that decision; no predeclared 21-metric suite. |
| HTTP API | A non-local operator or another trusted tool needs read/write access that CLI/file interfaces cannot provide. | Read-only status plus a narrow intent endpoint through the single writer. |
| Dashboard/phone UI | Measured operator time or missed decisions makes the CLI inadequate. | One “needs attention” view and stop action; no framework requirement. |
| Notifications | Blocked tasks wait materially longer because the operator does not poll status. | One outbound channel with deduplication; no inbound command path. |
| Planner | Human ticket preparation becomes the measured throughput bottleneck after enough successful manually specified tasks. | One read-only planner producing frozen task contracts for supervisor validation. |
| Domain policies and contract tickets | Real cross-area collisions or interface breakage recur. | Static ownership map and explicit dependency contract; not an orchestrator per domain/service. |
| Advanced scheduler/fairness | Three-worker capacity is persistently saturated and old ready tickets starve. | Deterministic FIFO/aging within the global cap. |
| `codex_testgen` or separate test author | Review evidence shows missing acceptance tests are a dominant escaped-defect source. | Use it only for the demonstrated risk classes. |
| Full test-tamper and flaky-test machinery | Workers actually weaken tests or flaky failures consume attempts. | Add detectors for observed repository patterns, not generic AST infrastructure first. |
| Post-merge G4 and auto-revert | The compare-and-fast-forward invariant fails to prevent post-integration regressions, or external mutation exists. | Verify current head and stop; add auto-revert only after its risk is reviewed. |
| Capability tokens and T0–T3 matrix | A real task requires temporary staging/network/secret authority. | One narrowly scoped, expiring grant for the demonstrated capability. T4 remains human-only. |
| Audit hash chain and off-box export | Compliance, hostile-admin threat, or forensic evidence requires tamper evidence beyond append-only history and backups. | Hash only the action/evidence ledger; export to one chosen target. |
| Multi-project support | A second real repository is approved and cannot use an independent Orchid instance cheaply. | Add project keying to frozen contracts and state; keep one supervisor. |
| DeepSeek worker adapter | DeepSeek V4 Pro is available and beats the current cheap-worker baseline on a representative, versioned benchmark. | Worker adapter behind the same gateway; absence of its key remains a normal configuration. |
| Autonomy promotion policy | Real quality, intervention, and spend data support a less supervised mode. | One explicit promotion/demotion rule set; do not prebuild five levels. |
| Larger corpus/chaos program | A real incident class or release gate needs repeatable fault injection. | Add one regression fixture/drill per observed or high-consequence failure. |

The planner, if justified, remains a single role. P2 does not authorize parent plus one domain
orchestrator per service.

## DEFER — unnecessary for this project

| Existing or rejected concept | Decision |
|---|---|
| Kubernetes, container orchestration as the control plane, multi-node HA, Raft, distributed locks | Defer permanently for the single-host design. Containers may later sandbox tests only. |
| Kafka, RabbitMQ, Redis Streams, or another dispatch broker | Defer permanently. Durable local state is the queue. |
| Microservices per planner, domain, provider, reviewer, CI, or merge role | Defer permanently. Keep role boundaries in-process or short-lived. |
| One orchestrator per product service/domain | Defer permanently unless the project is fundamentally re-scoped. Static ownership and one optional planner are sufficient. |
| Network LLM proxy/gateway service | Defer. The required gateway is an in-process neutral boundary over adapters. |
| Vector database or nondeterministic repository RAG | Defer. Use manifest-backed structural selection and repository search. |
| Generic plugin ABI and third-party control-plane plugins | Defer. Adapters are reviewed modules behind a frozen interface. |
| Self-hosted model serving | Defer. It is unrelated to proving or operating the control loop. |
| Generic CI/CD platform, deployment orchestration, autonomous production access, G5/T4 automation | Defer. Orchid P0–P2 ends at safely integrated source. |
| Multi-tenant OIDC/SSO/RBAC engine | Defer. This is a single-operator local system. |
| Distributed tracing stack/collector | Defer. Action ids, execution ids, evidence hashes, and structured logs are sufficient. |
| Real-time collaborative editing, built-in terminal emulator, WebSocket control channel | Defer. They do not improve autonomous correctness. |
| ML-driven concurrency or autoscaling | Defer. The worker ceiling remains three until measured evidence supports a separately reviewed change. |
| Fixed five-level `L0`–`L4` program and 98-day platform roadmap as an implementation prerequisite | Defer as a package. Individual mechanisms return only through the P1/P2 triggers above. |

## Disposition of the Operation 1 milestones

| Existing milestone | New disposition |
|---|---|
| M0 — Skeleton and state | Split. Minimal state, frozen transitions, action idempotency, and dry fixtures are P0. Hash chains, full schema, views, and model-based exhaustiveness are P2. Synthetic `DONE` is not the milestone. |
| M1 — Process spine | Mostly P1. Foreground supervisor and basic timeout are P0; systemd, restart recovery, stop controls, backup, and disk refusal precede real projects. Tmux, broad leases, modes, and chaos breadth are P2. |
| M2 — Git and deterministic gates | Core P0. Worktrees, scope, required tests, safe rebase, and fast-forward are the truth slice. Secret/tamper/flaky hardening is P1/P2; post-merge auto-revert is P2. |
| M3 — First real agent | Core P0, but it cannot precede minimal independent review. Cost hard stops and host hardening move to P1. |
| M4 — Independent review org | Minimal review, findings, revision, and separation of duties move to P0. Test generation and corpus/metrics breadth are P2. |
| M5 — Planning layer | P2 after manual ticket writing is measured as the bottleneck. Domain orchestrator hierarchy is DEFER. |
| M6 — Economics and resilience | Simple cost record/caps and bounded failure handling are P1. Sophisticated budgets, fairness, fallback, and circuit logic are P2. |
| M7 — Human interface | P2 and trigger-driven. A dashboard is explicitly not P0. |
| M8 — Security hardening | Split. Real-project safety floor is P1; staging capabilities, TOTP flows, and off-box audit are P2; T4 automation is DEFER. |
| M9 — Autonomy ramp | P2 policy after evidence. The fixed five-level ladder is not a prerequisite. |

## Preserved decisions

The cutline deliberately keeps the strongest parts of Operation 1:

- one host, one supervisor decision authority, and durable SQLite state;
- fresh model sessions and state outside providers;
- provider adapters isolating vendor churn;
- task-specific deterministic context packs;
- immutable Git commits and isolated worktrees;
- deterministic tests as necessary evidence;
- organizationally independent review tied to an exact SHA;
- serialized fast-forward integration; and
- no distributed infrastructure, message broker, vector database, or LLM-driven supervisor.

What changes is order and breadth: the thinnest version of each correctness boundary is built
together, before operational elaboration.

## Contract ownership for the next three workers

The next tickets must repeat the full ticket contract; this table is not a substitute for it.

| Worker | Owned areas | Prohibited overlap | Frozen inputs |
|---|---|---|---|
| 1 — durable core | Minimal store, task/action records, state transitions, concurrency accounting. | Gateway/adapters, Git operations, verification/review/integration behavior. | All serialized contracts and enums in `FROZEN_CONTRACTS.md`. |
| 2 — execution | Worktree/branch manager, gateway, adapters, runner, context manifest. | State semantics, deterministic gate verdicts, integration decisions. | Worker, adapter, and execution-result contracts; Worker 1's store API. |
| 3 — truth gates | Candidate verifier, independent review ingest, supervisor approval checks, integration, truth-slice fixtures. | Provider-native invocation and state schema changes. | Task, review-finding, supervisor-action, and state-machine contracts; Worker 1/2 APIs. |

## Integration order

Integrate Worker 1 first, Worker 2 second against the frozen core, and Worker 3 last against both.
Before each integration, the supervisor reviews the complete diff, runs deterministic tests, and
checks owned/prohibited files. Do not run a fourth implementation worker.
