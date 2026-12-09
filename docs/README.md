# Orchid — Architecture Documentation

**Orchid** is a local-first, single-node, deterministic control plane that drives LLM coding
agents (Claude Code with Opus/Sonnet, Codex CLI) to develop a commercial software product on
one 24×7 Ubuntu server with minimal human involvement.

These six documents define the architecture. They are designed to be read in order, but each is
self-contained with explicit cross-references to siblings.

## Document index

| Document | Lines | Scope |
|---|---|---|
| [`architecture.md`](architecture.md) | 2517 | **Hub document.** Goals, design axioms, system context, component inventory, control loop, data flow, orchestrator model, provider adapters, session lifecycle, SQLite schema, gate pipeline, dashboard API, observability, failure-mode table, SLOs, autonomy levels. |
| [`task-state-machine.md`](task-state-machine.md) | 1957 | Entity model (objectives → tickets → attempts → runs), state catalog, transition tables with guards and effects, failure classification, retry/backoff/circuit breaking, recovery semantics, escalation model, invariants, worked traces, testing strategy. |
| [`process-model.md`](process-model.md) | 1888 | systemd units, supervisor tick loop, run lifecycle, tmux model, leases/heartbeats/timeouts, concurrency/admission, modes (RUNNING/PAUSED/DRAINING/STOPPED), STOP_ALL semantics, restart recovery, scheduling, backups, chaos drills. |
| [`security-model.md`](security-model.md) | 1918 | Threat model, trust boundaries, permission tiers T0–T4, enforcement layers (OS users, filesystem, secrets, sandboxing, egress, git hooks), capability protocol, self-modification protection, prompt-injection controls, audit chain, human-in-the-loop policy, incident response, security drills. |
| [`repository-layout.md`](repository-layout.md) | 1146 | Control-plane tree, product-repo relationship, `var/` runtime layout, naming conventions, git model (worktrees, branches, hooks, history policy), policy/config files, database files/migrations, artifact/log layout, `.gitignore`/`.gitattributes`. |
| [`implementation-plan.md`](implementation-plan.md) | 864 | Milestones M0–M9 with exit criteria, sequencing strategy, dependency graph, first 28 build tasks, risk register, success metrics, kill criteria, autonomy ramp schedule. |
| [`PROVIDER_AVAILABILITY.md`](PROVIDER_AVAILABILITY.md) | 82 | Implemented provider availability tracker, limit-signal parsing and the `PROVIDER_WAIT` reconciler with its polling policy. A status report, not a design document. |
| [`ORCHIDCTL.md`](ORCHIDCTL.md) | 150 | The `orchidctl` CLI (Execution API v1 over the state store), its exit codes, and `repo_url` bare-mirror support. A status report. |
| [`DURABLE_ROOT.md`](DURABLE_ROOT.md) | 52 | The `~/.orchid` durable root, how it is chosen, the startup permission check and `orchidctl init`. A status report. |
| [`RECOVERY.md`](RECOVERY.md) | 52 | `orchidctl recover`: reconciling tasks, jobs and worktrees after a reboot or crash. A status report. |
| [`POLICY.md`](POLICY.md) | 103 | Standing per-project execution policy, how the supervisor consults it before a per-call grant, and `orchidctl policy`. A status report. |
| [`SCOPE_AMENDMENTS.md`](SCOPE_AMENDMENTS.md) | 147 | Scope amendments: a worker's request to widen `owned_files`, the standing policy's `auto_approve` / `never` / caps, owner decisions through the `approve` action, durable events, bench accounting. A status report. |
| [`T3_ENGINE.md`](T3_ENGINE.md) | 151 | The optional `t3_thread_v1` engine: runs an attempt as a T3 Code thread behind the provider gateway, pinned to 0.1.13. Setup, scoped session, security cautions, live-verification checklist. Fake-server tested only. |

## Key concepts

| Concept | Where defined |
|---|---|
| Design axioms A1–A10 | `architecture.md` §2 |
| Reconciliation loop (2 s tick) | `architecture.md` §5, `process-model.md` §3 |
| Permission tiers T0–T4 | `security-model.md` §4, `architecture.md` §3 |
| Gate sequence G0–G5 | `architecture.md` §11 |
| Autonomy levels L0–L4 | `architecture.md` §14.5 |
| Ticket states and transitions | `task-state-machine.md` §2–§3 |
| FailureClass and retry policy | `task-state-machine.md` §5–§6 |
| STOP_ALL semantics | `process-model.md` §8.4, `security-model.md` §10.4 |
| Audit hash chain | `security-model.md` §9, `architecture.md` §10.5 |
| SQLite schema | `architecture.md` §10 |
| Provider adapter contract | `architecture.md` §8 |
| Parent/child orchestrator model | `architecture.md` §7 |

## ADRs

Architecture Decision Records are stored in [`adr/`](adr/) and referenced from the
`knowledge` table for injection into agent context packs.
