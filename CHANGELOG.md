# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

No version has been tagged. There are no GitHub releases. Development continues
on `main`. Entries below are milestones taken from the
commit history and from `docs/`. A phase report is the evidence; a design
document in `docs/README.md` is the intended system, which is larger than the
code.

### Added

- Live provider availability and `PROVIDER_WAIT` reconciliation. A per-provider,
  per-account tracker (migration `0003`), limit-signal parsing into `retry_at`, and
  a reconciler that resumes parked tasks after the reset with no human action, never probes
  before `retry_at`, and follows the documented polling and backoff policy. Tested with the
  mock provider and a fake clock (`docs/PROVIDER_AVAILABILITY.md`).
- `provider-wait-tick` state CLI command and `RetryAtElapsedProber`: an idempotent, control-mode-aware
  pass that releases `PROVIDER_WAIT` tasks to `READY` once `retry_at` has elapsed, drivable from
  cron or launchd.
- Design baseline: architecture, task state machine, process model, security
  model, repository layout, and implementation plan. Index:
  `docs/README.md`.
- MVP control-plane foundation: SQLite state, provider-neutral worker gateway
  contracts, and isolated git, tmux, and process managers.
- Deterministic truth slice. A mock worker and an independent mock reviewer
  take a frozen ticket to `DONE` (`docs/TRUTH_SLICE_REPORT.md`). Configuration
  profiles and immutable snapshots drive that path
  (`docs/PHASE1D2_PROFILE_CUTOVER_REPORT.md`).
- Codex CLI adapter, workspace permission profiles, and managed invocation
  plumbing for a single Ubuntu host.
- Candidate capture, admission, and contained completion, with offline runs
  that reach `DONE` (`docs/PHASE2C2_SUPERVISOR_CANDIDATE_COMPLETION_REPORT.md`).
- Bubblewrap 0.12.0 preparation and an owner-run install handoff for
  `/opt/orchid`, plus a dedicated AppArmor profile. Upstream source is not in
  this repository (`docs/PHASE2C2_PATCHED_BUBBLEWRAP_BUILD_REPORT.md`,
  `docs/PHASE2C2_PATCHED_BUBBLEWRAP_INSTALL_HANDOFF.md`).
- Local patches for Codex CLI 0.153.4 under `tools/patches/` (descriptor
  ownership and workspace lock). Codex source is not vendored.
- OpenCode review adapter and a read-only review contract. One real DeepSeek
  review ran and was rejected by that contract
  (`docs/PHASE2D4_INDEPENDENT_REAL_REVIEW_AND_DONE_REPORT.md`).
- Authorized review-only continuation after a blocked review
  (`docs/PHASE2D4_2_REVIEW_ONLY_CONTINUATION_REPORT.md`).
- Durable lifecycle for synthetic runs, including reopen after process exit,
  through `DONE` (`docs/PHASE2D4_3_DURABLE_LIFECYCLE_READINESS_REPORT.md`).
- Open-source baseline: license, contributor docs, security policy, this
  changelog, third-party notices, project metadata, and GitHub CI scaffolding.

### Fixed

- Read-only review output that names the candidate's files or commit is
  rejected instead of accepted as approval
  (`docs/PHASE2D4_1_READ_ONLY_REVIEW_CONTRACT_REPORT.md`,
  `docs/PHASE2D4_INDEPENDENT_REAL_REVIEW_AND_DONE_REPORT.md`).
- Selected-account runtime and socket-probe failures were recorded and
  repaired in the Phase 2D3 reports without treating a blocked trial as
  `DONE`.
- Ubuntu's packaged Bubblewrap was not accepted for the helper after a
  sandbox-setup fix had been reverted. The project moved to a reviewed
  0.12.0 build (`docs/PHASE2C2_BUBBLEWRAP_REQUALIFICATION_REPORT.md`).

### Security

- Codex sandbox probes found workspace-write reads outside the worktree and an
  inherited environment variable. Write-enabled autonomous Codex stayed
  unqualified at that checkpoint (`docs/PHASE2A_CODEX_SECURITY_REPORT.md`).
- Later host qualification bound a patched Codex CLI, Bubblewrap 0.12.0, and
  the dedicated AppArmor profile. See `SECURITY.md` for what that does and
  what it does not do. No real model-written change has reached `DONE`.

[Unreleased]: https://github.com/siddharthakatiyar/orchid/commits/main
