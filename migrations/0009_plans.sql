-- orchid-migration: 0009
-- requires: 0008
-- title: planner (an objective decomposed into a DAG of tasks, approved by the owner)
-- destructive: no

-- A plan is an objective for one project, decomposed into a small DAG of tickets (docs/PLANNER.md). The API writes the
-- plan and the owner's decisions; the supervisor loop generates drafts (the `plan` role), releases tasks whose
-- dependencies are DONE, holds the dependents of a failed task and rolls the plan's status up. `status` is the
-- plan's current status; each draft is one row of `plan_revisions`. Nothing executes before a revision is approved.
CREATE TABLE plans (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    correlation_id TEXT NOT NULL UNIQUE,
    submission_json TEXT NOT NULL,
    submission_sha256 TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'GENERATING', 'DRAFT', 'REJECTED', 'FAILED', 'APPROVED', 'RUNNING', 'BLOCKED', 'DONE'
    )),
    status_reason TEXT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    approved_revision INTEGER,
    version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_plans_status ON plans(status);

-- One draft per revision. `source` says who wrote it: the `plan` role (`model`) or a person (`manual`). `owner_notes`
-- is the owner's text that asked for it (untrusted data for the plan role); `generation_attempts` counts plan-role
-- runs (the first plus at most one retry with the validation error), durable so a restart never runs a third.
CREATE TABLE plan_revisions (
    plan_id TEXT NOT NULL REFERENCES plans(id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    source TEXT NOT NULL CHECK (source IN ('model', 'manual')),
    status TEXT NOT NULL CHECK (status IN ('generating', 'draft', 'approved', 'rejected', 'superseded', 'failed')),
    owner_notes TEXT,
    draft_json TEXT,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    reason TEXT,
    generation_attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    PRIMARY KEY (plan_id, revision)
);

-- The task each node of the approved revision became (`task_id` is `<plan_id>-<node_id>`). Its edges are the
-- ordinary `task_dependencies` rows (migration 0001), written in the same transaction as the tasks. A plan task is
-- created DRAFT and held: the supervisor does not accept it until the executor sets `released_at` (every dependency
-- DONE, its base chosen). `hold_reason` says why a held task cannot be released yet (a dependency failed, or its
-- dependencies' work is not on the integration branch); NULL while it simply waits.
CREATE TABLE plan_tasks (
    plan_id TEXT NOT NULL REFERENCES plans(id) ON DELETE RESTRICT,
    node_id TEXT NOT NULL,
    task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL,
    released_at TEXT,
    hold_reason TEXT,
    PRIMARY KEY (plan_id, node_id)
);

-- The owner's plan actions (approve, reject, revise), keyed like `api_action_ledger`: a replay of the same key and
-- body returns the recorded result and writes nothing; the same key with another body is a conflict.
CREATE TABLE plan_action_ledger (
    plan_id TEXT NOT NULL REFERENCES plans(id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL,
    action TEXT NOT NULL,
    request_sha256 TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (plan_id, idempotency_key)
);
