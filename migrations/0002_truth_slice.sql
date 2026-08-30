-- orchid-migration: 0002
-- requires: 0001
-- title: durable autonomous truth-slice journal
-- destructive: no

CREATE TABLE supervisor_actions (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL CHECK (kind IN (
        'ACCEPT_TASK', 'DISPATCH_IMPLEMENTER', 'DISPATCH_REVIEWER',
        'RUN_VERIFICATION', 'REQUEST_REVISION', 'APPROVE_INTEGRATION',
        'INTEGRATE', 'MARK_DONE', 'BLOCK_TASK', 'UNBLOCK_TASK', 'FAIL_TASK'
    )),
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    candidate_sha TEXT,
    reason_code TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK (status IN ('planned', 'applied', 'failed')),
    created_at TEXT NOT NULL,
    applied_at TEXT
);
CREATE INDEX idx_supervisor_actions_task ON supervisor_actions(task_id, created_at, id);

CREATE TABLE supervisor_artifacts (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL,
    stage TEXT NOT NULL,
    git_sha TEXT,
    sha256 TEXT,
    path TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    CHECK (git_sha IS NOT NULL OR sha256 IS NOT NULL)
);
CREATE INDEX idx_supervisor_artifacts_task ON supervisor_artifacts(task_id, created_at, id);

CREATE TABLE supervisor_worktrees (
    execution_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    role TEXT NOT NULL CHECK (role IN ('implement', 'revise', 'review', 'integration')),
    branch TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL UNIQUE,
    base_sha TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'retained', 'retired')),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_supervisor_worktrees_task ON supervisor_worktrees(task_id, created_at);

CREATE TABLE supervisor_test_results (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    stage TEXT NOT NULL CHECK (stage IN ('candidate', 'integration')),
    candidate_sha TEXT NOT NULL,
    test_id TEXT NOT NULL,
    command_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'succeeded', 'failed', 'timed_out', 'cancelled', 'start_failed'
    )),
    exit_code INTEGER,
    duration_seconds REAL NOT NULL,
    stdout_path TEXT NOT NULL,
    stdout_sha256 TEXT NOT NULL,
    stderr_path TEXT NOT NULL,
    stderr_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(task_id, stage, candidate_sha, test_id)
);
CREATE INDEX idx_supervisor_tests_task ON supervisor_test_results(task_id, created_at, id);

CREATE TABLE integration_results (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    candidate_sha TEXT NOT NULL,
    previous_default_sha TEXT NOT NULL,
    integrated_sha TEXT,
    rebase_status TEXT NOT NULL,
    tests_passed INTEGER NOT NULL CHECK (tests_passed IN (0, 1)),
    fast_forwarded INTEGER NOT NULL CHECK (fast_forwarded IN (0, 1)),
    default_head_verified INTEGER NOT NULL CHECK (default_head_verified IN (0, 1)),
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE(task_id, candidate_sha)
);
CREATE INDEX idx_integration_results_task ON integration_results(task_id, created_at, id);

CREATE TABLE control_state (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    mode TEXT NOT NULL CHECK (mode IN ('RUNNING', 'PAUSED', 'STOPPED')),
    reason TEXT,
    updated_at TEXT NOT NULL
);
INSERT INTO control_state(singleton, mode, reason, updated_at)
VALUES (1, 'RUNNING', NULL, '1970-01-01T00:00:00Z');

CREATE TABLE control_events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    mode TEXT NOT NULL CHECK (mode IN ('RUNNING', 'PAUSED', 'STOPPED')),
    reason TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE integration_lock (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    owner_id TEXT NOT NULL,
    acquired_at TEXT NOT NULL
);
