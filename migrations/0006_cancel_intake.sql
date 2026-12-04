-- orchid-migration: 0006
-- requires: 0005
-- title: cancel intake for the Execution API
-- destructive: no

-- Intake for the `cancel` action. The API only inserts a `pending` row (and a `cancel_requested` event); the
-- supervisor applies it (`applied`: the task is now CANCELLED) or refuses it (`refused`: the transition table
-- has no edge, e.g. the task reached DONE first) and records the outcome here.
CREATE TABLE task_cancellations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL,
    reason TEXT,
    requested_by TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'applied', 'refused')),
    resolved_at TEXT,
    result_reason TEXT,
    UNIQUE (task_id, idempotency_key)
);
CREATE INDEX idx_task_cancellations_pending ON task_cancellations(task_id, status, id);
