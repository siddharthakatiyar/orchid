-- orchid-migration: 0003
-- requires: 0002
-- title: live provider availability tracker and PROVIDER_WAIT waits
-- destructive: no

-- One row per provider account: the tracker's current belief about whether it can be called.
-- ``retry_at`` is the provider-stated reset (NULL when unknown or for exhausted credits).
-- ``next_probe_at`` is when the reconciler may spend one probe; it is never earlier than
-- ``retry_at``. The journal of how the row got here is ``provider_probes`` plus the task events.
CREATE TABLE provider_availability (
    provider TEXT NOT NULL,
    account TEXT NOT NULL DEFAULT 'default',
    status TEXT NOT NULL CHECK (status IN (
        'available', 'limited', 'credits_exhausted', 'unknown'
    )),
    limit_kind TEXT CHECK (limit_kind IS NULL OR limit_kind IN (
        'rate_limit', 'usage_window', 'credits_exhausted'
    )),
    reason TEXT,
    source TEXT NOT NULL,
    retry_at TEXT,
    next_probe_at TEXT,
    last_probe_at TEXT,
    probe_count INTEGER NOT NULL DEFAULT 0 CHECK (probe_count >= 0),
    limit_count INTEGER NOT NULL DEFAULT 0 CHECK (limit_count >= 0),
    probing_since TEXT,
    last_observation_key TEXT,
    observed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (provider, account)
);

-- Every probe is recorded (reason, cost, result). A probe is written as 'started' before the
-- call, so a crash mid-probe leaves an auditable row that recovery marks 'abandoned'.
CREATE TABLE provider_probes (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    account TEXT NOT NULL,
    reason TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('started', 'ok', 'limited', 'failed', 'abandoned')),
    cost_usd REAL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    FOREIGN KEY (provider, account) REFERENCES provider_availability(provider, account)
);
CREATE INDEX idx_provider_probes_key ON provider_probes(provider, account, started_at, id);

-- Which PROVIDER_WAIT task waits on which provider account. A task is resumed once none of
-- its wait rows is still open.
CREATE TABLE provider_waits (
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    provider TEXT NOT NULL,
    account TEXT NOT NULL,
    created_at TEXT NOT NULL,
    released_at TEXT,
    release_reason TEXT,
    PRIMARY KEY (task_id, provider, account),
    FOREIGN KEY (provider, account) REFERENCES provider_availability(provider, account)
);
CREATE INDEX idx_provider_waits_open ON provider_waits(provider, account) WHERE released_at IS NULL;
