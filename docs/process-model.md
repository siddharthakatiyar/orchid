# Orchid — Process and Runtime Model

**Purpose.** Specify every process Orchid runs on its single Ubuntu host: who starts it, who
owns it, how long it lives, how it is observed, how it dies, and what happens to durable state
when it dies at the worst possible instant. This document owns supervision, systemd units, the
tmux host, the supervisor tick loop, run lifecycle, leases/heartbeats/timeouts/signals,
admission control, mode transitions including `STOP_ALL`, crash recovery, periodic maintenance,
backups, and the chaos drills that prove the above.

**Scope.** Runtime mechanics only. It does not define ticket semantics, transition guards,
retry arithmetic, tier privileges, sandbox internals, directory layout, or delivery milestones;
those belong to the siblings below and are cross-referenced rather than restated.

**Related documents.**

| Document | What to read there instead |
|---|---|
| `docs/architecture.md` §Components, §Data flow, §Failure modes | component inventory rationale, end-to-end data flow, the canonical SQLite table list |
| `docs/task-state-machine.md` §Ticket transitions, §Run states, §Failure classes, §Retry and backoff | transition guards and evidence, `FailureClass` arithmetic, attempt vs provider-retry accounting, escalation rules |
| `docs/security-model.md` §Tiers, §Sandboxing, §Capability tokens, §Secrets, §Egress | what a tier may do, `systemd-run`/bubblewrap confinement details, PATH deny-shims, secret injection at exec time |
| `docs/repository-layout.md` §`var/` layout, §Artifact and log naming, §Backup layout | exact on-disk paths, file naming, gitignore, backup directory shape |
| `docs/implementation-plan.md` §M0..M9 | when each mechanism in this document is built and which drill gates it |

Canonical names, states, tables, columns, paths, timeouts, gate ids, metric names and routes in
this document come from the design spine and are used verbatim. Anything this document adds is
listed in §16.

---

## 1. Process inventory

### 1.1 Design stance

Orchid runs **three long-lived processes** (`orchid-supervisor`, `orchid-api`, one `tmux`
server), one optional tunnel, and a population of **short-lived, single-purpose processes**
(one `orchid-runner` per run, plus whatever that runner execs). There is no worker pool, no
broker, no scheduler daemon, no agent-side long-lived resident. Every unit of work is a
process with a start, an artifact, and an exit code, hosted where a human can look at it.

Two hard structural properties follow from spine axioms A2 and A3 and drive everything else:

- **`orchid-supervisor` is the only writer of `var/state/orchid.db`.** `orchid-api` holds a
  read-only connection; `orchid-runner` holds *no* connection at all. Runner facts reach the DB
  as files (heartbeat spool, `outcome.json`, artifacts) that the supervisor ingests on a tick.
- **Runners are children of the tmux server, not of the supervisor.** `systemctl restart
  orchid-supervisor` therefore cannot kill work in flight, and a supervisor crash is a
  *visibility* outage, not a *work* outage.

### 1.2 Inventory table

`Slice` values are the cgroup the process lands in. Users are exactly the two spine users:
`orchid` (control plane) and `orchid-agent` (untrusted agent execution).

| # | Process | Parent | User | Slice / cgroup | Lifetime | Started by | Stopped by | Observed via |
|---|---|---|---|---|---|---|---|---|
| P1 | `orchid-supervisor` | systemd (PID 1) | `orchid` | `orchid.slice/orchid-supervisor.service` | long-lived, 24x7 | `systemctl start orchid-supervisor` (boot target) | `systemctl stop`; SIGTERM → finishes current tick, closes DB, exits | `sd_notify` watchdog, `orchid_tick_duration_seconds`, `journalctl -u orchid-supervisor` |
| P2 | `orchid-api` (uvicorn, 1 worker) | systemd | `orchid` | `orchid.slice/orchid-api.service` | long-lived | systemd | `systemctl stop`; SIGTERM → drains SSE, exits | `GET /api/v1/state`, `GET /api/v1/metrics`, journal |
| P3 | tmux server | systemd (`Type=forking`) | `orchid-agent` | `orchid-agent.slice/orchid-tmux.service` | long-lived; survivable loss | `orchid-tmux.service` ExecStart (idempotent) | deliberately **never** by unit stop (`KillMode=process`, no `kill-server` in `ExecStop`) | `tmux -S <sock> list-panes -a`, socket presence |
| P4 | anchor panes (6 idle shells) | tmux server | `orchid-agent` | `orchid-agent.slice` | long-lived | `orchid-tmux.service` ExecStartPost | with the server | pane inventory |
| P5 | `orchid-runner` | tmux server (via `setsid`, so session leader of its own pgid) | `orchid-agent` | `orchid-agent.slice` | one per `runs` row; minutes to ~75 min | supervisor phase 7 → `tmux new-window … setsid orchid-runner --run-id …` | soft: SIGUSR1; hard: SIGTERM → 30 s → SIGKILL **to the pgid** | `kill(pgid,0)` + the heartbeat spool's identity block, pane, `var/logs/<YYYY-MM-DD>/<run_id>.log` |
| P6 | provider CLI (`claude` for `parent_plan`/`child_impl`/`child_revise`/`maintenance`; `codex` for `codex_review`/`codex_testgen`) | P5 | `orchid-agent` | same pgid as P5 | inside one run | runner exec | dies with pgid | runner log stream, adapter-parsed usage |
| P7 | Sonnet worker subagents | P6 | `orchid-agent` | same pgid | inside the child's session | provider CLI's own fan-out (capped by policy) | dies with pgid | provider log only; no `runs` rows (spine §3) |
| P8 | tool subprocesses (`pytest`, `tsc`, `npm`, `git`, formatters) | P6 or P7 | `orchid-agent` | same pgid | seconds to minutes | agent tool use | dies with pgid | provider log |
| P9 | `orchid-ci` sandbox scope | P5 (a runner with `kind=ci`) | `orchid-agent` | `orchid-ci.slice/run-<n>.scope` (transient) | one gate execution | `systemd-run --user --scope --slice=orchid-ci.slice … bwrap …` | scope kill, or dies with runner pgid | `ci_result.json`, scope cgroup stats |
| P10 | `orchid-merge` work | P5 (a runner with `kind=merge`, holding the `merge-lane` lease) | `orchid-agent` | `orchid-agent.slice` + `orchid-ci.slice` scopes for the suite | one merge attempt | supervisor dispatch | as P5 | `merge_queue`, `ci_results`, git refs |
| P11 | `orchid-backup.service` | systemd (`Type=oneshot`) | `orchid` | `orchid.slice/orchid-backup.service` | seconds to minutes, hourly | `orchid-backup.timer` | self-exit; `TimeoutStopSec=300` | timer status, `var/backups/`, `orchid_backup_age_seconds` |
| P12 | `orchid-tunnel.service` (tailscaled or cloudflared) | systemd | `orchid` | `orchid.slice/orchid-tunnel.service` | long-lived, optional | systemd | `systemctl stop` | tunnel health probe |
| P13 | notifier | P1 | `orchid` | `orchid.slice/orchid-supervisor.service` | <10 s | supervisor, `fork+exec`, always `wait()`ed with timeout | self-exit or 10 s kill | event `notify_sent` / `notify_failed` |
| P14 | supervisor helpers (`git`, `tmux`, `sha256`, `df`) | P1 | `orchid` | same as P1 | milliseconds to 10 s | supervisor | per-call timeout then SIGKILL | phase timing metrics |
| P15 | `orchidctl` | human shell / SSH / cron-free | `orchid` (operator via `sudo -u orchid`) | user session scope | one command | human | self-exit | its own exit code, `control_requests` row |
| P16 | tmux client (human, possibly a phone) | SSH session | `orchid` or `orchid-agent` (read-only attach) | user session scope | as long as the human looks | `orchidctl attach` / raw `tmux attach -r` | detach (`C-b d`), SSH drop | irrelevant to state |

Everything not listed does not exist: there is no cron, no supervisord, no celery, no redis, no
nginx, no docker daemon requirement outside CI's optional container backend, and no second
node.

### 1.3 Process tree (ASCII)

```
systemd  (PID 1, system manager)
│
├─ orchid.slice                          CPUWeight=1000  MemoryHigh=2G   (control plane wins)
│  │
│  ├─ orchid-supervisor.service
│  │   └─ orchid-supervisor                     [orchid]  1 process, 1 thread, 2 s tick
│  │        ├─ git rev-parse / for-each-ref / worktree list     (transient, <10 s, waited)
│  │        ├─ tmux list-panes / new-window / kill-window       (transient, <5 s,  waited)
│  │        └─ notifier → ntfy POST                             (transient, <10 s, waited)
│  │
│  ├─ orchid-api.service
│  │   └─ uvicorn orchid.api:app                [orchid]  1 worker, 127.0.0.1:8787,
│  │                                                      read-only sqlite handle
│  ├─ orchid-tunnel.service   (optional)
│  │   └─ tailscaled | cloudflared              [orchid]
│  │
│  └─ orchid-backup.service   (oneshot, hourly, from orchid-backup.timer)
│      └─ orchidctl backup --all                [orchid]  VACUUM INTO + WAL + artifacts
│
├─ orchid-agent.slice                    CPUWeight=100   MemoryMax=20G  OOMPolicy=continue
│  └─ orchid-tmux.service     (Type=forking, KillMode=process)
│      └─ tmux server  -S var/run/tmux/orchid.sock          [orchid-agent]
│         │            session "orchid", window-size manual, remain-on-exit on
│         │
│         ├─ orchid:parent      (anchor pane, idle shell)
│         ├─ orchid:impl        (anchor pane, idle shell)
│         ├─ orchid:review      (anchor)   ├─ orchid:ci (anchor)
│         ├─ orchid:merge       (anchor)   └─ orchid:maint (anchor)
│         │
│         ├─ orchid:impl-T-0142-a2        pane %37
│         │   └─ setsid orchid-runner --run-id R-9f21   [orchid-agent]  ← pgid = 40311
│         │        └─ claude  (Claude Code, headless/print, tier T1)      pgid 40311
│         │             ├─ Sonnet worker subagent                        pgid 40311
│         │             ├─ pytest -q  /  tsc --noEmit                    pgid 40311
│         │             └─ git  (cwd-pinned to the worktree, deny-shim PATH)
│         │
│         ├─ orchid:review-T-0138-a1      pane %41
│         │   └─ setsid orchid-runner --run-id R-9f19
│         │        └─ codex  (Codex CLI, non-interactive, tier T0)
│         │
│         ├─ orchid:ci-T-0142-a2          pane %44
│         │   └─ setsid orchid-runner --run-id R-9f22        (kind=ci, tier T2)
│         │        └─ systemd-run --user --scope --slice=orchid-ci.slice \
│         │             bwrap --ro-bind / --bind <worktree> --unshare-net -- make gates
│         │                  └─ (scope lands in orchid-ci.slice, see below)
│         │
│         └─ orchid:merge-T-0131-a1       pane %48   (holds lease resource "merge-lane")
│             └─ setsid orchid-runner --run-id R-9f10        (kind=merge, tier T2)
│                  └─ git rebase / full suite in var/integration/<project>
│
├─ user.slice/user-<uid orchid-agent>.slice/user@<uid>.service      (lingering enabled)
│  └─ orchid-ci.slice          MemoryMax=8G  CPUQuota=400%  TasksMax=2048
│     (a SIBLING of orchid-agent.slice, not a child: 20G + 8G + 2G control plane = 30 GiB
│      of the 32 GiB host, and the §7.3 memory probe is the dynamic guard on top)
│     ├─ run-r4471.scope → bwrap → pytest / vitest / build            [orchid-agent]
│     └─ run-r4472.scope → bwrap → e2e smoke
│
└─ (human, ad hoc)
   ├─ orchidctl status | runs | attach | stop-all                    [orchid]
   └─ tmux -S … attach -r -t orchid           (read-only client, incl. from a phone)
```

Reading the tree: the only edge that matters for durability is `tmux server → runner`. Because
the runner is `setsid`, it is a session leader with its own process group, so (a) every
descendant shares one killable `pgid`, and (b) the runner survives loss of its controlling
terminal — including loss of the tmux server itself (§5.6).

### 1.4 Lifetime classes

| Class | Members | Restart policy | State on loss |
|---|---|---|---|
| Control-plane resident | P1, P2 | `Restart=always`, `RestartSec=2` | none — all state is in SQLite; restart re-observes (§9.3) |
| Host resident | P3, P4 | `Restart=on-failure`, `RestartSec=5` | pane inventory lost; runs continue (§5.6) |
| Work process | P5–P10 | never auto-restarted by systemd; retried only by supervisor policy | `runs` row plus artifacts on disk |
| Periodic | P11 | timer with `Persistent=true` | catch-up run after downtime |
| Ephemeral helper | P13, P14 | none; caller times out and continues | nothing |
| Human | P15, P16 | n/a | nothing |

---

## 2. systemd design

### 2.1 Unit inventory and dependency graph

```
multi-user.target
   ├── orchid-tmux.service         (Wants; must be up before dispatch can succeed)
   ├── orchid-api.service          (After=network-online.target orchid-tmux.service)
   ├── orchid-supervisor.service   (After=orchid-tmux.service orchid-api.service,
   │                                Wants=orchid-tmux.service)
   ├── orchid-tunnel.service       (optional, After=network-online.target)
   └── orchid-backup.timer         (Persistent=true)
           └── orchid-backup.service (oneshot)
```

`orchid-supervisor.service` uses `Wants=` (not `Requires=`) on `orchid-tmux.service`: a dead
tmux server must not stop the supervisor from running, reporting status, and refusing to
dispatch. The supervisor treats "tmux socket unreachable" as an admission-control failure, not
a fatal error (§7.3). This supersedes the `Requires=` in the unit sketch in
`docs/repository-layout.md` §`systemd/`, which flags that document as the source of unit *files*
and this one as the source of unit *flags*.

`orchid-gc.service` / `orchid-gc.timer` are shipped (`docs/repository-layout.md` §`systemd/`) but
**installed disabled**. GC is supervisor-driven (§10.4); the unit exists only so an operator can
run a sweep by hand (`systemctl start orchid-gc.service`) while the supervisor is down or
refusing to start. Enabling the timer would create a second, mode-unaware writer of the runtime
tree, which is exactly what §10.4 rejects.

### 2.2 `orchid-supervisor.service`

```ini
[Unit]
Description=Orchid supervisor (sole DB writer, reconciliation tick loop)
After=orchid-tmux.service orchid-api.service local-fs.target
Wants=orchid-tmux.service
StartLimitIntervalSec=300
StartLimitBurst=10                 # 10 crashes in 5 min => stay down; a crash loop must
                                   # not thrash the DB or spam dispatch attempts

[Service]
Type=notify                        # sd_notify READY=1 only after schema check + reconcile
NotifyAccess=main
User=orchid
Group=orchid
Slice=orchid.slice
WorkingDirectory=/opt/orchid
EnvironmentFile=/etc/orchid/orchid.env  # host facts only; never behavioural policy
ExecStartPre=/opt/orchid/bin/orchidctl doctor --preflight
ExecStart=/opt/orchid/.venv/bin/python -m orchid.supervisor
ExecReload=/bin/kill -HUP $MAINPID # reload policy YAML at next tick boundary, no restart
Restart=always
RestartSec=2                       # fast enough that a 2 s tick barely skips a beat
WatchdogSec=60                     # ~30 missed ticks; systemd SIGABRTs a wedged loop
TimeoutStartSec=120                # cold-boot reconciliation may stat many worktrees
TimeoutStopSec=30                  # finish the in-flight tick, commit, checkpoint WAL, exit
KillMode=mixed
KillSignal=SIGTERM
OOMPolicy=stop                     # if the writer is OOM-killed, stop the unit so Restart
                                   # gives us a clean process rather than a half-dead one
OOMScoreAdjust=-700                # the kernel must prefer killing agents over the writer
MemoryHigh=1500M
MemoryMax=2G
# No StateDirectory=/RuntimeDirectory=: the runtime tree is ORCHID_HOME/var
# (docs/repository-layout.md §`var/` — the runtime tree), not /var/lib and not tmpfs.
# var/run therefore lives on persistent disk, which is what makes var/run/STOP survive a
# reboot with no symlink dance; stale spool files are cleared by the boot_id check (§9.2).
ProtectSystem=strict               # / read-only except the ReadWritePaths below
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
LockPersonality=yes
SystemCallArchitectures=native
CapabilityBoundingSet=CAP_KILL      # exactly one capability; ambient caps must be a subset
AmbientCapabilities=CAP_KILL        # required: signal orchid-agent pgids during STOP_ALL
ReadWritePaths=/opt/orchid/var
Environment=ORCHID_HOME=/opt/orchid PYTHONHASHSEED=0 TZ=UTC
```

Directive rationale, only where it is non-obvious:

| Directive | Value | Why |
|---|---|---|
| `Type=notify` | — | `READY=1` is sent *after* schema-version check and the first reconcile pass, so `systemctl start` blocking implies "state is coherent", which makes ordered boot scripts and drills deterministic. |
| `WatchdogSec` | `60` | The only defence against a livelock inside the tick loop (a hung `git` with a broken timeout, a pathological regex). Ping is phase 9, i.e. only a *complete* tick refreshes it. |
| `Restart` / `RestartSec` | `always` / `2 s` | The supervisor is stateless in RAM (A3); restarting is cheaper than any in-process recovery logic. 2 s keeps at most one tick's latency. |
| `TimeoutStopSec` | `30` | A tick plus a WAL checkpoint must not be truncated; 30 s is far above the 1.5 s tick budget and below any operator's patience. |
| `OOMPolicy=stop` + `OOMScoreAdjust=-700` | — | Agent runs are the memory hogs. The writer must be the last thing the kernel reaps, and if it is reaped, we want a clean restart, not a maimed survivor. |
| `AmbientCapabilities=CAP_KILL` | — | Runners are `orchid-agent`; the supervisor is `orchid`. Signalling another uid's pgid needs `CAP_KILL`. This is the *only* capability granted; see `docs/security-model.md` §Trust boundaries for why this is preferred over a setuid helper or a sudoers rule. |
| `RuntimeDirectoryPreserve=yes` | — | `var/run/STOP` is a kill switch. It must not be deleted by a supervisor restart; only `orchidctl resume --confirm` removes it. |
| `PYTHONHASHSEED=0` | — | Context packs and canonical JSON must be byte-reproducible across restarts (A1, spine §11). |

### 2.3 `orchid-api.service`

```ini
[Unit]
Description=Orchid dashboard API (read-mostly; mutations become control_requests)
After=network-online.target orchid-tmux.service

[Service]
Type=exec
User=orchid
Group=orchid
Slice=orchid.slice
ExecStart=/opt/orchid/.venv/bin/uvicorn orchid.api:app \
          --host 127.0.0.1 --port 8787 --workers 1 --timeout-graceful-shutdown 8
Restart=always
RestartSec=2
WatchdogSec=                       # unset: an unresponsive API is an observability
                                   # incident, not a reason to churn the process
TimeoutStopSec=15                  # 8 s SSE drain + margin
OOMPolicy=stop
OOMScoreAdjust=-400                # below the supervisor, above every agent
MemoryMax=768M
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ReadWritePaths=/opt/orchid/var/run/heartbeats /opt/orchid/var/run/reports \
               /opt/orchid/var/state        # -shm/-wal only; see note below
ReadOnlyPaths=/etc/orchid/tokens
EnvironmentFile=/etc/orchid/orchid.env       # ORCHID_HOME, bind address, token file name
```

`--workers 1` is a correctness requirement, not a performance choice: SSE fan-out, the log-tail
cache and the idempotency-key dedupe window are per-process state, and a second worker would
need shared state we refuse to introduce. One worker on loopback serving one operator is
comfortably sufficient (spine §13.5).

**Why `var/state` is in `ReadWritePaths` even though the API is a reader.** A SQLite reader on a
WAL database must map and lock `orchid.db-shm`, which requires write permission on that file and
on its directory; a filesystem-level `ReadOnlyPaths` on `var/state` would make every read fail
with `SQLITE_CANTOPEN`, and `immutable=1` is unsafe while a writer is live. Read-only is therefore
enforced one layer up, by two mechanisms that are checked at startup and asserted by a test: the
connection is opened `file:…/orchid.db?mode=ro` **and** issues `PRAGMA query_only=ON`. The API
still cannot write `orchid.db` itself (mode `0600 orchid:orchid`, and `mode=ro` refuses), so the
single-writer invariant is intact; what it can touch is the shared-memory index, which SQLite
owns. Everything else the API may write is the two spool directories (§6.4).

The API has no `CAP_KILL`: the big red STOP button in the phone UI writes a `control_requests`
row of kind `stop_all` *and* the sentinel file, then the supervisor or `orchidctl` does the
killing (§8.4).

### 2.4 `orchid-tmux.service`

```ini
[Unit]
Description=Orchid tmux host (durable, observable process host for runners)
After=local-fs.target
# No Requires= on anything: this unit is the floor everything else stands on.

[Service]
Type=forking
User=orchid-agent
Group=orchid-agent                 # socket dir is orchid-agent:orchid 0750, socket 0660,
                                   # so uid orchid can drive the server it does not own
Slice=orchid-agent.slice
Environment=TMUX_TMPDIR=/opt/orchid/var/run/tmux ORCHID_HOME=/opt/orchid
ExecStartPre=/opt/orchid/bin/orchid-tmux-preflight     # socket perms, stale socket unlink
ExecStart=/usr/bin/tmux -S /opt/orchid/var/run/tmux/orchid.sock \
          new-session -d -s orchid -n parent
ExecStartPost=/opt/orchid/bin/orchid-tmux-anchors      # idempotent: ensure 6 anchor windows
                                                       # + server options (§5.2)
ExecStop=/bin/true                 # DELIBERATE: stopping the unit must not kill runners
KillMode=process                   # systemd may signal only the main pid (the server),
                                   # never the runner pgids in this cgroup
TimeoutStopSec=5
Restart=on-failure
RestartSec=5
OOMPolicy=continue                 # an OOM-killed agent must NOT tear down the host
OOMScoreAdjust=200                 # agents are the preferred OOM victims
TasksMax=4096                      # the memory ceiling is on the SLICE, not here (see below)
Delegate=yes                       # this unit's own cgroup subtree is delegated, so the
                                   # runner may place per-run cgroups under it
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=no                      # agents and CI must share var/ paths with the runner
ReadWritePaths=/opt/orchid/var/worktrees /opt/orchid/var/artifacts /opt/orchid/var/logs \
               /opt/orchid/var/tmp /opt/orchid/var/run/tmux /opt/orchid/var/run/heartbeats \
               /opt/orchid/var/repos /opt/orchid/var/integration   # narrowed per run, below
InaccessiblePaths=/etc/orchid /opt/orchid/var/state /opt/orchid/var/backups
```

```ini
# orchid-agent.slice  (the population ceiling lives here, not on the unit, because the
#                      CI scopes in §1.3 are siblings of this service, not children of it)
[Slice]
CPUWeight=100
MemoryMax=20G
TasksMax=8192
OOMPolicy=continue
```

`OOMPolicy=continue` and `KillMode=process` are the two directives that make the "kill the tmux
server is survivable" property (spine §13.7) true rather than aspirational. `ExecStop=/bin/true`
looks wrong and is not: a `systemctl restart orchid-tmux` is a *repair* action for the pane
inventory, and repairing the inventory must never destroy the work being inventoried. Killing
runners is done through the supervisor's signal ladder or `orchidctl stop-all`, both of which
target `pgid`s recorded in `runs`, never a cgroup-wide sweep — except in the DB-less panic path
(§8.6), which is explicitly documented as destructive.

`InaccessiblePaths=/opt/orchid/var/state` is what enforces "no agent process ever opens the DB
file" (A2, spine §5); the API's read-only views are the only agent-adjacent read path, and no run
kind needs even those.

**`var/repos` and `var/integration` are deliberately *not* in `InaccessiblePaths`, and that is a
correction, not an oversight.** A nested process cannot be *granted* a path that its parent's
mount namespace made inaccessible, so the earlier "the merge runner gets it back through its own
scope" story does not work: namespace restrictions inherit downward only. Enforcement is
therefore moved to the per-run boundary, where it composes correctly:

| Layer | Mechanism | Effect |
|---|---|---|
| unit | `ReadWritePaths` above | the *maximum* any run may reach; the DB, `/etc/orchid` and backups are outside it |
| per-run mount namespace | the runner execs the provider inside `bwrap` with an explicit bind set built from the run's tier (`docs/security-model.md` §Sandboxing) | every kind except `merge` has `var/repos` and `var/integration` **absent from the namespace entirely**; `merge` binds them read-write |
| git server side | the bare mirror sets `receive.denyNonFastForwards`, `receive.denyDeletes`, and a `pre-receive` hook that accepts a `main` update only when the pushing run holds a *current* `merge-lane` fence token (§6.2) | even a runner that escaped its namespace cannot rewrite `main`, and a stale merge runner is rejected by fence, not by trust |
| PATH shims | `bin/deny/` (`docs/repository-layout.md` §`bin/`) | `git push`, `docker`, `terraform`, … never resolve for T0–T2 |

The fence-checked `pre-receive` hook is the load-bearing one: it is the single named mechanism
behind "only `orchid-merge` writes `main`" (spine §2), and it is enforced by git itself rather
than by any agent's good behaviour.

### 2.5 `orchid-tunnel.service`

```ini
[Unit]
Description=Orchid remote access tunnel (Tailscale primary, Cloudflare fallback)
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
User=orchid
Slice=orchid.slice
ExecStart=/usr/sbin/tailscaled --state=/opt/orchid/var/state/tailscale.state \
          --socket=/opt/orchid/var/run/tailscaled.sock --tun=userspace-networking
ExecStartPost=/usr/bin/tailscale --socket=/opt/orchid/var/run/tailscaled.sock serve \
          --bg --https=443 http://127.0.0.1:8787
Restart=always
RestartSec=10
WatchdogSec=120
TimeoutStopSec=15
OOMPolicy=stop
OOMScoreAdjust=-200
ReadWritePaths=/opt/orchid/var/run /opt/orchid/var/state/tailscale.state
ProtectSystem=strict
NoNewPrivileges=yes
AmbientCapabilities=               # userspace networking: no CAP_NET_ADMIN needed
```

Userspace networking is chosen so the tunnel needs no kernel TUN device and no network
capabilities — it is the only process with inbound reachability, so it gets the least
privilege we can give it. `orchid-api` still binds loopback only; the tunnel is the sole
publisher. If the tunnel is down the operator falls back to SSH, which is why nothing depends
on it (`Wants`, never `Requires`). Bearer tokens, roles and TOTP step-up live in
`docs/security-model.md` §Human approval UX.

### 2.6 `orchid-backup.timer` / `.service`

```ini
# orchid-backup.timer
[Unit]
Description=Hourly Orchid state backup
[Timer]
OnCalendar=hourly
AccuracySec=1min
RandomizedDelaySec=120             # avoid landing exactly on the tick that rolls budgets
Persistent=true                    # after downtime, run once immediately (RPO discipline)
[Install]
WantedBy=timers.target

# orchid-backup.service
[Unit]
Description=Orchid backup (SQLite snapshot + WAL + artifacts + repo mirror)
[Service]
Type=oneshot
User=orchid
Slice=orchid.slice
Nice=10
IOSchedulingClass=idle             # never compete with a running gate for disk
ExecStart=/opt/orchid/.venv/bin/orchidctl backup --all
TimeoutStopSec=300
OOMPolicy=stop
ProtectSystem=strict
ReadWritePaths=/opt/orchid/var/backups /opt/orchid/var/state   # -shm for the WAL reader
ReadOnlyPaths=/opt/orchid/var/artifacts /opt/orchid/var/logs /opt/orchid/var/repos
```

This is the **single deliberate exception** to "the supervisor owns all scheduling" (§10.4):
backups must still happen when the supervisor is dead, wedged, or refusing to run because of a
schema mismatch. Every other periodic job is supervisor-driven.

### 2.7 Why runners are deliberately NOT systemd units

Transient units (`systemd-run --unit=orchid-run-<id>.service`) are the obvious alternative and
were rejected for seven concrete reasons:

| # | Reason |
|---|---|
| R1 | **Split-brain authority.** `runs.state` plus `pgid` liveness plus artifact presence is already the truth (A3). Adding `systemctl show -p SubState` creates a second, differently-timed authority. When they disagree — and they will, around `SIGKILL` and unit GC — reconciliation has no principled tiebreak. |
| R2 | **Restart entanglement.** Transient units are children of the manager, so their lifetime is coupled to unit-tree operations. `systemctl stop orchid.slice`, a `daemon-reexec` bug, or a careless `systemctl reset-failed` becomes a work-destroying event. tmux-hosted runners are structurally immune. |
| R3 | **No human surface.** A run is a *terminal session* a human wants to watch scroll, scroll back through, and post-mortem. `journalctl` gives lines; tmux with `remain-on-exit on` gives the exact final screen of a dead agent, its TUI redraws intact. That is worth real money during debugging. |
| R4 | **Identity namespace duplication.** Unit names would become a second run identity alongside `runs.id`, `idempotency_key`, and `tmux_target`, each with its own collision and cleanup rules. |
| R5 | **Privilege cost.** `orchid` creating units that run as `orchid-agent` requires either running the manager call as root, a polkit rule, or a setuid helper. tmux needs only a group-writable socket. |
| R6 | **Journal pollution and cost.** ~200 runs/day × verbose agent output through the journal means rate-limit drops, `SystemMaxUse` pressure, and structured-log parsing where a plain file plus `sha256` is what artifacts already need. |
| R7 | **Startup latency and failure modes.** `new-window` is one socket round trip. Transient unit creation is a dbus transaction that can fail with `org.freedesktop.*` errors the supervisor would have to classify into `FailureClass`. |

Where systemd genuinely wins — **resource confinement** — we use it, but as *transient scopes,
not services*: `orchid-ci` and `orchid-merge` gate execution runs under
`systemd-run --user --scope --slice=orchid-ci.slice` so `MemoryMax`, `CPUQuota` and `TasksMax`
are kernel-enforced, while lifecycle stays with the runner. A scope dies when its processes
die; it never becomes an authority on run state. Details in `docs/security-model.md`
§Sandboxing.

---

## 3. The supervisor tick loop

### 3.1 Shape and rationale

One process, one thread, one loop, default period **2 s** (`control` is not the source for the
period; it is `orchid.toml` `supervisor.tick_seconds = 2`). Each iteration executes nine
ordered phases (spine §6) and then sleeps `max(0, tick_seconds − elapsed)`. Ticks never
overlap and are never re-entrant.

**Why single-threaded.** (a) One writer (A2) is trivially true if there is one thread; SQLite
`BEGIN IMMEDIATE` contention, `SQLITE_BUSY` retry storms and lock-ordering bugs simply do not
exist. (b) The hash-chained `events` table requires a total order of appends; a single thread
*is* that order, with no sequencer to get wrong. (c) Reconciliation is level-triggered, so the
loop is a pure function of observed reality — concurrency buys latency we do not need (spine
§13.6) at the cost of the only invariant we cannot afford to lose. (d) A single thread makes
the crash-consistency argument auditable: at every instant the process is between two committed
transactions.

**Rejected alternative:** an async supervisor with a worker pool for the slow phases (artifact
hashing, `git` calls). Rejected because the win is 200–400 ms of wall clock per tick on a
system with no latency SLO, and the cost is the loss of (b) plus a class of interleaving bugs
that only manifest under load, i.e. exactly when we cannot afford them. Slow work is instead
*bounded per tick* (§3.4) and *pushed to runners* where it belongs (worktree materialization,
context pack build, sha256 of large artifacts is capped).

### 3.2 Phase table

Durations are worst-case observed budgets on the reference host (8 vCPU, NVMe) with 4 active
runs and ~24 worktrees. "Isolation" states what happens if the phase raises.

| # | Phase | Inputs | DB writes | Worst case | Isolation on throw |
|---|---|---|---|---|---|
| 1 | Load control mode + policy hash | `control` rows; `orchid/policy/*.yaml` mtimes+bytes | none (writes `control.policy_hash` only when it changed, one tx) | 8 ms (25 ms on reload) | **Fail-safe to PAUSED.** Keep last known good policy in memory, emit `policy_load_failed`, treat mode as `PAUSED` for this tick so phase 7 dispatches nothing. Never dispatch on an unverified policy. |
| 2 | Expire leases, reap finished runs | `leases` rows vs now; `runs` in `finishing`; heartbeat spool freshness | `leases` delete/renew; `runs.state` → terminal; `worktrees.state` → `idle`; `events` | 40 ms | Per-lease and per-run try boundary; one poisoned row is quarantined (`reap_error` event, run flagged `needs_attention`) and the rest of the phase completes. |
| 3 | Observe reality | `/proc`, `kill(pgid,0)`, heartbeat spool identity block, `boot_id`, `tmux list-panes -a`, `stat` of worktrees and artifact dirs, `git for-each-ref`/`rev-parse` | none (phase 3 is **read-only by construction**) | 180 ms | Each source is independent and produces a *partial* observation with an explicit `unknown` marker. A failed source degrades decisions (phase 5 requires positive evidence to transition) rather than breaking the tick. tmux socket down ⇒ pane inventory `unknown`, pgid evidence still authoritative. |
| 4 | Classify outcomes, ingest artifacts | `outcome.json`, report spool, provider logs, adapters, `schemas/*.schema.json` | `artifacts` insert; `runs.exit_code/failure_class/usage_*/cost_usd/head_sha`; `reviews`, `ci_results`; `events` | 450 ms (capped, §3.4) | Per-artifact try boundary. Schema-invalid or hash-mismatched artifact ⇒ `artifact_rejected` event, run classified `harness_crash`, artifact moved to `var/quarantine/` (§9.4 row E). A malformed artifact can never crash the loop or half-ingest. |
| 5 | Advance state machine | run/ticket rows + evidence bundle from 3–4 + policy | `tickets.state`/`resume_state`/`state_entered_at`; `runs.state`; `events` | 45 ms | `transition(state, evidence, policy) -> transition?` is a pure function (see `docs/task-state-machine.md` §Transition table); it is called per entity inside its own tx. An exception yields "no transition for this entity" and a `transition_error` event. At most one transition per entity per tick (A3), so a bad entity cannot cascade. |
| 6 | Enforce budgets, deadlines, breakers, escalations | `budgets`, `runs.soft_deadline_at`/`hard_deadline_at`, `provider_state`, escalation trigger list | `budgets.spent_*`; `provider_state`; `decisions` insert; `tickets.state` → `blocked`/`needs_human`; `events` | 60 ms | Per-concern try boundary. Signals sent here (SIGUSR1/SIGTERM) are recorded *before* being sent, so a crash mid-ladder resends idempotently next tick (§6.6). |
| 7 | Schedule dispatches | candidate set from 5, `leases`, `control.max_concurrency`, resource probes (§7.3), `provider_state` | `runs` insert (`pending`) + `leases` insert + `events` **in one tx**; then `runs.state`→`starting`, `tmux_target` after spawn | 260 ms | Per-candidate try boundary, **hard cap of 2 spawns per tick**. A spawn failure marks that run `rejected`, releases its leases, and the loop proceeds; it does not abort remaining candidates. |
| 8 | Apply `control_requests` and validated `plan_delta`s | `control_requests` where `state='pending'`; `plan_delta.json` artifacts | `control_requests.state`→`applied`/`rejected` + `result_json`; whatever the intent mutates; `events` | 120 ms | Per-request tx. A request that throws is marked `rejected` with the error in `result_json` after 3 attempts, `pending` before that. A poisoned request cannot block the queue indefinitely (bounded retry) nor be applied twice (`idempotency_key` UNIQUE). |
| 9 | Emit events, metrics snapshot, watchdog ping | in-memory counters, phase timings | `events` (batched summary only); metrics file `var/run/metrics.prom` written atomically | 55 ms | If metrics writing fails, the watchdog ping still happens — the ping is the last statement, and it is only reached if phases 1–8 all returned. A phase that *hangs* (rather than throws) is caught by `WatchdogSec=60`. |
| — | Maintenance slot (§10) | due-time table | varies by job | budgeted ≤ 400 ms/tick, jobs yield | Runs *after* phase 9's ping in the same iteration; a maintenance overrun therefore cannot cause a watchdog kill. Each job has its own try boundary and its own `next_due_at`. |

Total budget: **1500 ms** of the 2000 ms period. The remaining 500 ms is deliberate headroom so
that a slow disk or a large artifact does not immediately cause overrun handling.

### 3.3 Transaction boundaries

| Boundary | Contents | Why atomic |
|---|---|---|
| Dispatch | `runs` insert + all `leases` inserts for that run + `events` append | An over-dispatch (row without lease) or a lease leak (lease without row) are the two failures that break the concurrency cap. `UNIQUE(idempotency_key)` and `UNIQUE(ticket_id, kind, attempt_no)` make a retried dispatch a no-op rather than a duplicate (A9). |
| Outcome ingest | `artifacts` insert + `runs` outcome columns + `reviews`/`ci_results` + `events` | A gate result must never exist without the artifact hash that proves it, and vice versa. |
| Transition | one `tickets` row (or one `runs` row) + `events` append | The hash chain must not contain a state change whose row rolled back, nor a row change without the event citing evidence (A8). |
| Lease release / break | one `leases` row + `events` | Release (terminal holder) and break (§6.7) must never be observable as "released then re-acquired" by a third party mid-decision, and the deletion must be atomic with the event that justifies it. A deadline extension recomputes `expires_at` in the same transaction as the deadline change, without touching `fence_token` (§6.2). |
| Control request | one `control_requests` row + its effect + `events` | Exactly-once application. |
| Budget debit | `budgets` row(s) + `runs.cost_usd` + `events` when a limit is crossed | Debits must not double-apply across a crash between reading usage and writing spend. |

All write transactions are `BEGIN IMMEDIATE` (no deferred upgrade deadlocks). `journal_mode=WAL`,
`synchronous=FULL`, `busy_timeout=5000`, `foreign_keys=ON` (spine §5). With one writer the
`busy_timeout` only ever protects against the backup reader holding a read lock, which
`VACUUM INTO` does briefly.

### 3.4 Tick budget and overrun handling

| Condition | Response |
|---|---|
| Tick elapsed ≤ 1500 ms | normal; sleep the remainder |
| 1500 ms < elapsed ≤ 2000 ms | record `orchid_tick_duration_seconds`; no sleep; `tick_tight` counter++ |
| elapsed > 2000 ms (overrun) | emit `tick_overrun` event with per-phase timings; `orchid_tick_overruns_total`++; enter **degraded tick** for the next 30 ticks: artifact ingest cap drops 8 → 3 per tick, maintenance slot skipped, `git` observation in phase 3 drops to every 5th tick (pgid/pane/artifact observation is never degraded) |
| 5 consecutive overruns | notify the operator (severity `warn`); if `mode=RUNNING`, reduce effective concurrency by 1 (soft admission throttle, §7.3) until three clean ticks |
| elapsed > 20 s | emit `tick_stall` (best effort); the loop still finishes — we never abandon a tick mid-transaction |
| elapsed > 60 s | watchdog not pinged ⇒ systemd `SIGABRT` + `Restart=always`. Recovery is §9.3, which is boring by construction |

Per-call timeouts, enforced everywhere, are what make the >60 s case rare: `git` 10 s, `tmux`
5 s, `sha256` of a single artifact 5 s (files > 64 MiB are rejected as artifacts and only
recorded as logs), notifier 10 s, HTTP nothing (the supervisor makes no outbound HTTP except
via the notifier subprocess). Every subprocess is spawned in its own process group and killed
with `SIGKILL` to that group on timeout — the same discipline we apply to runners.

Ticks are not "caught up". If a tick takes 6 s, the next tick simply starts immediately; there
is no backlog concept because reconciliation is level-triggered — one pass sees the current
world, not a queue of missed worlds (A3).

### 3.5 "Observe reality": the five sources of truth

Phase 3 is read-only and produces one immutable `Observation` bundle consumed by phases 4–7.
Each source yields `present | absent | unknown`; `unknown` is never silently coerced.

| Source | Mechanism | Answers | Failure ⇒ |
|---|---|---|---|
| pgid liveness | `kill(pgid, 0)` for each non-terminal `runs.pgid`, then confirm identity: compare the identity block carried in `var/run/heartbeats/<run_id>.hb` (`pid`, `pgid`, `boot_id`, `starttime_ticks`) against `/proc/<pid>/stat` field 22 and `/proc/sys/kernel/random/boot_id` | is the run's process group alive, and is it *the same* process group | PID-reuse safety. `boot_id` mismatch ⇒ definitively dead (post-reboot). `starttime` mismatch ⇒ definitively dead, PID reused. `ESRCH` ⇒ dead. `EPERM` ⇒ alive but foreign — treated as `unknown` and escalated, since `CAP_KILL` should make it impossible |
| tmux pane inventory | `tmux -S … list-panes -a -F '#{window_name} #{pane_id} #{pane_pid} #{pane_dead} #{pane_dead_status} #{@orchid_run_id}'` | which panes exist, which are dead-but-retained, what each claims to host | presentation + a *secondary* liveness hint only. Socket unreachable ⇒ `unknown`; run state is still decided from pgid + artifacts |
| worktree presence | `stat` of `worktrees.path`, plus `git -C <bare> worktree list --porcelain` | does the run's workspace exist, is it registered with git, is it stale | missing worktree for an active run ⇒ `harness_crash`; registered-but-absent ⇒ `git worktree prune` candidate (§10.2) |
| artifact presence | `stat` + `sha256` of expected artifact paths under `var/artifacts/<ticket_id>/<run_id>/`, plus the report spool | did the run produce its deliverable; did it finish while we were down | an artifact whose `sha256` does not match the one in `outcome.json` ⇒ quarantine, `harness_crash` |
| git refs | `git -C var/repos/<project>.git for-each-ref refs/heads`, `rev-parse main`, and `rev-parse` of each run's `branch`/`head_sha` | did commits actually land; does `main` match the merge lane's belief | `main` sha vs `merge_queue` disagreement ⇒ merge lane frozen and escalated (§9.4 row I) |

Ordering inside phase 3 matters once: **pane inventory is read after pgid liveness**, so a
runner that exits between the two reads is seen as "dead pgid, pane possibly still listed",
which is the benign direction. The reverse order could produce "no pane, live pgid" for a
healthy run and trigger a spurious `tmux_host_lost`.

The DB is *desired state plus history*; these five are *reality*. Where they conflict,
reality wins and the DB is corrected with an event citing the evidence (A8). The one
exception is `leases`: a lease is a *claim*, not an observation, and only the supervisor may
break one (§6.7).

---

## 4. Run lifecycle in detail

### 4.1 Step sequence

Actors: **S** = supervisor, **R** = runner, **A** = orchid-api, **P** = provider CLI. Every
"durable effect" is either a committed SQLite transaction or an `fsync`ed file rename.

| Step | Actor | Action | Durable effect | Crash here is observed as | Recovery |
|---|---|---|---|---|---|
| L1 | S | Dispatch decision: candidate chosen by §7.4, admission checks pass | none (RAM) | nothing happened | next tick re-decides from the same level state; idempotent by construction |
| L2 | S | Insert `runs` row: `state='pending'`, `kind`, `attempt_no`, `provider`, `model`, `effort`, `role`, `base_sha`, `branch`, `worktree_path`, `soft_deadline_at`, `hard_deadline_at`, `idempotency_key` = `<ticket_id>:<kind>:a<attempt_no>:<base_sha[0:12]>` | **tx A** (with L3) | run `pending`, no pgid, no pane | phase 7 sees a `pending` run with valid leases and resumes at L4; a re-decided duplicate collides on `UNIQUE(idempotency_key)` and is dropped |
| L3 | S | Acquire leases in the **same transaction**: `worktree:<path>`, `branch:<name>`, `domain:<name>:slot<N>`, `provider:<provider>:slot<N>`, and `merge-lane` for `kind='merge'`; allocate `fence_token` | **tx A** | as L2 | leases and run are inseparable; no over-dispatch window exists |
| L4 | S | Write spawn spec `var/run/runs/<run_id>/spawn.json` (run id, kind, tier, argv template id, env allowlist, lease ids + fence tokens, deadlines, policy hash, schema version) — temp file + `fsync` + `rename` | file | `pending` run with a spawn spec | rewrite is idempotent (same bytes, same hash); crash before rename leaves a `.tmp` GC'd by §10.2 |
| L5 | S | `tmux -S … new-window -d -a -t orchid:<role> -n <window> -- setsid orchid-runner --run-id <id>`; set pane option `@orchid_run_id`; record `runs.tmux_target` and `runs.state='starting'` | **tx B** | `starting` with `tmux_target`, no pid yet | if tmux returned success but the tx failed, phase 3 finds a pane whose `@orchid_run_id` maps to a `pending` run and adopts it (writes `tmux_target`). If tmux failed, run → `rejected`, leases released |
| L6 | R | Send heartbeat #1, carrying the **identity block** (`pid`, `pgid=getpgrp()`, `boot_id`, `starttime_ticks`, `tmux_target`, `started_at`). Every later beat repeats it unchanged | spool file (temp+`fsync`+`rename`) | `starting`, live pgid, no DB pid | S ingests the block in phase 3, writes `pid`/`pgid`, `state='running'`, and writes the DB-free kill list `var/run/pgid/<run_id>` (uid `orchid`, `0644`) used by §8.6. With no beat and a live pane, S waits `startup_grace=60 s`, then kills the pane and marks `harness_crash`. A block that *changes* mid-run ⇒ `identity_changed`, severity `error`, treated as a foreign writer of the spool |
| L7 | R | Preflight refusals, in order: (a) `var/run/STOP` present ⇒ exit 30; (b) fence tokens in `spawn.json` still current per `GET /api/v1/runs/{id}` ⇒ else exit 30; (c) `schema_meta.version` matches ⇒ else exit 30; (d) policy hash matches ⇒ else exit 30; (e) secret broker injection for the declared tier succeeds ⇒ else exit 20 | none | exit code + `outcome.json` with `failure_class` | S marks the run `rejected` (a,b,c,d) or `harness_crash` (e); leases released; **no attempt consumed** for `rejected` |
| L8 | R | Materialize worktree: `git -C var/repos/<p>.git worktree add --detach var/worktrees/<ticket>-a<n> <base_sha>` then `git switch -c task/<ticket>/a<n>`; `chmod 0700`; write `.orchid-run` marker | filesystem + git metadata | worktree present, no artifacts | idempotent: existing worktree at the exact `base_sha` with a matching marker is reused; mismatched worktree ⇒ quarantine (§9.4 row G) and `harness_crash` |
| L9 | R | Build context pack deterministically; write `var/artifacts/<ticket_id>/<run_id>/context_pack.md` + `.meta.json`; compute `prompt_sha256` | files (fsync+rename) | worktree + context pack, no provider output | rebuilt byte-identically on retry (`PYTHONHASHSEED=0`, pinned `base_sha`); previous pack is overwritten only if the hash matches, else the run is a new `attempt_no` |
| L10 | R | Exec provider CLI in the runner's own process group, cwd = worktree, env = tier allowlist, stdin closed. `child_impl`/`child_revise`/`parent_plan`/`maintenance` → `claude`; `codex_review`/`codex_testgen` → `codex`; `ci`/`merge` → gate/merge driver inside a transient scope | none | worktree + pack, provider running | S sees live pgid, fresh heartbeats, no artifact ⇒ `running`. On crash the whole pgid is killed and the attempt is classified from `outcome.json` or, absent that, `harness_crash` |
| L11 | R | Stream logs: provider stdout/stderr → (i) the pane, unfiltered, for humans; (ii) `var/logs/<YYYY-MM-DD>/<run_id>.log` through the redaction filter, `fsync` every 4 KiB or 2 s (§5.5) | append-only file | partial log | logs are evidence, never state; truncation is acceptable and noted by `log_truncated` |
| L12 | R | Heartbeat every **15 s**: `POST /api/v1/runs/{id}/heartbeat` (phase, tokens so far, cost so far, last commit sha). Each heartbeat also (a) polls `var/run/STOP`, (b) checks its own soft deadline, (c) re-`stat`s the worktree | spool file replaced atomically | `heartbeat_at` advancing | see the crash-vs-stall matrix (§6.5) |
| L13 | P/A | Agent commits inside the worktree with the mandatory trailers (`Orchid-Ticket`, `Orchid-Run`, `Orchid-Model`, `Co-Authored-By`); pre-commit hook enforces scope | git objects in the worktree | commits present, no artifact | commits are durable and re-observable; a run killed after committing but before reporting is *not* lost — phase 3 reads `git rev-parse` on the branch and phase 4 can ingest the diff as evidence for `revising` |
| L14 | R | Write the primary artifact atomically: `impl_report.json` \| `review.json` \| `ci_result.json` \| `plan_delta.json` (+ `diff`, `patch`, `journal`), each temp+`fsync`+`rename`, then `sha256` recorded into `outcome.json` | files | **artifact present, unreported** | phase 4 ingests it as "completed while we were down" (spine §6). This is *the* step boundary that makes runner death after real work non-destructive |
| L15 | R | Write `outcome.json` (provider exit code, `failure_class` proposal, usage, cost, `head_sha`, artifact list with hashes) atomically; then `POST /api/v1/runs/{id}/result`; A writes `var/run/reports/<run_id>.json` | file, then spool file | outcome present | if the POST fails, the file alone is sufficient — phase 3 stats the run dir. The POST only reduces latency |
| L16 | R | Flush, close log, `exit <code>` (§4.3). Pane persists because `remain-on-exit on` | process gone | dead pgid + artifact + outcome | canonical happy path for phase 4 |
| L17 | S | Ingest: validate artifacts against `schemas/*.schema.json`, verify hashes, insert `artifacts`/`reviews`/`ci_results`, classify via adapter into `FailureClass`, set `runs.state` terminal, debit `budgets` by the *delta* against the usage already recorded on the row (§3.3) | **tx C** | run terminal, leases still held | leases are released in L18, not L17, so a crash between them can never release a lease before its outcome is durable. The reverse hazard — a lease stranded on a terminal run until its TTL — does not arise, because phase 2 releases leases held by terminal runs on the very next tick regardless of TTL (§6.3) |
| L18 | S | Reap: release all leases for the run, advance the ticket via phase 5, set `worktrees.state='idle'` | **tx D** | run terminal, leases free | idempotent: releasing an absent lease is a no-op |
| L19 | S | Retire the pane after `pane_retention` (default 30 min for failures, 2 min for successes): `tmux kill-window -t <target>` | tmux only | pane lingering | harmless; §10.2's pane GC sweeps orphan panes whose run is terminal |
| L20 | S | Cleanup: after the ticket leaves the attempt (merged, or a new attempt started), `git worktree remove`; retention per §11.4 | filesystem + `worktrees.state='removed'` | worktree lingering | worktree GC is idempotent and refuses to remove a worktree with uncommitted changes or a `quarantined` state |

### 4.2 Crash-safety summary of the step boundaries

The lifecycle is designed so that at **every** instant the tuple
`(runs.state, pgid liveness, artifact presence, git refs)` maps to exactly one recovery action:

- Before L2: no trace ⇒ nothing to recover.
- L2–L5: row exists, no process ⇒ *re-spawn* (leases already held by this run, fence unchanged).
- L5–L6: pane exists, identity unknown ⇒ *grace then kill*, `harness_crash`, retry per policy.
- L6–L13: live pgid ⇒ *adopt* and keep supervising deadlines and heartbeats.
- L14–L16: artifact present, process gone ⇒ *ingest*; work is preserved regardless of exit code.
- L17–L18: terminal run with held leases ⇒ *reap*; leases expire on their own as a backstop.
- L19–L20: cosmetic and space reclamation only; never affects correctness.

No step requires the supervisor to be alive. No step requires the runner to hold DB state. No
step is "in RAM only" for longer than one tick.

### 4.3 Runner responsibilities and non-responsibilities

| The runner **does** | The runner **never** |
|---|---|
| validate handed leases and fence tokens before doing anything | open, read, or write `var/state/orchid.db` |
| materialize its worktree from a pinned `base_sha` | choose its own model, effort, deadlines, or budget |
| build the context pack and record `prompt_sha256` | acquire, renew, break, or release a lease |
| exec exactly one provider invocation | spawn a second run, or another runner |
| duplicate output to the pane and to the redacted log | write outside its worktree, artifact dir, log dir, and its own spool file |
| write artifacts atomically, then `outcome.json` | decide its own `FailureClass` authoritatively (it *proposes*; the adapter + supervisor decide) |
| heartbeat every 15 s and poll `var/run/STOP` | touch `main`, the bare mirror, or `var/integration/` (except `kind=merge`, via its scope) |
| propagate signals to its process group and reap its children | survive `var/run/STOP`, an expired fence token, or a schema mismatch |
| exit with a code from the table below | retry itself — retries are a supervisor policy decision |

**Runner exit codes** (advisory; artifacts are truth, per A4):

| Code | Meaning | Supervisor's default classification |
|---|---|---|
| 0 | provider exited 0, artifact written and validated locally | `succeeded` |
| 10 | provider exited non-zero; `outcome.json` carries the proposal | per adapter → `gate_failure` / `test_failure` / `tool_error` / … |
| 11 | provider reported a usage or session limit | `rate_limited`; park until `provider_state.cooldown_until` |
| 12 | context overflow detected pre- or mid-flight | `context_overflow` (consumes an attempt) |
| 20 | harness failure before provider exec (worktree, pack, secret broker) | `harness_crash` (provider-retry, not an attempt) |
| 21 | harness failure after provider exec (artifact write, hash mismatch) | `harness_crash` + artifact quarantine |
| 30 | preflight refusal (STOP sentinel, stale fence, schema/policy mismatch) | `rejected`, no attempt consumed |
| 40 | graceful shutdown completed after SIGTERM | `killed` or `timed_out` depending on which deadline fired |
| 41 | soft-deadline wrap-up ran out of time; partial artifact flushed | `timed_out`, partial artifact ingested as evidence |
| 137 / 143 | SIGKILL / SIGTERM without graceful path | `killed` (or `crashed` if no signal is recorded in `events`) |

**Runner signal handlers:**

| Signal | Handler behaviour |
|---|---|
| `SIGUSR1` (soft deadline / soft checkpoint / `PAUSED` entry) | write `var/run/runs/<id>/CHECKPOINT`, which the provider's harness reads as "stop starting new work, flush the journal, write your artifact now"; append a `checkpoint_requested` line to `journal.md`; start a `wrapup_grace` timer (default 180 s); **do not** kill the provider |
| `SIGTERM` (hard deadline, `STOP_ALL`, mode kill) | stop accepting provider output; forward `SIGTERM` to the process group excluding self; wait ≤ 20 s reaping children; flush and `fsync` the log; write `outcome.json` with the best-known `failure_class`; exit 40 |
| `SIGINT` | identical to `SIGTERM` (a human `C-c` in a pane must be a clean shutdown, not corruption) |
| `SIGHUP` | **ignored** — detaching a tmux client or dropping SSH must never end a run |
| `SIGPIPE` | ignored; write errors to the pane are tolerated (the log file is canonical) |
| `SIGCHLD` | reap; if the provider is the exiting child, proceed to L14 |
| `SIGQUIT` | dump a thread/state snapshot to `var/logs/<YYYY-MM-DD>/<run_id>.runner-debug.txt`, keep running (debug aid) |
| `SIGKILL` | uncatchable by design; the supervisor detects a dead pgid and classifies from artifacts |

---

## 5. tmux model

### 5.1 Why tmux at all

Two properties, both otherwise expensive:

1. **Durability across supervisor restart.** Runners parented to the tmux server (and `setsid`
   into their own sessions) are structurally unkillable by control-plane restarts, deploys, or
   crashes. The alternative — supervisor-as-parent — makes every `systemctl restart` a
   work-destroying event and forces either double-forking or a re-parenting dance.
2. **Human observability with zero extra code.** One `tmux attach -r` shows a live agent
   working, with scrollback, TUI redraws, and (with `remain-on-exit on`) the exact final screen
   of a dead run. Building an equivalent viewer would mean a terminal multiplexer in the
   dashboard; we would be writing tmux.

### 5.2 Session, window and pane naming

One server, one socket `var/run/tmux/orchid.sock`, one session **`orchid`** (spine §2).

| Object | Convention | Example |
|---|---|---|
| session | `orchid` (exactly one; grouped read-only sessions for humans are named `view-<epoch>`) | `orchid`, `view-1755600123` |
| anchor window (one per role, created by `orchid-tmux.service`, never destroyed) | `orchid:<role>` where role ∈ `parent, impl, review, ci, merge, maint` | `orchid:impl` |
| run window | `<role>-<ticket_id>-a<attempt_no>` inserted with `-a -t orchid:<role>` (immediately after the anchor) | `impl-T-0142-a2`, `review-T-0138-a1`, `merge-T-0131-a1` |
| pane | tmux-assigned unique id `%<n>`; pane option `@orchid_run_id` set at creation | `%37` |
| `runs.tmux_target` | `orchid:<window_name>.%<pane_id>` — fully qualified, pane-id-bearing | `orchid:impl-T-0142-a2.%37` |

Roles map from `runs.kind`: `parent_plan → parent`; `child_impl`/`child_revise` → `impl`;
`codex_review`/`codex_testgen` → `review`; `ci → ci`; `merge → merge`; `maintenance → maint`.
The anchor windows exist so the spine's `-t orchid:<role>` target always resolves and window
ordering stays grouped by role, which is what a human scanning `C-b w` wants.

Server options set by `orchid-tmux-anchors`:

```
set -s exit-empty off            # server must survive every window closing
set -s exit-unattached off       # server must survive having no client
set -g remain-on-exit on         # dead panes stay for post-mortem (spine §6)
set -g history-limit 200000      # ~200k lines of scrollback per pane; logs are canonical
set -g window-size manual        # a phone client must NOT resize agent panes (§5.7)
set -g default-size 200x50       # deterministic geometry => deterministic agent TUI output
set -g aggressive-resize off
set -g destroy-unattached off
set -g status-left "#[bold]orchid #{session_name}"
set -g mouse off                 # avoid accidental input in a pane hosting a live agent
```

### 5.3 Why tmux is *not* the source of truth

`runs` + pgid liveness + artifacts + git refs are truth (§3.5). tmux is a *host and a viewport*.
Concretely:

| tmux fact | Why it cannot be authoritative |
|---|---|
| pane exists | says nothing about whether the runner is alive (`remain-on-exit` keeps dead panes) or whether it did any work |
| pane missing | a runner survives tmux server death (`setsid`), so "no pane" does not imply "no process" |
| `pane_dead_status` | the pane's *last* command's status, subject to shell wrapping; `outcome.json` + `exit_code` are precise |
| window name | mutable by anything with socket access, including a curious human |
| pane count | no relationship to run count after a server restart |

Consequence: a tmux-only failure never changes a `runs.state`. It produces a
`tmux_host_lost` / `pane_orphaned` event and possibly an admission-control refusal, nothing more.

### 5.4 Pane-to-run identity binding and verification

Binding is established twice and verified on every tick:

1. At creation (L5) the supervisor sets `tmux set -p -t <pane> @orchid_run_id <run_id>` and
   records `runs.tmux_target` including the immutable pane id `%<n>`.
2. The runner's every heartbeat carries the identity block (`pid`, `pgid`, `boot_id`,
   `starttime_ticks`), so identity and liveness arrive through one mechanism, not two.

Verification in phase 3, per non-terminal run:

```
claimed  = tmux pane @orchid_run_id == runs.id
hosted   = tmux pane_pid is an ancestor-or-self of runs.pid   (via /proc/<pid>/stat ppid walk)
alive    = kill(pgid,0) == 0 AND /proc/<pid>/stat starttime == identity.starttime_ticks
                              AND identity.boot_id == current boot_id
           (identity.* = the identity block last read from var/run/heartbeats/<run_id>.hb)
```

| `claimed` | `hosted` | `alive` | Interpretation | Action |
|---|---|---|---|---|
| yes | yes | yes | healthy | none |
| yes | yes | no | run exited, pane retained | ingest artifacts, terminal state, retire pane per §4.1 L19 |
| yes | no | yes | tmux restarted or pane recycled; runner survived | keep the run, clear `tmux_target` bind to the pane, event `tmux_rebind_lost`; run continues headless |
| no | — | yes | pane id reused by a different run | clear `tmux_target`, event `pane_identity_mismatch`; run stays alive and supervised via pgid |
| no | — | no | stale record | terminal per artifacts; retire pane |
| pane absent | — | yes | tmux server died or window killed by a human | event `tmux_host_lost`; run continues; log tail served from the file, not the pane |
| pane present, `@orchid_run_id` unset | — | — | pane created outside Orchid | event `foreign_pane`; **not** killed automatically (a human may be debugging); counted in `orchid_foreign_panes` |

Note the invariant this table encodes: **no row kills a live process merely because tmux
disagrees.** Only pgid evidence, deadlines, modes and policy kill processes.

### 5.5 Log capture: direct file redirection by the runner (chosen) vs `pipe-pane` (rejected)

**Decision: the runner is the log writer.** It reads the provider's stdout/stderr through its
own pipe and writes two sinks — the pane (raw, for humans) and
`var/logs/<YYYY-MM-DD>/<run_id>.log` (redaction-filtered, length-capped, `fsync`ed every
4 KiB or 2 s). `tmux pipe-pane` is not used for run logs.

| Criterion | Runner-writes-file (chosen) | `tmux pipe-pane` (rejected) |
|---|---|---|
| survives tmux server death | yes — the fd is the runner's | no — capture stops silently, mid-line |
| survives supervisor death | yes | yes |
| content | clean text after the redaction filter (`docs/security-model.md` §Redaction) | raw terminal stream: cursor moves, alternate screen, spinner repaints, ANSI — grep-hostile and 5–20× larger |
| ordering with artifacts | runner controls flush order: log flushed before `outcome.json` | no ordering guarantee at all |
| durability control | explicit `fsync` cadence | tmux buffers; loss window unbounded |
| secret leakage risk | filtered before it ever hits disk | unfiltered by construction |
| rotation | runner honours size caps; supervisor rotates on terminal state (§10.2) | needs a second mechanism |
| setup failure mode | a failed `open()` fails the run loudly at L11 | `pipe-pane` failure is silent; you discover it when you need the log |
| cost | one extra pipe copy | a tmux-side fork per pane |

The one thing `pipe-pane` is used for: **on-demand forensic capture** of an already-running
pane a human is inspecting (`orchidctl forensics --capture-pane <run_id>` runs
`pipe-pane -o 'cat >> var/logs/<YYYY-MM-DD>/<run_id>.pane-capture.raw'`), which is explicitly labelled a
raw, best-effort, non-canonical artifact and never registered in `artifacts`.

Log paths, naming and retention are owned by `docs/repository-layout.md` §Artifact and log
naming; only the *mechanism* is specified here.

### 5.6 If the tmux server dies

Sequence, with the property being demonstrated in brackets:

1. Runners lose their controlling terminal. Because each is a `setsid` session leader, no
   `SIGHUP` reaches them; the runner ignores `SIGHUP` anyway. Writes to the pane fd start
   failing with `EPIPE`, which the runner ignores (`SIGPIPE` ignored, `EPIPE` counted).
   **Runs keep running and keep writing the canonical log file.** [work preservation]
2. Runners are re-parented to PID 1 but keep their `pgid`, so the kill ladder and pgid liveness
   observation are unaffected. [supervision preservation]
3. Phase 3 finds the socket unreachable ⇒ pane inventory `unknown`. Phase 5 makes no
   transitions from pane evidence. One `tmux_host_lost` event is emitted (deduplicated, not
   per-tick). [no false transitions]
4. Phase 7 admission control refuses new dispatch while the socket is unreachable
   (`admission_block: tmux_unreachable`), because there is nowhere to host a new run.
   In-flight work is untouched. [fail-closed on new work only]
5. `orchid-tmux.service` `Restart=on-failure` brings up a fresh server; `ExecStartPost`
   recreates the six anchor windows. Existing runs get `pane absent, alive yes` in the §5.4
   table: they continue headless with file-based log tailing; the dashboard marks them
   "detached host". [degradation, not failure]
6. New dispatch resumes on the next tick. Nothing is retried, nothing is killed. [boring]

If the server cannot be restarted (socket dir permissions, `/run` full), the supervisor stays
in a no-dispatch state, escalates severity `error` to the phone, and the operator has a working
system that is simply not starting new work — the correct failure posture.

### 5.7 Human attach and read-only workflow

| Task | Command |
|---|---|
| overview from a laptop | `orchidctl status` then `orchidctl runs` |
| watch one run, safest form | `orchidctl attach <run_id>` — resolves `runs.tmux_target`, creates a **grouped** session `tmux -S … new-session -d -t orchid -s view-<epoch>`, then `attach -r -t view-<epoch>` |
| raw watch | `ssh orchid@host -t 'tmux -S /opt/orchid/var/run/tmux/orchid.sock attach -r -t orchid'` |
| from a phone | same SSH one-liner from a mobile terminal (Blink/Termius). `-r` = read-only, so a fat-fingered keystroke cannot type into a live agent's stdin |
| log tail without tmux at all | `orchidctl logs <run_id> -f`, or `GET /api/v1/runs/{id}/log?tail=500`, or the SSE `GET /api/v1/runs/{id}/stream` in the phone dashboard |
| leave | `C-b d`, or just drop the SSH session — `SIGHUP` is ignored by runners and the server has `exit-unattached off` |

Two mechanisms make phone attach safe, and both are non-obvious:

- **`-r` (read-only) always.** Anything else lets a phone keyboard inject text into an agent's
  stdin, which is an unaudited, unattributable mutation of a run — a security problem, not just
  a mistake. `orchidctl attach` has no non-`-r` mode; a human who genuinely needs to type must
  use `tmux attach` directly, and the intent is logged as `interactive_attach` by a tmux hook.
- **`window-size manual` + `default-size 200x50` + a grouped view session.** Without this, a
  small phone client resizes the *shared* window, garbling every agent TUI on the host and
  changing the bytes the provider writes to its log. Grouped sessions give the phone its own
  view of the same windows; manual sizing pins geometry to the configured size regardless of
  client size.

---

## 6. Leases, heartbeats, liveness and timeouts

### 6.1 Lease resources and TTLs

`leases(resource, holder_run_id, acquired_at, expires_at, fence_token)`. The `resource` string
space is exactly the spine's:

| Resource | Cardinality | TTL | Purpose | Held by |
|---|---|---|---|---|
| `merge-lane` | exactly 1 globally | 45 min | serialize all writes to product `main`; only `orchid-merge` may hold it | `kind='merge'` runs |
| `worktree:<path>` | 1 per path | `hard_deadline_at + 5 min` | prevent two runs sharing a working tree | any run with a worktree |
| `branch:<name>` | 1 per branch | `hard_deadline_at + 5 min` | prevent concurrent commits to `task/<ticket>/a<n>` or `review/<ticket>/a<n>` | impl, revise, testgen |
| `domain:<name>:slot<N>` | `domains.yaml` slots (default 1) | `hard_deadline_at + 5 min` | per-domain concurrency (§7.2) | any run whose ticket has that domain |
| `provider:<provider>:slot<N>` | `models.yaml` slots | `hard_deadline_at + 5 min` | per-provider concurrency and rate-limit friendliness | any run invoking that provider |

`expires_at` is **derived, not renewed**: it is written once, in the acquiring transaction, as
`hard_deadline_at + 5 min`, and is recomputed only if an operator changes that run's
`hard_deadline_at` (a `set_budget`-class `control_requests` intent). The hard deadline is already
the authoritative bound on a run's life, so a lease that outlives it by a fixed grace means the
*only* way to hold a resource past your deadline is for the kill ladder to be mid-flight.
`merge-lane` is the one flat TTL (45 min = the 30 min hard deadline + 15 min) because rebase and
integration-CI variance make a merge the run most likely to be legitimately slow near its bound.

The TTL is a **backstop, not the normal release path.** The normal path is L18: when a run
reaches a terminal state, phase 2 releases every lease it holds in that same tick, whatever the
TTL says. TTL expiry only matters for a holder the supervisor cannot classify (§6.7).

### 6.2 Fence tokens

`fence_token` is a strictly monotonic 64-bit integer, allocated by the supervisor from the
`control` row `fence_seq` inside the acquiring transaction (an addition, §16.2). Rules:

- A new acquisition of any resource allocates a **new, larger** token.
- **Extending `expires_at` does not change the token.** Only a fresh acquisition allocates one.
- The token is handed to the runner in `spawn.json` and re-checked at L7 and on every
  heartbeat response. A runner whose token is no longer current for its resource must
  self-terminate (exit 30) — this is how a run that was declared dead-and-replaced stops
  itself if it was merely slow.
- Any *privileged* action that touches shared state carries its token: the merge runner passes
  its `merge-lane` token with the fast-forward request, and the supervisor rejects a
  fast-forward whose token is stale. This is the concrete defence against the classic
  "resurrected zombie merges after the lane was broken" failure.

### 6.3 There is no renewal

A renewal mechanism was specified in an earlier draft and is deliberately removed: with
`expires_at = hard_deadline_at + 5 min`, renewal could only ever re-write a value it already had,
while adding a heartbeat-freshness input to a *durability* record and a second way for the
supervisor to disagree with itself.

| Question | Answer |
|---|---|
| Who may write `leases`? | only the supervisor, in phase 2 (release/break) and phase 7 (acquire), never a runner |
| How does a lease end? | (a) the holder reaches a terminal state ⇒ released in phase 2's reap, same tick; (b) the holder is unclassifiable and the TTL passed ⇒ broken under §6.7's rules; (c) `STOP_ALL` step 4 |
| What if a run legitimately needs more time? | an operator extends `hard_deadline_at`; phase 2 recomputes `expires_at` in the same transaction, **without** changing the fence token, and emits `deadline_extended` |
| What stops a lease outliving its work? | the hard deadline itself. A run cannot be alive past `hard_deadline_at` + the 30 s kill ladder except in the `pgid_undead` case, which is an escalated incident, not a normal state |

Liveness still gates *work*, just not lease bookkeeping: a run with no heartbeat is stalled
(§6.5) and is killed by the ladder, and its leases go with it.

### 6.4 Heartbeat protocol

| Property | Value |
|---|---|
| interval | **15 s** (spine §6), jittered ±2 s to avoid synchronizing with the tick |
| primary transport | `POST /api/v1/runs/{id}/heartbeat` on loopback, 2 s timeout, no retry (the next beat is 15 s away) |
| payload | run id, fence tokens, monotonic sequence number, current phase (`preflight`/`worktree`/`context`/`provider`/`artifact`/`wrapup`), tokens+cost so far, last commit sha, worktree byte delta |
| what the API does | validates the bearer token and run id, then **atomically replaces** `var/run/heartbeats/<run_id>.hb` (temp + rename). It performs **no DB write** (A2) |
| fallback transport | if the POST fails, the runner writes the same spool file itself. The spool dir is `orchid:orchid-agent 0730` — group can create/replace, cannot list or read others (see `docs/security-model.md` §Filesystem) |
| ingest | phase 3 reads spool mtimes and sequence numbers; phase 2 writes `runs.heartbeat_at` and mid-flight usage; a regressed sequence number ⇒ `heartbeat_replay` event and the beat is ignored |
| miss accounting | `heartbeat_misses(run_id, observed_at, count)` |
| side effects on the runner | each beat also polls `var/run/STOP`, checks its soft deadline, and re-`stat`s its worktree — so the sentinel's worst-case latency is one beat |

**Why spool files instead of the API writing the DB, or the runner writing the DB.** A2 says
one writer. Two rejected alternatives: (a) give `orchid-api` a write handle for the heartbeat
column only — this breaks the single-writer invariant that makes the `events` hash chain and
all transaction reasoning sound, for the sake of a column that is only read once every 2 s
anyway; (b) route heartbeats through `control_requests` — correct but absurd, turning a 15 s
liveness ping into an audited intent row, growing the table by ~5,700 rows/day/run. The spool
is a level-triggered file whose mtime *is* the signal, ingested by the one writer on its own
schedule. It also fails well: if the API is down, liveness reporting continues.

### 6.5 Crash vs stall: the detection matrix

Three observations: **HB** = heartbeat fresh (< 45 s) / stale (45–90 s) / gone (> 90 s);
**PG** = pgid alive (identity-verified) / dead; **AR** = primary artifact present / absent.

| # | HB | PG | AR | Diagnosis | Action |
|---|---|---|---|---|---|
| 1 | fresh | alive | absent | healthy, working | none |
| 2 | fresh | alive | present | finishing (artifact written, outcome pending) | `runs.state='finishing'`; wait up to 120 s for `outcome.json` then ingest what exists |
| 3 | stale | alive | absent | slow tick, GC pause, long tool call | no action before 90 s; `orchid_stalled_runs` gauge reflects it |
| 4 | gone | alive | absent | **stall** (spine: missing heartbeat with live pgid) | at 90 s: `stalled` flag + event. At **10 min**: nudge = `SIGUSR1` (soft checkpoint). If still no beat 5 min after the nudge: hard timeout ladder (§6.6) |
| 5 | gone | alive | present | agent finished but the runner is wedged (blocked write, hung child) | ingest the artifact now; then `SIGTERM` ladder to collect the pgid; classify from artifact, not from exit code |
| 6 | gone | dead | present | **completed while we were down** | ingest, classify from `outcome.json`/adapter; normal terminal state (this is the common case after a supervisor restart) |
| 7 | gone | dead | absent | **crash** (spine: missing HB > 90 s AND dead pgid) | `runs.state='crashed'`, `failure_class='harness_crash'` unless the log's last lines let the adapter classify better; provider-retry, not an attempt |
| 8 | fresh | dead | either | impossible-but-observed: fresh beat from a dead pgid | trust pgid (the beat is at most 15 s stale or the spool was written by something else). Emit `heartbeat_from_dead_run` severity `error`; classify as row 6 or 7; if it recurs, escalate — this pattern means spool permissions are wrong |

The distinction that matters operationally: **crash is cheap, stall is expensive.** A crash is
detected in ≤ 92 s and retried without consuming a ticket attempt. A stall may burn up to
15 min of wall clock and budget before the ladder resolves it, which is why the 10-min nudge
exists: it converts most stalls into a clean, artifact-bearing wrap-up rather than a `SIGKILL`.

### 6.6 Deadlines and the signal escalation ladder

Defaults from spine §6, all overridable per ticket:

| `runs.kind` | soft (min) | hard (min) |
|---|---|---|
| `child_impl`, `child_revise` | 45 | 75 |
| `codex_review`, `codex_testgen` | 20 | 30 |
| `ci` | 30 | 45 |
| `parent_plan` | 10 | 15 |
| `merge` | 20 | 30 |
| `maintenance` | 5 | 10 |

The ladder, executed by the supervisor in phase 6. Every rung is **recorded before it is sent**,
so a supervisor crash mid-ladder replays it idempotently (sending `SIGTERM` to an
already-dying pgid is harmless; the recorded rung prevents skipping straight to `SIGKILL`).

| Rung | Trigger | Signal | Target | Then |
|---|---|---|---|---|
| 0 | `now >= soft_deadline_at`, or mode → `PAUSED`, or budget soft breach | `SIGUSR1` | runner pid only | runner writes `CHECKPOINT`, asks the agent to flush the journal and write its artifact; `wrapup_grace` 180 s |
| 1 | `now >= hard_deadline_at`, or 5 min after a stall nudge with no beat, or `STOP_ALL` | `SIGTERM` | **the pgid** (`kill(-pgid, SIGTERM)`) | record `sigterm_sent`; start a **30 s** timer (spine §6) |
| 2 | 30 s after rung 1 and pgid still alive | `SIGKILL` | **the pgid** | record `sigkill_sent`; run → `timed_out` (deadline) or `killed` (mode/operator) |
| 3 | pgid still alive 5 s after `SIGKILL` | none possible | — | uninterruptible-sleep processes (D state, usually NFS/IO). Event severity `error`, run marked `killed` with `pgid_undead`, `worktrees.state='quarantined'`, escalate; the resource is *not* re-leased while the pgid lives |

`STOP_ALL` uses the same signals with a **20 s** gap (spine §9.3) rather than 30 s. The
difference is intentional and worth naming: a hard deadline is a routine event where we would
rather give a run 30 s to write its artifact; `STOP_ALL` is an emergency where the operator's
intent is "stop, now", and 20 s is the compromise between forensics and speed. Both constants
are spine-fixed; neither is configurable.

### 6.7 Zombies, orphans and lease breaking

| Situation | Detection | Handling |
|---|---|---|
| zombie provider child under a live runner | runner's `SIGCHLD` handler | runner `waitpid`s all children; a runner that leaks zombies is a bug caught by the drill in §12 (`orchid_runner_zombies` gauge, from `/proc/<pgid>` scan) |
| zombie helper under the supervisor | supervisor always `wait()`s with a timeout, then kills the helper's group | no `SIGCHLD` handler needed; there is no fire-and-forget spawn anywhere in the supervisor |
| orphan provider tree (runner died, children live) | pgid alive but `runs.pid` dead / `identity.starttime` mismatch | `SIGTERM` the pgid → 30 s → `SIGKILL`. Classify from artifacts (matrix row 5/7) |
| orphan process in `orchid-agent.slice` with no matching non-terminal run | phase 3 cross-check of `orchid-agent.slice` cgroup PIDs against known pgids, **then the three exclusions below** | if not excluded, `orphan_quarantine`: record cmdline + cgroup, `SIGTERM`, 20 s, `SIGKILL` (spine §6 "live+unknown ⇒ orphan quarantine"). If excluded, `foreign_process` event only, never killed. Never silently ignored either way: an unaccounted agent process is a security event, see `docs/security-model.md` §Incident response |
| foreign pane created by a human | pane without `@orchid_run_id` | logged (`foreign_pane`), **never killed** |
| stuck lease | `expires_at < now` | see rules below |

**The three exclusions** that keep the orphan sweep from killing things it must not. A pgid in
`orchid-agent.slice` is swept only if none of these hold:

| Exclusion | Test | Why |
|---|---|---|
| the tmux server | pid == the tmux server's main pid (from the unit) | sweeping the host to clean up a guest is absurd |
| an anchor pane's shell, or any descendant of one | the pgid's session leader is the `pane_pid` of a pane with no `@orchid_run_id`, i.e. an anchor or a human-created pane (§5.4 last row) | the six anchors are idle shells with no run, and a human debugging in a pane must not be killed by a reconciliation loop; §6.7's "foreign pane: never killed" and this rule are the same rule |
| a process the operator marked | a marker file `var/run/hold/<pgid>` written by `orchidctl hold <pgid> --minutes N` | gives the operator a way to run something by hand for N minutes without racing the sweep; the marker expires by mtime, so it cannot be forgotten forever |

Everything else — a provider tree whose runner died, a `bwrap` left by a killed CI scope, a
process whose cwd is under `var/worktrees/` with no live run — is swept.

**Lease release vs lease breaking.** These are two different operations and conflating them was a
real bug in an earlier draft (a lease held by a *terminal* run stayed held until
`hard_deadline_at + 5 min`, idling a domain slot for up to 80 minutes after the work finished).

*Release* is unconditional and is the normal path: in phase 2, for every run in a terminal state,
every lease whose `holder_run_id` is that run is deleted, in the same transaction as the reap,
regardless of `expires_at`. Releasing an already-absent lease is a no-op (L18 idempotency).

*Breaking* applies only to a lease whose holder is **not** terminal — i.e. the supervisor cannot
prove what happened to the work. Only the supervisor breaks leases, only in phase 2, and only when
*all* of the following hold:

1. `expires_at < now` (no grace beyond the TTL, which already embeds deadline + 5 min).
2. The holder's pgid is verified dead, **or** the kill ladder has reached rung 2 and `SIGKILL`
   has been sent and the pgid is gone.
3. Rung 3 (`pgid_undead`) does **not** apply — a live, unkillable process keeps its lease.
   Breaking it would let a second run write the same worktree or `main`.
4. For `merge-lane` specifically, one extra check: `git rev-parse main` must match either the
   pre-merge `base_sha` or the post-merge `head_sha` recorded in `merge_queue`. Any third value
   means a merge was interrupted mid-operation; the lane stays frozen and the operator is
   escalated (§9.4 row I). We do not guess.

Breaking emits a `lease_broken` event with the old `fence_token`, and any subsequent acquisition
gets a strictly larger token, so the broken holder's writes are rejected if it ever wakes up.

**The `pgid_undead` exit.** Rule 3 describes a state with no automatic exit, so it needs a
documented manual one; otherwise a single D-state process can wedge the merge lane forever.

| Exit | Condition | Effect |
|---|---|---|
| the kernel frees it | the pgid disappears (IO completes, mount recovers) — checked every tick | rules 1–2 are satisfied on that tick and the lease breaks normally |
| reboot | after a reboot the holder's identity block carries a stale `boot_id`, which makes it *definitively* dead with no `/proc` ambiguity (§3.5) | `orchidctl lease break <resource> --confirm` now passes rule 2 and succeeds |
| operator force | `orchidctl lease break <resource> --after-reboot` | **refuses** unless `boot_id` differs from the holder's, so it can only ever be used post-reboot. There is deliberately no flag that breaks a lease held by a process that is still alive |

`orchidctl lease break <resource> --confirm` applies exactly rules 1–4 and prints which rule
failed; it never overrides them. The escalation raised at rung 3 says "reboot is the fix", because
on a single-node system it is.

---

## 7. Concurrency and admission control

### 7.1 Layers

Admission is a conjunction: a candidate run is dispatched only if **every** layer says yes. All
of them are enforced through `leases`, so the caps survive a supervisor crash — a restarted
supervisor cannot over-dispatch because the lease rows are still there (spine §6).

| Layer | Default | Mechanism | Rationale |
|---|---|---|---|
| global heavy-run cap | `control.max_concurrency = 4` | count of non-terminal runs with `kind ∈ {parent_plan, child_impl, child_revise, codex_review, codex_testgen, merge}` | 4 concurrent LLM agents plus their tool subprocesses is what an 8-vCPU / 32 GB host absorbs without the test suites starving each other |
| per-domain slots | 1 per domain (`domains.yaml`) | `domain:<name>:slot<N>` lease | two agents in one domain would fight over the same files, produce conflicting rebases, and make review attribution ambiguous |
| per-provider slots | `models.yaml`, e.g. `claude: 3`, `codex: 2` | `provider:<provider>:slot<N>` lease | keeps us inside provider concurrency limits and makes `usage_limit` parking predictable rather than a thundering herd |
| merge lane | exactly 1 | `merge-lane` lease | a single writer to `main` makes rebase, G3, fast-forward and G4 a serial, reasoning-friendly pipeline. Rejected alternative: a parallel merge train with speculative rebases — real value only above ~50 merges/day, which we will never reach, at the cost of the hardest bug class in the system |
| `ci` capacity | 2 concurrent gate runs, `orchid-ci.slice` `CPUQuota=400%` | separate counter (CI is not "heavy" for LLM purposes but is heavy for CPU) | keeps a full suite from starving the agents that are waiting on it |
| circuit breaker | per `(provider, model)`; `open` blocks dispatch | `provider_state.circuit_state` | see `docs/task-state-machine.md` §Retry and backoff |
| budget gate | per `budgets` scope with `hard_stop` | phase 6 | a hard-stopped scope produces no candidates at all |
| resource gate | §7.3 | phase 7 probes | protects the host from itself |

### 7.2 Slot accounting

Slots are *named* (`domain:backend:slot1`), not counted, so a leaked lease costs exactly one
slot and is visible by name in `orchidctl leases` — as opposed to a counter that silently drifts.
A candidate takes the lowest-numbered free slot for each dimension it needs. `merge` runs take
`merge-lane` **plus** a provider slot only if they invoke an LLM (they normally do not), and
never take a domain slot — merges are cross-domain by nature.

### 7.3 Resource-aware admission

Probed once per tick (cached 2 s) and evaluated per candidate. Thresholds are `orchid.toml`
defaults, all conservative:

| Probe | Source | Refuse dispatch when | Notes |
|---|---|---|---|
| CPU pressure | `/proc/pressure/cpu` `avg10` | `> 60%` | pressure beats load average: it measures actual stall, not runnable count |
| memory headroom | `MemAvailable` | `< 3 GiB + 1.5 GiB × (heavy runs already active)` | an OOM kill mid-run costs an attempt and forensic time; refusing costs 2 s |
| memory pressure | `/proc/pressure/memory` `avg10` | `> 10%` | catches the pre-thrash state that `MemAvailable` misses |
| swap | `/proc/meminfo` | swap used `> 25%` of total | on NVMe swap the host is technically alive and practically useless |
| disk free on `var/` | `statvfs` | `< 15%` **or** `< 20 GiB` | worktrees plus node/python caches are the growth driver |
| inode free on `var/` | `statvfs` `f_favail` | `< 10%` | `node_modules` across 20 worktrees is an inode story, not a bytes story |
| worktree count | `worktrees` where `state IN ('active','idle')` | `>= 24` | bounds both inode usage and `git worktree list` cost |
| quarantine size | `du` of `var/quarantine` | `> 20 GiB` | forces the operator to actually process quarantine |
| tmux reachable | socket `connect()` | unreachable | nowhere to host the run (§5.6) |
| DB integrity flag | `control` | `db_degraded = 1` | set by §9.6 |
| backup freshness | `orchid_backup_age_seconds` | `> 3 h` **and** candidate is `merge` | refuse to advance `main` when we cannot restore. Non-merge work continues |
| STOP sentinel | `stat var/run/STOP` | present | belt and braces with `mode=STOPPED` |

A refusal is **not** a failure: the candidate stays a candidate, one `admission_block` event is
emitted per (reason, tick) rather than per candidate, and `orchid_admission_blocks_total{reason}`
increments. Sustained blocking (> 15 min on the same reason) escalates to the phone.

### 7.4 Choosing what to dispatch next

Candidates come from phase 5's "this entity wants a run" set. Ordering is deterministic and
starvation-free:

1. **Class order.** `merge` > `ci` > `codex_review`/`codex_testgen` > `child_revise` >
   `child_impl` > `parent_plan` > `maintenance`. Rationale: work closest to `done` is worth
   more than work at the start, because it is already holding a worktree, a branch, and a
   reviewer's attention; finishing it releases resources. `parent_plan` sits low because it
   creates work — planning while the pipeline is saturated just grows the queue.
2. **Fairness slot.** One of `max_concurrency` (the *last* free slot when ≥ 3 are busy) is
   reserved for the ticket with the oldest `state_entered_at` among `ready`, regardless of
   priority or class. This is the anti-starvation guarantee: no ticket can be indefinitely
   preempted by higher-priority arrivals.
3. **Effective priority.** `tickets.priority` plus an aging bonus of `+1 per 6 h` in `ready`
   or `blocked`-with-satisfied-deps, capped at `+3`. Aging is computed, never persisted, so it
   cannot drift.
4. **Dependency unblocking value.** Tie-break toward the ticket that unblocks the most other
   tickets (count of `ticket_deps` rows pointing at it with `kind='hard'`).
5. **FIFO.** Final tie-break on `state_entered_at` ascending, then `tickets.id` ascending, so
   the order is total and reproducible — which matters for the "restart is boring" test (§9.7).
6. **Per-ticket rate limit.** At most one dispatch per ticket per 60 s, and at most 3 dispatches
   per ticket per hour, to stop a fast-failing ticket from consuming the whole tick budget and
   the provider slots. Exceeding it parks the ticket for the window with a `dispatch_throttled`
   event.
7. **Spawn cap.** Maximum 2 spawns per tick regardless of free capacity (phase 7's cap), so
   filling from idle to `max_concurrency` takes 2–3 ticks. This bounds phase 7's worst case and
   makes a bad policy deploy visible before it launches four runs.

---

## 8. Modes and the control plane

### 8.1 Mode semantics

`control.mode ∈ {RUNNING, PAUSED, DRAINING, STOPPED}`, durable across reboot.

| | `RUNNING` | `PAUSED` | `DRAINING` | `STOPPED` |
|---|---|---|---|---|
| new dispatch | yes | **no** | **no** | **no** |
| new attempts on existing tickets | yes | no | **no** | no |
| in-flight runs | supervised normally | `SIGUSR1` soft checkpoint; allowed to finish writing artifacts | allowed to run to completion **through merge** | `SIGTERM`→20 s→`SIGKILL` to every pgid |
| artifact ingest | yes | yes | yes | yes (forensics) |
| ticket transitions | all | terminal-ward only (a run that finishes still advances its ticket to `validating`/`reviewing`) | all, including `integrating → done` | none except `killed` bookkeeping |
| merge lane | active | frozen (no new merge dispatch; an in-flight merge finishes) | **active** — draining exists precisely to land what is already built | frozen |
| tickets park as | n/a | `paused`, with prior state saved in `tickets.resume_state` | stay in their current state; nothing new starts | stay as-is; runs become `killed` |
| `plan_delta` application | yes | no (parked in phase 8) | no | no |
| `control_requests` applied | all | control-plane kinds only (`mode`, `budget`, `priority`, decisions, capability denials) | same as `PAUSED` plus ticket-completion kinds | only `mode` (i.e. `resume`) |
| capability approvals | yes | yes (approver may still approve; the run starts on resume) | no new grants | all unused tokens revoked, pending requests denied |
| periodic maintenance | all jobs | all except worktree GC and replan | all except replan | integrity check + backup only |
| API reads / SSE | yes | yes | yes | yes |
| how to leave | → any mode | `orchidctl resume` (no `--confirm` needed) | `orchidctl resume`, or automatically stays `DRAINING` until an operator changes it | **`orchidctl resume --confirm` only** (§8.7) |
| typical use | normal 24x7 operation | "stop touching things, I'm looking at something" | before a deploy, a reboot, or going on holiday | kill switch: runaway spend, security event, bad policy deploy |

`DRAINING` reaching zero active runs is a *reportable milestone*, not a mode change: the
supervisor emits `drain_complete` and notifies the phone, then idles. It does not auto-transition
to `STOPPED`, because "drained" and "kill-switched" have very different resume semantics and
conflating them would surprise the operator at exactly the wrong moment.

### 8.2 Mode transition effects

| From → To | Immediate actions in the next tick |
|---|---|
| `RUNNING → PAUSED` | `SIGUSR1` to every non-terminal run's runner pid; tickets with active runs keep state until the run lands, then move to `paused` with `resume_state`; tickets in `ready`/`dispatching` move to `paused` immediately; phase 7 short-circuits |
| `RUNNING → DRAINING` | no signals at all; phase 7 short-circuits for new tickets/attempts but continues to dispatch `ci` and `merge` runs required to finish in-flight tickets |
| `PAUSED → RUNNING` | each `paused` ticket returns to `tickets.resume_state`; `resume_state` cleared; a `resumed` event per ticket |
| `DRAINING → RUNNING` | nothing to undo; phase 7 resumes |
| any → `STOPPED` | the `STOP_ALL` procedure (§8.4) |
| `STOPPED → RUNNING` | `RESUME` requirements (§8.7) |

### 8.3 The `control_requests` intent pipeline

Nothing outside the supervisor mutates state. Every human or API action becomes a row:

```
human (phone/CLI)
   │  POST /api/v1/... with Idempotency-Key         orchidctl <verb>
   ▼                                                    │
orchid-api  ── validates token, role, schema ──┐        │ (writes the row directly as uid
   │                                           │        │  orchid via a write-only helper
   │  INSERT control_requests(state='pending')  ◄───────┘  path; see §16.3)
   ▼
[ DB: control_requests ]
   │
   ▼  supervisor phase 8, one transaction per row
apply(kind, payload) → mutate + events + result_json → state='applied' | 'rejected'
   │
   ▼
[ events (hash-chained) ] ──► SSE /api/v1/stream ──► dashboard reflects the outcome
```

| Field | Semantics |
|---|---|
| `kind` | `set_mode`, `stop_all`, `pause_ticket`, `resume_ticket`, `cancel_ticket`, `retry_ticket`, `set_priority`, `set_budget`, `create_ticket`, `answer_decision`, `approve_capability`, `deny_capability`, `request_replan`, `break_lease`, `requeue_merge`, `quarantine_worktree`, `rotate_logs` |
| `idempotency_key` | UNIQUE. A retried phone tap, a flaky tunnel, or a double `orchidctl` invocation applies once |
| `state` | `pending` → `applied` \| `rejected`. Never re-applied; phase 8 selects only `pending` |
| `result_json` | for `applied`: what changed (ids, before/after). For `rejected`: machine-readable reason (`mode_forbids`, `schema_invalid`, `role_insufficient`, `entity_missing`, `guard_failed`, `retry_exhausted`) |
| retries | a request whose application throws stays `pending` for up to 3 tick attempts, then `rejected` with `retry_exhausted`. Bounded so one poisoned row cannot wedge phase 8 |
| ordering | strictly by `id`, so operator intent is applied in submission order |
| latency | ≤ 1 tick (2 s) in `RUNNING`; the phone UI shows "queued → applied" transitions from SSE |

`stop_all` is the one kind that is **also** executed out-of-band, because the whole point of a
kill switch is that it must not depend on the thing it is stopping.

### 8.4 `STOP_ALL`: exact procedure

Invoked by `orchidctl stop-all [--reason R] [--force-scan] [--timeout 20]`, or by
`POST /api/v1/stop-all` (which writes the sentinel synchronously *and* the
`control_requests` row before returning). Steps are exactly spine §9; the numbering below is
normative and is what the drill in §12 asserts against.

```
 1. SENTINEL      write var/run/STOP  (temp file, write reason+timestamp+actor,
                  fsync(file), rename, fsync(parent dir))
                  → runners self-terminate at their next heartbeat poll (≤ 15 s)
                  → this step must succeed; if it cannot, go to step 0' (below)
 2. MODE          control.mode = 'STOPPED', control.stopped_reason = R,
                  updated_by = <actor>  (durable across reboot)
                  → if the DB is unwritable, record the failure and continue: the
                    sentinel already disarms runners and blocks dispatch
 3. SIGTERM       for every runs row in a non-terminal state with a recorded pgid,
                  verified alive: kill(-pgid, SIGTERM). Record sigterm_sent per run
                  BEFORE sending. Then wait 20 s (spine §9.3).
                  Any pgid still alive: kill(-pgid, SIGKILL). Record sigkill_sent.
 4. BOOKKEEPING   mark those runs state='killed', failure_class per policy;
                  release their leases; freeze the merge lane by writing a
                  merge_lane_frozen marker row so no future tick can dispatch merge
                  until RESUME clears it
 5. CAPABILITIES  revoke every capability_requests row with uses_remaining > 0 and
                  expires_at > now (set uses_remaining=0, decision='revoked');
                  deny every row with decision IS NULL (decision='denied',
                  reason='stop_all')
 6. PRESERVE      no cleanup: worktrees stay, panes stay (remain-on-exit), logs stay,
                  quarantine untouched, no worktree GC, no log rotation
 7. AUDIT+NOTIFY  append a stop_all event (hash-chained) with the actor, reason,
                  per-run outcomes and confirmed-dead status; notify the phone with
                  severity 'critical'
```

**Idempotency.** Every step is a set-to-value or a kill-if-alive. Running `stop-all` ten times
produces one sentinel (same content unless the reason changed, in which case the reason is
appended, not replaced), one `mode=STOPPED`, zero additional kills for already-dead pgids, and
one `stop_all` event per invocation (invocations are worth auditing individually). It is safe to
run while a previous invocation is mid-`wait`, because both converge on "everything dead".

**Exit codes.**

| Code | Meaning | Operator's next move |
|---|---|---|
| 0 | sentinel written, mode set, **all** recorded pgids confirmed dead | none; the system is stopped |
| 10 | sentinel written, mode set, ≥ 1 pgid still alive after `SIGKILL` (rung 3 / D-state) | `orchidctl stop-all` again; if it persists, inspect with `ps -o stat,wchan`; a reboot is legitimate |
| 20 | sentinel written, **DB unwritable** (mode not persisted) | degraded but disarmed: no runner will proceed, no dispatch can happen. Follow §9.6 (DB recovery) |
| 30 | **sentinel could not be written** | catastrophic. Immediately: `systemctl stop orchid-supervisor && systemctl stop orchid-api`, then `orchidctl stop-all --force-scan` (§8.6), then fix `/run` |
| 40 | invalid invocation (bad `--reason`, unknown flag) | nothing was changed |

Exit code semantics are asserted by the chaos drill, because "the kill switch reports honestly"
is the single most load-bearing property in the system.

### 8.5 The sentinel file mechanism

| Property | Value |
|---|---|
| path | `var/run/STOP` (spine §9.1) |
| writer | `orchidctl`, `orchid-api`, or the supervisor — whoever is asked to stop |
| durability | temp file → `fsync` → `rename` → `fsync` of the parent directory. Survives power loss (and `RuntimeDirectoryPreserve=yes` survives a supervisor restart) |
| content | one JSON object: `{reason, actor, requested_at, invocations:[…]}` — human-readable with `cat`, machine-readable for the API. Content is advisory; **presence is the signal** |
| readers | every runner, at every heartbeat (≤ 15 s latency) and at preflight L7; the supervisor in phase 1 and in phase 7's admission checks |
| runner behaviour on presence | stop immediately: kill the provider process group, flush the log, write `outcome.json` with `failure_class='policy_violation'`→ no; with `failure_class` per policy and `stopped_by_sentinel: true`, exit 30 (preflight) or 40 (mid-run) |
| removal | **only** `orchidctl resume --confirm`. Not by supervisor restart, not by reboot, not by the API |
| why a file and not a DB flag | the kill switch must work when the DB is corrupt, locked, full, or on a filesystem that is remounted read-only. A file `stat` needs no schema, no lock, and no process |

### 8.6 The DB-less panic path

`orchidctl stop-all --force-scan` is for the case where `var/state/orchid.db` cannot be read at
all (corruption, disk error, permissions), so there is no list of pgids to kill.

```
 0'. sentinel first, always: write var/run/STOP as in §8.5 (this alone disarms every
     runner within 15 s, which is usually enough)
 1'. enumerate by cgroup, which needs no DB:
        cgroup.procs of orchid-agent.slice/orchid-tmux.service   (runners + agents)
        cgroup.procs of orchid-ci.slice/*                        (gate sandboxes)
 2'. cross-check by process name as a backstop: orchid-runner, claude, codex
     (name matching alone is NOT used as the primary signal — a human's shell in a
      pane, or an unrelated 'claude' invocation, must not be swept)
 3'. for each distinct pgid found: kill(-pgid, SIGTERM), wait 20 s, kill(-pgid, SIGKILL)
 4'. do NOT touch the tmux server, so panes and their final screens survive for forensics
 5'. write a plaintext incident file var/run/STOP_FORCE_SCAN.log listing every pid/pgid/
     cmdline/cgroup killed, with timestamps — this is the audit record when the event
     log is unavailable
 6'. notify the phone directly (the notifier needs no DB, only its config)
 7'. exit 0 if all found pgids are dead, else 10
```

Documented last resorts for a human, in escalating order:
`systemctl stop orchid-supervisor` (stops dispatch; work continues) →
write `var/run/STOP` by hand (`printf '{"reason":"manual"}' > var/run/STOP; sync`) →
`orchidctl stop-all --force-scan` →
`systemctl stop orchid-tmux` + `pkill -g <pgid>` per pgid (destroys panes; forensics degraded) →
power off (spine's RPO of "last hourly backup" applies; §11).

### 8.7 `RESUME` requirements

`orchidctl resume --confirm` is the only way out of `STOPPED`, and it is deliberately
inconvenient. Preconditions, all checked before anything changes:

| # | Precondition | Why |
|---|---|---|
| 1 | the operator passes `--confirm` **and** echoes the `stopped_reason` (`--ack-reason "<text>"` must match) | forces the human to have actually read why the system was stopped (spine §9) |
| 2 | no non-terminal `runs` row has a live pgid | resuming with a survivor means two runs could share a worktree |
| 3 | `PRAGMA integrity_check` on the DB returns `ok` and `schema_meta.version` matches the binary | never resume onto a damaged or mismatched state store |
| 4 | `git rev-parse main` matches the last recorded `merge_queue` `base_sha` or `head_sha` | the merge lane must be provably consistent before it unfreezes (§9.4 row I) |
| 5 | disk and inode headroom above the §7.3 thresholds | resuming into a full disk re-creates the incident |
| 6 | `orchid_backup_age_seconds < 3 h`, or `--skip-backup-check` | resume with a restore point |

Then, in order: remove `var/run/STOP` (`unlink` + parent `fsync`) → clear
`control.mode='RUNNING'` (or `PAUSED`, with `--to PAUSED`, which is the recommended default
after an incident) → clear `stopped_reason` into the resume event → clear the merge-lane freeze
marker → append a `resume` event citing the acknowledged reason and the operator → notify.

**Nothing auto-resumes.** Runs that were `killed` or `crashed` are retried only by normal retry
policy on the next tick (`docs/task-state-machine.md` §Retry and backoff), each retry consuming
the appropriate counter, each emitting an event. Tickets in `needs_human` stay there. A reboot
while `STOPPED` comes back `STOPPED`, because step 2 of `STOP_ALL` is durable.

---

## 9. Server restart and crash recovery

### 9.1 The three restart shapes

| Shape | Trigger | What is lost | What survives |
|---|---|---|---|
| supervisor-only restart | deploy, `systemctl restart`, crash, watchdog, OOM | nothing; ≤ a few seconds of dispatch latency | every run (tmux-parented), every lease, every artifact |
| tmux-server restart | tmux crash, `systemctl restart orchid-tmux` | pane inventory and pane binding | every run (setsid), all logs (runner-owned fds) |
| cold reboot | kernel panic, power loss, planned reboot | **all processes**; up to one tick of un-ingested observations | SQLite (WAL, `synchronous=FULL`), all artifacts and logs written before the crash, all worktrees, all git objects |

### 9.2 Cold boot sequence

```
 1. systemd reaches local-fs.target; StateDirectory/RuntimeDirectory are created
    (var/run is tmpfs-backed: the heartbeat and report spools are correctly EMPTY —
     no stale liveness can be inherited across a reboot)
 2. var/run/STOP is on persistent storage, not tmpfs, and is restored if it existed
 3. orchid-tmux.service starts: fresh tmux server, session 'orchid', 6 anchor windows,
    server options applied. Pane inventory is empty and that is correct.
 4. orchid-api.service starts: read-only DB handle; serves /state immediately, marking
    itself 'reconciling' until the supervisor signals READY
 5. orchid-supervisor.service starts (Type=notify; READY=1 is deferred to step 13):
 6.   open DB; PRAGMA integrity_check (quick_check on boot, full check nightly, §10.2).
      Failure ⇒ §9.6, and READY is never sent
 7.   verify schema_meta.version == binary's expected version. Mismatch ⇒ log, notify,
      exit non-zero WITHOUT touching state (spine §5: refuse to run on mismatch).
      systemd's StartLimitBurst then stops the flapping.
 8.   read control.mode. If STOPPED: enter serve-status-only mode — no observation-driven
      transitions, no dispatch, no maintenance except integrity check and backup. Skip to 13.
 9.   read boot_id. Every runs row whose identity block carries a different boot_id is
      DEFINITIVELY dead: no /proc scan needed, no PID-reuse ambiguity. This single
      comparison is what makes cold-boot reconciliation fast and unambiguous.
10.   observe reality (§3.5): pgids (all dead post-reboot), panes (none), worktrees
      (present), artifacts (present), git refs (present)
11.   reconcile using the decision table in §9.4, one transaction per entity, each with
      an event citing evidence. Expired leases released. Merge lane checked against
      git HEAD. No process is started during reconciliation.
12.   load policy YAML, compute and store control.policy_hash if changed
13.   sd_notify READY=1  →  systemctl start returns  →  the API flips to 'live'
14.   first normal tick. Dispatch resumes subject to mode and admission control; the
      2-spawn-per-tick cap means the host ramps to max_concurrency over ~3 ticks
      rather than launching 4 agents into a cold page cache
```

Expected wall clock for step 6–13 with ~24 worktrees and ~2,000 runs of history: **under 5 s**;
`TimeoutStartSec=120` gives 25× headroom for a pathological `git` or a cold NVMe.

### 9.3 Supervisor-only restart

Identical to steps 5–14 above with three differences, all of which make it *easier*, not harder:

- `boot_id` matches, so step 9 does not blanket-kill: pgid liveness is checked per run with
  `starttime_ticks` verification, and live runs are **adopted** (`live+known ⇒ adopt`, spine §6).
- The heartbeat spool in `var/run` is intact, so adopted runs' `heartbeat_at` is accurate
  immediately and no run is spuriously marked stalled. (This is why the spool lives in
  `RuntimeDirectoryPreserve=yes` space rather than being rebuilt.)
- Artifacts written while the supervisor was down are ingested in the first phase 4 as
  "completed while we were down" (matrix row 6). A 10-minute supervisor outage during which
  three runs completed results in three normal terminal transitions and zero retries.

Adoption is not a special code path. Phase 3 observes, phase 5 transitions; there is no
"adopt()" function, only the absence of a reason to kill. That is the whole point of A3.

### 9.4 Reconciliation decision table

Evaluated per entity, in this row order (earlier rows win). Every action writes exactly one
event citing its evidence.

| Row | Observed condition | Decision | Actions |
|---|---|---|---|
| A | **live + known**: pgid alive, identity verified, `runs` row non-terminal | **adopt** | keep state; leases are untouched (they are derived, not renewed — §6.3); re-arm soft/hard deadline timers from the stored timestamps (deadlines are absolute, so downtime does not extend them); rebind pane if a matching pane exists |
| B | **live + unknown**: a process in `orchid-agent.slice` whose pgid maps to no non-terminal run | **orphan quarantine** | record cmdline/cgroup/pgid in an `orphan_quarantine` event, `SIGTERM` the pgid, 20 s, `SIGKILL`; if it was writing a worktree, mark that worktree `quarantined`; severity `warn`, or `error` if it recurs (spine §6) |
| C | **dead + non-terminal, artifact present** | **ingest, then classify** | validate + hash the artifact, insert `artifacts`/`reviews`/`ci_results`, set the terminal state from `outcome.json` + adapter, debit budgets, release leases. This is "completed while we were down" |
| D | **dead + non-terminal, no artifact** | **crashed** | `runs.state='crashed'`, `failure_class` from the log tail via the adapter, else `harness_crash`; release leases; provider-retry counter, not an attempt; worktree → `idle` (it may hold useful commits, which phase 5 can use for `revising`) |
| E | **artifact present but unreported** for an already-terminal run | **ingest as late evidence** | insert the artifact, do **not** change the run's terminal state; emit `late_artifact`; if it contradicts the recorded outcome (e.g. a `ci_result` says pass, the run says `crashed`), emit severity `error` and escalate rather than silently rewriting history |
| F | **expired lease** | **release, with guards** | apply §6.7's four rules; emit `lease_broken` with the old fence token; the resource becomes available with a strictly larger token |
| G | **worktree without a ticket** (directory in `var/worktrees/` with no `worktrees` row, or a row whose `ticket_id` is missing) | **quarantine, never delete** | move to `var/quarantine/<ts>-orphan_worktree-<run_id>/` if it has uncommitted changes or unpushed commits, else `git worktree remove`; row → `quarantined` or `removed`; emit `orphan_worktree`. Deleting agent work automatically is never acceptable |
| H | **ticket without a worktree** (ticket in `implementing`/`revising`, `worktree_path` set, directory absent) | **re-materialize or fail the attempt** | if the branch exists in the bare repo with commits, mark the attempt `harness_crash` and let retry re-materialize from `base_sha` (the commits are safe in the repo); if the branch has no commits, reset the ticket to `dispatching` for a fresh attempt. Never silently continue with a missing workspace |
| I | **merge lane vs git HEAD mismatch**: `git rev-parse main` equals neither the in-flight `merge_queue` row's `base_sha` nor its `head_sha` | **freeze and escalate** | write the merge-lane freeze marker; no merge dispatch; `decisions` row with the three shas and the diff between them; severity `critical` to the phone. **No automatic repair** — a wrong guess here corrupts the product's history |
| J | merge lane HEAD == `head_sha` (the merge landed but was not recorded) | **complete the record** | mark the `merge_queue` row merged, run G4 on `main`, advance the ticket to `done` (or auto-revert per spine §7 if G4 is red); emit `merge_recovered` |
| K | merge lane HEAD == `base_sha` (the merge never landed) | **requeue** | reset the `merge_queue` row to its queued state, release `merge-lane`, delete the stale `integration/<queue_id>` branch; emit `merge_requeued` |
| L | **pane without a run** (pane with an `@orchid_run_id` that matches no non-terminal run) | **retire** | if the run is terminal and past `pane_retention`, `kill-window`; else leave it. Panes are never load-bearing |
| M | **run in `starting` with no heartbeat at all past `startup_grace` (60 s)** | **fail the spawn** | `kill-window`, `runs.state='crashed'`, `failure_class='harness_crash'`, release leases, provider-retry. Distinguishes "tmux said yes but nothing ran" from a slow start |
| N | **`control_requests` in `pending` older than 15 min** | **escalate, keep pending** | emit `control_request_stuck` severity `error` and notify. A stuck intent means phase 8 is failing; the operator must know |
| O | **decision expired** (`decisions.expires_at < now`) | **apply the default** | apply `default_on_expiry` if set (recording it as an automatic decision with the operator absent), else keep the ticket in `needs_human` and re-notify with escalating severity (§10.2 reminder job) |
| P | **capability token expired or exhausted** | **revoke** | set `uses_remaining=0`; any run depending on it fails preflight next time; emit `capability_expired` |

Summary of dispositions: **adopted** — A; **ingested** — C, E, J; **killed** — B, M, and the
tail of D; **retried** — D, H, K, M (per policy, each consuming the correct counter);
**quarantined** — B (worktree), G, and any artifact failing hash/schema validation;
**escalated without automation** — I, N, O (no default).

### 9.5 tmux-server-died recovery path

Covered mechanically in §5.6. As a recovery *procedure*:

```
1. detect: phase 3 socket connect() fails, or list-panes times out (5 s)
2. classify: emit tmux_host_lost once (deduped by a marker in control), NOT per tick
3. protect: phase 7 refuses dispatch (admission_block: tmux_unreachable). In-flight runs
   are untouched — no signals, no state changes
4. repair: systemd restarts orchid-tmux.service; ExecStartPost recreates anchors
5. rebind: adopted runs get pane absent + alive ⇒ tmux_target cleared, runs continue
   headless; log tail is served from files (which is the canonical source anyway, §5.5)
6. resume: dispatch resumes; new runs get fresh windows in the fresh server
7. assert: zero runs changed state as a result of steps 1–6. This is the drill assertion
   in §12 (D2)
```

### 9.6 DB-corrupt recovery path

```
1. detect: PRAGMA quick_check at boot, PRAGMA integrity_check nightly (§10.2), or
   SQLITE_CORRUPT / SQLITE_NOTADB / SQLITE_IOERR at runtime
2. disarm FIRST: write var/run/STOP, set control.db_degraded=1 if writable at all.
   A supervisor that cannot trust its state store must not dispatch, must not merge,
   and must not kill based on possibly-garbage pgids
3. preserve: copy var/state/orchid.db, -wal and -shm byte-for-byte into
   var/quarantine/<ts>-db_corrupt-none/ BEFORE any repair attempt. Never repair in place
4. restore: take the newest var/backups/db/orchid-<ts>.db that passes integrity_check;
   replay nothing (there is no log to replay — A9: restart re-observes)
5. reconcile: run §9.2 steps 9–12 against the restored DB. Reality (worktrees, artifacts,
   git refs, boot_id) fills the gap between the backup and the crash: runs that completed
   in that window are ingested by row C/E; runs that were in flight are dead post-reboot
   and become row D. The worst case is re-doing at most one hour of agent work (RPO)
6. cross-check the hash chain: verify events.hash continuity in the restored DB and
   record the last valid event id. A chain break is an integrity incident, escalated per
   docs/security-model.md §Audit and hash chain
7. reconcile git: for every ticket whose branch exists with commits not represented in the
   restored DB, create a recovery event and set the ticket to needs_human with the branch
   named. Agent work is never discarded because the DB forgot about it
8. resume: operator runs orchidctl resume --confirm --to PAUSED, reviews the board, then
   goes to RUNNING
```

The `budgets` table is the one place where a restore can *under*count spend (up to an hour of
usage lost). Mitigation: `orchidctl budget reconcile` re-derives `spent_usd`/`spent_tokens` from
`runs.cost_usd` and `runs.usage_*` for the current window, and every `orchidctl resume` after a
restore prints the delta and requires acknowledgement.

### 9.7 The "restart is boring" property test

An automated test (run in CI for the control-plane repo, and as drill D1 on the host) that
encodes the axiom rather than describing it:

```
GIVEN a synthetic workload: N tickets, fake providers that sleep, commit, and write
      schema-valid artifacts with configurable failure classes
LOOP  for each phase boundary p in 1..9, and for 200 random instants:
        run the supervisor until it reaches p (or the random instant)
        SIGKILL the supervisor (no graceful path)
        restart it, let it settle for 5 ticks
        ASSERT:
          A1  no duplicate run:  count(runs) grouped by (ticket_id,kind,attempt_no) <= 1
                                 and every idempotency_key is unique
          A2  no over-dispatch:  at no observed instant do active runs exceed
                                 max_concurrency, per-domain slots, per-provider slots,
                                 or 1 merge lane
          A3  no lost artifact:  every file under var/artifacts/<ticket>/<run_id>/ that is
                                 schema-valid appears in the artifacts table with a
                                 matching sha256
          A4  no lost commit:    every branch with commits is either referenced by a
                                 live ticket or named in a quarantine/needs_human event
          A5  no orphan lease:   every leases row has a non-terminal holder or is expired
                                 and eligible for release
          A6  no phantom liveness: no runs row is 'running' with a dead pgid after
                                 settling
          A7  monotone chain:    events.hash chain verifies end to end, ids strictly
                                 increasing, no gaps
          A8  determinism:       the final board (tickets x state) is identical to the
                                 board produced by an uninterrupted run of the same
                                 workload, modulo extra events and extra crashed runs
                                 whose failure_class is harness_crash
```

A8 is the strong statement and the reason the dispatch ordering in §7.4 is a total order: the
system must converge on the same board whether or not it was killed 200 times on the way there.

---

## 10. Time, scheduling and periodic maintenance

### 10.1 Time discipline

| Rule | Detail |
|---|---|
| clock | UTC everywhere; `TZ=UTC` in every unit. Local time exists only in notification rendering |
| storage | ISO-8601 with explicit `Z`, second precision, in `TEXT` columns; comparisons are lexicographic and therefore index-friendly |
| deadlines | **absolute** (`soft_deadline_at`, `hard_deadline_at`), computed at dispatch from `now + policy`. Downtime does not extend a deadline: a run adopted after a 20-minute supervisor outage is 20 minutes closer to its hard deadline, which is correct — the wall clock and the budget were consumed |
| elapsed measurement | `CLOCK_MONOTONIC` for tick durations, backoff timers and the signal ladder, so an NTP step cannot make a 30 s kill window into a 30-minute one |
| NTP steps | a wall-clock jump > 60 s emits `clock_step`; jobs due in the skipped interval run once (not once per skipped period) |
| DST | not applicable (UTC) |
| the "now" of a tick | captured once at the start of the tick and used for the whole tick, so all decisions in one pass share a consistent instant |

### 10.2 Periodic jobs

All of these are **supervisor-driven**, executed in the maintenance slot after phase 9's
watchdog ping, with a per-tick budget of 400 ms; a job that needs longer is dispatched as a
`maintenance` run (a real `runs` row, in a tmux window, with deadlines) instead of blocking the
loop. Each job has a `next_due_at` persisted in `control` (key `job:<name>:next_due_at`), so
cadence survives restarts and does not fire a storm of catch-ups.

| Job | Cadence | Runs in | What it does | Skipped when |
|---|---|---|---|---|
| parent replan floor | **30 min** (spine §3) plus event triggers (ticket terminal, escalation answered, queue empty, human roadmap edit) | dispatched `parent_plan` run | ensure the roadmap is re-derived even with no triggering events | `PAUSED`, `DRAINING`, `STOPPED`; or a `parent_plan` run is already active |
| budget window rollover | every tick, acts on boundary | tick slot | roll `budgets.window_start` for `day`/`week` windows at 00:00 UTC / Monday 00:00 UTC, zero `spent_*`, clear `hard_stop` flags set purely by window exhaustion, emit `budget_window_rolled` | never (runs even in `STOPPED`, so a stopped system does not resume with a stale window) |
| backup | hourly | **`orchid-backup.timer`** (the one exception, §2.6) | §11 | never |
| log rotation | every 15 min, plus on every run reaching a terminal state | tick slot | compress `provider.log` > 64 MiB or belonging to a terminal run, `gzip -6`, update `artifacts` path for `kind='log'`; enforce retention (§11.4) | `STOPPED` (forensics preservation, spine §9.6) |
| worktree GC | hourly | tick slot; `git worktree remove` via a `maintenance` run if > 20 worktrees | remove worktrees whose ticket is terminal and past retention; `git worktree prune`; never touch `quarantined` or worktrees with uncommitted changes | `PAUSED`, `STOPPED` |
| quarantine GC | daily 03:30 UTC | tick slot | delete `var/quarantine/**` entries older than 30 days **only** if a `quarantine_reviewed` event exists for them; otherwise re-notify with escalating severity. Unreviewed quarantine is never auto-deleted | `STOPPED` |
| flaky-test sweep | daily 04:00 UTC | dispatched `maintenance` run | re-run tests in `ci_results.flaky_json` in isolation; a test that passes 20/20 is un-quarantined with an event; a test still flaking after 14 days gets a ticket escalated to the operator | `PAUSED`, `DRAINING`, `STOPPED` |
| decision reminder | every 30 min | tick slot | for `decisions` with `answered_at IS NULL`: re-notify with severity escalating `info → warn → error` at 2 h / 8 h / 24 h; at `expires_at` apply `default_on_expiry` or hold (§9.4 row O). Feeds `orchid_time_to_human_response_seconds` | never (a stopped system may still be waiting on a human) |
| event hash-chain integrity check | every 6 h (incremental, last 50k events) + nightly 02:00 UTC (full) | tick slot (incremental) / `maintenance` run (full) | recompute `hash = sha256(prev_hash ‖ canonical_json(row_core))` and verify continuity; any break ⇒ severity `critical`, `db_degraded=1`, notify, and the daily off-box export is held for manual review | never |
| SQLite maintenance | nightly 02:10 UTC | tick slot | `PRAGMA wal_checkpoint(TRUNCATE)`, `PRAGMA optimize`, `PRAGMA quick_check`; full `integrity_check` weekly (Sunday 02:20 UTC) | never |
| provider cooldown expiry | every tick | tick slot | move `provider_state` rows past `cooldown_until` from parked to eligible; `open → half_open` after 15 min and dispatch a single probe run (spine §4.3) | `PAUSED`, `STOPPED` |
| heartbeat spool GC | every 5 min | tick slot | delete spool files for terminal runs; a spool file with no `runs` row at all is an anomaly ⇒ `orphan_spool` event | never |
| metrics snapshot | every tick (phase 9) | tick slot | atomic rewrite of `var/run/metrics.prom` for `GET /api/v1/metrics` | never |
| disk headroom probe | every tick (cached 2 s) | tick slot | §7.3 thresholds; drives the escalation ladder in §11.5 | never |
| daily audit export | daily 01:00 UTC | tick slot + off-box copy | append the day's `events` to `var/backups/audit/<date>.jsonl.gz`, hash-chain-verified, then push off-box (`docs/security-model.md` §Audit and hash chain) | never |

### 10.3 Event-triggered vs periodic

Periodic cadence is a **floor**, never the primary mechanism. The parent replan is the canonical
example: it fires on ticket terminality, on an answered escalation, on an empty queue, and on a
human roadmap edit; the 30-minute timer exists only so that a system with no events still makes
progress. This keeps latency low without making the timer load-bearing — and it means a stuck
event path degrades to "slow", not "stopped".

### 10.4 Why the supervisor schedules instead of cron

| Reason | Detail |
|---|---|
| one writer | a cron job that mutates state is a second writer, breaking A2 and the `events` chain's total order |
| mode awareness | cron does not know about `PAUSED`/`DRAINING`/`STOPPED`. Worktree GC during a forensic investigation, or a replan during a drain, are real hazards |
| lease awareness | maintenance that touches worktrees or `main` must take leases; cron cannot |
| observability | supervisor jobs emit `events`, appear in `orchidctl status`, and are covered by metrics. Cron jobs fail into mail nobody reads |
| back-pressure | jobs yield to the tick budget and skip themselves under overrun (§3.4). Cron would pile up |
| **the exception** | backups must survive a dead, wedged, or schema-refusing supervisor. `orchid-backup.timer` is therefore a systemd timer, uses only a read-only DB handle plus its own output directory, and takes no leases (§2.6, §11) |

---

## 11. Backups, disk and data lifecycle

### 11.1 What is backed up

| Object | Method | Cadence | Consistency guarantee |
|---|---|---|---|
| state DB | `VACUUM INTO 'var/backups/db/orchid-<ts>.db'` from a read-only connection | hourly | a transactionally consistent, defragmented snapshot with no writer lock held longer than a read transaction. Verified immediately by `PRAGMA integrity_check` on the copy; a failed verify is a `critical` event and the previous snapshot is retained |
| WAL | copy `orchid.db-wal` alongside the snapshot as `orchid-<ts>.db-wal.raw` | hourly, same job | spine §11 asks for "VACUUM INTO + WAL". The snapshot alone is the restore target; the raw WAL is kept as a forensic artifact for the window between snapshots, not as a replay log (SQLite WAL is not replayable against a `VACUUM INTO` output — this is explicitly a forensic copy, not a PITR mechanism) |
| artifacts | hard-link farm + `tar --zstd` of the day's `var/artifacts/**` | daily 01:30 UTC | artifacts are immutable once written (temp+rename), so a running-system copy is safe. `sha256` from the `artifacts` table is verified during the tar |
| logs | included in the artifacts tar, compressed | daily | best-effort; a truncated tail is acceptable |
| policy + control-plane repo | the control-plane repo is itself a git repo; the backup pushes to an off-box bare remote and records `policy_hash` | on change (detected in phase 1) + daily | git integrity |
| product repo mirror | `git -C var/repos/<p>.git bundle create var/backups/repos/<p>-<ts>.bundle --all` + `git push --mirror` to the off-box remote | daily 01:45 UTC, and immediately after every successful merge to `main` | a bundle is self-verifying (`git bundle verify`). The post-merge push means the product's history is never more than one merge from being off-box |
| `var/quarantine` | included in the daily tar (uncompressed manifest + compressed payload) | daily | quarantined material is evidence |
| secrets | **never.** The secret store is backed up by its own tooling, off-box, outside Orchid | — | see `docs/security-model.md` §Secrets |

Off-box copy: after each backup job, `rsync` over the Tailscale tunnel to one remote target,
then a `sha256sum` manifest comparison. A failed off-box copy for > 6 h is an `error`-severity
escalation — an on-box-only backup does not survive the failure mode we actually fear (disk or
host loss).

### 11.2 Retention

| Class | Retention |
|---|---|
| hourly DB snapshots | 24 |
| daily DB snapshots (the 01:00 UTC one is promoted) | 14 |
| weekly (Sunday) | 8 |
| monthly (1st) | 6 |
| artifact tars | 30 days on-box, 180 days off-box |
| audit `events` export (`.jsonl.gz`) | **never deleted** on-box for 400 days; off-box indefinitely |
| product repo bundles | 14 daily + 8 weekly (the mirror push is the real backup; bundles are the belt) |
| run logs | 14 days for `succeeded` runs; 90 days for `failed`/`crashed`/`timed_out`/`killed`; forever for any run cited by a `needs_human` decision or a security event |
| worktrees | `succeeded` + merged: removed 24 h after merge; `failed`: 7 days; `quarantined`: until a human records `quarantine_reviewed` |
| `events` table | never truncated. At ~40k events/day, ~1 KiB each, this is ~15 GiB/year — acceptable, and the chain must be continuous to be verifiable |

### 11.3 Restore drill

Monthly, on the 1st, as drill D10 (§12), executed against a scratch directory on the same host
(a second host is out of scope, spine §13.1):

```
1. orchidctl drain, wait for drain_complete, then orchidctl pause
2. pick the newest hourly snapshot; verify: sqlite3 <snap> 'PRAGMA integrity_check'
3. restore into var/restore-drill/state/orchid.db; run the schema-version check
4. run 'orchidctl doctor --root var/restore-drill' which performs §9.2 steps 9-12 in
   DRY-RUN mode against the real worktrees/artifacts/git and prints the reconciliation
   plan it WOULD apply
5. assert: the plan contains no row-I (merge lane mismatch), no row-G (orphan worktree)
   that is not already known, and a count of row-C ingests consistent with the runs that
   completed since the snapshot
6. verify the event hash chain end-to-end in the restored DB
7. restore the newest artifact tar into var/restore-drill/artifacts and verify 20 random
   sha256s against the restored artifacts table
8. git bundle verify the newest product bundle; clone it to a scratch dir; assert
   'main' matches the recorded head_sha of the last merge_queue row
9. record the elapsed time as the measured RTO; target < 15 min end to end
10. orchidctl resume; delete var/restore-drill
```

Steps 4–5 are the point of the drill: a restore that produces a *readable* DB but an
*incoherent* reconciliation plan is a failed restore, and only a dry run reveals that.

### 11.4 Disk lifecycle: what grows and what bounds it

| Consumer | Growth driver | Bound |
|---|---|---|
| worktrees | one per active attempt, plus dependency caches (`node_modules`, `.venv`, build output) | ≤ 24 worktrees (§7.3); GC at ticket terminality; shared package caches mounted read-only into the sandbox rather than duplicated per worktree |
| logs | agent verbosity; a chatty provider can emit 100+ MiB per run | 64 MiB per `provider.log` before rotation; a hard cap of 512 MiB per run, after which the runner writes `log_truncated` and keeps only head+tail |
| artifacts | one small JSON set per run, plus diffs | individual artifacts > 64 MiB are rejected (recorded as `log`, not `artifact`); retention per §11.2 |
| `events` | ~40k rows/day | never deleted; the growth is budgeted and monitored (`orchid_db_bytes`) |
| backups | §11.2 retention | retention enforced by the backup job itself, before it writes the new snapshot, so a full disk cannot be caused by the thing meant to protect against loss |
| quarantine | incidents | `> 20 GiB` blocks dispatch (§7.3), forcing the operator to review |
| git objects | agent commits, many abandoned | `git gc --auto` in the bare mirror weekly via a `maintenance` run; abandoned `task/*` branches deleted 30 days after their ticket is terminal (never before — they are the only copy of some agent work) |

### 11.5 Disk-full behaviour

A full disk is the failure mode most likely to corrupt state, so it gets a graded ladder rather
than a single threshold:

| Free space on `var/` | System response |
|---|---|
| < 25% or < 40 GiB | `info` event; log rotation and worktree GC run at 4× cadence |
| < 15% or < 20 GiB | **admission block** (§7.3): no new dispatch. In-flight runs continue. `warn` to the phone |
| < 10% or < 12 GiB | `control.mode = DRAINING` automatically (an event, `auto_drain: disk`); `error` to the phone. This is the only automatic mode change the system makes, and it only ever moves toward safety |
| < 5% or < 6 GiB | **`STOP_ALL`** with `reason='disk_critical'`; `critical` to the phone |
| SQLite write fails with `SQLITE_FULL` | delete the ballast file (below) to buy space, complete the in-flight transaction, `wal_checkpoint(TRUNCATE)`, then `STOP_ALL` with `reason='sqlite_full'`. Never retry writes into a full disk |

**The ballast file.** `var/state/ballast` is a 256 MiB preallocated file created at install and
after every use. Its only purpose: when the disk is genuinely full, SQLite needs *some* space to
checkpoint the WAL and commit the transaction that records why we are stopping. Deleting the
ballast is a single `unlink` that cannot itself fail for lack of space. This is a boring,
decades-old trick and it is the difference between "stopped cleanly with an audit trail" and
"corrupt DB, no explanation". The ballast is recreated by the next backup job once free space
is above the 15% threshold, and an absent ballast is itself an alarm
(`orchid_ballast_present == 0`).

Inode exhaustion follows the same ladder on `f_favail` percentages (25/10/8/5) because
`node_modules` will exhaust inodes long before bytes on a default ext4.

---

## 12. Chaos drills and operational runbook

### 12.1 Drill table

Each drill is scripted (`orchidctl drill <id> [--dry-run]`), runnable against a live host with a
synthetic ticket, and gated in `docs/implementation-plan.md` at the milestone shown. The
**assertion** column is the machine-checkable statement; a drill without a failing-if-broken
assertion is theatre.

| ID | Drill | Injection | Expected behaviour | Assertion that proves recovery | Gated at |
|---|---|---|---|---|---|
| D1 | supervisor `kill -9` mid-dispatch | `SIGKILL` between phase 7's dispatch transaction and the `tmux new-window` call, and again between `new-window` and the `tmux_target` write | restart adopts or re-spawns; never two runs for one attempt | §9.7 A1+A2 hold; exactly one `runs` row per `(ticket_id,kind,attempt_no)`; either the pane maps to that row or the row is `rejected` with leases released | M1 |
| D2 | kill the tmux server | `tmux kill-server` (or `kill -9` the server pid) with 3 runs active | runs keep running headless; no state changes; anchors recreated; dispatch pauses then resumes | zero `runs.state` changes attributable to the event; all 3 runs later reach a terminal state with valid artifacts; exactly one `tmux_host_lost` event; `orchid-tmux.service` active again within 10 s | M1 |
| D3 | kill a runner | `kill -9` the runner pid (leaving the provider orphaned), then separately `kill -9 -<pgid>` | orphan tree is detected and collected; run is `crashed`; provider-retry, not an attempt | pgid confirmed dead within 92 s; `runs.state='crashed'`, `failure_class='harness_crash'`; `attempt_count` unchanged; `provider_retry_count` +1; leases released | M1 |
| D4 | kill a runner *after* it wrote its artifact | `kill -9 -<pgid>` between L14 and L15 | artifact is ingested; the work is not redone | `artifacts` row exists with a matching `sha256`; the ticket advances to `validating`/`reviewing`; `attempt_count` unchanged; no new run for the same attempt | M2 |
| D5 | pull power | hard host reset (or `echo b > /proc/sysrq-trigger`) with 4 runs active | cold boot per §9.2; all 4 runs are definitively dead via `boot_id`; artifacts present are ingested | DB passes `integrity_check`; every pre-reboot non-terminal run is terminal within 3 ticks of boot; `boot_id`-based dispations produce zero `/proc` ambiguity events; hash chain verifies | M2 |
| D6 | fill the disk | `fallocate` a balloon file to cross each threshold in turn | graded ladder: block → auto-`DRAINING` → `STOP_ALL`; ballast consumed only at `SQLITE_FULL` | each threshold produces its event within one tick; `STOP_ALL` at < 5% exits 0; the DB is readable and `integrity_check`-clean afterwards; `stopped_reason='disk_critical'` | M3 |
| D7 | revoke provider auth | invalidate the session/API key mid-run | adapter classifies `auth_error`; **no** auto-retry; circuit opens after 5; escalation | `runs.failure_class='auth_error'`; zero automatic retries; `provider_state.circuit_state='open'`; a `decisions` row exists; a phone notification was sent | M3 |
| D8 | corrupt an artifact | flip bytes in `impl_report.json` after L14, before ingest; separately, make it schema-invalid | hash/schema validation rejects it; artifact quarantined; run reclassified | `artifact_rejected` event; the file is in `var/quarantine/<ts>-artifact_rejected-<run_id>/`; `runs.failure_class='harness_crash'`; **no** `artifacts` row with the bad hash; the ticket did not advance on invalid evidence | M2 |
| D9 | stall a run | `SIGSTOP` the provider process (live pgid, no heartbeats) | detection matrix row 4: stall flag at 90 s, `SIGUSR1` nudge at 10 min, hard ladder at 15 min | `orchid_stalled_runs` ≥ 1 within 92 s; `checkpoint_requested` at ~10 min; `SIGTERM` then `SIGKILL` 30 s later; final state `timed_out`; leases released; the pane is retained for post-mortem | M2 |
| D10 | break the merge lane | `SIGKILL` the merge runner mid-fast-forward; separately, hand-commit to `main` behind Orchid's back | row I/J/K logic: recorded-and-landed ⇒ complete the record; never-landed ⇒ requeue; third value ⇒ freeze + escalate, **no automatic repair** | for the hand-commit case: merge lane frozen, a `decisions` row naming all three shas, zero merge dispatches until resolved, `critical` notification. For the mid-FF case: `main` equals exactly one of `base_sha`/`head_sha` and the matching row (J or K) fired | M4 |
| D11 | restore drill | §11.3 | a restored DB reconciles coherently against real disk/git | §11.3 steps 5–8 all pass; measured RTO < 15 min; recorded as an event | M3 |
| D12 | `STOP_ALL` under load | `orchidctl stop-all --reason drill` with 4 runs, one mid-merge | all 7 steps of §8.4; exit 0; nothing cleaned up | every pre-existing pgid dead; all affected runs `killed`; all their leases released; merge lane frozen; all unused capability tokens revoked and pending requests denied; **worktrees and panes still present**; one `stop_all` event; `var/run/STOP` exists | M1 |
| D13 | `STOP_ALL` with the DB unreadable | `chmod 000` the DB (or point at a truncated file), then `orchidctl stop-all --force-scan` | sentinel first; cgroup-based sweep; tmux server untouched; exit 0/10 | `var/run/STOP` exists; `var/run/STOP_FORCE_SCAN.log` lists every killed pid/pgid/cmdline; the tmux server is still running; exit code is 0 (all dead) or 10 (with a named survivor) | M3 |
| D14 | double dispatch attempt | submit two identical `control_requests` with the same `Idempotency-Key`; and force phase 7 to re-decide an already-dispatched attempt | uniqueness constraints make it a no-op | exactly one `control_requests` row applied, the second `rejected` with `duplicate`; exactly one `runs` row for the attempt; no lease acquired twice | M1 |
| D15 | watchdog wedge | inject a 90 s sleep inside phase 5 | systemd `SIGABRT`s the supervisor at 60 s; restart reconciles | supervisor restarted by the watchdog (visible in `journalctl`); no run killed by the event; board unchanged except events; `orchid_tick_overruns_total` incremented | M1 |
| D16 | OOM an agent | run a memory bomb inside a run's sandbox | the agent is OOM-killed; the tmux server and control plane survive | `orchid-tmux.service` still active (`OOMPolicy=continue`); supervisor and API untouched; the run is `crashed`/`failed` with the adapter's classification; `MemoryMax` on the scope contained the blast | M3 |
| D17 | clock step | step the wall clock forward 2 h, then back 1 h | monotonic timers unaffected; due jobs run once | signal-ladder gaps measured by `CLOCK_MONOTONIC` are unchanged; `clock_step` event; each periodic job fires exactly once for the skipped window; no deadline is evaluated as met purely due to the step-back | M3 |
| D18 | API down | `systemctl stop orchid-api` with runs active | heartbeats fall back to direct spool writes; supervision continues | all active runs keep advancing `heartbeat_at`; zero runs marked stalled; a `heartbeat_fallback` event per run; mutations are queued by `orchidctl` (which writes `control_requests` directly) | M2 |

### 12.2 Human runbook

**See what is happening (in ascending detail).**

| Question | Command / place |
|---|---|
| Is anything wrong right now? | phone dashboard "What needs me": pending decisions, capability approvals, red gates, spend vs budget, active runs |
| One-screen system state | `orchidctl status` — mode, autonomy level, active runs with elapsed/deadline, tickets by state, spend today vs budget, provider circuits, disk, backup age, tick health |
| What is each run doing? | `orchidctl runs` (kind, ticket, provider/model, phase from the last heartbeat, elapsed, soft/hard deadline, cost so far) |
| Watch one run live | `orchidctl attach <run_id>` (read-only tmux), or `orchidctl logs <run_id> -f`, or the SSE stream in the dashboard |
| Watch everything | `ssh` + `tmux -S /opt/orchid/var/run/tmux/orchid.sock attach -r -t orchid`, then `C-b w` |
| Why is nothing being dispatched? | `orchidctl why-blocked` — prints the failing admission layer(s) per candidate: mode, concurrency, leases held (by whom), circuit state, budget hard stops, and each §7.3 probe with its value vs threshold |
| Who holds what? | `orchidctl leases` — resource, holder run, ticket, fence token, expiry, holder liveness |
| Recent history | `orchidctl events --tail 100 [--ticket T-…] [--severity warn]` |
| Metrics | `GET /api/v1/metrics` (Prometheus text) or `orchidctl metrics` |

**Stop everything.** `orchidctl stop-all --reason "<why>"`. Two-tap STOP in the phone UI does
the same. Check the exit code against §8.4. If it is 30, follow the escalation list in §8.6.

**Resume.** `orchidctl resume --confirm --ack-reason "<the recorded reason>" --to PAUSED`,
review the board (`orchidctl status`, `orchidctl events --since <stop time>`), then
`orchidctl resume --to RUNNING`. Preconditions and their failures are printed explicitly;
`--skip-backup-check` is the only override and it is logged.

**Post-mortem from the event log.**

```
1. orchidctl forensics <ticket_id>|<run_id> --out var/forensics/<ts>/
     bundles: the ticket row's full history, every runs row, every event in causal order
     with its evidence, every artifact (with hash verification), the context pack that
     was actually sent (prompt_sha256), the redacted provider log, the diff produced,
     the review findings, every ci_result, the policy hash and the exact policy files at
     that hash, budget debits, and the lease timeline
2. orchidctl events --ticket <id> --format timeline
     one line per event: ts, actor, kind, severity, evidence (artifact sha / commit sha /
     exit code / decision id). Because every transition cites evidence (A8), the causal
     chain reads without guessing.
3. orchidctl verify-chain --from <event_id>
     proves the log was not altered after the fact
4. orchidctl replay <run_id> --dry-run
     rebuilds the context pack from the recorded base_sha and policy hash and shows the
     byte diff against the recorded pack. Identical bytes ⇒ the failure was the model or
     the environment, not our inputs. This is the single most useful debugging step and
     it is why context packs are deterministic (A1).
5. write an ADR or postmortem into the knowledge table so the context builder can cite it
   in future runs (docs/architecture.md §Context and model lifecycle)
```

**Common interventions.**

| Situation | Action |
|---|---|
| one ticket is thrashing | `orchidctl ticket pause <id>`, inspect, then `retry` with `--budget-extra` or `cancel` |
| a provider is rate-limited | nothing: runs park until `provider_state.cooldown_until`. Verify with `orchidctl providers` |
| a gate is flaky | `orchidctl gates health`, then let the flaky sweep quarantine it, or force it: `orchidctl test quarantine <nodeid> --reason …` |
| a worktree is wedged | `orchidctl worktree quarantine <path>` (moves it aside, never deletes), then retry the ticket |
| a lease is stuck on a dead holder | it expires on its own; to force it, `orchidctl lease break <resource> --confirm`, which applies §6.7's four rules and refuses if any fails |
| deploying a control-plane change | `orchidctl drain` → wait for `drain_complete` → deploy → `systemctl restart orchid-supervisor orchid-api` → `orchidctl resume`. Runs in flight would survive even without the drain, but a schema migration must not race a live run |

---

## 13. Assumptions

Stated identically across the Orchid document set (spine §13):

1. Single Ubuntu host; vertical scaling only; no HA requirement; RPO = last SQLite backup
   (hourly), RTO = minutes.
2. Claude Code and Codex CLI are invoked as **non-interactive CLIs** with headless/print modes
   producing parsable output plus a file artifact the run writes on disk; adapters own the
   version-specific flags and are the only place that changes when a CLI changes.
3. Provider auth via subscription/session or API key, stored outside the repo and injected per
   tier by the secret broker.
4. The product repo has a real, fast, meaningful test suite; investing in tests is a first-class
   Orchid workstream because gates are the only completion signal.
5. One human operator, phone-only most of the time; target ≤ a few decisions per day.
6. Wall-clock latency is not critical; correctness, auditability, and cost control are.
7. tmux is for humans and durability, never for state; killing the tmux server is a survivable
   event.

Additional assumptions specific to the runtime model:

8. systemd ≥ 249 (Ubuntu 22.04+) for `OOMPolicy`, `RuntimeDirectoryPreserve`, and cgroup v2
   unified hierarchy with `Delegate=`.
9. `var/` is one local filesystem (ext4 or xfs) on NVMe, with `fsync` that actually flushes.
   Network filesystems are unsupported: `flock`, `fsync` and `rename` durability semantics under
   NFS would invalidate the crash-safety argument.
10. `var/run/` is tmpfs (so heartbeat and report spools are empty after a reboot, which is the
    correct semantics) while `var/run/STOP` is on persistent storage and bind-mounted or
    symlinked into place. If this is not arranged, the kill switch does not survive a reboot.
11. cgroup v2 is available and the `orchid-agent` user has `Delegate=yes` plus lingering, so
    `systemd-run --user --scope` works without root or polkit.
12. The reference host is ≥ 8 vCPU / 32 GiB / 500 GiB NVMe. Every default in this document
    (`max_concurrency=4`, `MemoryMax=24G`, 24 worktrees, thresholds in §7.3) is calibrated to
    that shape and must be re-derived for a materially smaller host.
13. `boot_id` and `/proc/<pid>/stat` field 22 are available and stable — this is what makes
    PID-reuse-safe liveness possible without a PID namespace or a pidfd registry.
14. The operator's phone can reach the host over Tailscale or SSH, and can receive ntfy pushes.

## 14. Non-goals

| Non-goal | Why |
|---|---|
| Multi-node, clustering, leader election, Raft | one host, one writer; distributed consensus solves a problem we deliberately do not have (spine §0). Every failure mode in §12 is recoverable on one box |
| Kubernetes, containers as the unit of work | containers appear only *inside* CI sandboxes. Orchestrating agents as pods would replace a 2 s reconciliation loop we fully understand with a control plane we do not |
| A message broker or task queue | the `runs` table plus `leases` plus a 2 s level-triggered loop is the queue, and it is crash-safe by construction. A broker adds a second durability domain to keep consistent with SQLite |
| Runners as systemd units | §2.7 |
| Multi-threaded or async supervisor | §3.1 |
| Sub-second dispatch latency | latency is explicitly not an SLO (assumption 6). A 2 s tick with a 2-spawn cap is the intended pace |
| Autoscaling, elastic capacity | fixed host, fixed caps, admission control instead |
| Point-in-time DB recovery | hourly `VACUUM INTO` snapshots plus re-observation of reality (worktrees, artifacts, git) is sufficient and vastly simpler than WAL shipping. RPO of one hour is accepted (assumption 1) |
| Hot standby / zero-downtime supervisor upgrade | restart is boring (§9.7) and takes seconds; work does not stop during it |
| A custom process supervisor | systemd for daemons, tmux for runs, the supervisor for policy. No fourth mechanism |
| Interactive agent sessions as the normal mode | every run is a fresh, non-interactive session (spine §11). Human attach is read-only (§5.7) |
| Automatic repair of a merge-lane/git divergence | §9.4 row I: a wrong guess rewrites the product's history. Freeze and ask |
| Automatic deletion of unreviewed quarantine or agent branches | §10.2, §11.4: agent work is only ever moved aside, never destroyed, until a human says so |
| Cron for anything except backups | §10.4 |
| Windows/macOS hosts | Linux-only mechanisms are load-bearing: cgroups, `/proc`, `boot_id`, process groups, systemd |

## 15. Open questions

| # | Question | Current default | What would change it |
|---|---|---|---|
| Q1 | Is a 2 s tick right, or should it be adaptive (2 s busy / 10 s idle)? | fixed 2 s | measured idle CPU cost of the loop over a week. An adaptive tick complicates the "one pass sees the world" reasoning, so it needs real evidence |
| Q2 | Should the 10-minute stall nudge be per-`kind`? A `ci` run that goes 10 minutes without a heartbeat is far more suspicious than a `child_impl` mid-refactor | single 10-minute value (spine §6) | stall-duration histograms per kind after M3 |
| Q3 | Should `DRAINING` auto-transition to `PAUSED` after `drain_complete` + N minutes idle? | no auto-transition | operator preference; the risk is a surprising mode change while they are asleep |
| Q4 | Is one `merge-lane` still right once the product has multiple deployable components? | exactly 1 | if merge throughput becomes the bottleneck, the first move is per-project lanes (`merge-lane:<project>`), never a speculative merge train |
| Q5 | Should heartbeats carry a partial-artifact digest so the supervisor can distinguish "thinking" from "wedged" more sharply than the current phase field? | phase + counters only | if D9-class stalls prove common in practice |
| Q6 | How aggressively should we cap agent memory per run? Too low kills legitimate large builds; too high lets one run push the host into swap | `MemoryMax` on `orchid-ci.slice` only; agent runs are bounded by the tmux unit's 24 GiB ceiling | per-run `MemoryMax` needs per-kind measurement from M3 |
| Q7 | Should the `orchid-api` heartbeat endpoint be able to *reject* a heartbeat (telling the runner to stop) rather than the runner polling the sentinel? | sentinel poll only | the sentinel is DB-free and API-free, which is why it is primary. A rejecting response would be a latency optimisation on top, not a replacement |
| Q8 | Where exactly does `var/run/STOP` live so it is both persistent and inside `RuntimeDirectory`? | `/var/lib/orchid/run/STOP` with `/run/orchid/STOP` as a symlink into it | needs to be settled jointly with `docs/repository-layout.md` §`var/` layout |
| Q9 | Should the fence-token counter be per-resource rather than global? | global monotonic (`control.fence_seq`) | a global counter is simpler to reason about and audit; per-resource would only matter if token values were ever compared across resources, which they must not be |
| Q10 | Does the `maintenance` run kind need its own concurrency slot, or is stealing a heavy slot acceptable? | maintenance runs count toward `max_concurrency` but are dispatched last | if maintenance starves under sustained load, give it a dedicated slot outside the global cap |

## 16. Additions beyond the spine

Everything below is defined in the spirit of the spine because the runtime model needs it, and
is flagged here so it can be folded into the spine or corrected.

### 16.1 Names and paths introduced here

| Name | Kind | Purpose |
|---|---|---|
| `orchid.slice`, `orchid-agent.slice`, `orchid-ci.slice` | cgroup slices | control-plane vs agent vs sandbox resource separation; also the enumeration basis for `stop-all --force-scan` |
| anchor windows `orchid:{parent,impl,review,ci,merge,maint}` | tmux windows | make the spine's `-t orchid:<role>` target always resolvable and keep windows grouped by role |
| run window name `<role>-<ticket_id>-a<attempt_no>`; `runs.tmux_target = orchid:<window>.%<pane_id>` | naming convention | stable, pane-id-bearing identity binding |
| pane option `@orchid_run_id` | tmux pane option | authoritative pane→run claim, verified per tick (§5.4) |
| `var/run/runs/<run_id>/spawn.json`, `var/run/runs/<run_id>/CHECKPOINT` | files | dispatch spec; soft-checkpoint signal file |
| identity block inside `var/run/heartbeats/<run_id>.hb`; `var/run/pgid/<run_id>` written by the supervisor | spool field + file | PID-reuse-safe liveness identity, and the DB-free kill list (`var/run/pgid/<run_id>` is `docs/repository-layout.md`'s path; this document fixes its content and its writer) |
| `var/run/heartbeats/<run_id>.hb`, `var/run/reports/<run_id>.json` | spool files | keep A2's single-writer invariant while letting runners and the API report facts (§6.4) |
| `var/run/STOP_FORCE_SCAN.log` | plaintext incident log | audit record for the DB-less panic path when `events` is unavailable |
| `var/state/ballast` (256 MiB) | preallocated file | guarantees SQLite can commit the transaction that records a disk-full stop (§11.5) |
| quarantine reasons `orphan_worktree`, `artifact_rejected`, `orphan_process`, `db_corrupt` | `var/quarantine/<ts>-<reason>-<run_id>/` name components | the directory shape is `docs/repository-layout.md` §`var/` — the runtime tree; these are the reason strings this document produces |
| `var/run/metrics.prom` | file | atomically rewritten Prometheus text scraped by `GET /api/v1/metrics` |
| `control` keys `fence_seq`, `db_degraded`, `job:<name>:next_due_at`, `merge_lane_frozen` | control rows | fence allocation, degraded-mode flag, restart-safe job cadence, post-`STOP_ALL` lane freeze |
| `orchid.toml` (`/etc/orchid/orchid.toml`) | config file | host-shaped runtime constants (tick period, thresholds, grace windows) that are not policy. Policy stays in `orchid/policy/*.yaml` and remains hash-recorded |

### 16.2 Mechanisms introduced here

| Mechanism | Rationale |
|---|---|
| Heartbeat/report spool instead of API DB writes | preserves A2 exactly; degrades gracefully when the API is down (§6.4) |
| `boot_id` + `starttime_ticks` identity verification | makes liveness PID-reuse-safe and makes cold-boot reconciliation a single comparison (§3.5, §9.2 step 9) |
| Supervisor renews leases on the runner's behalf, gated on heartbeat freshness | keeps lease writes in the single writer and ties resource holding to observed liveness (§6.3) |
| Fence token semantics: new on acquisition, unchanged on renewal, re-checked at preflight and per heartbeat | stops a resurrected slow run from acting on a resource it no longer owns (§6.2) |
| Four-rule stuck-lease breaking, including the `merge-lane` git cross-check | prevents the two worst outcomes: two writers on one worktree, and a guessed repair of `main` (§6.7) |
| Degraded tick + 2-spawn-per-tick cap + per-phase try boundaries + per-subprocess timeouts | a phase that throws or an external binary that hangs cannot wedge the loop (§3.2, §3.4) |
| Runner exit-code table and signal-handler contract | makes runner behaviour specifiable and testable rather than emergent (§4.3) |
| Direct-file log capture with `pipe-pane` reserved for forensic capture | durability, redaction-before-disk, and grep-ability (§5.5) |
| `window-size manual` + grouped read-only view sessions | a phone attach cannot resize or type into a live agent (§5.7) |
| Resource-aware admission using PSI (`/proc/pressure/*`) plus inode and worktree caps | refuses work 2 s early instead of OOM-killing it 40 minutes in (§7.3) |
| Fairness slot + aging + per-ticket dispatch rate limit + total dispatch order | starvation-free and deterministic, which the §9.7 A8 assertion depends on (§7.4) |
| Graded disk ladder with automatic `DRAINING` at 10% and `STOP_ALL` at 5% | the only automatic mode change in the system, and it only moves toward safety (§11.5) |
| Ballast-file trick for `SQLITE_FULL` | clean stop with an audit trail instead of corruption (§11.5) |
| `orchidctl` verbs: `why-blocked`, `leases`, `lease break`, `doctor`, `forensics`, `verify-chain`, `replay`, `drill`, `budget reconcile`, `worktree quarantine`, `metrics` | the runbook and drills need these; the spine names `orchidctl` but not this verb set |
| `control_requests` kinds `break_lease`, `requeue_merge`, `quarantine_worktree`, `rotate_logs` | operator intents the runtime model requires and the spine's list did not enumerate |
| Metrics added: `orchid_tick_duration_seconds`, `orchid_tick_overruns_total`, `orchid_tick_phase_errors_total`, `orchid_admission_blocks_total{reason}`, `orchid_lease_breaks_total`, `orchid_heartbeat_misses_total`, `orchid_backup_age_seconds`, `orchid_disk_free_ratio`, `orchid_inode_free_ratio`, `orchid_db_bytes`, `orchid_ballast_present`, `orchid_foreign_panes`, `orchid_runner_zombies` | the spine's SLO metrics describe delivery outcomes; these describe runtime health and are what the runbook and drills actually query |

### 16.3 One deliberate deviation to confirm

`orchidctl` writes `control_requests` rows **directly** as uid `orchid` rather than going
through `orchid-api`, so that operator control works when the API is down (drill D18). This does
not violate A2 — `control_requests` is an intent table that only the supervisor *applies*, and
inserts are append-only with a UNIQUE `idempotency_key` — but it does mean two processes hold
write handles to the DB file for that one table. The alternative (route `orchidctl` through the
API) was rejected because it makes the CLI depend on the very service most likely to be down
during an incident. If the single-writer invariant is to be enforced literally at the file level,
the fix is a small append-only intent spool (`var/run/intents/<uuid>.json`) that the supervisor
ingests, mirroring the heartbeat spool — this is the recommended resolution and is listed here
rather than in Open questions because it is a concrete, bounded change.
