-- orchid-migration: 0007
-- requires: 0006
-- title: retry intake for the Execution API
-- destructive: no

-- Intake for the owner's `retry` action on a BLOCKED or RETRYABLE task. The API only inserts a `pending` row (and a
-- `retry_requested` event); the supervisor applies it (`applied`: BLOCKED/RETRYABLE -> READY through the transition
-- table) or refuses it (`refused`: the task left those states first, or the table has no edge) and records the outcome.
CREATE TABLE task_retries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL,
    reason TEXT,
    requested_from_state TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'applied', 'refused')),
    resolved_at TEXT,
    result_reason TEXT,
    UNIQUE (task_id, idempotency_key)
);
CREATE INDEX idx_task_retries_pending ON task_retries(task_id, status, id);
