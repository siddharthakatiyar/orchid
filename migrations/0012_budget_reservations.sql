-- orchid-migration: 0012
-- requires: 0011
-- title: durable provider spend reservations
-- destructive: no

-- A bound remains held until the matching provider report is committed, even across a UTC midnight.
CREATE TABLE budget_reservations (
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    invocation_id TEXT NOT NULL,
    bound_usd REAL NOT NULL CHECK (bound_usd > 0),
    reserved_at TEXT NOT NULL,
    settled_at TEXT,
    PRIMARY KEY (task_id, invocation_id)
);
CREATE INDEX idx_budget_pending ON budget_reservations(task_id) WHERE settled_at IS NULL;
CREATE INDEX idx_budget_events ON events(task_id,created_at) WHERE event_type='cost_recorded';
