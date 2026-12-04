-- orchid-migration: 0005
-- requires: 0004
-- title: revise intake, per-task hold and the Execution API action idempotency ledger
-- destructive: no

-- Intake for the `revise` action. The API only inserts a `pending` row; the supervisor reconciles it into
-- a new attempt (status `applied`, `attempt_number` set). `feedback` is untrusted operator text.
CREATE TABLE task_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL,
    feedback TEXT NOT NULL,
    feedback_sha256 TEXT NOT NULL,
    requested_from_state TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'applied')),
    applied_at TEXT,
    attempt_number INTEGER CHECK (attempt_number IS NULL OR attempt_number > 0),
    UNIQUE (task_id, idempotency_key)
);
CREATE INDEX idx_task_revisions_task ON task_revisions(task_id, status, id);

-- One row per paused task. No row means the task is schedulable. Orthogonal to the task state and to the
-- global control mode (PAUSED/STOPPED).
CREATE TABLE task_holds (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE RESTRICT,
    reason TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Accepted Execution API actions (revise, pause, resume), keyed by (task, idempotency_key). A replay with the
-- same request digest returns the stored result and changes nothing; a different digest is a conflict.
CREATE TABLE api_action_ledger (
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL,
    action TEXT NOT NULL,
    request_sha256 TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, idempotency_key)
);
