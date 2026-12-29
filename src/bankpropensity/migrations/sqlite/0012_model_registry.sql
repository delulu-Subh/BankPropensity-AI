-- Tenant-scoped model registry with one production version per dataset/target/task.
CREATE TABLE IF NOT EXISTS model_registry_versions (
    id TEXT PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^a-f0-9]*'),
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    registry_key TEXT NOT NULL CHECK (length(registry_key) = 64 AND registry_key NOT GLOB '*[^a-f0-9]*'),
    model_run_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    lifecycle_state TEXT NOT NULL CHECK (lifecycle_state IN ('registered', 'approved', 'production', 'retired')),
    created_by TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    approved_by TEXT REFERENCES users(id) ON DELETE RESTRICT,
    promoted_by TEXT REFERENCES users(id) ON DELETE RESTRICT,
    rollback_from_model_run_id TEXT,
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL,
    approved_at TEXT,
    promoted_at TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (organization_id, id),
    UNIQUE (organization_id, registry_key, version),
    UNIQUE (organization_id, model_run_id),
    FOREIGN KEY (organization_id, model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, rollback_from_model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS model_registry_one_production_idx
    ON model_registry_versions(organization_id, registry_key)
    WHERE lifecycle_state = 'production';
CREATE INDEX IF NOT EXISTS model_registry_history_idx
    ON model_registry_versions(organization_id, registry_key, version DESC);

CREATE TABLE IF NOT EXISTS model_registry_events (
    id TEXT PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^a-f0-9]*'),
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    registry_id TEXT NOT NULL,
    model_run_id TEXT NOT NULL,
    actor_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    action TEXT NOT NULL CHECK (action IN ('registered', 'approved', 'promoted', 'superseded', 'rollback', 'retired')),
    from_state TEXT,
    to_state TEXT NOT NULL CHECK (to_state IN ('registered', 'approved', 'production', 'retired')),
    note TEXT NOT NULL CHECK (length(note) BETWEEN 8 AND 500),
    created_at TEXT NOT NULL,
    UNIQUE (organization_id, id),
    FOREIGN KEY (organization_id, registry_id)
        REFERENCES model_registry_versions(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS model_registry_events_history_idx
    ON model_registry_events(organization_id, registry_id, created_at DESC, id DESC);

CREATE TRIGGER IF NOT EXISTS model_registry_events_no_update
BEFORE UPDATE ON model_registry_events
BEGIN
    SELECT RAISE(ABORT, 'model_registry_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS model_registry_events_no_delete
BEFORE DELETE ON model_registry_events
BEGIN
    SELECT RAISE(ABORT, 'model_registry_events is append-only');
END;
