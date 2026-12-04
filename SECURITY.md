# Security

Orchid has no releases. There is no supported version range and no security
branch. The only maintained line is `integration/mvp-foundation`, which is also
the GitHub default branch. `main` is not the active development line. Fixes
land on the default branch when a maintainer merges them.

## Reporting

Report vulnerabilities through GitHub private vulnerability reporting:

<https://github.com/siddharthakatiyar/orchid/security/advisories/new>

Please include the commit you tested, the component (supervisor, provider
launch, sandbox helper, state store, or review/integration gate), and the
impact you can demonstrate. Leave out live credentials, session identifiers,
and copies of account files. If you need to show a path, describe it relative
to the repository or as a redacted absolute path.

Do not file a public GitHub issue for a vulnerability. The issue templates
point here on purpose. Allow time for a fix on the default branch before any
public write-up. There is no bounty program.

## Scope

In scope:

- The Python control plane in this repository: task authorization, the
  supervisor's state transitions, worktree and candidate handling, deterministic
  verification, review acceptance, and integration.
- Provider launch and containment code under `src/providers/` and
  `src/execution/`, including how credentials and the filesystem are exposed to
  a worker or reviewer.
- The Bubblewrap preparation and installation helpers under `tools/`, and the
  AppArmor profile shipped as `docs/phase2c2_orchid_bwrap_012.apparmor`.
- Patches under `tools/patches/` that change Codex CLI sandbox behavior, where
  the defect is in the patch or in how Orchid applies it.

Out of scope:

- Upstream Codex CLI, OpenCode, Bubblewrap, the Linux kernel, systemd, and
  model-provider APIs, except where an Orchid patch or launcher misuses them.
  Report those to their own maintainers.
- The designed dashboard, phone stop control, nftables egress proxy, secret
  broker, and audit export. They are specified in `docs/security-model.md` and
  are not running code in this tree. A missing future control is a design gap,
  not a vulnerability in a shipped feature.
- A person who already has local root, or physical access, on the host. The
  threat model states that this defeats on-box controls.
- Social engineering of the maintainer, and availability complaints against a
  development checkout that is not operated as a service.

## Running untrusted agents

Orchid's job is to run agents that read untrusted repositories and that can
follow instructions embedded in that content. The design treats both the
repository contents and the agent process as untrusted the whole time. Read
`docs/security-model.md` for the full intended model. This section says what
that document specifies and what this prototype actually enforces.

### Designed

`docs/security-model.md` specifies one single-tenant Ubuntu host and two
adversaries: untrusted content, and an agent that will misuse whatever
authority it has. A targeted attacker who is already root is out of scope. The
objectives, in priority order, include: no unattended path to production
credentials, secrets leaving the host only toward an allowlisted provider,
guardrail paths that cannot be quietly edited, `DONE` only from deterministic
gates, a reconstructable history, a bounded blast radius per run, a spend cap,
and a stop control that still works when the database is unavailable.

The designed enforcement stack is layered:

- Two OS users, one for the supervisor and one for agent processes.
- Filesystem modes so a worker cannot write the database or the integration
  branch.
- A secret broker that injects provider credentials for one run.
- PATH deny-shims for dangerous commands.
- Bubblewrap, under a systemd scope, when executing agent-authored code, with
  no network in that sandbox.
- nftables plus an allowlist proxy for any provider egress.
- The provider CLI's own permission profile.
- Git hooks that refuse pushes and history rewrites from a worker.

Permission tiers T0–T4 are part of that design. T4 is never granted to an
autonomous run. The document is explicit that several of these controls are
single-layered, and that concurrent runs share one agent user.

### Implemented in this prototype

The running code is the supervisor loop in `src/`, not the full stack above.

What is in the tree and has been exercised on the development host:

- The supervisor is the component that moves a task forward. A worker or a
  reviewer cannot mark `DONE` by saying so. Integration fast-forwards only
  after scope checks, required tests on the exact commit, and an accepted
  review. The offline mock demo (`PYTHONPATH=src python -m supervisor.demo`)
  shows that loop without a model. See `docs/TRUTH_SLICE_REPORT.md`.
- Each attempt uses its own git worktree and branch.
- Codex is launched through an adapter with an explicit permission profile.
  An early non-model probe
  (`docs/PHASE2A_CODEX_SECURITY_REPORT.md`) showed that the installed
  workspace-write profile still allowed reads outside the workspace and passed
  an inherited environment variable into the sandbox. Autonomous write-enabled
  Codex was recorded as not production-ready at that checkpoint. Later phases
  moved the qualified host onto a reviewed Codex CLI 0.153.4 build plus a
  private Bubblewrap helper.
- Bubblewrap 0.12.0 is prepared by `tools/prepare_bubblewrap.py` from an
  external release archive. The archive is not stored in this repository.
  `tools/install_bubblewrap_012.py` is an owner-run installer for a
  previously reviewed binary and for the AppArmor profile
  `docs/phase2c2_orchid_bwrap_012.apparmor`. The documented install prefix is
  `/opt/orchid/bubblewrap/0.12.0`. The profile attaches only to that binary.
  Its setup rules allow a broad set of mount, namespace, file, and network
  operations. The child profile denies capabilities. That is capability
  separation inside AppArmor, and it is not a restrictive filesystem policy.
  Ubuntu's packaged Bubblewrap was rejected for this use after a sandbox-setup
  fix had been reverted (`docs/PHASE2C2_BUBBLEWRAP_REQUALIFICATION_REPORT.md`).
  The build report's status at build time was prepared, not qualified.
  Later host reports record the same binary installed and used for offline
  qualification (`docs/PHASE2D2_CURRENT_HOST_QUALIFICATION_AND_LIVE_READINESS_REPORT.md`,
  `docs/PHASE2D4_3_DURABLE_LIFECYCLE_READINESS_REPORT.md`).
- Two local patches against Codex CLI 0.153.4 live under `tools/patches/`.
  They adjust Bubblewrap descriptor ownership and the workspace lock. Codex
  source is not vendored here.
- Managed jobs on the qualified host go through the systemd user manager.
  Reviewer child processes have been run inside a Bubblewrap private network
  namespace so the provider credential stays with the parent process
  (`docs/PHASE2D4_INDEPENDENT_REAL_REVIEW_AND_DONE_REPORT.md`).
- Host qualification is a recorded, expiring bundle of identities (kernel,
  helper, policy, and code). It is not a standing attestation for other
  machines. A managed-job receipt from a different boot is rejected.

### Limits

Treat these as properties of the prototype:

- No real model-written change has reached `DONE`. The real review in Phase 2D4
  blocked on invalid review output. Phase 2D4.3 reached `DONE` with synthetic
  provider responses. See
  `docs/PHASE2D4_INDEPENDENT_REAL_REVIEW_AND_DONE_REPORT.md` and
  `docs/PHASE2D4_3_DURABLE_LIFECYCLE_READINESS_REPORT.md`.
- Separate service users, the secret broker, PATH deny-shims, nftables egress
  control, the hash-chained audit export, and the phone stop control are
  design text. They are not enforced by this checkout.
- The AppArmor profile does not, by itself, confine the worker to a worktree.
- Qualification evidence from the development host does not transfer to a
  laptop or to GitHub-hosted CI.
- Local root defeats the on-box controls the design relies on.
- The offline demo trusts the user who launches it. It is a deterministic
  fixture, not a sandbox.

Do not point this prototype at production credentials, customer data, or a
repository you cannot afford to expose to the agent account on that host.
