# orchidctl and remote repositories

`orchidctl` is a transport of the [Execution API v1](../contracts/execution-api.v1.json): the same documents the
[HTTP server](EXECUTION_API.md) (`orchidctl serve`) exchanges, over a local command line. It reads and writes Orchid's durable state through `state.StateStore`; it does not
duplicate transition rules, and it adds no migration.

Run it with `uv run --frozen orchidctl …` (console script from `[project.scripts]`) or
`python -m orchidctl …` (with `src` importable). It runs from a checkout: the state store and the contract
schema are read from the repository's `migrations/` and `contracts/` directories.

## Durable root

State and mirrors live under one private root: `--root`, else `$ORCHID_HOME`, else `root:` in the host config,
else `~/.orchid`. It is created with mode `0700` and vetted on every start: owned by you, mode `0700` or tighter,
no unexpected symlink, not on a temporary or memory-backed filesystem, no replaceable ancestor. A root that fails
is refused (exit 6) with the reason and the remedy. `orchidctl init --fix-permissions` repairs a loose mode. See
[DURABLE_ROOT.md](DURABLE_ROOT.md).

```
~/.orchid/
  state/orchid.db                 SQLite state (override with --db)
  mirrors/<host>/<path>.git       bare mirrors, one per remote
  worktrees/<host>/<path>/<task>  task worktrees cut from a mirror
```

## Commands

Every command accepts `--json`, `--root` and `--db`.

| Command | What it does | `--json` document |
| --- | --- | --- |
| `init [--fix-permissions]` | Create or vet the durable root and migrate the state database. | `root` (extension) |
| `submit <file\|-\|json>` | Validate a `task_submission`, fetch the mirror, verify the base, persist a `DRAFT` task (the supervisor accepts it). | `task` |
| `status <task_id>` | Current state, attempts, gates, candidate. | `task` |
| `events <task_id> [--since CURSOR] [--follow]` | The task's event log. | `event_page` (one per line with `--follow`) |
| `list [--project P] [--state S]` | All tasks, oldest first. | `task_list` (extension: `tasks[]` are `task` documents) |
| `cancel <task_id> [--reason R]` | The `cancel` action. | `action_result` |
| `approve <task_id> --gate scope_amendment:<id> --decision approve\|reject [--reason R] [--idempotency-key K]` | The `approve` action for a scope amendment waiting for the owner ([SCOPE_AMENDMENTS.md](SCOPE_AMENDMENTS.md)): intake that the supervisor applies. Exit 4 when refused. | `action_result` |
| `retry <task_id> [--reason R] [--idempotency-key K]` | The `retry` action for a `BLOCKED` or `RETRYABLE` task: intake that the supervisor loop applies (`→ READY`, or `→ INTEGRATION` after a publication failure). | `action_result` |
| `pause [--reason R]` / `resume [--reason R]` | Set Orchid's global control mode (`PAUSED` / `RUNNING`). | `control_mode` (extension) |
| `pause --task ID [--reason R] [--idempotency-key K]` / `resume --task ID …` | The per-task `pause` / `resume` actions. | `action_result` |
| `revise <task_id> (--feedback TEXT \| --feedback-file PATH\|-) [--idempotency-key K]` | The `revise` action: queue a new attempt for a `DONE`, `BLOCKED` or `ESCALATED` task (refused while `BLOCKED` with `high_risk_requires_human`: approve with `retry`). | `action_result` |
| `recover [--log-root DIR]` | Reconcile tasks, jobs and worktrees with what survived a reboot or crash ([RECOVERY.md](RECOVERY.md)). Refuses with exit 4 (`supervisor_running`) while a supervisor holds the database lease. | `recovery` (extension) |
| `policy show [--project P] [--history]` / `policy set --project P <file\|-\|json> [--reason R]` / `policy clear --project P` | Standing per-project execution policy and its journal ([POLICY.md](POLICY.md)). | `policy`, `policy_list` (extensions) |
| `plan create\|show\|list\|approve\|reject\|revise\|events` | Plans: an objective as a DAG of tasks, approved by the owner before anything runs ([PLANNER.md](PLANNER.md)). Exit 4 when an action is refused. | `plan`, `plan_list`, `plan_action_result`, `plan_event_page` |
| `capacity` | Worker slots and live provider availability. | `capacity` |
| `serve [--host H] [--port P] [--token-file F] [--slots N]` | Serve the Execution API over HTTP on a loopback address with a bearer token ([EXECUTION_API.md](EXECUTION_API.md)). | `server` (one line, extension) |
| `provider-wait-tick` | Run one `PROVIDER_WAIT` reconcile pass: the existing `orchid-state provider-wait-tick` implementation. | `provider_wait_tick` (extension) |

Documents carry `schema_version: "orchid.execution-api/v1"`. The `task`, `event_page`, `action_result`,
`capacity` and `error` documents validate against the contract schema; `task_list`, `control_mode`, `server`
and `provider_wait_tick` are orchidctl-local shapes the contract does not define.

Without `--json` the output is stable text for people and scripts:

- `status`: `key: value` lines in a fixed order (`task`, `state`, `correlation`, `project`, `title`, `revision`,
  `attempts`, `created`, `updated`, then optional `candidate` and `gate` lines).
- `list`: one tab-separated row per task: `task_id`, `state`, `project`, `title`.
- `events`: one tab-separated row per event: `sequence`, `timestamp`, `type`, summary.
- `submit`: `submitted <task_id>` (or `already submitted <task_id>`), then the `status` text.
- Errors go to stderr as `error: <message>`. With `--json` they go to stdout as
  `{"kind":"error","code":…,"message":…,"details":[…],"exit_code":N}` so a caller parses one stream.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success (including a `cancel` of an already-cancelled task, and a `submit` replay). |
| 1 | Unexpected internal error. |
| 2 | Invalid input: usage error, document violates the schema or a server-side check, bad cursor/state/id. |
| 3 | Task not found. |
| 4 | Refused: the action is illegal in the current state (`accepted: false`), the idempotency key was reused with a different document, or the store rejected the change. |
| 5 | Repository error: fetch failed, `base_ref` missing, `base_sha` missing after fetch or not reachable from `base_ref`. |
| 6 | Durable root or state database unusable. |

### submit

The input is a `task_submission` JSON file, `-` for stdin, or an inline JSON object. `submit` checks, in order:
the JSON Schema (all violations are listed in `details`), then the checks the schema cannot express (duplicate
`test_id`, a concrete `owned_files` path matched by `prohibited_files`), then the idempotency key.

- **Idempotency.** `(correlation_id, revision)` is the key. The task id is derived deterministically:
  `<correlation_id>-r<revision>` (a correlation id with unsafe characters or over 100 characters gets a short
  hash suffix). Resubmitting the identical document returns the existing task (exit 0); a different document
  under the same pair is refused (exit 4). A new `revision` is a new task.
- **Nothing is persisted on failure.** The mirror is fetched and the base verified before the task is written.
- **Mapping.** `budget.attempts` becomes the attempt limit (`max_retries = attempts - 1`). The whole accepted
  document is stored in the task's `contract` under `execution_api`, with `repo.url` reduced to its
  credential-free canonical form. A project is registered per remote, with the mirror as its `repo_path`.
- **Branch per task.** A task integrates into, and in pull-request mode opens its PR against, the branch its own
  submission names: `repo.default_branch`, else `repo.base_ref`. Two checkouts of one remote on different branches
  (`main` and `org`, say) are one project (one mirror, one standing policy, one budget) whose tasks each keep their
  branch; the project's own `default_branch` is only the one its first submission named. A revision of a task keeps
  its branch, and a resubmission of the same `(correlation_id, revision)` with another branch is a conflict (exit 4).
- **Dispatch is separate.** `submit` leaves the task `DRAFT`. A supervisor driver accepts it and runs it: a task whose
  `risk` is not `ordinary` stops at `BLOCKED` `high_risk_requires_human` until an owner `retry`, and a failed repository
  check stops it at `BLOCKED` `repository_check_failed: <cause>` ([accept](EXECUTION_API.md#accept)) (the
  "API writes an intake table, the supervisor reconciles" axiom). See [pull request integration](EXECUTION_API.md#pull-request-integration)
  for publishing task branches and opening GitHub PRs.

### events

`events` maps Orchid's durable events onto the contract's event types. The cursor is opaque to callers (today
the decimal sequence): pass a page's `next_cursor` as `--since` to resume. `next_cursor` is `null` only for a
first read that found nothing.

| Orchid event | Contract event |
| --- | --- |
| `task_created` | `accepted` (`revision`, `resolved_base_sha`) |
| transition to `DONE` | `done` (with `integrated_sha` for local integration when recorded) |
| `pr_opened`, `pr_updated` | `pr_opened`, `pr_updated` (`url`, `number`, `branch`, `head_sha`, `draft`) |
| transition to `BLOCKED`, `ESCALATED`, `PROVIDER_WAIT` | `blocked` (`reason`) |
| transition to `RETRYABLE` | `failed` (`retryable: true`) |
| any other transition or claim | `state_changed` |
| `review_recorded` | `gate_result` (gate `review`) |

Other internal events (supervisor action journal, executions) have no contract form and are skipped; sequence
numbers therefore may have gaps. `--follow` polls every `--interval` seconds (default 1), prints new events as
they arrive, and **exits 0 once the task is terminal (`DONE`/`CANCELLED`) and drained**, on Ctrl-C, or after
`--idle-timeout` seconds without events. With `--json` it prints one compact `event_page` per line.

### cancel, pause, resume

`cancel` writes intake only (a `task_cancellations` row and a `cancel_requested` event) and prints an
`action_result` with `accepted: true`, `status: "pending"` and the unchanged state; the supervisor applies it through
`StateStore.transition_task` (or refuses it, `status: "refused"`) at its next reconcile. A task with no edge to
CANCELLED (DONE) is refused at once (`accepted: false`, exit 4). An already-cancelled task reports `accepted: true`,
`status: "applied"`. `--idempotency-key` deduplicates a retried cancel (same key and reason replays the recorded
outcome; the same key with a different reason is `idempotency_conflict`).

### revise, per-task pause and resume

`revise` and `pause|resume --task` print an `action_result` and exit 4 when refused (wrong state, a revision already
pending), 4 on an `idempotency_conflict`, 3 for an unknown task. Without `--idempotency-key` the CLI generates a fresh
key, so only an explicit key makes a retried command idempotent. `revise` writes intake only; run the supervisor to
start the attempt. Semantics: [EXECUTION_API.md](EXECUTION_API.md#revise).

`pause` and `resume` without `--task` are the global control mode (`PAUSED`/`RUNNING`). While paused,
`provider-wait-tick` skips (`skipped: control_mode:PAUSED`), exactly as `orchid-state provider-wait-tick` does.

## Remote repositories (`repo_url`)

A task may name a remote (`repo.url`, https or ssh) instead of a local path. Orchid then owns the checkout:

1. **Normalise.** `https://GitHub.com/acme/api.git/`, `https://user:token@github.com/acme/api` and
   `https://github.com/acme/api` are one repository, canonical form `https://github.com/acme/api`. ssh
   spellings (`ssh://git@host/a/b.git`, `git@host:a/b`) normalise to `ssh://git@host/a/b`; only the ssh user
   name is kept. Ports become part of the host key (`host-2222`). Paths with `..`, empty segments or unusual
   characters are rejected (exit 2).
2. **Mirror.** `~/.orchid/mirrors/<host>/<path>.git` is a bare repository, created on first use. Remote
   branches are fetched into `refs/remotes/origin/*` and tags into `refs/tags/*`, with `--prune`, under an
   inter-process lock. Branches Orchid creates (`agent/...`) live in the same repository and are never touched
   by a fetch.
3. **Fetch before use.** The mirror is fetched when the task is submitted and again immediately before the
   implementation worktree is created (`TruthSliceSupervisor(mirror_refresh=…)`).
4. **Verify the base.** With `base_sha`, the commit must exist in the mirror after the fetch (otherwise
   `base_sha_missing`, exit 5) and be reachable from `base_ref` (otherwise `base_sha_not_reachable`). Without
   it, `base_ref` is resolved to its tip when submitted (`resolved_base_sha` on the `accepted` event). A missing
   branch is `base_ref_missing`.
5. **Worktree.** `MirrorStore.create_task_worktree` cuts the worktree from the mirror at the verified sha under
   `<root>/worktrees/…`, branch `agent/<domain>/<task_id>`. `WorktreeManager` accepts a bare repository and an
   explicit `worktree_root` for this; its behaviour for a normal checkout is unchanged.

**Credentials.** Orchid never stores or logs credentials in URLs. Userinfo is dropped from https URLs before
anything is persisted, printed or written to the mirror's git config, and git's stderr is redacted in every
message. Authenticate with a git credential helper or ssh keys; `GIT_TERMINAL_PROMPT=0` makes a missing
credential a fast failure instead of a prompt.

**Local repositories are unchanged.** `repo_path` tickets, `orchid-state` and the supervisor demo work exactly
as before. The Execution API contract only carries `repo.url`; `file://` and absolute-path remotes are accepted
by `MirrorStore` (this is how the tests use local bare repositories as remotes) but are not valid in a
`task_submission`.
