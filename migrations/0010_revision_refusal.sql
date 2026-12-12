-- orchid-migration: 0010
-- requires: 0009
-- title: a queued revision can be refused
-- destructive: no

CREATE TABLE task_revisions_0010 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL,
    feedback TEXT NOT NULL,
    feedback_sha256 TEXT NOT NULL,
    requested_from_state TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'applied', 'refused')),
    applied_at TEXT,
    attempt_number INTEGER CHECK (attempt_number IS NULL OR attempt_number > 0),
    refused_at TEXT,
    refused_reason TEXT,
    UNIQUE (task_id, idempotency_key)
);
INSERT INTO task_revisions_0010(id, task_id, idempotency_key, feedback, feedback_sha256, requested_from_state,
                                requested_by, requested_at, status, applied_at, attempt_number)
SELECT id, task_id, idempotency_key, feedback, feedback_sha256, requested_from_state, requested_by, requested_at,
       status, applied_at, attempt_number
  FROM task_revisions;
DROP TABLE task_revisions;
ALTER TABLE task_revisions_0010 RENAME TO task_revisions;
CREATE INDEX idx_task_revisions_task ON task_revisions(task_id, status, id);
