-- Persistent per-model/per-dataset drift scans for scheduled tenant monitoring.
CREATE TABLE model_drift_monitor_runs (
    id char(32) PRIMARY KEY CHECK (id ~ '^[a-f0-9]{32}$'),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    registry_id char(32) NOT NULL,
    model_run_id char(32) NOT NULL,
    dataset_id char(32) NOT NULL,
    registry_version integer NOT NULL CHECK (registry_version > 0),
    source_fingerprint char(64) NOT NULL CHECK (source_fingerprint ~ '^[a-f0-9]{64}$'),
    drift_status text NOT NULL CHECK (drift_status IN ('low_drift_signal', 'moderate_drift_signal', 'high_drift_signal', 'insufficient_reference')),
    labels_available boolean NOT NULL,
    report_json jsonb NOT NULL CHECK (pg_column_size(report_json) <= 2097152),
    check_count integer NOT NULL DEFAULT 1 CHECK (check_count > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    last_checked_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, model_run_id, dataset_id),
    FOREIGN KEY (organization_id, registry_id)
        REFERENCES model_registry_versions(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, dataset_id)
        REFERENCES datasets(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX model_drift_monitor_org_status_idx
    ON model_drift_monitor_runs(organization_id, drift_status, last_checked_at DESC);
CREATE INDEX model_drift_monitor_model_history_idx
    ON model_drift_monitor_runs(organization_id, model_run_id, last_checked_at DESC);

ALTER TABLE model_drift_monitor_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE model_drift_monitor_runs FORCE ROW LEVEL SECURITY;
CREATE POLICY model_drift_monitor_tenant_policy ON model_drift_monitor_runs
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

GRANT SELECT, INSERT, UPDATE ON model_drift_monitor_runs TO bankpropensity_web_runtime;
