# Planner: an objective as a DAG of tasks

The planner breaks an objective into a **plan**: at most 12 small nodes, each a future task with its own scope, and
`depends_on` edges between them. Nothing runs until the owner **approves** the plan. After approval Orchid creates one
child task per node, linked by `task_dependencies`. A task starts only when every task it depends on is `DONE`, meaning
integrated. A failed dependency holds its dependents and reports why. Every plan task still goes through the
supervisor's own accept step (ticket, repository checks, the `high_risk` human gate) before it runs.

Code: `src/planner/` (the model, store, generation and executor), `src/orchidctl/plans.py` (the API documents),
`contracts/plan.v1.json` (the schema) and `migrations/0009_plans.sql` (the tables).

## Lifecycle

```
             create (objective only)            create (with a hand-written draft)
                     |                                         |
                     v                                         v
               GENERATING --(plan role: valid draft)--> DRAFT --approve--> APPROVED --> RUNNING --> DONE
                 |   |   |                              |   ^                              |  ^
  (two invalid   |   |   +-- reject ---------------+    |   | revise (notes or draft)      v  |
   drafts, or    |   +-- revise (draft only) --> DRAFT   |   |                            BLOCKED
   interrupted)  v                                 v    v   |
              FAILED --------revise---------->  REJECTED ---+
```

- **GENERATING**: the supervisor loop runs the `plan` role for the plan on a worker thread of its own, one plan at a
  time, so a slow planner never holds up the loop (it only starts runs and collects results). The planner reads the
  repository and returns a JSON plan. If no plan role is configured, the plan waits in this state and the loop logs
  that once. A plan stuck here can be **rejected**, or **revised with a hand-written draft** (revise with notes is
  refused while a run is in progress); the run is cancelled and its late result dropped. Stopping the loop cancels the
  run too; the plan stays GENERATING and the next start runs it with the attempts it has left.
- **DRAFT**: a revision is waiting for the owner. Its tasks do not exist yet.
- **REJECTED** / **FAILED**: final for that revision. `revise` starts a new one.
- **APPROVED**: the child tasks exist (all `DRAFT`, held). The next loop pass releases the roots, and the plan rolls
  up to:
  - **RUNNING** while no task needs the owner;
  - **BLOCKED** when a task is `BLOCKED`, `ESCALATED` or `CANCELLED` (including `high_risk_requires_human` at the
    accept step), or a held task cannot be released because its dependencies' work is not on the integration branch;
  - **DONE** when every task is `DONE`. A DONE plan is finished: the executor no longer looks at it.

  `BLOCKED` is not final: once the owner retries or revises the failed task and it finishes, the plan returns to
  RUNNING and then DONE.

Each plan has numbered **revisions** (1, 2, ...). `approve`, `reject` and `revise` name the revision they decide on.
An action against an older revision is refused, so the owner never approves a draft they have not seen. A revision is
`generating`, `draft`, `approved`, `rejected`, `superseded` (a newer one replaced it), or `failed`. Approval is
all-or-nothing and final: an approved plan cannot be revised. To change the work, retry or revise individual tasks.

## Plan generation (the `plan` role)

The plan role is a read-only worker run through the normal provider gateway:

- `WorkerInput.role = "plan"`, with no permitted tools, in a throwaway `git clone --shared` of the project mirror,
  detached at the plan's base, with its remote removed (the worker is never given the mirror's path). The clone lives
  under `ORCHID_HOME/worktrees/plans` and is removed after the run. Its refs, config and hooks are its own.
- On the T3 engine the plan role's approvals go to a **read-only gate** (`ReadOnlyApprovalGate`), whatever the
  project's standing policy allows: file reads inside the clone (not `.git`/`.orchid`) and read-only `git`
  subcommands (`status`, `log`, `show`, `diff`, `grep`, `ls-files`, ...) are accepted; every file change and every
  other command is declined. A git command is refused with any global option, with an option that writes a file or
  runs a program (`--output`, a pager, an external diff, textconv), with one that reads a file instead of the
  repository (`--no-index`, `blame --contents`, `grep -f`/`--file`, `ls-files --exclude-from`/`-X`,
  `--pathspec-from-file`, `--ignore-revs-file`, `--stdin`), or with a path argument outside the clone (absolute,
  `~`, or climbing out with `..`).
- The context packet carries `plan_request`: the objective, `max_nodes`, the `plan_draft` JSON Schema, sizes, a summary
  of the task defaults, owner notes, the previous draft, and on a retry the validation errors.
- The worker reports `worker_output` with role `plan`. It must have no commits and no changed files, and
  `head_sha == input_sha`. The draft goes in the new `plan` field. A run that moves HEAD or leaves changes in the
  clone fails the plan. So does any change to the mirror itself: its `HEAD`, `config`, `hooks/`, every tag and every
  branch are fingerprinted before the run (`for-each-ref`, which reads loose and packed refs) and compared after it.
  Orchid keeps working on the mirror meanwhile, so these changes are its own and not counted: Orchid's per-task
  branches of existing tasks (`agent/<domain>/<task>`, `task|review|integration/<task>/<execution>`,
  `orchid/<task>`); a **fast-forward** of a task's integration branch (the branch its submission named) to a commit
  Orchid recorded as integrated for that task of the project **during the run**; and the loop creating a task's
  integration branch at, or fast-forwarding it to, that task's `base_sha` before driving it. A roll-back, a jump to an
  older integrated commit, any other new, moved or deleted branch or tag fails the plan.
- The draft is validated: against the `plan_draft` schema, then the graph checks below, then each node's derived
  `task_submission` against the Execution API schema. An invalid draft is retried **once** with the errors listed. A
  second invalid draft, or a provider failure, makes the plan `FAILED` with a clear `status_reason`.
- Attempts are counted durably before each run. A crash mid-generation never causes a third run: after a restart the
  plan becomes FAILED with "plan generation was interrupted after N attempt(s); revise the plan to try again".

Configuring the planner model:

- **T3 engine.** Add an optional `[t3.roles.plan]` table with `instance_id` and `model`, like
  `[t3.roles.implementation]` ([T3_ENGINE.md](T3_ENGINE.md)). The loop then builds a planner per project, behind the
  same policy authorizer and dispatch guard as the other roles.
- **Mock engine (`--loop-plan`).** Add `"plan_outputs": [<draft>, ...]` to the loop plan JSON. Attempt *n* returns
  entry *n*, and the last entry repeats. Tests use this.
- **Hand-written drafts.** Put `draft` in the submission (or pass `revise --draft`). Generation is skipped and the
  draft goes straight to DRAFT after the same validation.

## Plan draft (`orchid.plan/v1`)

```json
{
  "schema": "orchid.plan/v1",
  "summary": "optional one-paragraph overview",
  "nodes": [
    {"id": "api", "title": "Add the endpoint", "description": "...", "acceptance": ["GET /x returns 200"],
     "scope": ["src/api/x.py", "tests/api/test_x.py"], "depends_on": [], "size": "s"},
    {"id": "ui", "title": "Show it", "description": "...", "acceptance": ["..."],
     "scope": ["web/x/**"], "depends_on": ["api"], "size": "m"}
  ]
}
```

Validation rules (`src/planner/model.py`, `check_draft`):

- 1 to 12 nodes (or fewer, if the submission sets `max_nodes`). Ids are unique, lower-case, and at most 32 characters.
- Every `depends_on` id exists, no node depends on itself or twice on the same node, and the graph is **acyclic**. A
  cycle is reported with its path (`a -> b -> a`).
- Scope: 1 to 20 relative repo paths or globs. Absolute paths, `..`, `.git`/`.orchid`, whole-repo patterns (`*`,
  `**`), paths listed in `task_defaults.prohibited_files`, and duplicates are refused.
- Overlapping scope between two nodes that do not depend on each other (directly or transitively) is a **warning**,
  not an error, because the two tasks may race. Warnings appear on the plan.
- Each node becomes a `task_submission` that must validate. Its fields:
  - `correlation_id`: `<plan_id>/<node_id>`;
  - `owned_files`: the node's scope;
  - `requirements`: the node's requirements, or its description;
  - everything else comes from the plan submission's `task_defaults`. `${task_id}` in `required_commit` is replaced
    with the child task's id.

## Execution

On approval, one transaction creates every child task (`<plan_id>-<node_id>`, state `DRAFT`, actor `planner`), records
them in `plan_tasks`, and adds a `task_dependencies` edge for each `depends_on` link. An edge into a task outside the
plan is impossible. Each task's `execution_api.revision` is 1 (a new task); the plan revision it came from is
`task.plan.revision`.

A plan task is **held**: the supervisor loop does not drive it while it is DRAFT and not released. The loop decides
this from the task row itself (its contract carries `plan` from the transaction that created it), so a task approved in
the middle of a pass is never picked up early. On every pass, the plan executor then does the following. It never
changes a task's state itself.

1. **Release.** A held task whose dependencies are all `DONE` gets its base and is marked released (`released_at`; a
   `plan_task_released` event). It is still `DRAFT`: the supervisor's own **accept step** then runs as for any DRAFT
   task, in the same pass: it writes the ticket, checks the repository (the base is on the default branch, frozen
   interfaces exist), and either moves it to `READY` or, for a `high_risk` task, to `BLOCKED`
   (`high_risk_requires_human`) for the owner. That check works on a remote's bare mirror too.
   - A root starts from the plan's `base_sha`.
   - A dependent starts from the tip of `refs/heads/<branch>` in the mirror, the plan's own branch (its submission's
     `repo.default_branch`, else `repo.base_ref`; every task of the plan inherits it), which must contain the plan base
     and every dependency's `integrated_sha`. Under local fast-forward integration it therefore builds on its
     dependencies' work.
   - When the tip does not contain them (pull-request integration: the dependencies' commits are in open PRs), the
     task is **not** released on the plan base without them: it stays held with
     `dependency_not_integrated: ...`, and the plan is BLOCKED with that reason. Approval already refuses a plan with
     dependency edges for a project whose policy sets `integration_mode: pull_request` (below).
   - A diamond (`a -> b, a -> c, {b, c} -> d`) releases `d` once, after both `b` and `c` are DONE.
2. **Hold.** A held task with a dependency that is `BLOCKED`, `ESCALATED` or `CANCELLED`, or itself held for one,
   records a hold reason `dependency_blocked: depends on <task> (node <n>), which is <STATE or held>: <why>` (a
   `plan_task_held` event; the plan document's node and `task.plan` show `held` and `hold_reason`). The task stays
   `DRAFT`: it never ran and needs no action of its own. Once its dependency becomes DONE after all (the owner
   `retry`s or `revise`s the failed task), the reason is cleared and it is released like any other.
3. **Roll up** the plan's status, with one `plan_status_changed` event per change. A DONE plan is left out of later
   passes.

`_assert_dependencies_satisfied` still guards `-> READY` and claims, as for any task.

**Restart and recovery.** The executor keeps no durable state of its own. Every pass re-reads plans and tasks, and each
step is one transaction that re-checks its precondition (release only a held DRAFT task with all dependencies DONE).
A crash or restart mid-DAG therefore loses nothing and applies nothing twice. Task-level recovery (`orchidctl
recover`) is unchanged.

## API (Execution API v1, additive)

| Request | Success | Document |
| --- | --- | --- |
| `POST /v1/plans` | `201` created, `200` replay of an identical submission (+ `Location`) | `plan` |
| `GET /v1/plans[?status=S]` | `200` | `plan_list` |
| `GET /v1/plans/{plan_id}` | `200` | `plan` |
| `POST /v1/plans/{plan_id}/actions` | `200` accepted, `409` refused | `plan_action_result` |
| `GET /v1/events?since=C&plan_id=P` | `200` | `plan_event_page`: the plan's events and all of its tasks' events |
| `GET /v1/events?since=C&include=plans` | `200` | `plan_event_page`: the whole feed plus every plan's events |

New error codes: `400 invalid_plan_submission` (the submission fails the schema) and `422 invalid_plan` (a hand-written
draft fails validation; the details list each problem). Repository errors are the same as for `POST /v1/tasks`.
On `/v1/events`, `plan_id` excludes `task_id` and `include`; `include` accepts only `plans` and excludes `task_id`.

**The plain v1 feed is unchanged.** `GET /v1/events` without `plan_id` or `include=plans` never returns a plan event,
so every event on it has a `task_id` (execution-api.v1 `event`, which still requires it). Plan events come only on the
two opt-in pages above, whose kind is `plan_event_page` (plan.v1): each item is either a plan.v1 `plan_event` or an
execution-api.v1 `event`.

**`plan_submission`**: `{schema_version, kind: "plan_submission", correlation_id, repo: {url, base_ref, base_sha?,
default_branch?}, objective, owner_notes?, max_nodes?, task_defaults: {risk?, prohibited_files, frozen_interfaces,
non_goals, required_tests, required_commit, required_report}, provider, budget, max_total_usd?, publication?, draft?, requested_by?}`.

Check the project and its runner before creating or approving a draft. If the project has no planner, supply a reviewed
`draft` or split the request. Check `approval_blockers` against the current revision. Dependency edges that require
a predecessor on the target branch cannot be fulfilled by PR publication alone. The owner can split the plan, remove
the dependency if the work is independent, or explicitly choose a compatible integration policy. No implicit mode
change is made. The shared plan ceiling `max_total_usd` applies across children in addition to the individual
[task budgets](BUDGET.md).

- `correlation_id` is the idempotency key and derives the plan id (`plan-<slug>`).
- `provider` and `budget` are copied into every child task.

**`plan`**: `{plan_id, project_id, correlation_id, objective, status, status_reason, revision, approved_revision,
base_sha, summary, nodes[], warnings[], counts?, revisions[], created_at, updated_at}`.

- `nodes` are in topological order: `{id, title, description, acceptance, scope, depends_on, size, task_id?, state?,
  state_reason?, held?, hold_reason?, waiting_on?}`. The task fields appear once the current revision is approved;
  `held` says the task is DRAFT and not released yet, `hold_reason` why it cannot be (above), and `waiting_on` lists
  the dependencies that are not DONE yet.
- `counts` is `{total, done, active, waiting, blocked}`.
- Each entry of `revisions` is `{revision, status, source: model|manual, created_at, decided_at, reason,
  generation_attempts, has_owner_notes}`.

**`plan_action_request`**: `{schema_version, kind: "plan_action_request", idempotency_key, action: approve|reject|revise,
revision, notes?, draft?}`.

- `revise` needs `notes` (sent back to the plan role) or `draft` (hand-written).
- `approve` and `reject` take no draft. `reject` keeps `notes` as its reason.
- An `approve` of a plan with dependency edges is refused when the project's policy sets `integration_mode:
  pull_request` (dependents would start without their dependencies' work).
- Every decision is recorded under its `idempotency_key`, refused ones included: the same key and body replays the
  recorded result (with the status and revision of that moment) and decides nothing again. The same key with a
  different request is `409 idempotency_conflict`.

**`plan_action_result`**: `{action, plan_id, accepted, status, revision, reason?}`.

**`plan_event`** (`plan_status_changed`, plan.v1): `{sequence, id, type: "plan_status_changed", plan_id, timestamp,
actor?, payload: {plan_id, revision, from, to, reason?, counts?}}`. No `task_id`; served only on a `plan_event_page`.

**`task.plan`** (new optional field on `task`): `{plan_id, node_id, revision, depends_on[], held?, hold_reason?}`, set
on a plan's child tasks. `depends_on` lists task ids; `revision` is the plan revision.
A v1 client reads a task's hold from here (or from the plan's nodes) by polling: a hold has no event on the v1 feed
(see Limits).

## CLI

```
orchidctl plan create <file|-|json>                        # plan_submission -> plan
orchidctl plan show <plan_id>                              # plan
orchidctl plan list [--status S]                           # plan_list
orchidctl plan approve <plan_id> [--revision N] [--idempotency-key K]
orchidctl plan reject  <plan_id> [--revision N] [--reason R] [--idempotency-key K]
orchidctl plan revise  <plan_id> (--notes TEXT | --notes-file PATH|- | --draft FILE|-|JSON) [--revision N] [--idempotency-key K]
orchidctl plan events  <plan_id> [--since CURSOR]          # plan_event_page
```

All of these accept `--json`, `--root` and `--db`. `--revision` defaults to the plan's current revision. A refused
action exits 4.

## Limits and open edges

- Plans with dependency edges need local integration. A pull-request project (by policy) refuses to approve them; a
  project configured for pull requests elsewhere holds the dependents (`dependency_not_integrated`) instead of
  stacking them on the dependencies' PR branches, which is not implemented.
- `high_risk` stops at the accept step for plan tasks. Tasks submitted directly with `POST /v1/tasks` are created
  `READY` by the API and do not pass through that step (unchanged by the planner).
- There is no plan-level cancel. Cancel the child tasks; the plan then shows BLOCKED.
- Plans and nodes are capped at 12 nodes and 20 scope entries per node.
- The planner's T3 thread is not tracked by remote-run recovery. A crash mid-generation fails the plan (see above)
  rather than reattaching to the thread.
- The mirror comparison after generation does not cover checkpoint refs (`refs/orchid/*`), fetched refs
  (`refs/remotes/*`) or Orchid's per-task branches, which Orchid itself changes while a plan is generated; a planner
  touching one could at worst make a later task fail to start, not change integrated work.
- `stop` cancels a running plan-role run and waits for it within the same grace period as the task in flight.
- **Holds have no v1 event.** A held task stays DRAFT, so the plain v1 feed shows nothing when a hold starts, changes
  or ends. A v1 client learns of it by polling `GET /v1/tasks/{id}` (`task.plan.held`, `task.plan.hold_reason`) or
  `GET /v1/plans/{id}` (each node's `held` and `hold_reason`; the plan's `status_reason`), or by following
  `GET /v1/events?plan_id=P`, where the plan's `plan_status_changed` events show the plan becoming BLOCKED.
- Migration 0009 changed in place before release. A database migrated by an early build of the planner branch lacks
  `plan_tasks.released_at`/`hold_reason`; the planner refuses it (`PlanSchemaError`: rebuild the database, i.e. move
  it aside and run `orchidctl init`) rather than fail later.
- A plan-role run cancelled by a stop keeps the attempt it used; after a restart the plan gets what is left of its two.
