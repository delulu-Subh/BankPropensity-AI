-- BankPropensity AI: canonical PostgreSQL tenant, RBAC, job, outbox, idempotency, and audit schema.
-- Run as a migration owner (never the runtime application role).
-- The runtime login role must inherit bankpropensity_runtime and MUST NOT have BYPASSRLS.
-- Every tenant-scoped transaction MUST execute:
--   SELECT set_config('app.current_org_id', '<org-uuid>', true);
-- Identity/login queries set app.current_user_id or run via SECURITY DEFINER functions below.

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS citext;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version text PRIMARY KEY,
    checksum_sha256 char(64) NOT NULL CHECK (checksum_sha256 ~ '^[a-f0-9]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE organizations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 160),
    slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    disabled_at timestamptz
);

CREATE TABLE users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email citext NOT NULL UNIQUE CHECK (length(email) BETWEEN 3 AND 320),
    password_hash text NOT NULL CHECK (length(password_hash) >= 40),
    display_name text NOT NULL CHECK (length(trim(display_name)) BETWEEN 1 AND 160),
    is_active boolean NOT NULL DEFAULT true,
    password_changed_at timestamptz NOT NULL DEFAULT now(),
    last_login_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memberships (
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    role text NOT NULL CHECK (role IN ('owner', 'admin', 'analyst', 'viewer')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (organization_id, user_id)
);

CREATE INDEX memberships_user_idx ON memberships(user_id, organization_id);

CREATE TABLE datasets (
    id char(32) NOT NULL CHECK (id ~ '^[a-f0-9]{32}$'),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    created_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    filename text NOT NULL CHECK (length(trim(filename)) BETWEEN 1 AND 255),
    extension text NOT NULL CHECK (extension IN ('.csv', '.xlsx')),
    object_key text NOT NULL CHECK (length(object_key) BETWEEN 1 AND 512),
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (pg_column_size(metadata) <= 2097152),
    metadata_schema_version integer NOT NULL DEFAULT 2 CHECK (metadata_schema_version >= 1),
    row_count bigint NOT NULL CHECK (row_count >= 0),
    column_count integer NOT NULL CHECK (column_count >= 0),
    size_bytes bigint NOT NULL DEFAULT 0 CHECK (size_bytes >= 0),
    sha256 char(64) CHECK (sha256 IS NULL OR sha256 ~ '^[a-f0-9]{64}$'),
    status text NOT NULL CHECK (status IN ('uploading', 'ready', 'failed', 'deleting', 'deleted')),
    created_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    PRIMARY KEY (id),
    UNIQUE (organization_id, id)
);

CREATE INDEX datasets_org_created_idx
    ON datasets(organization_id, created_at DESC, id DESC)
    WHERE deleted_at IS NULL;

CREATE TABLE model_runs (
    id char(32) NOT NULL CHECK (id ~ '^[a-f0-9]{32}$'),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    dataset_id char(32) NOT NULL,
    created_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    champion_name text,
    target_column text,
    positive_label text,
    object_key text CHECK (object_key IS NULL OR length(object_key) BETWEEN 1 AND 512),
    artifact_sha256 char(64) CHECK (artifact_sha256 IS NULL OR artifact_sha256 ~ '^[a-f0-9]{64}$'),
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (pg_column_size(metadata) <= 2097152),
    metadata_schema_version integer NOT NULL DEFAULT 2 CHECK (metadata_schema_version >= 1),
    status text NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'deleted')),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    deleted_at timestamptz,
    PRIMARY KEY (id),
    UNIQUE (organization_id, id),
    FOREIGN KEY (organization_id, dataset_id)
        REFERENCES datasets(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX model_runs_org_created_idx
    ON model_runs(organization_id, created_at DESC, id DESC)
    WHERE deleted_at IS NULL;
CREATE INDEX model_runs_dataset_idx
    ON model_runs(organization_id, dataset_id, created_at DESC);

-- Enforceable typed foreign keys instead of an unconstrained polymorphic resource_id.
CREATE TABLE jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    requested_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    kind text NOT NULL CHECK (kind IN ('train', 'batch_score', 'report_pdf', 'metrics_xlsx')),
    dataset_id char(32),
    model_run_id char(32),
    status text NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    progress smallint NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (pg_column_size(payload) <= 1048576),
    result jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (pg_column_size(result) <= 1048576),
    attempt_count smallint NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts smallint NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 10),
    cancel_requested boolean NOT NULL DEFAULT false,
    worker_id text,
    heartbeat_at timestamptz,
    error_code text CHECK (error_code IS NULL OR length(error_code) <= 80),
    error_message text CHECK (error_message IS NULL OR length(error_message) <= 500),
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    completed_at timestamptz,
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

CREATE INDEX jobs_queue_idx ON jobs(status, created_at)
    WHERE status IN ('queued', 'running');
CREATE INDEX jobs_org_created_idx ON jobs(organization_id, created_at DESC, id DESC);

-- Transactional outbox to avoid DB-commit / queue-enqueue race conditions.
CREATE TABLE job_outbox (
    id bigserial PRIMARY KEY,
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    job_id uuid NOT NULL,
    event_type text NOT NULL CHECK (event_type IN ('job_enqueued')),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'dispatched', 'dead')),
    attempt_count smallint NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_error text CHECK (last_error IS NULL OR length(last_error) <= 500),
    available_at timestamptz NOT NULL DEFAULT now(),
    dispatched_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (organization_id, job_id)
        REFERENCES jobs(organization_id, id) ON DELETE RESTRICT
);

CREATE INDEX job_outbox_pending_idx ON job_outbox(status, available_at)
    WHERE status = 'pending';

CREATE TABLE idempotency_keys (
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    idempotency_key varchar(128) NOT NULL CHECK (length(trim(idempotency_key)) BETWEEN 1 AND 128),
    request_sha256 char(64) NOT NULL CHECK (request_sha256 ~ '^[a-f0-9]{64}$'),
    job_id uuid,
    response_json jsonb CHECK (response_json IS NULL OR pg_column_size(response_json) <= 65536),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (organization_id, user_id, idempotency_key),
    FOREIGN KEY (organization_id, job_id)
        REFERENCES jobs(organization_id, id) ON DELETE RESTRICT,
    CHECK (expires_at > created_at)
);

CREATE INDEX idempotency_expiry_idx ON idempotency_keys(expires_at);

CREATE TABLE audit_events (
    id bigserial PRIMARY KEY,
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    actor_user_id uuid REFERENCES users(id) ON DELETE RESTRICT,
    action text NOT NULL CHECK (length(trim(action)) BETWEEN 1 AND 120),
    resource_type text NOT NULL CHECK (length(trim(resource_type)) BETWEEN 1 AND 64),
    resource_id text CHECK (resource_id IS NULL OR length(resource_id) <= 128),
    outcome text NOT NULL DEFAULT 'success' CHECK (outcome IN ('success', 'denied', 'failure')),
    request_id text CHECK (request_id IS NULL OR length(request_id) <= 64),
    source_ip inet,
    details jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (pg_column_size(details) <= 16384),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX audit_events_org_created_idx
    ON audit_events(organization_id, created_at DESC, id DESC);
CREATE INDEX audit_events_resource_idx
    ON audit_events(organization_id, resource_type, resource_id);

-- Row-Level Security on ALL tenant AND identity tables. Missing/empty context matches no rows.
ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE organizations FORCE ROW LEVEL SECURITY;
CREATE POLICY organizations_tenant_policy ON organizations
    USING (
        id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
        OR EXISTS (
            SELECT 1 FROM memberships m
            WHERE m.organization_id = organizations.id
              AND m.user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
        )
    );

ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE users FORCE ROW LEVEL SECURITY;
CREATE POLICY users_self_or_org_policy ON users
    USING (
        id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
        OR EXISTS (
            SELECT 1 FROM memberships m
            WHERE m.user_id = users.id
              AND m.organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
        )
    );

ALTER TABLE memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE memberships FORCE ROW LEVEL SECURITY;
CREATE POLICY memberships_self_or_org_policy ON memberships
    USING (
        organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
        OR user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
    );

ALTER TABLE datasets ENABLE ROW LEVEL SECURITY;
ALTER TABLE datasets FORCE ROW LEVEL SECURITY;
CREATE POLICY datasets_tenant_policy ON datasets
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

ALTER TABLE model_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE model_runs FORCE ROW LEVEL SECURITY;
CREATE POLICY model_runs_tenant_policy ON model_runs
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;
CREATE POLICY jobs_tenant_policy ON jobs
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

ALTER TABLE job_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_outbox FORCE ROW LEVEL SECURITY;
CREATE POLICY job_outbox_tenant_policy ON job_outbox
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE idempotency_keys FORCE ROW LEVEL SECURITY;
CREATE POLICY idempotency_tenant_policy ON idempotency_keys
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_events FORCE ROW LEVEL SECURITY;
CREATE POLICY audit_events_tenant_policy ON audit_events
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

-- Append-only audit events.
REVOKE UPDATE, DELETE, TRUNCATE ON audit_events FROM PUBLIC;

-- Scheduled cleanup helper for expired idempotency keys.
CREATE OR REPLACE FUNCTION purge_expired_idempotency_keys(batch_limit integer DEFAULT 1000)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    deleted_count integer;
BEGIN
    WITH victims AS (
        SELECT ctid FROM idempotency_keys
        WHERE expires_at <= now()
        LIMIT GREATEST(1, LEAST(batch_limit, 10000))
    )
    DELETE FROM idempotency_keys WHERE ctid IN (SELECT ctid FROM victims);
    GET DIAGNOSTICS deleted_count = ROW_COUNT;
    RETURN deleted_count;
END;
$$;

-- Scoped SECURITY DEFINER login lookup so RLS on users/organizations/memberships
-- stays enforced for all ordinary application queries.
CREATE OR REPLACE FUNCTION lookup_user_for_login(p_email citext)
RETURNS TABLE (
    id uuid,
    email citext,
    password_hash text,
    display_name text,
    is_active boolean,
    password_changed_at timestamptz
)
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT u.id, u.email, u.password_hash, u.display_name, u.is_active, u.password_changed_at
    FROM users u
    WHERE u.email = p_email
    LIMIT 1;
$$;

REVOKE ALL ON FUNCTION lookup_user_for_login(citext) FROM PUBLIC;
REVOKE ALL ON FUNCTION purge_expired_idempotency_keys(integer) FROM PUBLIC;

-- Scoped worker claim function so RLS stays enforced on all user/API queries
-- while workers never need BYPASSRLS.
CREATE OR REPLACE FUNCTION claim_next_queued_job(p_worker_id text)
RETURNS SETOF jobs
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_job jobs%ROWTYPE;
BEGIN
    SELECT * INTO v_job
    FROM jobs
    WHERE status = 'queued'
    ORDER BY created_at ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    UPDATE jobs
    SET status = 'running',
        attempt_count = attempt_count + 1,
        worker_id = p_worker_id,
        heartbeat_at = now(),
        started_at = COALESCE(started_at, now())
    WHERE organization_id = v_job.organization_id AND id = v_job.id
    RETURNING * INTO v_job;

    UPDATE job_outbox
    SET status = 'dispatched',
        dispatched_at = now()
    WHERE organization_id = v_job.organization_id AND job_id = v_job.id AND status = 'pending';

    RETURN NEXT v_job;
END;
$$;

REVOKE ALL ON FUNCTION claim_next_queued_job(text) FROM PUBLIC;

-- Least-privilege runtime role with column-level UPDATE restrictions on immutable ownership fields.
DO $$
BEGIN
    CREATE ROLE bankpropensity_runtime
        NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

GRANT USAGE ON SCHEMA public TO bankpropensity_runtime;
GRANT SELECT ON schema_migrations TO bankpropensity_runtime;
GRANT SELECT ON organizations, memberships TO bankpropensity_runtime;
GRANT SELECT ON users TO bankpropensity_runtime;
GRANT UPDATE (display_name, last_login_at, password_hash, password_changed_at, is_active) ON users TO bankpropensity_runtime;

GRANT SELECT, INSERT ON datasets TO bankpropensity_runtime;
GRANT UPDATE (metadata, metadata_schema_version, status, deleted_at) ON datasets TO bankpropensity_runtime;

GRANT SELECT, INSERT ON model_runs TO bankpropensity_runtime;
GRANT UPDATE (champion_name, target_column, positive_label, object_key, artifact_sha256, metadata, metadata_schema_version, status, completed_at, deleted_at) ON model_runs TO bankpropensity_runtime;

GRANT SELECT, INSERT ON jobs TO bankpropensity_runtime;
GRANT UPDATE (model_run_id, status, progress, result, attempt_count, cancel_requested, worker_id, heartbeat_at, error_code, error_message, started_at, completed_at) ON jobs TO bankpropensity_runtime;

GRANT SELECT, INSERT ON job_outbox TO bankpropensity_runtime;
GRANT UPDATE (status, attempt_count, last_error, available_at, dispatched_at) ON job_outbox TO bankpropensity_runtime;
GRANT USAGE, SELECT ON SEQUENCE job_outbox_id_seq TO bankpropensity_runtime;

GRANT SELECT, INSERT, UPDATE, DELETE ON idempotency_keys TO bankpropensity_runtime;

GRANT SELECT, INSERT ON audit_events TO bankpropensity_runtime;
GRANT USAGE, SELECT ON SEQUENCE audit_events_id_seq TO bankpropensity_runtime;
GRANT EXECUTE ON FUNCTION lookup_user_for_login(citext) TO bankpropensity_runtime;
GRANT EXECUTE ON FUNCTION purge_expired_idempotency_keys(integer) TO bankpropensity_runtime;
GRANT EXECUTE ON FUNCTION claim_next_queued_job(text) TO bankpropensity_runtime;
