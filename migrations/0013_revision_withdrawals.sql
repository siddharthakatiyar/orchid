-- orchid-migration: 0013
-- requires: 0012
-- title: stop a specific revision even if its request arrives late
-- destructive: no

CREATE TABLE revision_withdrawals (
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    revision_key TEXT NOT NULL,
    withdrawn_at TEXT NOT NULL,
    PRIMARY KEY (task_id, revision_key)
);
