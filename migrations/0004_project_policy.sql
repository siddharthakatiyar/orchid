-- orchid-migration: 0004
-- requires: 0003
-- title: standing per-project execution policy and its append-only journal
-- destructive: no

-- At most one current standing policy per project. No row means "no standing policy": every
-- call keeps needing its own grant, exactly as before this migration. ``project_id`` is not a
-- foreign key on purpose: a policy may be written before the project's first task registers it.
CREATE TABLE project_policies (
    project_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL CHECK (version > 0),
    policy_json TEXT NOT NULL,
    policy_sha256 TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);

-- Every change, in order, with the full before and after documents. Immutable.
CREATE TABLE policy_journal (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('set', 'clear')),
    actor TEXT NOT NULL,
    reason TEXT,
    before_json TEXT,
    before_sha256 TEXT,
    after_json TEXT,
    after_sha256 TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_policy_journal_project ON policy_journal(project_id, sequence);

CREATE TRIGGER policy_journal_is_immutable_update
BEFORE UPDATE ON policy_journal
BEGIN
    SELECT RAISE(ABORT, 'policy_journal is append-only');
END;

CREATE TRIGGER policy_journal_is_immutable_delete
BEFORE DELETE ON policy_journal
BEGIN
    SELECT RAISE(ABORT, 'policy_journal is append-only');
END;
