-- Add target-free unsupervised analysis to the durable job queue.
-- SQLite cannot alter a table CHECK constraint in place, so rebuild jobs and
-- its direct outbox child while preserving all existing job/outbox records.
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TABLE jobs_new (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    requested_by TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL CHECK (
        kind IN (
            'train',
            'batch_score',
            'report_pdf',
            'metrics_xlsx',
            'unsupervised_analysis',
            'time_series_forecast'
        )
    ),
    dataset_id TEXT,
    model_run_id TEXT,
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')
    ),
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
        (kind IN ('train', 'unsupervised_analysis', 'time_series_forecast') AND dataset_id IS NOT NULL)
        OR (kind IN ('batch_score', 'report_pdf', 'metrics_xlsx') AND model_run_id IS NOT NULL)
    )
);

INSERT INTO jobs_new (
    id, organization_id, requested_by, kind, dataset_id, model_run_id, status,
    progress, payload, result, attempt_count, max_attempts, cancel_requested,
    worker_id, heartbeat_at, error_code, error_message, created_at, started_at,
    completed_at
)
SELECT
    id, organization_id, requested_by, kind, dataset_id, model_run_id, status,
    progress, payload, result, attempt_count, max_attempts, cancel_requested,
    worker_id, heartbeat_at, error_code, error_message, created_at, started_at,
    completed_at
FROM jobs;

CREATE TABLE job_outbox_new (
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

INSERT INTO job_outbox_new (
    id, organization_id, job_id, event_type, status, attempt_count,
    last_error, available_at, dispatched_at, created_at
)
SELECT
    id, organization_id, job_id, event_type, status, attempt_count,
    last_error, available_at, dispatched_at, created_at
FROM job_outbox;

DROP TABLE job_outbox;
DROP TABLE jobs;

ALTER TABLE jobs_new RENAME TO jobs;
ALTER TABLE job_outbox_new RENAME TO job_outbox;

CREATE INDEX IF NOT EXISTS jobs_queue_idx ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS jobs_org_created_idx
    ON jobs(organization_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS jobs_stale_heartbeat_idx
    ON jobs(status, heartbeat_at) WHERE status = 'running';
CREATE INDEX IF NOT EXISTS job_outbox_pending_idx ON job_outbox(status, available_at);
CREATE INDEX IF NOT EXISTS jobs_export_lookup_idx
    ON jobs(organization_id, status, json_extract(result, '$.export_id'));

COMMIT;
PRAGMA foreign_keys = ON;
