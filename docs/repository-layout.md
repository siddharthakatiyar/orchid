# Orchid — Repository Layout, Paths and Conventions

**Purpose** — Fix the physical layout of Orchid: which repositories exist, what lives where in the
control-plane tree, what lives in the gitignored `var/` runtime tree, how every identifier, branch,
worktree, artifact, log, lease, event and metric is named, how the git model is wired, which files
are policy versus generated versus secret, and how the SQLite file and its migrations are managed.
This document is the naming authority: if another document needs a path or an id format, it cites
this one.

**Scope** — In scope: directory trees, file naming, id grammars, git branch/tag/hook layout, policy
and configuration file inventory with annotated sketches, migration convention, artifact/log
retention layout, `.gitignore` policy, backup layout. Out of scope: state semantics
(`docs/task-state-machine.md`), runtime process behaviour (`docs/process-model.md`), enforcement
mechanisms and threat model (`docs/security-model.md`), component responsibilities and data flow
(`docs/architecture.md`), build sequencing (`docs/implementation-plan.md`). Where this document
names a mechanism owned elsewhere, it names it and stops.

**Related documents** — `docs/architecture.md` (component inventory, SQLite schema concept),
`docs/task-state-machine.md` (states, failure classes, retries), `docs/process-model.md` (units,
tick loop, tmux, leases, backup/GC execution), `docs/security-model.md` (tiers, capability tokens,
secret broker, sandboxing, protected-path enforcement, redaction), `docs/implementation-plan.md`
(milestones), `docs/adr/` (accepted decisions), `docs/runbooks/` (operator procedures).

Conventions used below: `ORCHID_HOME` is the control-plane repo root, `/opt/orchid` in production.
All repo-relative paths in the spine (`var/state/orchid.db`, `var/repos/<project>.git`, `bin/deny/`,
`orchid/policy/*.yaml`) are relative to `ORCHID_HOME`. `[P]` marks a **protected path**
(self-modification critical): any diff touching it forces `tickets.risk_tier=critical` and human
merge approval per axiom A10.

---

## 1. The two-repo rule and the project registry

### 1.1 Rule

Orchid keeps the **control-plane repo** and every **product repo** in physically distinct git
repositories, always. There is no monorepo mode, no submodule linkage, and no shared working tree.

```
 human's clone / off-box remote (optional)
        |  ssh push (human only)
        v
 +-----------------------------------------------------------------------+
 | CONTROL PLANE (privileged)                                            |
 |   ORCHID_HOME=/opt/orchid   <-- checkout of var/repos/orchid.git @tag  |
 |   owned by orchid:orchid, mode 0755, read-only to orchid-agent        |
 |   code, policy, prompts, schemas, migrations, systemd units, hooks     |
 +-----------------------------------------------------------------------+
        |                                    ^
        | reads policy/prompts/schemas       | deploys a pinned tag
        v                                    |
 +-----------------------------------------------------------------------+
 | RUNTIME (gitignored, not in any repo)                                 |
 |   var/state/orchid.db      var/run/     var/logs/    var/artifacts/   |
 |   var/repos/<project>.git  var/integration/<project>  var/worktrees/  |
 +-----------------------------------------------------------------------+
        |
        | git worktree add (per attempt), 0700 orchid-agent
        v
 +-----------------------------------------------------------------------+
 | PRODUCT REPOS (untrusted content, agent-writable worktrees only)      |
 +-----------------------------------------------------------------------+
```

The control-plane repo is *also* registered as a product (project `orchid`, mirror
`var/repos/orchid.git`, domain `control-plane`). Agents that improve Orchid do so exactly like any
other project: in a worktree cut from that mirror, gated, reviewed, merged by `orchid-merge`. The
**running** control plane at `/opt/orchid` is a separate checkout pinned to an annotated release tag
and is never the tree an agent edits. Promoting a merged control-plane commit into `/opt/orchid` is a
deliberate, human-confirmed deploy step (`orchidctl self-update --tag vX.Y.Z`), never a side effect
of a merge. This is what makes A10 physically true rather than aspirational: an agent cannot edit the
bytes the supervisor is currently executing.

| Why separate | Consequence if merged into one repo |
|---|---|
| Permission asymmetry | An agent worktree would contain `orchid/policy/**`, `bin/deny/**` and systemd units; scope globs become the only barrier instead of one of several. |
| Blast radius | A bad product-side `rm -rf` or dependency script in a worktree could reach control-plane sources. |
| Protected-path classification | Protected globs are cheap and unambiguous when the control plane is a whole repo; inside a monorepo they become a per-path lint that agents are incentivised to weaken. |
| Release cadence and pinning | The control plane deploys by tag with human confirmation; products merge continuously. One history cannot carry both policies. |
| Gate configuration | Gate commands, test selectors and risk defaults differ per project; `projects.yaml` keys on project identity. |
| Secret surface | The control plane references secret *names* (broker keys); products must never see them. |

Alternative considered: a single repo with directory-scoped CODEOWNERS-style rules. Rejected because
the enforcement point would be a check that lives inside the same tree the agent is editing, and
because worktree materialisation would copy the control plane into every attempt's sandbox.

### 1.2 How Orchid refers to a product

A project exists when it has a row in the registry file `orchid/policy/projects.yaml` **and** a bare
mirror at `var/repos/<project>.git`. Nothing else creates a project; the supervisor refuses to
dispatch a ticket whose domain resolves to an unregistered project.

| Registry field | Meaning | Example |
|---|---|---|
| `name` | Project key; `[a-z0-9][a-z0-9-]{1,30}`; used in all paths and lease strings. | `sparrow` |
| `mirror` | Canonical bare mirror, always `var/repos/<name>.git`. | `var/repos/sparrow.git` |
| `default_branch` | The only branch `orchid-merge` fast-forwards. | `main` |
| `integration_checkout` | Merge-lane-only checkout, always `var/integration/<name>`. | `var/integration/sparrow` |
| `upstream` | Optional off-box remote for mirror push (backup/visibility); never a pull source during a run. | `git@github.com:acme/sparrow.git` |
| `domains` | Subset of `domains.yaml` domains this project owns. | `[backend, frontend, data]` |
| `commands` | Named command set: `install`, `fast`, `full`, `e2e`, `build`, `fmt`, `lint`, `typecheck`. Gate definitions reference these names, never raw shell. | `fast: "make test-fast"` |
| `gates_profile` | Named profile in `gates.yaml` plus per-project overrides. | `standard` |
| `protected_globs` | Product-side paths that force `risk_tier=critical` (migrations, auth, billing). | `["db/migrations/**"]` |
| `release_tag_pattern` | Regex a release tag must match. | `^v[0-9]+\.[0-9]+\.[0-9]+$` |
| `deploy` | Staging/production targets and required tier (`T3`/`T4`); absent means undeployable. | `staging: {tier: T3}` |
| `retention_overrides` | Optional per-project artifact retention overrides (§8.3). | `logs_hot_days: 30` |

---

## 2. Control-plane repository tree

```
/opt/orchid/                                # ORCHID_HOME; repo root; orchid:orchid 0755
├── README.md                               # what Orchid is, how to bring it up, links into docs/
├── CLAUDE.md                               # repo instructions consumed by Claude Code runs
├── AGENTS.md                               # repo instructions consumed by Codex CLI runs
├── Makefile                                # the only supported task entrypoint (§2.8)
├── pyproject.toml                          # package metadata, pinned deps, tool config
├── uv.lock                                 # exact dependency lock; lockfile-only installs
├── .gitignore  .gitattributes  .editorconfig
├── docs/
│   ├── architecture.md                     # hub document
│   ├── task-state-machine.md               # states/transitions/failure classes
│   ├── process-model.md                    # daemons, tick loop, recovery, drills
│   ├── security-model.md              [P]  # tiers, threat model, enforcement
│   ├── repository-layout.md                # this document
│   ├── implementation-plan.md              # M0..M9
│   ├── adr/NNNN-kebab-title.md             # accepted decisions, forward-numbered, immutable
│   └── runbooks/                           # operator procedures, one file per situation
├── orchid/                                 # the Python package (import root `orchid`)
│   ├── supervisor/                    [P]  # tick loop, reconciler, scheduler, transition fn; sole DB writer
│   ├── adapters/                           # provider adapters: argv/env/cwd, exit->FailureClass, usage/cost
│   ├── runner/                             # per-run wrapper: lease, worktree, context pack, exec, report
│   ├── ci/                                 # deterministic gate execution G0..G5, ci_result.json emission
│   ├── gitops/                             # mirror/worktree/branch/rebase/merge/tag operations + hook sources
│   ├── tmuxctl/                            # session/window lifecycle, pane inventory, liveness observation
│   ├── context/                            # deterministic byte-budgeted context pack assembly
│   ├── store/                              # SQLite access, migrations runner, views, idempotency helpers
│   ├── api/                                # FastAPI read routes, SSE streams, control_requests intake
│   ├── cli/                                # orchidctl command surface
│   ├── policy/                        [P]  # the seven YAML policy files (§6) + loader/validator
│   ├── security/                     [P]  # tier enforcement, sandbox profiles, egress rules, scope checks
│   ├── secrets/                      [P]  # secret broker: sops/pass read, per-tier env injection, access log
│   └── notify/                             # ntfy/Telegram/email escalation delivery, outbound only
├── prompts/                                # versioned prompt templates (§2.6)
│   ├── _partials/                          # shared blocks included by role templates
│   ├── parent/                             # parent_plan
│   ├── child/                              # child_impl, child_revise
│   ├── worker/                             # Sonnet worker/subagent briefs used inside a child run
│   ├── codex_review/                       # codex_review
│   └── codex_testgen/                      # codex_testgen
├── schemas/                                # JSON Schema for every machine-read artifact (§2.7)
│   ├── plan_delta.schema.json  impl_report.schema.json  review.schema.json
│   ├── ci_result.schema.json   journal.schema.json
│   ├── context_pack.schema.json  manifest.schema.json  event_kinds.yaml
│   └── policy/*.schema.json                # one schema per policy file in orchid/policy/
├── dashboard/
│   ├── src/                                # phone-first SPA source (board, decisions, STOP)
│   └── dist/                               # built bundle, committed (server has no node toolchain)
├── bin/
│   ├── orchidctl                           # thin launcher for orchid.cli; works with the DB read-only
│   └── deny/                          [P]  # PATH deny shims prepended for T0..T2 (§2.9)
├── systemd/                           [P]  # unit/timer sources installed to /etc/systemd/system
├── migrations/                        [P]  # NNNN_name.sql, forward-only (§7)
├── tests/
│   ├── unit/                               # pure functions: transition(), adapters, context builder
│   ├── model/                              # model-based/property tests over the state machine
│   ├── integration/                        # real sqlite+git+tmux on a scratch ORCHID_HOME, fake provider
│   ├── chaos/                              # kill/crash/full-disk/clock-jump drills
│   ├── fake_provider/                      # stub provider CLI used as the adapter target in tests
│   └── fixtures/                           # canned repos, artifacts, policy sets, golden context packs
└── var/                                    # runtime tree, gitignored, never committed (§3)
```

### 2.1 Directory purpose, one line each (package)

| Path | Purpose | Protected |
|---|---|---|
| `orchid/supervisor/` | Single-threaded tick loop, observation, pure transition function, scheduler, budget/lease/deadline enforcement. Only writer of `var/state/orchid.db`. | yes |
| `orchid/adapters/` | Per-provider translation of a run into argv/env/cwd, exit-code and stderr classification into `FailureClass`, usage/cost parsing, provider-limit detection. The only place a CLI flag change lands. | no |
| `orchid/runner/` | The short-lived per-run wrapper: acquire lease, materialise worktree, build context pack, exec provider, stream logs through the redactor, collect artifact, report to `orchid-api`, exit. | no |
| `orchid/ci/` | Deterministic gate execution (`G0`..`G5`) inside a sandbox; emits `ci_result.json`; contains no LLM calls. | no |
| `orchid/gitops/` | Mirror/worktree/branch/rebase/fast-forward/tag operations, patch export, ref naming validation, and the hook sources installed into mirrors and worktrees. | no |
| `orchid/tmuxctl/` | Creates the `orchid` session and role bands, launches windows, inventories panes for liveness observation. Presentation and durability only; never a source of truth. | no |
| `orchid/context/` | Deterministic, byte-budgeted, priority-ordered context pack assembly with logged truncation and recorded `prompt_sha256`. | no |
| `orchid/store/` | SQLite connection discipline (WAL, `synchronous=FULL`, `busy_timeout`, `foreign_keys`), migration runner, view definitions, idempotency-key helpers. | no |
| `orchid/api/` | Read-mostly HTTP surface, SSE streams, runner heartbeat/result intake; converts mutations into `control_requests`. | no |
| `orchid/cli/` | `orchidctl` verbs, including the DB-independent `stop-all --force-scan` path. | no |
| `orchid/policy/` | The seven human-owned YAML files plus loader, schema validation, cross-file referential checks and `policy_hash` computation. | yes |
| `orchid/security/` | Tier→capability mapping, sandbox profile generation, egress allowlists, diff-scope checker, protected-path classifier, audit hash chain. | yes |
| `orchid/secrets/` | Secret broker: decrypt from `sops`/`pass` at exec time, inject per-tier env allowlists, log every access, feed known secret values to the redactor. | yes |
| `orchid/notify/` | Escalation delivery to phone (ntfy primary), retry/dedup, no inbound control path. | no |

### 2.2 Protected paths

Any diff whose file set intersects these globs sets `risk_tier=critical`, requires human merge
approval, and triggers the `control-plane self-modification` escalation. Enforcement lives in
`docs/security-model.md` §Self-modification protection; the glob list itself is data in
`orchid/policy/tiers.yaml` so that it is reviewable, and a change to that list is itself a protected
diff.

| Glob | Rationale |
|---|---|
| `orchid/policy/**` | Budgets, tiers, gates, retries — the guardrails themselves. |
| `orchid/security/**` | Enforcement code for scope, sandbox, egress, audit chain. |
| `orchid/secrets/**` | Secret broker; a subtle change exfiltrates credentials. |
| `orchid/supervisor/**` | The transition function and the single-writer discipline. |
| `bin/deny/**` | PATH shims; removing one silently re-enables `git push`. |
| `systemd/**` | Sandbox flags (`ProtectSystem`, `NoNewPrivileges`), user split. |
| `migrations/**` | Schema changes are irreversible in a forward-only world. |
| `schemas/**` | Loosening a schema is equivalent to disabling artifact validation. |
| `docs/security-model.md` | The stated model must not drift from the enforced one. |
| `Makefile`, `.gitattributes` | Build/merge behaviour and check invocation. |
| `uv.lock`, `pyproject.toml` | The dependency surface. Spine §8 makes a new dependency a human decision; without these globs an agent adds one by editing a lockfile. |
| `prompts/_partials/**` | House rules, scope contract, escalation contract and journal format — guardrail text that every role template includes. |

### 2.3 `docs/`

Six owned documents (§14 of the spine), plus `adr/` and `runbooks/`. ADRs are `NNNN-kebab-title.md`,
4-digit, gapless, forward-only; an ADR is never edited after acceptance except to add a
`Superseded-by: NNNN` header. Baseline runbooks: `stop-all-and-recover.md`,
`answer-a-decision.md`, `approve-a-capability.md`, `migrate-the-database.md`,
`restore-from-backup.md`, `quarantine-a-worktree.md`, `rotate-provider-credentials.md`,
`deploy-control-plane-tag.md`, `unstick-the-merge-lane.md`, `handle-red-post-merge-gate.md`.

### 2.4 `dashboard/`

`src/` is the phone-first SPA (board, "what needs me", decision answering, capability approval, log
tail, two-tap STOP). `dist/` is a committed build product: the server intentionally has no Node
toolchain and no build-time network access, so deploy is `git checkout` plus a systemd restart.
Alternative rejected: build on the server — it would require Node, a package cache, and network
egress on the privileged host for no benefit. `dashboard/dist/**` is marked
`linguist-generated` and `merge=binary` in `.gitattributes` so it conflicts loudly instead of
merging wrongly.

### 2.5 `systemd/`

Sources for `orchid-supervisor.service`, `orchid-api.service`, `orchid-tmux.service`,
`orchid-tunnel.service` (optional), `orchid-backup.service` + `orchid-backup.timer`,
`orchid-gc.service` + `orchid-gc.timer`. Installed by `make install-units` (root) which copies to
`/etc/systemd/system/`, never symlinks into the repo — a symlink would let a merged control-plane
commit change the running unit without a deploy step. Sketch:

```ini
# systemd/orchid-supervisor.service (sketch; full flags in docs/process-model.md §Units)
[Unit]
Description=Orchid supervisor (sole state writer)
After=network-online.target orchid-tmux.service
Requires=orchid-tmux.service
StartLimitIntervalSec=300
StartLimitBurst=5
[Service]
User=orchid
Group=orchid
WorkingDirectory=/opt/orchid
EnvironmentFile=/etc/orchid/orchid.env          # host settings only, never policy
ExecStartPre=/opt/orchid/bin/orchidctl doctor --preflight
ExecStart=/opt/orchid/.venv/bin/python -m orchid.supervisor
Restart=always
RestartSec=5s
WatchdogSec=60s
ProtectSystem=strict
ReadWritePaths=/opt/orchid/var
PrivateTmp=yes
NoNewPrivileges=yes
[Install]
WantedBy=multi-user.target
```

`ExecStartPre` is a fail-closed preflight (schema version, policy validity, modes, shims, disk
floor), so a bad deploy leaves the unit **failed** rather than half-running. `StartLimitBurst`
bounds the restart loop: five failures in five minutes stop the retries permanently instead of
spinning at `RestartSec=5s` forever. `orchid-api.service` has no such dependency and stays up to
serve the `schema_mismatch` flag (§7.3), which is how the operator sees why the system is idle.

### 2.6 `prompts/` — templating and versioning

| Rule | Specification |
|---|---|
| Filename | `prompts/<role_dir>/<name>.v<N>.md.j2`, e.g. `prompts/child/impl.v3.md.j2`. `<N>` is an integer, no minor versions. |
| Engine | Jinja2, `StrictUndefined`, autoescape off, no filesystem loader outside `prompts/`, no arbitrary expressions in data — templates render text, they never execute policy decisions. |
| Front matter | Each template starts with a YAML front-matter block: `id`, `version`, `roles` (subset of `runs.kind`), `required_vars`, `output_schema` (a `schemas/` filename), `byte_budget_hint`, `changelog`. Loader validates front matter and that every `required_var` is supplied. |
| Immutability | A published `vN` file is never edited in place. Any semantic change adds `v(N+1)`. Rationale: `runs.prompt_sha256` and archived context packs must remain explainable, and A/B comparison across attempts requires stable versions. Typo-only fixes are still a version bump. |
| Selection and pinning | `models.yaml` binds role → template id **and** the sha256 of that template's *include closure* (the role template plus every partial it includes, concatenated in include order): `prompt: {id: child/impl.v3, sha256: <64 hex>}`. A prompt rollout is therefore a policy change with a `policy_hash` bump, and editing a published `vN` file or one of its partials makes the pin mismatch and fails policy validation (§6.9) instead of silently changing behaviour. This is what makes the immutability rule above mechanical rather than a convention. |
| Partials | `prompts/_partials/*.md.j2` (house rules, commit trailer contract, scope contract, escalation contract, journal format). Included, never duplicated. |
| Recording | The rendered prompt bytes are written to the run's artifact dir as `prompt.md`; `sha256(prompt.md) = runs.prompt_sha256`; template ids/versions and the `policy_hash` are recorded in `context_pack.json`. |
| Anti-anchoring | `codex_review` templates may not include `_partials/implementer_rationale.md`; the loader rejects such an include for review roles (spine §3). |

### 2.7 `schemas/` — the artifact validation rule

**Invariant: every artifact an LLM produces is JSON-Schema-validated before it can influence
state.** Ingest happens in tick phase 4; validation failure means the artifact is copied to
`var/quarantine/`, the run is classified `tool_error`, and no state advance occurs on its evidence.
Retry semantics for that class are owned by `docs/task-state-machine.md` §Failure classes.

| Schema | Produced by | Notes |
|---|---|---|
| `plan_delta.schema.json` | `parent_plan` | Ops restricted to the spine §3 list; unknown op → reject. |
| `impl_report.schema.json` | `child_impl`, `child_revise` | Declares changed files, tests run, self-assessment, open risks; changed-file list is cross-checked against the real diff, mismatch ⇒ `scope_violation` candidate. |
| `review.schema.json` | `codex_review` | Findings with severity, `head_sha`, verdict enum `approve|approve_with_nits|changes_requested|reject`. |
| `ci_result.schema.json` | `orchid-ci`, `orchid-merge` | `gate` ∈ `G0..G5`, status, durations, failing test ids, `flaky_json`. |
| `journal.schema.json` | any agent run | Append-only `journal.md` front-matter entries (milestone, ts, run id, summary); the context builder reads the tail. |
| `context_pack.schema.json` | `orchid/context/` | Manifest of pack inputs, byte budget, truncations, template versions, `policy_hash`. |
| `manifest.schema.json` | `orchid/runner/` | Per-run artifact manifest (§8.2). |
| `event_kinds.yaml` | — | Closed registry of allowed `events.kind` strings; an unregistered kind is refused at write. The registry is the union of `docs/task-state-machine.md` §3.3 and the additions in §13 of this document; `make check` fails if the file and that table diverge. |
| `policy/*.schema.json` | — | One schema per policy file; used by `make check` and by the loader (§6.9). |

Schema versioning: `$id: https://orchid.local/schemas/<kind>/v<N>`, `additionalProperties: false`
everywhere, and a required `schema_version` integer field. Adding a required field is a new `vN`;
the ingest layer accepts the two most recent versions of each schema so a control-plane deploy does
not orphan artifacts written minutes earlier.

### 2.8 `Makefile` targets

| Target | Does | Requires supervisor stopped |
|---|---|---|
| `make setup` | Create `.venv`, install from `uv.lock` only, install hooks, create `var/` skeleton with modes. | no |
| `make check` | `fmt --check` + `lint` + `typecheck` + `test-unit` + `schemas` + `policy-validate` + `migration-chain` (§7.2: one file per number, unbroken `requires:` chain, checksums stable). The single pre-merge gate command for the control-plane project. | no |
| `make fmt` / `make lint` / `make typecheck` | Formatter, linter, type checker. | no |
| `make test-unit` / `test-model` / `test-integration` / `test-chaos` | The four suites in `tests/`. `test-integration` and `test-chaos` run against a scratch `ORCHID_HOME` under `var/tmp/` and a fake provider; they never touch the live DB. | no |
| `make schemas` | Validate every `schemas/*.json` as JSON Schema and every fixture artifact against it. | no |
| `make policy-validate` | Load `orchid/policy/*.yaml` through the real loader, run cross-file checks, print `policy_hash`. | no |
| `make policy-hash` | Print the `policy_hash` only (used by runbooks and CI diffs). | no |
| `make migrate` | Apply pending migrations after taking a backup (§7.3). Refuses if the supervisor is running. | yes |
| `make db-backup` | `VACUUM INTO` snapshot into `var/backups/` with manifest. | no |
| `make install-hooks` | Install client hook path config and mirror hooks for every registered project. | no |
| `make install-units` | Copy `systemd/*` to `/etc/systemd/system`, `daemon-reload`. Root. | yes (for supervisor unit changes) |
| `make doctor` | Preflight: schema version, policy validity, path modes/ownership, deny-shim presence, tmux server, disk free, secret broker reachability. | no |
| `make drill-<name>` | Run one named chaos drill from `tests/chaos/`. | no |
| `make clean` | Remove build caches and `var/tmp/*`. Never touches `var/state`, `var/artifacts`, `var/logs`, `var/repos`. | no |

### 2.9 `bin/`

`bin/orchidctl` is a launcher with no logic beyond finding the venv; it must work when the DB is
unreadable so `stop-all --force-scan` survives corruption. `bin/deny/` holds PATH shims prepended to
`PATH` for T0–T2 runs (`/opt/orchid/bin/deny:/usr/local/bin:/usr/bin:/bin`). Shims are owned
`orchid:orchid` mode `0555` in a tree the agent cannot write. A `PATH` entry alone is bypassable by
absolute path, so for T0–T2 the sandbox profile additionally read-only bind-mounts each shim over
the real binary (`bin/deny/git` over `/usr/bin/git`, and so on) inside the run's mount namespace;
the shim is the only `git` the agent can reach. Profile generation is `orchid/security/`'s job and
the enforcement argument is `docs/security-model.md`'s.

| Shim | Policy (details in `docs/security-model.md` §PATH deny shims) |
|---|---|
| `git` | Wrapper: allow read/commit/branch inside the assigned worktree; deny `push`, `--force`, `config --global`, `remote add/set-url`, `worktree` management, operations with `-C`/`--git-dir` outside the assigned worktree, and every hook-disabling form (`--no-verify`, `-c core.hooksPath=…`, `-c core.hooksPath`, `GIT_CONFIG*`/`GIT_DIR`/`GIT_WORK_TREE` in the child environment). |
| `curl`, `wget` | Deny unless the host matches the tier's egress allowlist; always deny writing to `-o` outside the worktree. |
| `docker`, `kubectl`, `terraform`, `aws`, `gcloud`, `psql`, `mysql`, `ssh`, `scp`, `systemctl`, `sudo` | Deny with exit 126 and a `policy_violation` event; T2 CI receives its container access through the sandbox launcher, not through these names. |
| `rm` | Wrapper rejecting recursive removal of any path outside the worktree, and any argument that resolves to `/`, `$ORCHID_HOME`, or `var/`. |

---

## 3. `var/` — the runtime tree

`var/` is a real directory under `ORCHID_HOME`, gitignored in full (`/var/` in `.gitignore`), and is
the only path that grows. A deployment may make it a symlink to a dedicated filesystem
(`/srv/orchid-var`) to bound disk risk; `make doctor` checks free space and refuses dispatch below a
configured floor. FHS purity (`/var/lib/orchid`) was rejected in favour of matching the spine's
repo-relative paths exactly, which keeps every documented path copy-pasteable.

| Path | Owner:group | Mode | Purpose | Backup path |
|---|---|---|---|---|
| `var/` | orchid:orchid | 0751 | Runtime root; `o+x` only so agents can traverse to what they are granted. | — |
| `var/state/` | orchid:orchid | 0700 | Authoritative state. `orchid-agent` has no access at all. | hourly |
| `var/state/orchid.db` | orchid:orchid | 0600 | SQLite DB, WAL mode. | hourly (`VACUUM INTO`, never a raw copy) |
| `var/state/orchid.db-wal`, `-shm` | orchid:orchid | 0600 | WAL and shared-memory files; present while any connection is open. | never copied directly |
| `var/state/policy-snapshots/<policy_hash>/` | orchid:orchid | 0700 | Verbatim copy of the seven policy files for each hash the supervisor has loaded, so an old run is explainable after policy edits. Bounded: a snapshot is collectable once no retained artifact or event references its hash (in practice the artifact retention horizon, §8.3). | daily |
| `var/run/` | orchid:orchid | 0751 | Volatile coordination. `o+x` (not `o+r`) so an agent can reach a known path but cannot enumerate the tree. | no |
| `var/run/STOP` | orchid:orchid | 0644 | Kill-switch sentinel (fsynced). Presence alone stops runners even with a dead DB. Survives reboot deliberately. | daily (its presence is state) |
| `var/run/stop_all.json` | orchid:orchid | 0644 | Written with the sentinel: `stopped_reason`, actor, timestamp, pgid list. Keeps the reason legible when the DB is unreadable. | daily |
| `var/run/supervisor.pid`, `api.pid` | orchid:orchid | 0644 | Pid files for `--force-scan` and doctor. | no |
| `var/run/supervisor.alive` | orchid:orchid | 0644 | mtime touched each tick; lets `orchidctl status` report liveness without the DB. | no |
| `var/run/boot_id` | orchid:orchid | 0644 | Copy of `/proc/sys/kernel/random/boot_id` at supervisor start; distinguishes "host rebooted" from "supervisor restarted" (see below). | no |
| `var/run/pgid/<run_id>` | orchid:orchid | 0644 | DB-free kill list: one line per live run (`pgid`, tmux target, `starttime_ticks`, `boot_id`), written by the supervisor once phase 3 has ingested `identity.json`, removed when the run reaches a terminal state. Content and writer are fixed in `docs/process-model.md` §16.1. | no |
| `var/run/runs/<run_id>/` | orchid-agent:orchid | 2770 | Per-run control dir, pre-created by the supervisor at dispatch: `spawn.json` (supervisor→runner run spec, `0640 orchid:orchid`), `identity.json` (`pid`, `pgid`, `boot_id`, `starttime_ticks`), `status`, `outcome.json` — the last three written by the runner with temp-write + `fsync` + `rename`. | no |
| `var/run/heartbeats/<run_id>.hb` | orchid-agent:orchid | 2770 dir, 0660 file | Heartbeat spool, atomically replaced every 15 s by the runner directly or by `orchid-api` relaying the POST; carries the identity block used for PID-reuse-safe liveness. | no |
| `var/run/reports/<run_id>.json` | orchid:orchid | 0640 | `orchid-api`'s relay of the runner's result POST. The durable copy is `outcome.json`; this only reduces latency. | no |
| `var/run/intents/<uuid>.json` | orchid:orchid | 0640 | `orchidctl` fallback intent spool for when the DB is unwritable; drained in tick phase 8 and then unlinked. | no |
| `var/run/metrics.prom` | orchid:orchid | 0644 | Prometheus text, rewritten atomically each tick (phase 9); served verbatim by `GET /metrics`. | no |
| `var/run/tmux/orchid.sock` | orchid-agent:orchid | 0770 | The one tmux server socket. Agent-owned because the tmux server runs as `orchid-agent`; group-writable so the supervisor can inventory panes. | no |
| `var/run/api.sock` | orchid:orchid | 0660 | Unix socket for local API access; loopback TCP `127.0.0.1:8787` is the remote-via-Tailscale path. Runner heartbeat/result POSTs arrive here and are accepted only for a non-terminal `runs` row whose recorded `pgid` matches the peer's process group (`SO_PEERCRED` + `/proc/<pid>/stat`); every other route requires a bearer token over the TCP listener. | no |
| `var/worktrees/<ticket>-a<n>/` | orchid-agent:orchid | 0700 | Per-attempt checkout; the only writable product path for an agent. | no (re-derivable from git) |
| `var/integration/<project>/` | orchid:orchid | 0700 | Merge-lane-only checkout; agents never see it. | no |
| `var/repos/<project>.git` | orchid:orchid | 2750 | Canonical bare mirror. Group-readable so agents can read objects; group **write** is granted to an enumerated subset only (§5.1), never repo-wide. | daily (`git bundle`) + mirror push |
| `var/artifacts/<ticket>/<run_id>/` | orchid-agent:orchid while running, orchid:orchid after sealing | 0750 → 0550 sealed (files 0440) | Per-run artifacts, manifest, prompt, diffs, reports. Pre-created by the supervisor at dispatch; the parent `var/artifacts/<ticket>/` stays `0751 orchid:orchid`. | hourly while hot |
| `var/logs/runs/<run_id>/` | orchid-agent:orchid | 0750 | Per-run log dir, pre-created by the supervisor: `run.log` (redacted stream) and `provider.jsonl` (raw structured provider events, also redacted). Retention is selected from `runs.started_at`, never from a path component. | daily (compressed) |
| `var/quarantine/<ts>-<reason>-<run_id>/` | orchid:orchid | 0700 | Orphaned worktrees, schema-invalid artifacts, suspicious diffs. Never auto-deleted. | daily |
| `var/backups/` | orchid:orchid | 0700 | Local backup staging: DB snapshots, event exports, repo bundles, policy snapshots. | is the backup path; exported off-box |
| `var/tmp/` | orchid-agent:orchid | 1770 | Scratch for runs and integration tests; `PrivateTmp` still applies inside sandboxes. Wiped by `make clean` and on boot. | no |

Two properties of this table are load-bearing and easy to misread:

- **All runners share one uid.** `orchid-agent` is a single account, so filesystem modes separate
  *agent from control plane*, never *run from run*. Concurrent runs can in principle write each
  other's spool files, logs and worktrees. That is detected rather than prevented: lease fence
  tokens, the per-run `sha256` manifest (§8.2), and the `identity.json` `pgid`/`starttime_ticks`
  check make interference visible to the supervisor, and a mismatch quarantines instead of
  advancing state. Per-run uids were rejected as machinery a single operator would have to
  administer (`docs/security-model.md` owns the argument).
- **`var/run/` is cleared per *host boot*, never per supervisor restart.** On start the supervisor
  compares `/proc/sys/kernel/random/boot_id` with `var/run/boot_id`: on a mismatch every
  `var/run/runs/*`, `heartbeats/*`, `reports/*` and `pgid/*` entry is stale by construction and is
  archived to `var/quarantine/` if non-empty, then removed. On a match nothing is removed, because
  those files are exactly how a restarted supervisor re-adopts live runs. `var/run/STOP` and
  `stop_all.json` survive both cases deliberately.

Backup layout (mechanics in `docs/process-model.md` §Backup and GC):

```
var/backups/
├── db/<YYYY-MM-DD>/orchid.db.<HHMM>.sqlite3.zst      # hourly VACUUM INTO, 48h local
├── db/<YYYY-MM-DD>/orchid.db.<HHMM>.sha256
├── events/<YYYY-MM-DD>.events.jsonl.zst              # daily hash-chained audit export (off-box)
├── repos/<project>/<YYYY-MM-DD>.bundle               # daily git bundle --all
├── policy/<policy_hash>.tar.zst                      # policy set snapshot, on change
└── manifest/<YYYY-MM-DD>.manifest.sha256             # sha256 of everything produced that day
```

Local retention: hourly DB snapshots 48 h, daily 30 d, monthly 12 m. Off-box export is
`restic`-encrypted to a remote repository (fallback: `rsync` over ssh to a second host); RPO is the
last hourly snapshot, RTO minutes (spine §13.1).

---

## 4. Naming conventions

Global id rules: ids are **opaque-but-sortable** ASCII, `[A-Za-z0-9._-]{1,64}`, valid simultaneously
as filename components, git ref components and tmux window names (therefore no `:`, no `/` inside an
id, no `.` in tmux-facing names). Ids are **never reused and never renumbered**; a mistake is
corrected by allocating a new id and recording the supersession as an event. Counters are allocated
by the supervisor, the only writer, so no coordination scheme is needed. Fixed-width zero padding
makes lexicographic order equal creation order.

Ids that embed a date (`R`, `Q`, `D`, `C`) take it from `max(now_utc, last_allocated_date)` read
from the DB, never from the raw clock: a backwards NTP step must not let a second run claim an
id already used, and the `UNIQUE` constraints on those columns turn any residual collision into a
failed insert rather than an overwritten row. Dates are UTC everywhere; the host runs NTP and a
clock jump is a drill case in `docs/process-model.md`, not a correctness dependency.

| Thing | Pattern | Example | Notes |
|---|---|---|---|
| Objective id | `OBJ-<NNNN>` | `OBJ-0042` | Global monotonic. |
| Ticket id | `<PFX>-<NNNNN>` | `BE-00142` | `PFX` is the domain prefix from `domains.yaml`; counter is per prefix, 5 digits, sortable within a domain. Widening past 99999 appends a digit and is recorded as an ADR; existing ids never change. |
| Domain prefixes | 2–3 uppercase letters | `BE` backend, `FE` frontend, `DA` data, `IN` infra, `DO` docs, `CP` control-plane | Declared in `domains.yaml`; unique; never re-pointed to another domain. |
| Attempt | `a<n>`, n from 1 | `a3` | `runs.attempt_no`; monotonic per ticket, never reset by a `revising` loop. |
| Run id | `R<YYYYMMDD>-<NNNNNN>` | `R20260819-000431` | Per-day monotonic sequence in UTC. Sorts chronologically, short enough for a tmux name. |
| Merge queue id | `Q<YYYYMMDD>-<NNN>` | `Q20260819-014` | `merge_queue.id`; used verbatim in `integration/<queue_id>`. |
| Decision id | `D<YYYYMMDD>-<NNN>` | `D20260819-003` | Shown on the phone; short to read aloud. |
| Capability request id | `C<YYYYMMDD>-<NNN>` | `C20260819-001` | Paired with a token hash, never the token. |
| Event id | integer rowid | `918733` | Monotonic; hash chain gives ordering integrity. |
| Task branch | `task/<ticket_id>/a<n>` | `task/BE-00142/a3` | Created from pinned `base_sha`. |
| Review branch | `review/<ticket_id>/a<n>` | `review/BE-00142/a3` | Codex test authorship only; must pass gates itself. |
| Integration branch | `integration/<queue_id>` | `integration/Q20260819-014` | Merge lane staging; deleted after outcome. |
| Revert branch | `revert/<ticket_id>/<sha7>` | `revert/BE-00142/9f3c1ab` | G4 auto-revert path (addition, §13). |
| Human branch | `human/<user>/<slug>` | `human/sid/tighten-rate-limit` | Never created by an agent; the mirror hook rejects agent pushes to this namespace. |
| Worktree dir | `var/worktrees/<ticket_id>-a<n>` | `var/worktrees/BE-00142-a3` | Dash, not slash: one flat level keeps `0700` auditing trivial. |
| Integration checkout | `var/integration/<project>` | `var/integration/sparrow` | One per project, reused. |
| Artifact dir | `var/artifacts/<ticket_id>/<run_id>/` | `var/artifacts/BE-00142/R20260819-000431/` | Run id is unique, so filenames inside are kind-stable and timestamp-free. |
| Artifact filenames | fixed basenames per kind | `impl_report.json`, `review.json`, `ci_result.G1.json`, `plan_delta.json`, `journal.md`, `context_pack.json`, `prompt.md`, `diff.patch`, `patch.mbox`, `usage.json`, `manifest.json`, `MANIFEST.sha256` | Gate-scoped results carry the gate id (`ci_result.G3.json`). No timestamps, no counters. |
| Log dir | `var/logs/runs/<run_id>/` | `var/logs/runs/R20260819-000431/` | One directory per run: a run's logs are one `tar` unit and one `rm -r`. Directory count is bounded by the log retention window (§8.3), not by all history. |
| Log file | `var/logs/runs/<run_id>/run.log` | — | Redacted stream; compressed variant appends `.zst`. Retention is selected from `runs.started_at`, so no date is encoded in the path. |
| Provider stream | `var/logs/runs/<run_id>/provider.jsonl` | — | Raw structured provider events, redacted, retained on the log tier. |
| Run control dir | `var/run/runs/<run_id>/` | — | `spawn.json`, `identity.json`, `status`, `outcome.json` (§3). |
| tmux session | `orchid` | `orchid` | Exactly one; `orchid-tmux.service` guarantees it. |
| tmux window | `<run_id>_<kind_abbrev>` | `R20260819-000431_impl` | `automatic-rename off`, `remain-on-exit on`. Abbrevs: `plan`, `impl`, `revise`, `review`, `testgen`, `ci`, `merge`, `maint`. |
| tmux target | `orchid:<window_name>.0` | `orchid:R20260819-000431_impl.0` | Stored in `runs.tmux_target`. |
| tmux role bands | window index ranges per role | `child` = 20–49 | The spine's `-t orchid:<role>` resolves through `tmuxctl` to the first free index in the role's band: `parent` 10–19, `child` 20–49, `review` 50–59, `ci` 60–79, `merge` 80–89, `maintenance` 90–99, `0` reserved for the human's shell. Keeps a human's window list readable. |
| Lease resources | `merge-lane`, `worktree:<path>`, `branch:<name>`, `domain:<name>:slot<N>`, `provider:<provider>:slot<N>` | `branch:task/BE-00142/a3`, `domain:backend:slot1`, `provider:claude:slot2` | Exact strings from spine §5; the resource string is the unique key, so a duplicate dispatch cannot acquire it twice. |
| Event kinds | `<entity>_<verb>`, lowercase snake_case, registered | `ticket_state_changed`, `run_dispatched`, `run_finished`, `gate_passed`, `gate_failed`, `review_recorded`, `merge_succeeded`, `worktree_quarantined`, `budget_exhausted`, `stop_all` | Closed set in `schemas/event_kinds.yaml`. The vocabulary is owned by `docs/task-state-machine.md` §3.3; the kinds this document adds (`policy_reloaded`, `policy_reload_failed`, `artifact_rejected`, `capability_granted`, `gc_swept`, `events_pruned`, `migration_applied`, `merge_break_glass`, `self_update_applied`, `git_refs_observed`) are listed in §13 and must be added to the registry with them. No dots: `stop_all` is the spine's own shape and every other kind follows it. |
| Metric names | `orchid_[a-z0-9_]+`, unit-suffixed | `orchid_run_duration_seconds`, `orchid_gate_pass_ratio{gate="G1"}` | The spine §12 list is the complete set; additions require an ADR and must match the regex. |
| Policy hash | `sha256` hex, 12-char prefix in paths | `policy_hash=8f2c19ab77d0` | Over the seven policy files in fixed order, canonicalised. |
| ADR file | `docs/adr/<NNNN>-<kebab>.md` | `docs/adr/0007-forward-only-migrations.md` | Forward-only numbering. |
| Migration file | `migrations/<NNNN>_<snake>.sql` | `migrations/0007_add_flaky_json.sql` | §7. |
| Merge tag | `m/<ticket_id>` | `m/BE-00142` | Annotated; one per merged ticket. |
| Release tag | `v<MAJOR>.<MINOR>.<PATCH>` | `v0.4.1` | Annotated; must match the project's `release_tag_pattern`. |
| Keepalive ref | `refs/orchid/keep/<run_id>` | `refs/orchid/keep/R20260819-000431` | Holds objects of deleted branches for 14 days (§5.3). |

---

## 5. Git model

### 5.1 Topology

```
var/repos/sparrow.git            (bare mirror; canonical; only ref writer for main = orchid-merge)
   |  git worktree add                                  |  git worktree add
   v                                                    v
var/worktrees/BE-00142-a3        var/worktrees/FE-00087-a1      ... (0700 orchid-agent)
   branch task/BE-00142/a3          branch task/FE-00087/a1

var/repos/sparrow.git  --(fetch/checkout)-->  var/integration/sparrow  (0700 orchid; merge lane only)
                                                 branch integration/Q20260819-014 -> ff -> main
```

Worktrees are added directly from the bare mirror (`git --git-dir=var/repos/<p>.git worktree add`).
Per-attempt full clones were rejected: they cost disk and minutes per attempt and create a second
place where `main` could diverge. Because the worktree's `.git` is a file pointing into
`var/repos/<p>.git/worktrees/<id>/`, that admin directory must be writable by `orchid-agent`; the
mirror is therefore `setgid` group `orchid` with `core.sharedRepository=group`. Ref-namespace safety
does not depend on filesystem permissions: it depends on the mirror's `update` hook (§5.5) plus the
`branch:<name>` lease.

### 5.2 Ref namespace and who may write it

| Ref pattern | Writer | Enforcement |
|---|---|---|
| `refs/heads/main` | `orchid-merge` only, fast-forward only | `update` hook requires a valid `ORCHID_MERGE_FENCE` matching the lease fence token; every other writer rejected. |
| `refs/heads/task/*` | the owning `child_impl`/`child_revise` run | Lease `branch:task/<ticket>/a<n>`; hook rejects a name whose ticket/attempt does not match the pushing run's env. |
| `refs/heads/review/*` | `codex_testgen`, `codex_review` | Same, plus rejection if the ref already exists (attempt refs are write-once). |
| `refs/heads/integration/*` | `orchid-merge` | Requires `merge-lane` lease. |
| `refs/heads/human/*` | humans over ssh | Hook rejects if the pusher's uid is `orchid-agent`. |
| `refs/tags/m/*`, `refs/tags/v*` | `orchid-merge`, or a human for releases | Annotated only; deletes and updates rejected. |
| `refs/orchid/keep/*` | supervisor GC | Not fetched by default; invisible to agents. |

### 5.3 Branch lifecycle and cleanup

| Phase | Trigger | Action | Retained afterwards |
|---|---|---|---|
| Create | ticket `dispatching` | Acquire `branch:` + `worktree:` leases; `git worktree add -b task/<t>/a<n> <base_sha>`; record `base_sha`, `branch`, `worktree_path`. | — |
| Grow | `implementing` | Agent commits inside the worktree; hooks enforce scope/secret/trailers. | commits |
| Freeze | `validating` | `head_sha` recorded; `diff.patch` and `patch.mbox` exported to the artifact dir before anything else can rewrite the branch. | patch artifacts |
| Review | `reviewing` | `review/<t>/a<n>` created for test authorship; reviewed diff is `base_sha..head_sha`. | `review.json` |
| Integrate | `integrating` | `integration/<queue_id>` = `main@HEAD` + rebased task commits; G3 runs here. | `ci_result.G3.json` |
| Merge | G3 green | Fast-forward `main` to the rebased tip; annotated tag `m/<ticket_id>`; G4 on `main`. | merge tag, `main` history |
| Cleanup | ticket terminal (`done`, `failed`, `cancelled`) | Write `refs/orchid/keep/<run_id>`; delete `task/*`, `review/*`, `integration/*` branches; `git worktree remove`; mark `worktrees.state=removed`. | patch artifacts + keep-ref |
| Archive | keep-ref age > 14 d | Delete keep-ref; objects become collectable by `git gc` in a maintenance run. | patch artifacts only |
| Quarantine | scope violation, suspicious diff, orphan adoption failure | Move worktree to `var/quarantine/`, keep branch and keep-ref indefinitely, escalate. | everything |

Policy in one sentence: **delete the branch, keep the patch.** A failed attempt's value is its diff
and its reports, both of which live in the artifact tree with a sha256; keeping thousands of dead
refs would slow every `git` invocation and clutter the namespace an operator reads.

### 5.4 Commit conventions

Subject: `<type>(<scope>): <summary>` where `type` ∈ `feat|fix|refactor|test|docs|chore|perf|build`,
`scope` is a short module token, summary imperative, ≤ 72 chars, no trailing period. Body wrapped at
72 columns, explaining *why*. Required trailers on every agent commit (spine §7):

```
Orchid-Ticket: BE-00142
Orchid-Run: R20260819-000431
Orchid-Model: claude/opus
Co-Authored-By: Orchid Agent <orchid-agent@localhost>
```

Optional trailers: `Orchid-Attempt: a3`, `Orchid-Base: 9f3c1ab`, `Orchid-Prompt-SHA: <sha256>`,
`Orchid-Gate: G1`, `Orchid-Decision: D20260819-003`, `Orchid-Capability: C20260819-001`. Human
commits use the same subject grammar and carry `Orchid-Ticket` when one exists; they never carry
`Orchid-Run`. Default merge behaviour preserves the agent's individual commits (rebase, no squash);
`gates.yaml` may set `squash_on_merge: true` per project when a product wants one commit per ticket.

### 5.5 Hooks shipped with Orchid

Sources live in `orchid/gitops/hooks/{client,server}/`, owned `orchid:orchid`, mode `0555`, inside
the read-only control-plane tree. Client hooks are activated by setting
`core.hooksPath=/opt/orchid/orchid/gitops/hooks/client` in the worktree's local config at creation
time — hooks are therefore not copied into the agent's writable space and cannot be edited or
deleted by the agent. Server hooks are installed into each mirror's `hooks/` directory by
`make install-hooks`.

| Hook | Installed at | Checks | On failure |
|---|---|---|---|
| `pre-commit` | client (`core.hooksPath`) | Staged paths ⊆ `tickets.scope_globs_json`; secret scan (gitleaks ruleset in `orchid/security/gitleaks.toml`); protected-path detection; per-file size cap (default 512 KiB) and no new binaries; no edits to `.git*` config files. | exit 1, message names the offending path; a repeated attempt raises `scope_violation`. |
| `commit-msg` | client | Trailer presence and grammar; ticket id matches the run's ticket; subject grammar; no `Signed-off-by` forgery of a human identity. | exit 1. |
| `pre-push` | client | Unconditional deny (exit 1). Agents never push; the merge lane pushes as `orchid` with its own config. | exit 1 + `policy_violation` event. |
| `update` | server (mirror) | Per-ref authorisation table (§5.2); fast-forward-only for `main`; ref-name grammar; write-once for `review/*`; fence-token check for `main`. | reject ref. |
| `pre-receive` | server (mirror) | Reject any force update, any branch/tag delete of `main`/`m/*`/`v*`, any push containing a commit without required trailers, any push exceeding a size cap. | reject push. |
| `post-receive` | server (mirror) | Emit a `control_request` of kind `git_ref_observed` so the supervisor learns about human pushes without polling. | log only. |

### 5.6 History policy

Linear history, enforced structurally: the merge lane rebases the task commits onto `main@HEAD` and
then fast-forwards, so `main` has no merge commits and `git log --first-parent` is the whole story.
No `--force` anywhere, by deny shim and by hook. No history rewrite of any shared ref: correcting a
bad merge is a new revert commit (`revert/<ticket>/<sha7>` → normal lane), not a rewrite. If a
rewrite is ever unavoidable (leaked secret in history), it is a human procedure requiring
`orchidctl stop-all`, an ADR, a fresh mirror, and re-cloning every checkout; it is documented in
`docs/runbooks/` and never automated. Alternative considered: merge commits per ticket for
traceability. Rejected because the trailers plus the `m/<ticket_id>` tag already give exact
traceability, while a linear `main` makes bisecting a red G4 gate trivial.

### 5.7 How a human contributes without fighting the lane

1. Humans clone the mirror over ssh (`git clone orchid@host:/opt/orchid/var/repos/sparrow.git`) or
   work from the off-box `upstream`. They never edit `var/worktrees/*` and never edit
   `var/integration/*`; both are agent/lane territory and a stray human edit there is treated as a
   reconciliation anomaly.
2. They push a `human/<user>/<slug>` branch to the mirror. The `post-receive` hook files a
   `git_ref_observed` control request; the human then submits it into the lane with
   `orchidctl merge submit --branch human/sid/<slug> [--ticket BE-00142]`, which creates or attaches
   a ticket in `integrating` and enqueues a `merge_queue` row like any other.
3. The lane treats it identically: G0, G1, G3, G4 all run; G2 is performed by `codex_review` unless
   the human sets `--review waived`, which is recorded as an event and counted in
   `orchid_human_interventions_per_merge`.
4. Rebasing is the submitter's job. Because the lane is single-slot and rebases onto `main@HEAD`, a
   stale human branch fails G3 with `rebase_conflict` and is returned rather than silently merged.
5. Emergency path: `orchidctl drain` (finish in-flight, dispatch nothing), then
   `orchidctl merge break-glass --branch <ref> --reason <text>`, which performs the fast-forward
   with the fence token, records a `merge.break_glass` event, and notifies the phone. Direct
   `git push main` remains impossible even for the human's ssh key.
6. Control-plane changes by a human follow the same route into `var/repos/orchid.git`, then a
   separate deploy: `orchidctl self-update --tag vX.Y.Z` (stops the supervisor, checks out the tag
   at `/opt/orchid`, runs `make doctor`, restarts).

---

## 6. Policy and configuration files

All seven files live in `orchid/policy/`, are committed, are **human-edited only** (an agent diff to
them is a protected-path diff requiring human merge approval), are validated on load, and together
produce `control.policy_hash`. Pickup semantics are identical for all of them:

- The supervisor loads the whole set at tick phase 1, computes `policy_hash` over the seven files in
  fixed alphabetical order after YAML canonicalisation, and writes it to `control.policy_hash` when
  it changes, emitting `policy.reloaded` with old/new hashes and a snapshot into
  `var/state/policy-snapshots/<policy_hash>/`.
- **Atomic set semantics.** Either the whole set validates and becomes live, or none of it does. On
  a validation failure at runtime the previous set stays live, a `policy.reload_failed` event is
  emitted and the operator is notified; on a validation failure at supervisor **boot** the process
  refuses to start (no fallback to an unknown-good set).
- In-flight runs keep the hash they were dispatched under; a policy change never retro-applies to a
  running run. Budget tightening applies at the next debit, which may move a ticket to `blocked`.
- The `policy_hash` in force at dispatch is recorded in the run's dispatch event payload and in
  `context_pack.json` (`runs` has no policy column; see §13).

| File | Purpose | Editor | Effect of change |
|---|---|---|---|
| `models.yaml` | role → provider/model/effort, fallback chain, worker fan-out, prompt version pin, output caps | human | next dispatch |
| `retries.yaml` | FailureClass → counter class, caps, backoff, circuit breaker, park behaviour | human | next classification |
| `tiers.yaml` | T0..T4 capabilities: writable paths, egress, shims, sandbox profile, secret allowlist, protected globs | human | next dispatch |
| `domains.yaml` | domain → prefix, path globs, slots, default risk tier, test selector | human | next dispatch and next scope check |
| `budgets.yaml` | scope/window limits, warn thresholds, hard stops | human | next debit |
| `gates.yaml` | G0..G5 enablement, command names, timeouts, blocking severity, flaky retries | human | next gate run |
| `projects.yaml` | project registry (§1.2) | human | next dispatch; a removed project blocks its tickets |

### 6.1 `models.yaml`

```yaml
version: 1
defaults:
  max_output_tokens: 32000
  allow_downgrade: false          # downgrade only where explicitly permitted (spine §11)
roles:
  parent_plan:
    primary:  {provider: claude, model: opus, effort: high}
    fallback: [{provider: claude, model: sonnet, effort: high}]
    allow_downgrade: true         # planning degraded beats planning stopped
    prompt: parent/plan.v4        # pinned template version (§2.6)
    output_schema: plan_delta
  child_impl:
    primary: {provider: claude, model: opus, effort: medium}
    workers: {provider: claude, model: sonnet, max_fanout: 3}
    prompt: child/impl.v3
    output_schema: impl_report
  child_revise:  {inherits: child_impl, prompt: child/revise.v3}
  codex_review:  {primary: {provider: codex, model: codex, effort: high},
                  prompt: codex_review/review.v2, output_schema: review}
  codex_testgen: {primary: {provider: codex, model: codex, effort: high},
                  prompt: codex_testgen/testgen.v2, output_schema: impl_report}
  maintenance:   {primary: {provider: claude, model: sonnet},
                  fallback: [{provider: claude, model: haiku}], allow_downgrade: true}
```

### 6.2 `retries.yaml`

```yaml
version: 1
backoff: {base_seconds: 30, factor: 2, cap_seconds: 1800, jitter: full}   # spine §4.3
circuit_breaker: {threshold: 5, open_seconds: 900, half_open_probes: 1}
classes:
  transient_provider: {counter: provider_retry, max: 5, backoff: true}
  usage_limit:        {counter: provider_retry, max: 999, park_until: provider_state.cooldown_until}
  harness_crash:      {counter: provider_retry, max: 3, backoff: true}
  gate_failure:       {counter: attempt}
  test_failure:       {counter: attempt}
  rebase_conflict:    {counter: attempt}
  context_overflow:   {counter: attempt, on_retry: {shrink_context_pct: 40}}
  timeout:            {counter: attempt}
  tool_error:         {counter: attempt, quarantine_artifact: true}
  scope_violation:    {escalate: immediate}
  policy_violation:   {escalate: immediate}
  auth_error:         {escalate: immediate}
  budget_exhausted:   {escalate: immediate}
  unrecoverable:      {escalate: immediate}
```

### 6.3 `tiers.yaml`

```yaml
version: 1
protected_globs: ["orchid/policy/**", "orchid/security/**", "orchid/secrets/**",
                  "orchid/supervisor/**", "bin/deny/**", "systemd/**", "migrations/**",
                  "schemas/**", "docs/security-model.md", "Makefile", ".gitattributes"]
tiers:
  T0: {write_paths: [], egress: [provider_api], shims: all_deny, sandbox: readonly,
       secrets: [provider_token], cli_permission_profile: t0-readonly}
  T1: {write_paths: ["${worktree}", "${artifact_dir}"], egress: [provider_api],
       shims: all_deny, sandbox: workspace, secrets: [provider_token],
       cli_permission_profile: t1-workspace}
  T2: {inherits: T1, egress: [provider_api, loopback, package_registry_ro],
       toolchain: lockfile_only, containers: local, sandbox: build,
       cli_permission_profile: t2-build}
  T3: {inherits: T2, egress: [staging_hosts], secrets: [staging_deploy],
       requires_capability: true, requires_totp: true, default_enabled: false}
  T4: {autonomous: never, human_only: true, requires_capability: true, requires_totp: true,
       single_use: true, notes: "prefer a different host entirely"}
```

### 6.4 `domains.yaml`

```yaml
version: 1
domains:
  backend:       {prefix: BE, project: sparrow, slots: 1, default_risk_tier: medium,
                  globs: ["services/api/**", "libs/core/**"], tests: fast}
  frontend:      {prefix: FE, project: sparrow, slots: 1, default_risk_tier: low,
                  globs: ["apps/web/**"], tests: fast}
  data:          {prefix: DA, project: sparrow, slots: 1, default_risk_tier: high,
                  globs: ["db/**", "pipelines/**"], tests: full}
  infra:         {prefix: IN, project: sparrow, slots: 1, default_risk_tier: high,
                  globs: ["deploy/**", "infra/**"], tests: full}
  docs:          {prefix: DO, project: sparrow, slots: 1, default_risk_tier: low,
                  globs: ["docs/**", "README.md"], tests: none}
  control-plane: {prefix: CP, project: orchid, slots: 1, default_risk_tier: critical,
                  globs: ["orchid/**", "docs/**", "tests/**", "prompts/**", "schemas/**"],
                  tests: full, human_merge_approval: always}
```

Loader checks that owned glob sets are pairwise disjoint (a path owned by two domains would make
scope checking ambiguous), that every `project` is registered, and that every prefix is unique and
never previously bound to a different domain (prefix reuse would break id uniqueness).

### 6.5 `budgets.yaml`

```yaml
version: 1
global:   {day: {limit_usd: 60, hard_stop: true}, week: {limit_usd: 300, hard_stop: true}}
domain:
  default: {day: {limit_usd: 20, hard_stop: true}}
  control-plane: {day: {limit_usd: 10, hard_stop: true}}
ticket:
  default: {total: {limit_usd: 6, limit_tokens: 4000000, hard_stop: true}}
  by_risk_tier: {high: {total: {limit_usd: 12}}, critical: {total: {limit_usd: 12}}}
provider:
  claude: {day: {limit_usd: 50}}
  codex:  {day: {limit_usd: 15}}
warn_at_pct: 80        # notify once per window per scope
on_hard_stop: {tickets: blocked, notify: true, escalate: budget_breach}
```

### 6.6 `gates.yaml`

```yaml
version: 1
profiles:
  standard:
    order: [G0, G1, G2, G3, G4]
    G0: {kind: deterministic, timeout_s: 300,
         checks: [scope, secret_scan, format, commit_trailers, test_tamper]}
    G1: {kind: command, commands: [lint, typecheck, fast], timeout_s: 1800, workdir: worktree}
    G2: {kind: review, blocking_severity: high, anti_collusion: true}
    G3: {kind: command, commands: [install, full, build, e2e], timeout_s: 2700,
         workdir: integration}
    G4: {kind: command, commands: [full], workdir: integration, on_fail: auto_revert_and_escalate}
    G5: {enabled: false, tier: T3, commands: [deploy_staging, smoke]}
flaky: {retries: 2, isolate: true, on_pass_after_retry: [record_flaky, quarantine_test, file_ticket]}
never_auto_pass_red: true
projects: {sparrow: {profile: standard}, orchid: {profile: standard, G3: {commands: [check]}}}
```

### 6.7 `projects.yaml`

```yaml
version: 1
projects:
  sparrow:
    mirror: var/repos/sparrow.git
    default_branch: main
    integration_checkout: var/integration/sparrow
    upstream: git@github.com:acme/sparrow.git      # push mirror only
    domains: [backend, frontend, data, infra, docs]
    commands:
      install:  "make install"          # lockfile-only
      fast:     "make test-fast"
      full:     "make test"
      e2e:      "make e2e"
      build:    "make build"
      fmt:      "make fmt"
      lint:     "make lint"
      typecheck: "make typecheck"
    gates_profile: standard
    protected_globs: ["db/migrations/**", "services/api/auth/**", "billing/**"]
    release_tag_pattern: "^v[0-9]+\\.[0-9]+\\.[0-9]+$"
    deploy: {staging: {tier: T3, enabled: false}, production: {tier: T4, human_only: true}}
  orchid:
    mirror: var/repos/orchid.git
    default_branch: main
    integration_checkout: var/integration/orchid
    domains: [control-plane]
    commands: {install: "make setup", fast: "make test-unit", full: "make check",
               build: "true", e2e: "make test-integration"}
    gates_profile: standard
    protected_globs: ["orchid/policy/**", "orchid/security/**", "orchid/supervisor/**",
                      "bin/deny/**", "systemd/**", "migrations/**", "schemas/**"]
    deploy: {production: {tier: T4, human_only: true, note: "orchidctl self-update --tag"}}
```

A product repo may ship an advisory `.orchid/project.yaml` (suggested test commands, path hints).
It is read as a *hint only*, never as permission or gate configuration: it lives in untrusted,
agent-writable content and is therefore a prompt-injection surface. `projects.yaml` in the control
plane always wins, and a conflict is logged.

### 6.8 Configuration precedence

Behavioural policy comes only from the repo and the DB; the host environment carries only
deployment facts. This split is deliberate: it means "why did it do that?" is answerable from a
commit and a `policy_hash`, never from an env var nobody reviewed.

| Rank | Layer | May set | Audit trail |
|---|---|---|---|
| 1 (highest) | `orchidctl`/API request field | one-shot overrides for a single operation (`--budget-usd`, `--tier`, `--reason`) | `control_requests` row + event |
| 2 | Per-entity DB columns (`tickets.budget_usd`, `attempt_budget_extra`, `deadline_at`, `permission_tier`) | per-ticket deviations, set only by a human or a validated `plan_delta` | event with actor |
| 3 | `orchid/policy/*.yaml` | all behavioural policy | git history + `policy_hash` |
| 4 | `/etc/orchid/orchid.env` (systemd `EnvironmentFile`, root-owned `0640 root:orchid`) | `ORCHID_HOME`, bind address/port, tunnel name, notifier endpoint, secret backend selector, log level, `ORCHID_SCHEMA_EXPECT` for drills | file is under configuration management; `make doctor` prints it (values redacted) |
| 5 (lowest) | Built-in defaults in code | safe fallbacks matching the documented defaults | source |

Anything not in the layer-4 allowlist is ignored with a warning; a behavioural knob smuggled into
the environment is a configuration bug, not a feature. Secrets never appear in `orchid.env`: it
holds only the *names* of secrets to fetch.

### 6.9 Secrets location and validation on load

Secrets live outside every repository, at `/etc/orchid/secrets/` (`0750 root:orchid`), as
`sops`-encrypted YAML (`providers.sops.yaml`, `notify.sops.yaml`, `staging.sops.yaml`), with the
`age` identity at `/etc/orchid/age.key` (`0400 orchid`) — unreadable by `orchid-agent`, which is the
whole point. `pass` is the supported alternative backend, selected by
`ORCHID_SECRET_BACKEND=sops|pass`. The broker (`orchid/secrets/`) decrypts at exec time, injects
only the env names a tier allowlists, logs every access, and hands the plaintext values to the log
redactor so they can never appear in an artifact. Details: `docs/security-model.md` §Secrets.

Validation performed on every policy load, before the set can become live:

1. YAML parse with duplicate-key rejection and no custom tags.
2. JSON Schema validation per file (`schemas/policy/*.schema.json`), `additionalProperties: false`.
3. Referential checks: every `roles` key ⊆ `runs.kind`; every gate id ⊆ `G0..G5`; every
   `domains.*.project` ∈ `projects`; every `commands` name referenced by a gate exists in the
   project; every `secrets` name exists in the broker's index; `domains` globs pairwise disjoint;
   prefixes unique.
4. Semantic checks: no scope has an unbounded budget; `hard_stop: true` on `global.day`; no tier
   below T3 requests deploy secrets; T4 never marked autonomous; `protected_globs` is a superset of
   the spine's baseline list; every pinned prompt version file exists.
5. `policy_hash` computed and compared; on change, snapshot and emit `policy.reloaded`.

---

## 7. Database file layout and migrations

### 7.1 Files

`var/state/orchid.db` plus `-wal` and `-shm`, mode `0600 orchid:orchid`, in a `0700` directory.
`orchid-agent` has no path to the DB at all — not even read — because a read-only agent connection
would leak other tickets' specs, budgets and secret names. `orchid-supervisor` opens the only
read-write connection (`journal_mode=WAL`, `synchronous=FULL`, `busy_timeout=5000`,
`foreign_keys=ON`). `orchid-api` and `orchidctl` open `file:.../orchid.db?mode=ro` with
`PRAGMA query_only=1`. Backups use `VACUUM INTO`, never `cp` of a live WAL set.

### 7.2 Migration convention

```
migrations/
├── 0001_init.sql
├── 0002_add_worktrees.sql
├── 0007_add_flaky_json.sql
└── 0008_view_gate_health.sql
```

| Rule | Specification |
|---|---|
| Numbering | `NNNN` 4-digit, zero-padded, gapless, forward-only. Two branches proposing `0009` conflict at merge on purpose (`migrations/*.sql merge=binary` in `.gitattributes`); the loser renumbers. |
| Immutability | A merged migration file is never edited. Correcting one means writing the next one. Checksum drift is treated as tampering. |
| Header | Each file begins with `-- orchid-migration: 0007`, `-- requires: 0006`, `-- title: add flaky_json`, `-- destructive: no`. The runner parses and verifies these. |
| Transaction | Exactly one migration per file, applied inside one transaction. SQLite has transactional DDL, so a failed migration leaves the DB untouched. Table rebuilds set `foreign_keys=OFF` for the duration and the runner re-runs `PRAGMA foreign_key_check` afterwards. |
| No down migrations | Rollback is "restore the pre-migration backup", which is a real, tested runbook. Down migrations were rejected: they are written once, never exercised, and lie under pressure. |
| Destructive changes | Expand/contract across two releases: `NNNN` adds the new column/table and dual-writes; a later migration, at least one release later and with an ADR, drops the old one. A single migration may never drop a column holding audit evidence (`events`, `artifacts`). |
| Views | View definitions are migrations too (`DROP VIEW IF EXISTS` + `CREATE VIEW`); views are the API's only read surface (§7.5). |
| `schema_meta` | The runner, not the SQL, writes `schema_meta(version, applied_at, checksum)`; `checksum` is `sha256` over the concatenation of all applied migration files in order. |

Sketch:

```sql
-- orchid-migration: 0007
-- requires: 0006
-- title: record flaky test detail on ci_results
-- destructive: no
ALTER TABLE ci_results ADD COLUMN flaky_json TEXT;          -- NULL = no flakes observed
CREATE INDEX IF NOT EXISTS idx_ci_results_ticket_gate ON ci_results(ticket_id, gate, created_at);
```

### 7.3 Applying a migration (offline procedure)

| Step | Command | Failure action |
|---|---|---|
| 1 | `orchidctl drain` and wait for `orchid_active_runs == 0` | if runs will not drain, `orchidctl pause` and let in-flight finish, or `stop-all` for an emergency |
| 2 | `systemctl stop orchid-supervisor orchid-api` | abort |
| 3 | `orchidctl db backup --label pre-0007` → `var/backups/db/<date>/orchid.db.<HHMM>.sqlite3.zst` + sha256 | abort if backup or its checksum fails |
| 4 | `orchidctl db migrate --to 0007 --dry-run` (parses headers, checks chain and checksums) | abort |
| 5 | `orchidctl db migrate --to 0007` | transaction rolls back; restore not needed |
| 6 | `PRAGMA integrity_check` + `PRAGMA foreign_key_check` + `orchidctl doctor --schema` | restore the step-3 backup |
| 7 | `systemctl start orchid-api`, smoke `GET /state` (read-only, mismatch flag clear) | restore |
| 8 | `systemctl start orchid-supervisor`, then `orchidctl resume` | restore |

The supervisor never migrates on its own. It compares its compiled `EXPECTED_SCHEMA_VERSION` with
`schema_meta.version` at boot and **refuses to run on mismatch** (spine §5), emitting a
`schema_mismatch` notification. `orchid-api` in that state serves reads with a `schema_mismatch`
flag and rejects every mutation, so the dashboard shows why the system is idle rather than looking
mysteriously dead.

### 7.4 Read-only view layer

The API reads views only. Each read route maps to exactly one view or a parameterised query over
one view; adding a field to the dashboard therefore means adding a migration, which is reviewable,
rather than letting the HTTP layer grow ad-hoc joins over mutable tables. Views are also the
redaction boundary: they omit `capability_requests.token_hash`, secret names, and raw prompt bytes.

| View | Serves | Content |
|---|---|---|
| `v_ticket_board` | `GET /tickets`, `GET /stream` | ticket id, domain, title, state, risk/permission tier, attempts, spend, current run, age in state |
| `v_active_runs` | `GET /runs`, `GET /state` | run id, ticket, kind, provider/model, state, tmux target, heartbeat age, deadlines |
| `v_spend_today` | `GET /budgets`, `/metrics` | per scope: limit, spent, pct, hard_stop |
| `v_needs_human` | phone "what needs me", `GET /decisions` | pending decisions, capability approvals, red gates, budget breaches, stalled runs |
| `v_gate_health` | `GET /gates/health`, `/metrics` | per gate: pass ratio windowed, median duration, active flaky count |
| `v_run_detail` (addition) | `GET /runs/{id}` | one run joined to its artifacts, ci_results, review, usage |
| `v_event_feed` (addition) | `GET /events` | events with hash-chain position, redacted payload projection |
| `v_merge_queue` (addition) | `GET /queue` | queue position, state, base/head sha, attempts, wait time |
| `v_provider_health` (addition) | `GET /providers` | circuit state, cooldown, consecutive failures, last ok |
| `v_capability_requests` (addition) | `GET /capabilities` | request, tier, justification, decision, expiry, uses left (never the token) |

---

## 8. Artifact and log layout

### 8.1 Shape

```
var/artifacts/BE-00142/R20260819-000431/
├── manifest.json            # run identity, policy_hash, sealed_at, chain link to run.finished
├── MANIFEST.sha256          # "<sha256>  <relpath>" for every other file in this directory
├── context_pack.json        # inputs, byte budget, truncations, template versions
├── prompt.md                # exact rendered prompt bytes; sha256 == runs.prompt_sha256
├── impl_report.json         # role artifact (plan_delta.json / review.json / ci_result.G1.json ...)
├── journal.md               # agent-appended milestones (also copied to the ticket journal)
├── diff.patch               # base_sha..head_sha unified diff
├── patch.mbox               # git format-patch series, replayable
├── usage.json               # tokens in/out/cache, cost_usd, provider request ids
└── run.log -> ../../../logs/2026-08-19/R20260819-000431.log     # relative symlink
```

Logs live under `var/logs/<date>/` rather than inside the artifact directory because they are the
one thing that streams while a run is live (tailed by `GET /runs/{id}/stream`) and the one thing
with a much shorter retention tier. The symlink keeps forensic navigation one hop.

### 8.2 Manifest and integrity

`manifest.json` records: `run_id`, `ticket_id`, `kind`, `attempt_no`, `provider`, `model`,
`base_sha`, `head_sha`, `policy_hash`, `prompt_sha256`, `started_at`, `finished_at`, `exit_code`,
`failure_class`, file list with sha256 and byte counts, and `event_hash` — the hash-chain value of
the `run.finished` event, which ties the artifact set into the audit chain. Sealing sequence: the
runner writes files, writes `MANIFEST.sha256`, writes `manifest.json`, fsyncs the directory, then
reports; the supervisor re-verifies every sha256 at ingest, inserts `artifacts` rows, and chowns the
directory to `orchid:orchid` mode `0550` with files `0440`. A mismatch between a recomputed sha256
and the manifest quarantines the whole directory and classifies the run `tool_error`. Any artifact
that must be schema-validated (§2.7) is validated before its `artifacts` row exists, so an invalid
artifact can never be cited as evidence by a transition.

### 8.3 Retention tiers

| Tier | Age | Storage form | Location | In backup |
|---|---|---|---|---|
| hot | 0–14 d | uncompressed, sealed | `var/artifacts/`, `var/logs/` | hourly (DB), daily (files) |
| cold | 15–90 d | per-file `zstd -12`; logs compressed first | same paths, `.zst` suffix | daily |
| archive | 91–365 d | one `tar.zst` per ticket, exported off-box | `var/backups/archive/<ticket>.tar.zst` (local copy optional) | off-box only |
| deleted | > 365 d | gone locally; the off-box archive and the `artifacts` rows (path + sha256) remain | — | off-box retention policy |

Per-kind deviations: `context_pack`/`prompt` are the largest and least reused — cold at 7 d, deleted
at 90 d. `log` — cold at 7 d; deleted at 30 d for successful runs, kept to 365 d for any run whose
`failure_class` is non-null or whose ticket reached `needs_human`. `plan_delta`, `impl_report`,
`review`, `ci_result`, `journal`, `manifest`, `diff.patch`, `patch.mbox` — kept 365 d, and
permanently (archive tier, off-box) for tickets that reached `done`.

### 8.4 What is safe to delete, and when

| Item | Deletable when | Precondition | Deleted by |
|---|---|---|---|
| Worktree `var/worktrees/<t>-a<n>` | ticket terminal, or attempt superseded | `diff.patch` + `patch.mbox` sealed with sha256; no lease held; `worktrees.state != quarantined` | `maintenance` GC run |
| Task/review/integration branch | ticket terminal | keep-ref written | GC |
| Keep-ref `refs/orchid/keep/<run>` | age > 14 d | patch artifacts exist | GC |
| `var/logs/*` files | per tier table | run terminal; not referenced by an open decision or escalation | GC |
| `context_pack.json`, `prompt.md` | age > 90 d | `prompt_sha256` remains in `runs` | GC |
| `var/tmp/*` | any time when no run is live | — | GC / `make clean` |
| `var/backups/db/*` | outside retention window | a newer verified snapshot exists and its sha256 matched | backup timer |
| **Never deletable** | `events`, `artifacts` rows, `migrations/`, `schema_meta`, `var/quarantine/*` (until a human clears it), the last verified DB backup, any artifact of a ticket in a non-terminal state, any manifest of a merged ticket | | |

GC runs as a `maintenance` run kind under the same leases and budgets as everything else, is
dry-run by default (`orchidctl gc --apply` to act), and emits one event per class of deletion with
counts and byte totals. Deletion is never a side effect of a tick.

### 8.5 Redaction on write

Every byte that reaches `var/logs/` or `var/artifacts/` passes through the redactor **before** the
write, not in a later scrubbing pass: streams are filtered in the runner, and the filter's input set
is the union of (a) regex rules for known credential shapes, (b) the exact plaintext values the
secret broker injected into this run's environment, and (c) tier-specific denylisted env names.
Matches become `«redacted:<secret_name>»`. If the redactor itself fails to initialise, the run is
aborted rather than writing raw bytes — failing closed is the only safe direction. Rules and threat
analysis: `docs/security-model.md` §Log and artifact redaction.

---

## 9. Committed vs generated vs secret

| Committed (in the control-plane repo) | Generated (gitignored, re-derivable or runtime) | Secret (outside every repo) |
|---|---|---|
| `orchid/**` source, including `policy/*.yaml` | `var/state/orchid.db`, `-wal`, `-shm` | `/etc/orchid/secrets/*.sops.yaml` |
| `prompts/**` templates (versioned, immutable) | `var/run/**` (pids, sentinels, sockets) | `/etc/orchid/age.key` (age identity, `0400 orchid`) |
| `schemas/**` including `event_kinds.yaml` | `var/worktrees/**`, `var/integration/**` | `pass` store when that backend is selected |
| `migrations/**` | `var/repos/**` (product git data) | provider tokens / session material |
| `systemd/**` unit sources | `var/artifacts/**`, `var/logs/**` | API bearer tokens and TOTP seeds (`/etc/orchid/tokens/`, `0640 root:orchid`) |
| `bin/orchidctl`, `bin/deny/**` | `var/backups/**`, `var/quarantine/**`, `var/tmp/**` | staging/production deploy credentials (T3/T4) |
| `docs/**`, `docs/adr/**`, `docs/runbooks/**` | `.venv/`, `__pycache__/`, `.mypy_cache/`, `.pytest_cache/` | notifier tokens (ntfy/Telegram) |
| `tests/**` incl. `fixtures/**` and `fake_provider/**` | `dashboard/node_modules/`, source maps | ssh keys used for the `upstream` mirror push |
| `Makefile`, `pyproject.toml`, `uv.lock` | coverage reports, profile dumps | anything the secret broker can name |
| `dashboard/src/**` **and** `dashboard/dist/**` (generated but deliberately committed, §2.4) | rendered prompts (`prompt.md`) — generated per run | — |

`.gitignore` highlights (control-plane repo):

```gitignore
/var/                     # the entire runtime tree, unconditionally
/.venv/
__pycache__/
*.py[cod]
.mypy_cache/ .ruff_cache/ .pytest_cache/ htmlcov/ .coverage*
/dashboard/node_modules/
*.sqlite3 *.db *.db-wal *.db-shm     # belt and braces; the DB lives under /var/ anyway
*.sops.yaml.dec *.decrypted *.age
*.pem *.key *.p12 id_rsa* id_ed25519*
.env .env.* !.env.example
/orchid.env
*.log *.zst *.tar
.DS_Store
!/dashboard/dist/                     # committed on purpose (§2.4)
```

`.gitattributes` highlights: `* text=auto eol=lf`; `migrations/*.sql merge=binary` and
`orchid/policy/*.yaml merge=binary` so concurrent edits conflict loudly instead of interleaving;
`uv.lock merge=binary`; `dashboard/dist/** linguist-generated merge=binary`;
`*.png *.jpg *.zst binary`. Secret-shaped files are additionally caught by the `pre-commit` secret
scan, so a `.gitignore` miss is not a single point of failure.

---

## 10. Assumptions

1. One Ubuntu host, vertical scaling only, no HA requirement; RPO is the last hourly SQLite backup,
   RTO is minutes.
2. Claude Code and Codex CLI are invoked as non-interactive CLIs in headless/print mode, producing
   parsable output plus a file artifact written to disk; adapters own version-specific flags and are
   the only thing that changes when a CLI changes.
3. Provider auth is subscription/session or API key material stored outside every repository and
   injected per tier by the secret broker.
4. The product repo has a real, fast, meaningful test suite; investing in tests is a first-class
   Orchid workstream because gates are the only completion signal.
5. One human operator, phone-first, targeting no more than a few decisions per day.
6. Wall-clock latency is not critical; correctness, auditability and cost control are.
7. tmux is for humans and durability, never for state; killing the tmux server is survivable.
8. `ORCHID_HOME=/opt/orchid`, users `orchid` and `orchid-agent` exist with a shared `orchid` group,
   `orchid-agent` has no sudo rights and no DB access.
9. `var/` is on a filesystem with room for hot artifacts, logs and every live worktree, and a disk
   floor check gates dispatch.
10. Git ≥ 2.40 (worktrees from a bare repo, `--ff-only` semantics), SQLite ≥ 3.37 (`VACUUM INTO`,
    strict-ish typing available), Python ≥ 3.11.

## 11. Non-goals

- No monorepo mode, no submodules, no vendoring of a product into the control-plane repo.
- No multi-node layout, shared filesystem, object store, message broker, Kubernetes manifests, or
  container registry in the layout. One host, one directory tree.
- No down migrations, no ORM-generated schema, no schema autodiscovery. Migrations are hand-written
  SQL files.
- No mutable prompt files, no prompt hot-patching, no "latest" template alias.
- No secrets in git, not even encrypted: the encrypted files live in `/etc/orchid/secrets/`, and
  their absence from the repo is what makes the pre-commit secret scan a backstop rather than the
  primary control.
- No agent-writable path inside `ORCHID_HOME` other than `var/worktrees/`, `var/artifacts/<run>`
  (pre-seal) and `var/tmp/`.
- No history rewriting, force-pushing, or branch protection implemented by convention alone.
- No per-attempt full clones and no long-lived per-ticket worktrees kept "just in case".
- Not a general-purpose CI system, artifact registry, or log aggregator; `journald` plus files on
  one disk is the whole observability substrate, scraped by Prometheus if the operator wants it.

## 12. Open questions

1. **Ticket id width and prefix churn.** 5 digits per domain prefix is ample for the expected
   lifetime, but a domain rename (`backend` → `platform`) leaves the `BE` prefix historically
   correct and cosmetically wrong. Current answer: never re-point a prefix, add the new domain with
   a new prefix, and leave the old ids alone. Worth an ADR if renames become common.
2. **Where the per-run `policy_hash` lives.** It is recorded in the dispatch event payload and in
   `context_pack.json`, because `runs` has no such column. A `runs.policy_hash` column would make
   "which policy produced this run?" a single indexed query; it needs a migration and a spine
   amendment.
3. **Archive destination.** `restic` to an off-box repository is the default; whether the archive
   tier also lands in cheap object storage (and therefore whether an egress allowlist entry and a
   credential outside T4 is acceptable) is unresolved.
4. **Worktree admin-dir sharing.** `core.sharedRepository=group` plus a setgid mirror is the boring
   answer, but it grants `orchid-agent` group write inside `var/repos/<p>.git/worktrees/`. A
   bind-mounted per-attempt gitdir, or a per-attempt `--separate-git-dir`, would tighten this at the
   cost of more moving parts.
5. **Multi-project scale.** The layout assumes a small number of projects. If the count grows past
   roughly ten, `var/worktrees/` flatness and a single `projects.yaml` will want sharding
   (`var/worktrees/<project>/<ticket>-a<n>`), which is a naming change and therefore an ADR.
6. **`dashboard/dist/` in git.** Committing a build product keeps deploys hermetic but pollutes
   diffs and invites merge noise even with `merge=binary`. Alternative: publish it as a release
   asset fetched by `self-update`. Revisit if dashboard churn becomes frequent.
7. **Log volume.** If a single `child_impl` run's provider stream routinely exceeds a few hundred
   MB, `var/logs/` will dominate disk and the hot tier will need per-run truncation with a
   head/tail policy rather than whole-file retention.

## 13. Additions beyond the spine

These are defined here in the spirit of the spine because the layout needs them; none rename or
contradict a spine name.

| Addition | What it is | Why |
|---|---|---|
| `orchid/policy/projects.yaml` | Seventh policy file: the project registry. | The spine names `var/repos/<project>.git` but no registry; something must define a project's mirror, branch, commands, gates and domains. Folded into `policy_hash`. |
| `ORCHID_HOME=/opt/orchid`, `var/` inside it | Concrete root for the spine's repo-relative paths. | Every documented path becomes copy-pasteable. |
| Id grammars | `OBJ-`, `<PFX>-NNNNN`, `R<date>-NNNNNN`, `Q<date>-NNN`, `D<date>-NNN`, `C<date>-NNN` | The spine fixes branch/worktree patterns but not the id grammars they embed. |
| tmux role bands and window-name grammar | `parent` 10–19 … `maintenance` 90–99; window `<run_id>_<kind_abbrev>`; target `orchid:<window>.0` | Reconciles the spine's `-t orchid:<role>` with tmux's index-based targeting and with `runs.tmux_target`. |
| `revert/<ticket>/<sha7>`, `human/<user>/<slug>` branch namespaces | Ref namespaces for G4 auto-revert and human contributions. | G4's auto-revert and human co-working both need a home in the ref namespace. |
| `refs/orchid/keep/<run_id>` | 14-day object retention ref after branch deletion. | Makes "delete the branch, keep the patch" forensically safe. |
| Merge and release tag grammar | `m/<ticket_id>`, `v<MAJOR>.<MINOR>.<PATCH>` | The spine requires tagging on merge but not the tag shape. |
| `schemas/context_pack.schema.json`, `schemas/manifest.schema.json`, `schemas/event_kinds.yaml`, `schemas/policy/*.schema.json` | Schemas for the context pack, the run manifest, the closed event-kind registry, and the policy files. | The artifact-validation invariant should cover control-plane-authored machine-read files too. |
| Artifact filenames and `MANIFEST.sha256` / `manifest.json` | Fixed per-kind basenames plus a per-run sha256 manifest linked to the audit chain. | The spine fixes `artifacts.sha256` but not the on-disk convention. |
| `var/state/policy-snapshots/<policy_hash>/`, `var/run/supervisor.alive`, `var/run/pgid/<run_id>` | Policy provenance, DB-free liveness, and a kill list for `stop-all --force-scan`. | Makes forensics and the panic path work when the DB is unreadable. |
| Views `v_run_detail`, `v_event_feed`, `v_merge_queue`, `v_provider_health`, `v_capability_requests` | Additional read-only views. | The spine's five views do not cover every documented read route, and the API is view-only. |
| `orchidctl` verbs used above | `doctor`, `db backup`, `db migrate`, `gc`, `merge submit`, `merge break-glass`, `self-update` | Needed by the migration, GC, human-contribution and deploy procedures documented here. |
| `.orchid/project.yaml` (advisory) | Product-side hints, explicitly non-authoritative. | Lets a product suggest its own commands without creating a prompt-injection permission path. |
| `orchid-gc.service`/`.timer`, `/etc/orchid/orchid.env`, `/etc/orchid/tokens/` | GC unit and host-config/token locations. | The spine names the backup timer and "outside the repo" secrets; these pin the paths. |
