-- BankPropensity AI: SQLite schema for local development and automated testing.
-- Mirrors the PostgreSQL tenant/RBAC/job/outbox/idempotency/audit model.
-- NOTE: SQLite does not support PostgreSQL Row-Level Security; tenant isolation in
-- local/dev mode is enforced by application queries requiring organization_id.
-- Production MUST use PostgreSQL with RLS and FORCE ROW LEVEL SECURITY.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    checksum_sha256 TEXT NOT NULL CHECK (length(checksum_sha256) = 64),
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS organizations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 160),
    slug TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    disabled_at TEXT
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL CHECK (length(password_hash) >= 40),
    display_name TEXT NOT NULL CHECK (length(trim(display_name)) BETWEEN 1 AND 160),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    password_changed_at TEXT NOT NULL,
    last_login_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memberships (
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    role TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'analyst', 'viewer')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (organization_id, user_id)
);

CREATE INDEX IF NOT EXISTS memberships_user_idx ON memberships(user_id, organization_id);

CREATE TABLE IF NOT EXISTS datasets (
    id TEXT PRIMARY KEY CHECK (length(id) = 32),
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    created_by TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    filename TEXT NOT NULL CHECK (length(trim(filename)) BETWEEN 1 AND 255),
    extension TEXT NOT NULL CHECK (extension IN ('.csv', '.xlsx')),
    object_key TEXT NOT NULL CHECK (length(object_key) BETWEEN 1 AND 512),
    metadata TEXT NOT NULL DEFAULT '{}',
    metadata_schema_version INTEGER NOT NULL DEFAULT 2 CHECK (metadata_schema_version >= 1),
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    column_count INTEGER NOT NULL CHECK (column_count >= 0),
    size_bytes INTEGER NOT NULL DEFAULT 0 CHECK (size_bytes >= 0),
    sha256 TEXT,
    status TEXT NOT NULL CHECK (status IN ('uploading', 'ready', 'failed', 'deleting', 'deleted')),
    created_at TEXT NOT NULL,
    deleted_at TEXT,
    UNIQUE (organization_id, id)
);

CREATE INDEX IF NOT EXISTS datasets_org_created_idx
    ON datasets(organization_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS model_runs (
    id TEXT PRIMARY KEY CHECK (length(id) = 32),
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    dataset_id TEXT NOT NULL,
    created_by TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    champion_name TEXT,
    target_column TEXT,
    positive_label TEXT,
    object_key TEXT,
    artifact_sha256 TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    metadata_schema_version INTEGER NOT NULL DEFAULT 2 CHECK (metadata_schema_version >= 1),
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'deleted')),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    deleted_at TEXT,
    UNIQUE (organization_id, id),
    FOREIGN KEY (organization_id, dataset_id)
        REFERENCES datasets(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS model_runs_org_created_idx
    ON model_runs(organization_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS model_runs_dataset_idx
    ON model_runs(organization_id, dataset_id, created_at DESC);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    requested_by TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL CHECK (kind IN ('train', 'batch_score', 'report_pdf', 'metrics_xlsx')),
    dataset_id TEXT,
    model_run_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    progress INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    payload TEXT NOT NULL DEFAULT '{}',
    result TEXT NOT NULL DEFAULT '{}',
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 10),
    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0, 1)),
    worker_id TEXT,
    heartbeat_at TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    UNIQUE (organization_id, id),
    FOREIGN KEY (organization_id, dataset_id)
        REFERENCES datasets(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT,
    CHECK (
        (kind = 'train' AND dataset_id IS NOT NULL)
        OR (kind IN ('batch_score', 'report_pdf', 'metrics_xlsx') AND model_run_id IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS jobs_queue_idx ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS jobs_org_created_idx ON jobs(organization_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS job_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    job_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('job_enqueued')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'dispatched', 'dead')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_error TEXT,
    available_at TEXT NOT NULL,
    dispatched_at TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (organization_id, job_id)
        REFERENCES jobs(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS job_outbox_pending_idx ON job_outbox(status, available_at);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL CHECK (length(trim(idempotency_key)) BETWEEN 1 AND 128),
    request_sha256 TEXT NOT NULL CHECK (length(request_sha256) = 64),
    job_id TEXT,
    response_json TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (organization_id, user_id, idempotency_key),
    FOREIGN KEY (organization_id, job_id)
        REFERENCES jobs(organization_id, id) ON DELETE RESTRICT,
    CHECK (expires_at > created_at)
);

CREATE INDEX IF NOT EXISTS idempotency_expiry_idx ON idempotency_keys(expires_at);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    actor_user_id TEXT REFERENCES users(id) ON DELETE RESTRICT,
    action TEXT NOT NULL CHECK (length(trim(action)) BETWEEN 1 AND 120),
    resource_type TEXT NOT NULL CHECK (length(trim(resource_type)) BETWEEN 1 AND 64),
    resource_id TEXT,
    outcome TEXT NOT NULL DEFAULT 'success' CHECK (outcome IN ('success', 'denied', 'failure')),
    request_id TEXT,
    source_ip TEXT,
    details TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS audit_events_org_created_idx
    ON audit_events(organization_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS audit_events_resource_idx
    ON audit_events(organization_id, resource_type, resource_id);

-- Enforce append-only semantics on audit_events at the database layer too.
CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;
