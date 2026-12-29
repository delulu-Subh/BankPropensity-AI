-- Tenant-scoped model registry with one production version per dataset/target/task.
CREATE TABLE model_registry_versions (
    id char(32) PRIMARY KEY CHECK (id ~ '^[a-f0-9]{32}$'),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    registry_key char(64) NOT NULL CHECK (registry_key ~ '^[a-f0-9]{64}$'),
    model_run_id char(32) NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    lifecycle_state text NOT NULL CHECK (lifecycle_state IN ('registered', 'approved', 'production', 'retired')),
    created_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    approved_by uuid REFERENCES users(id) ON DELETE RESTRICT,
    promoted_by uuid REFERENCES users(id) ON DELETE RESTRICT,
    rollback_from_model_run_id char(32),
    notes text NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at timestamptz NOT NULL DEFAULT now(),
    approved_at timestamptz,
    promoted_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, id),
    UNIQUE (organization_id, registry_key, version),
    UNIQUE (organization_id, model_run_id),
    FOREIGN KEY (organization_id, model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, rollback_from_model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX model_registry_one_production_idx
    ON model_registry_versions(organization_id, registry_key)
    WHERE lifecycle_state = 'production';
CREATE INDEX model_registry_history_idx
    ON model_registry_versions(organization_id, registry_key, version DESC);

CREATE TABLE model_registry_events (
    id char(32) PRIMARY KEY CHECK (id ~ '^[a-f0-9]{32}$'),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    registry_id char(32) NOT NULL,
    model_run_id char(32) NOT NULL,
    actor_user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    action text NOT NULL CHECK (action IN ('registered', 'approved', 'promoted', 'superseded', 'rollback', 'retired')),
    from_state text,
    to_state text NOT NULL CHECK (to_state IN ('registered', 'approved', 'production', 'retired')),
    note text NOT NULL CHECK (length(note) BETWEEN 8 AND 500),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, id),
    FOREIGN KEY (organization_id, registry_id)
        REFERENCES model_registry_versions(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, model_run_id)
        REFERENCES model_runs(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX model_registry_events_history_idx
    ON model_registry_events(organization_id, registry_id, created_at DESC, id DESC);

ALTER TABLE model_registry_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE model_registry_versions FORCE ROW LEVEL SECURITY;
CREATE POLICY model_registry_versions_tenant_policy ON model_registry_versions
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

ALTER TABLE model_registry_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE model_registry_events FORCE ROW LEVEL SECURITY;
CREATE POLICY model_registry_events_tenant_policy ON model_registry_events
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

REVOKE UPDATE, DELETE, TRUNCATE ON model_registry_events FROM PUBLIC;
DO $
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bankpropensity_web_runtime') THEN
        RAISE EXCEPTION 'bankpropensity_web_runtime must exist before model registry migration.';
    END IF;
END
$;

-- The web runtime can operate the organization registry; workers receive no registry grants.
GRANT SELECT, INSERT, UPDATE ON model_registry_versions TO bankpropensity_web_runtime;
GRANT SELECT, INSERT ON model_registry_events TO bankpropensity_web_runtime;
