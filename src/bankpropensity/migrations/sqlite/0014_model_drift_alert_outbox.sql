-- Durable, tenant-scoped delivery queue for external model-drift notifications.
CREATE TABLE IF NOT EXISTS model_drift_alert_outbox (
    id TEXT PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^a-f0-9]*'),
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    model_run_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    source_fingerprint TEXT NOT NULL CHECK (length(source_fingerprint) = 64 AND source_fingerprint NOT GLOB '*[^a-f0-9]*'),
    drift_status TEXT NOT NULL CHECK (drift_status IN ('moderate_drift_signal', 'high_drift_signal')),
    payload_json TEXT NOT NULL CHECK (length(payload_json) <= 16384),
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'sending', 'delivered', 'dead')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at TEXT NOT NULL,
    lease_expires_at TEXT,
    last_attempt_at TEXT,
    delivered_at TEXT,
    last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 120),
    created_at TEXT NOT NULL,
    UNIQUE (organization_id, id),
    UNIQUE (organization_id, model_run_id, dataset_id, source_fingerprint, drift_status),
    FOREIGN KEY (organization_id, model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, dataset_id)
        REFERENCES datasets(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS model_drift_alert_outbox_pending_idx
    ON model_drift_alert_outbox(organization_id, state, next_attempt_at, created_at);
