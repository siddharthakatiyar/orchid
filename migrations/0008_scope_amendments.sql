-- orchid-migration: 0008
-- requires: 0007
-- title: scope amendments (owned_files widened by a recorded decision)
-- destructive: no

-- A worker (or a scope failure) asks to add paths to a task's `owned_files`. One row per candidate execution
-- (`UNIQUE (task_id, execution_id)` makes the supervisor's creation idempotent across restarts). The supervisor
-- decides: `approved`/`denied` by the standing policy, or `pending` for the owner. The owner's answer arrives as
-- *intake* (`owner_decision`, written by the API) and the supervisor applies it (`approved`/`denied`, decided_by
-- `operator`). Approved paths widen the task's effective `owned_files` durably; the stored contract never changes.
CREATE TABLE scope_amendments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    execution_id TEXT NOT NULL,
    candidate_sha TEXT,
    source TEXT NOT NULL CHECK (source IN ('explicit', 'implicit')),
    paths_json TEXT NOT NULL,
    unmatched_json TEXT NOT NULL DEFAULT '[]',
    reason TEXT,
    requested_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'denied')),
    decided_by TEXT CHECK (decided_by IN ('policy', 'operator')),
    decision_rule TEXT,
    decision_reason TEXT,
    path_decisions_json TEXT NOT NULL DEFAULT '{}',
    decided_at TEXT,
    owner_decision TEXT CHECK (owner_decision IN ('approve', 'reject')),
    owner_key TEXT,
    owner_reason TEXT,
    owner_decided_at TEXT,
    UNIQUE (task_id, execution_id)
);
CREATE INDEX idx_scope_amendments_task ON scope_amendments(task_id, status, id);
