-- Durable, tenant-scoped delivery queue for external model-drift notifications.
CREATE TABLE model_drift_alert_outbox (
    id char(32) PRIMARY KEY CHECK (id ~ '^[a-f0-9]{32}$'),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    model_run_id char(32) NOT NULL,
    dataset_id char(32) NOT NULL,
    source_fingerprint char(64) NOT NULL CHECK (source_fingerprint ~ '^[a-f0-9]{64}$'),
    drift_status text NOT NULL CHECK (drift_status IN ('moderate_drift_signal', 'high_drift_signal')),
    payload_json jsonb NOT NULL CHECK (pg_column_size(payload_json) <= 16384),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'sending', 'delivered', 'dead')),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    lease_expires_at timestamptz,
    last_attempt_at timestamptz,
    delivered_at timestamptz,
    last_error text CHECK (length(last_error) <= 120),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, id),
    UNIQUE (organization_id, model_run_id, dataset_id, source_fingerprint, drift_status),
    FOREIGN KEY (organization_id, model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, dataset_id)
        REFERENCES datasets(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX model_drift_alert_outbox_pending_idx
    ON model_drift_alert_outbox(organization_id, state, next_attempt_at, created_at)
    WHERE state IN ('pending', 'sending');

ALTER TABLE model_drift_alert_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE model_drift_alert_outbox FORCE ROW LEVEL SECURITY;
CREATE POLICY model_drift_alert_outbox_tenant_policy ON model_drift_alert_outbox
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

GRANT SELECT, INSERT, UPDATE ON model_drift_alert_outbox
    TO bankpropensity_monitor_runtime;
