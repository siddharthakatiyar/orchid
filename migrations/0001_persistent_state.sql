-- orchid-migration: 0001
-- requires: none
-- title: persistent state layer
-- destructive: no

CREATE TABLE projects (
    id TEXT PRIMARY KEY,
    repo_path TEXT NOT NULL,
    default_branch TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    title TEXT NOT NULL,
    contract_json TEXT NOT NULL DEFAULT '{}',
    base_sha TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'DRAFT' CHECK (state IN (
        'DRAFT', 'READY', 'RUNNING', 'SELF_TEST', 'REVIEW', 'INTEGRATION',
        'DONE', 'PROVIDER_WAIT', 'RETRYABLE', 'BLOCKED', 'ESCALATED', 'CANCELLED'
    )),
    state_reason TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    max_retries INTEGER NOT NULL DEFAULT 3 CHECK (max_retries >= 0),
    claimed_by TEXT,
    claimed_at TEXT,
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_tasks_project_state ON tasks(project_id, state);

CREATE TABLE task_dependencies (
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    depends_on_task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, depends_on_task_id),
    CHECK (task_id <> depends_on_task_id)
);
CREATE INDEX idx_task_dependencies_parent ON task_dependencies(depends_on_task_id);

CREATE TABLE task_attempts (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    attempt_number INTEGER NOT NULL CHECK (attempt_number > 0),
    worker_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'RUNNING', 'COMPLETED', 'RETRYABLE', 'PROVIDER_WAIT', 'BLOCKED',
        'ESCALATED', 'CANCELLED'
    )),
    retry_number INTEGER NOT NULL CHECK (retry_number >= 0),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE(task_id, attempt_number)
);
CREATE INDEX idx_task_attempts_task ON task_attempts(task_id, attempt_number);

CREATE TABLE executions (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    task_attempt_id TEXT NOT NULL REFERENCES task_attempts(id) ON DELETE RESTRICT,
    execution_number INTEGER NOT NULL CHECK (execution_number > 0),
    role TEXT NOT NULL,
    status TEXT NOT NULL,
    provider TEXT,
    provider_org TEXT,
    model TEXT,
    external_id TEXT,
    input_sha TEXT,
    output_sha TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE(task_attempt_id, execution_number),
    UNIQUE(task_id, external_id)
);
CREATE INDEX idx_executions_task ON executions(task_id, started_at);

CREATE TABLE reviews (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    execution_id TEXT REFERENCES executions(id) ON DELETE RESTRICT,
    candidate_sha TEXT,
    verdict TEXT NOT NULL CHECK (verdict IN (
        'APPROVED', 'CHANGES_REQUESTED', 'REJECTED', 'BLOCKED'
    )),
    blocking_count INTEGER NOT NULL DEFAULT 0 CHECK (blocking_count >= 0),
    findings_json TEXT NOT NULL DEFAULT '[]',
    reviewer_org TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_reviews_task ON reviews(task_id, created_at);

CREATE TABLE locks (
    id TEXT PRIMARY KEY,
    resource_key TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    owner_id TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    released_at TEXT,
    release_reason TEXT
);
CREATE UNIQUE INDEX idx_locks_active_resource
    ON locks(resource_key) WHERE released_at IS NULL;
CREATE UNIQUE INDEX idx_locks_active_task
    ON locks(task_id) WHERE released_at IS NULL;

CREATE TABLE events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    task_id TEXT REFERENCES tasks(id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL,
    from_state TEXT,
    to_state TEXT,
    actor TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_events_task_sequence ON events(task_id, sequence);

CREATE TRIGGER events_are_immutable_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;

CREATE TRIGGER events_are_immutable_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;
