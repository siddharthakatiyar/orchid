# Integration surfaces

**Status: planned.** Nothing in this document is an implemented API. Orchid does
not currently call F.R.I.D.A.Y. or ContextOS, and neither project is a runtime
dependency of this repository.

This note describes the role Orchid is intended to fill beside two other
projects by the same maintainer:

| Project | Repository | Intended role |
| --- | --- | --- |
| F.R.I.D.A.Y. | <https://github.com/siddharthakatiyar/friday> | Coordinator. The repository is expected to become public. |
| ContextOS | <https://github.com/siddharthakatiyar/ContextOS> | Knowledge layer. |
| Orchid | <https://github.com/siddharthakatiyar/orchid> | Execution engine for one supervised coding task at a time. |

F.R.I.D.A.Y. would decide that work should be done and would hand Orchid a
task. Orchid would run its existing loop: task contract, isolated worktree,
worker, deterministic verification, independent review, and local fast-forward
integration. ContextOS would supply bounded retrieved context. Orchid would
keep authority over requirements, scope, acceptance, and whether a candidate
may integrate.

## Execution API

A future execution API would accept an authorized task and would emit lifecycle
events for the states the supervisor already records (including draft, ready,
running, self-test, review, integration, blocked, and done).

The API is not specified here and is not implemented. There is no HTTP server,
webhook, or client SDK in this tree. Events would describe supervisor facts.
They would not grant writes, change the selected candidate, or mark work done.
Done would remain a deterministic supervisor result, as it is today.

## ContextProvider boundary

`docs/CONTEXTPROVIDER_CANDIDATE_BOUNDARY.md` records a proposed Orchid-owned
boundary for supplementary context. A future `ContextProvider` would receive an
authorized task, a verified source or candidate view, an explicit read scope,
and a byte budget. It would return a closed packet of excerpts with repository
paths, ranges, hashes, omissions, and a packet hash. Orchid would check that
packet against its pinned objects before use.

That boundary is a design note from Phase 2B2. It is not a claim about
ContextOS APIs. Indexing, authentication, MCP transport, and runtime execution
are deferred. Retrieval cannot expand scope, replace the task contract, or
authorize integration. Mandatory requirements stay Orchid-owned even when
retrieval is empty.

## What is available now

The offline mock loop in `src/supervisor/demo.py` is a local process. It reads
`config/control-plane.yaml` from this checkout and writes a disposable SQLite
database and git fixture. See `README.md` for how to run it. Host-qualified
native runs are described in the Phase 2 reports under `docs/` and are not an
integration API.
