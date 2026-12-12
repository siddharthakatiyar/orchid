# Planner: an objective as a DAG of tasks

The planner breaks an objective into a **plan**: at most 12 small nodes, each a future task with its own scope, and
`depends_on` edges between them. Nothing runs until the owner **approves** the plan. After approval Orchid creates one
child task per node, linked by `task_dependencies`. A task starts only when every task it depends on is `DONE`, meaning
integrated. A failed dependency holds its dependents and reports why.

Code: `src/planner/` (the model, store, generation and executor), `src/orchidctl/plans.py` (the API documents),
`contracts/plan.v1.json` (the schema) and `migrations/0009_plans.sql` (the tables).

## Lifecycle

```
             create (objective only)            create (with a hand-written draft)
                     |                                         |
                     v                                         v
               GENERATING --(plan role: valid draft)--> DRAFT --approve--> APPROVED --> RUNNING --> DONE
                     |                                 |   ^                              |  ^
       (two invalid drafts, or interrupted)     reject |   | revise (notes or draft)      v  |
                     v                                 v   |                            BLOCKED
                  FAILED --------revise-------->  REJECTED -+
```

- **GENERATING**: the supervisor loop runs the `plan` role for the plan. The planner reads the repository and returns a
  JSON plan. If no plan role is configured, the plan waits in this state and the loop logs that once.
- **DRAFT**: a revision is waiting for the owner. Its tasks do not exist yet.
- **REJECTED** / **FAILED**: final for that revision. `revise` starts a new one.
- **APPROVED**: the child tasks exist (all `DRAFT`). The next loop pass releases the roots, and the plan rolls up to:
  - **RUNNING** while no task needs the owner;
  - **BLOCKED** when a task is `BLOCKED`, `ESCALATED` or `CANCELLED` on its own account. Tasks held only because a
    dependency failed do not count here;
  - **DONE** when every task is `DONE`.

  `BLOCKED` is not final: once the owner retries or revises the failed task and it finishes, the plan returns to
  RUNNING and then DONE.

Each plan has numbered **revisions** (1, 2, ...). `approve`, `reject` and `revise` name the revision they decide on.
An action against an older revision is refused, so the owner never approves a draft they have not seen. A revision is
`generating`, `draft`, `approved`, `rejected`, `superseded` (a newer one replaced it), or `failed`. Approval is
all-or-nothing and final: an approved plan cannot be revised. To change the work, retry or revise individual tasks.

## Plan generation (the `plan` role)

The plan role is a read-only worker run through the normal provider gateway:

- `WorkerInput.role = "plan"`, with no permitted tools, in a detached throwaway worktree of the project mirror at the
  plan's base. The worktree lives under `ORCHID_HOME/worktrees/plans` and is removed after the run.
- The context packet carries `plan_request`: the objective, `max_nodes`, the `plan_draft` JSON Schema, sizes, a summary
  of the task defaults, owner notes, the previous draft, and on a retry the validation errors.
- The worker reports `worker_output` with role `plan`. It must have no commits and no changed files, and
  `head_sha == input_sha`. The draft goes in the new `plan` field. A run that moves HEAD or leaves changes in the
  worktree fails the plan.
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
plan is impossible. On every pass, the supervisor loop's plan executor then does the following:

1. **Release.** A held task whose dependencies are all `DONE` gets its base and becomes `READY`:
   - A root starts from the plan's `base_sha`.
   - A dependent starts from the tip of `refs/heads/<default_branch>` in the mirror, provided that tip contains the
     plan base and every dependency's `integrated_sha`. Under local fast-forward integration it therefore builds on its
     dependencies' work. A base change is recorded as a `plan_task_base_set` event.
   - In pull-request mode the dependencies' commits are not on the branch yet, so a dependent starts from the plan
     base. The event records the reason.
   - A diamond (`a -> b, a -> c, {b, c} -> d`) releases `d` once, after both `b` and `c` are DONE.
2. **Block.** A held task with a dependency that is `BLOCKED`, `ESCALATED` or `CANCELLED` goes `DRAFT -> BLOCKED` with
   reason `dependency_blocked: depends on <task> (node <n>), which is <STATE>: <why>`. This is transitive: the
   dependents of a blocked dependent block too, in the same pass. Its contract `blocked` event carries
   `reason_code: "dependency_blocked"`.
   - Such a task never ran. Once its dependency becomes DONE after all (the owner `retry`s or `revise`s the failed
     task), it is released like any other.
   - `retry` on the held task itself is refused and names the dependency to retry instead.
3. **Roll up** the plan's status, with one `plan_status_changed` event per change.

The supervisor never claims a plan task while it is still `DRAFT`. `_assert_dependencies_satisfied` still guards
`-> READY` and claims, as for any task.

**Restart and recovery.** The executor keeps no state of its own. Every pass re-reads plans and tasks, and each step is
one transaction that re-checks its precondition: release only a held task with all dependencies DONE; block only a
DRAFT task. A crash or restart mid-DAG therefore loses nothing and applies nothing twice. Task-level recovery
(`orchidctl recover`) is unchanged.

## API (Execution API v1, additive)

| Request | Success | Document |
| --- | --- | --- |
| `POST /v1/plans` | `201` created, `200` replay of an identical submission (+ `Location`) | `plan` |
| `GET /v1/plans[?status=S]` | `200` | `plan_list` |
| `GET /v1/plans/{plan_id}` | `200` | `plan` |
| `POST /v1/plans/{plan_id}/actions` | `200` accepted, `409` refused | `plan_action_result` |
| `GET /v1/events?since=C&plan_id=P` | `200` | `event_page`: the plan's events and all of its tasks' events |

New error codes: `400 invalid_plan_submission` (the submission fails the schema) and `422 invalid_plan` (a hand-written
draft fails validation; the details list each problem). Repository errors are the same as for `POST /v1/tasks`.
`task_id` and `plan_id` cannot both be given on `/v1/events`.

**`plan_submission`**: `{schema_version, kind: "plan_submission", correlation_id, repo: {url, base_ref, base_sha?,
default_branch?}, objective, owner_notes?, max_nodes?, task_defaults: {risk?, prohibited_files, frozen_interfaces,
non_goals, required_tests, required_commit, required_report}, provider, budget, draft?, requested_by?}`.

- `correlation_id` is the idempotency key and derives the plan id (`plan-<slug>`).
- `provider` and `budget` are copied into every child task.

**`plan`**: `{plan_id, project_id, correlation_id, objective, status, status_reason, revision, approved_revision,
base_sha, summary, nodes[], warnings[], counts?, revisions[], created_at, updated_at}`.

- `nodes` are in topological order: `{id, title, description, acceptance, scope, depends_on, size, task_id?, state?,
  state_reason?, waiting_on?}`. The task fields appear once the current revision is approved; `waiting_on` lists the
  dependencies that are not DONE yet.
- `counts` is `{total, done, active, waiting, blocked}`.
- Each entry of `revisions` is `{revision, status, source: model|manual, created_at, decided_at, reason,
  generation_attempts, has_owner_notes}`.

**`plan_action_request`**: `{schema_version, kind: "plan_action_request", idempotency_key, action: approve|reject|revise,
revision, notes?, draft?}`.

- `revise` needs `notes` (sent back to the plan role) or `draft` (hand-written).
- `approve` and `reject` take no draft. `reject` keeps `notes` as its reason.
- A repeated `idempotency_key` replays the first result. The same key with a different request is `409
  idempotency_conflict`.

**`plan_action_result`**: `{action, plan_id, accepted, status, revision, reason?}`.

**Event `plan_status_changed`** (new in v1, additive): it has `plan_id` and **no `task_id`**. Its payload is
`{plan_id, revision, from, to, reason?, counts?}`. Consumers that do not know the type ignore it, as the v1
forward-compatibility rule requires. Every other event still has `task_id`.

**`task.plan`** (new optional field on `task`): `{plan_id, node_id, revision, depends_on[]}`, set on a plan's child
tasks. `depends_on` lists task ids.

## CLI

```
orchidctl plan create <file|-|json>                        # plan_submission -> plan
orchidctl plan show <plan_id>                              # plan
orchidctl plan list [--status S]                           # plan_list
orchidctl plan approve <plan_id> [--revision N] [--idempotency-key K]
orchidctl plan reject  <plan_id> [--revision N] [--reason R] [--idempotency-key K]
orchidctl plan revise  <plan_id> (--notes TEXT | --notes-file PATH|- | --draft FILE|-|JSON) [--revision N] [--idempotency-key K]
orchidctl plan events  <plan_id> [--since CURSOR]          # event_page
```

All of these accept `--json`, `--root` and `--db`. `--revision` defaults to the plan's current revision. A refused
action exits 4.

## Limits and open edges

- In pull-request integration mode, dependents do not build on their dependencies' unmerged work (see Release above).
- There is no plan-level cancel. Cancel the child tasks; the plan then shows BLOCKED.
- Plans and nodes are capped at 12 nodes and 20 scope entries per node.
- The planner's T3 thread is not tracked by remote-run recovery. A crash mid-generation fails the plan (see above)
  rather than reattaching to the thread.
- The read-only check after generation covers HEAD and the worktree status. It does not cover refs the planner might
  create in the mirror.
