-- Persistent per-model/per-dataset drift scans for scheduled tenant monitoring.
CREATE TABLE IF NOT EXISTS model_drift_monitor_runs (
    id TEXT PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^a-f0-9]*'),
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    registry_id TEXT NOT NULL,
    model_run_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    registry_version INTEGER NOT NULL CHECK (registry_version > 0),
    source_fingerprint TEXT NOT NULL CHECK (length(source_fingerprint) = 64 AND source_fingerprint NOT GLOB '*[^a-f0-9]*'),
    drift_status TEXT NOT NULL CHECK (drift_status IN ('low_drift_signal', 'moderate_drift_signal', 'high_drift_signal', 'insufficient_reference')),
    labels_available INTEGER NOT NULL CHECK (labels_available IN (0, 1)),
    report_json TEXT NOT NULL CHECK (length(report_json) <= 2097152),
    check_count INTEGER NOT NULL DEFAULT 1 CHECK (check_count > 0),
    created_at TEXT NOT NULL,
    last_checked_at TEXT NOT NULL,
    UNIQUE (organization_id, model_run_id, dataset_id),
    FOREIGN KEY (organization_id, registry_id)
        REFERENCES model_registry_versions(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, dataset_id)
        REFERENCES datasets(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS model_drift_monitor_org_status_idx
    ON model_drift_monitor_runs(organization_id, drift_status, last_checked_at DESC);
CREATE INDEX IF NOT EXISTS model_drift_monitor_model_history_idx
    ON model_drift_monitor_runs(organization_id, model_run_id, last_checked_at DESC);
