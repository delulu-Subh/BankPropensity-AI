-- Add the intermediate deleting state without rewriting the immutable initial schema.
-- SQLite has no ALTER TABLE support for changing CHECK constraints, so rebuild the
-- model_runs table while preserving its rows and referenced table name.
PRAGMA foreign_keys = OFF;

BEGIN IMMEDIATE;

CREATE TABLE model_runs_new (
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
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'deleting', 'deleted')),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    deleted_at TEXT,
    UNIQUE (organization_id, id),
    FOREIGN KEY (organization_id, dataset_id)
        REFERENCES datasets(organization_id, id) ON DELETE RESTRICT
);

INSERT INTO model_runs_new (
    id, organization_id, dataset_id, created_by, champion_name, target_column,
    positive_label, object_key, artifact_sha256, metadata, metadata_schema_version,
    status, created_at, completed_at, deleted_at
)
SELECT
    id, organization_id, dataset_id, created_by, champion_name, target_column,
    positive_label, object_key, artifact_sha256, metadata, metadata_schema_version,
    status, created_at, completed_at, deleted_at
FROM model_runs;

DROP TABLE model_runs;
ALTER TABLE model_runs_new RENAME TO model_runs;

CREATE INDEX IF NOT EXISTS model_runs_org_created_idx
    ON model_runs(organization_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS model_runs_dataset_idx
    ON model_runs(organization_id, dataset_id, created_at DESC);

COMMIT;
PRAGMA foreign_keys = ON;
