-- orchid-migration: 0011
-- requires: 0010
-- title: durable drive incidents and work selection indexes
-- destructive: no

-- Keys are a task id or a reserved :plans or :waits supervisor component.
CREATE TABLE drive_incidents (
    subject TEXT PRIMARY KEY,
    version INTEGER,
    cause TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0),
    first_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    retry_at TEXT NOT NULL,
    progress_at TEXT,
    escalated INTEGER NOT NULL DEFAULT 0 CHECK (escalated IN (0, 1))
);
CREATE INDEX idx_tasks_by_state ON tasks(state, created_at, id);
CREATE INDEX idx_drive_cancels ON task_cancellations(task_id) WHERE status = 'pending';
CREATE INDEX idx_drive_retries ON task_retries(task_id) WHERE status = 'pending';
CREATE INDEX idx_drive_revisions ON task_revisions(task_id) WHERE status = 'pending';
