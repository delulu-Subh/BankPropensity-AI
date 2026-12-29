-- Replace the legacy all-table RLS-exempt function owner with a NOLOGIN,
-- NOBYPASSRLS owner governed by table-specific RLS policies.
--
-- This migration is compatible with managed PostgreSQL services that do not grant
-- superuser access. The role can only access the exact rows/tables needed by the
-- SECURITY DEFINER login and queue-maintenance functions. Every other table keeps
-- its tenant policy and FORCE ROW LEVEL SECURITY.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bankpropensity_definer') THEN
        CREATE ROLE bankpropensity_definer
            NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
    END IF;
END
$$;

ALTER ROLE bankpropensity_definer
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bankpropensity_web_runtime') THEN
        CREATE ROLE bankpropensity_web_runtime
            NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS;
    END IF;
END
$$;

GRANT bankpropensity_runtime TO bankpropensity_web_runtime;

-- The definer role is NOLOGIN and cannot bypass RLS. These policies grant the
-- minimum global visibility required by the SECURITY DEFINER functions only.
GRANT USAGE ON SCHEMA public TO bankpropensity_definer;
GRANT SELECT ON users TO bankpropensity_definer;
GRANT SELECT, UPDATE ON jobs, job_outbox TO bankpropensity_definer;
GRANT SELECT, DELETE ON idempotency_keys TO bankpropensity_definer;
GRANT SELECT (id, source_ip, source_ip_hash) ON audit_events TO bankpropensity_definer;
GRANT UPDATE (source_ip, source_ip_hash) ON audit_events TO bankpropensity_definer;
REVOKE SELECT ON organizations, memberships FROM bankpropensity_definer;

DROP POLICY IF EXISTS users_definer_login_lookup ON users;
CREATE POLICY users_definer_login_lookup ON users
    FOR SELECT TO bankpropensity_definer
    USING (true);

DROP POLICY IF EXISTS jobs_definer_queue_maintenance ON jobs;
CREATE POLICY jobs_definer_queue_maintenance ON jobs
    FOR ALL TO bankpropensity_definer
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS job_outbox_definer_queue_maintenance ON job_outbox;
CREATE POLICY job_outbox_definer_queue_maintenance ON job_outbox
    FOR ALL TO bankpropensity_definer
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS idempotency_definer_expiry_cleanup ON idempotency_keys;
CREATE POLICY idempotency_definer_expiry_cleanup ON idempotency_keys
    FOR ALL TO bankpropensity_definer
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS audit_events_definer_privacy_backfill ON audit_events;
DROP POLICY IF EXISTS audit_events_definer_privacy_backfill_select ON audit_events;

-- UPDATE statements evaluate both the legacy-row visibility policy and this
-- narrowly constrained transition policy. The UPDATE policy is PUBLIC because
-- PostgreSQL role membership checks inside SECURITY DEFINER calls can differ
-- across managed providers; the column ACL below is the actual write boundary.
-- The ordinary runtime role has no UPDATE privilege on audit_events.
CREATE POLICY audit_events_definer_privacy_backfill_select ON audit_events
    FOR SELECT TO bankpropensity_definer
    USING (source_ip IS NOT NULL);

CREATE POLICY audit_events_definer_privacy_backfill ON audit_events
    FOR UPDATE TO PUBLIC
    USING (source_ip IS NOT NULL)
    WITH CHECK (source_ip IS NULL AND source_ip_hash IS NOT NULL);

CREATE OR REPLACE FUNCTION bankpropensity_backfill_legacy_audit_source_ip_hashes()
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $bp$
DECLARE
    affected_rows integer;
BEGIN
    UPDATE public.audit_events
       SET source_ip_hash = encode(public.digest(convert_to(source_ip::text, 'UTF8'), 'sha256'), 'hex'),
           source_ip = NULL
     WHERE source_ip IS NOT NULL;
    GET DIAGNOSTICS affected_rows = ROW_COUNT;
    RETURN affected_rows;
END
$bp$;

REVOKE ALL ON FUNCTION bankpropensity_backfill_legacy_audit_source_ip_hashes() FROM PUBLIC;

-- A NOLOGIN role can be an object owner without bypassing table RLS. Grant it
-- transient membership to the migration executor only for ownership transfer.
ALTER FUNCTION lookup_user_for_login(citext)
    SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION purge_expired_idempotency_keys(integer)
    SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION claim_next_queued_job(text)
    SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION reclaim_stale_jobs(integer)
    SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION bankpropensity_backfill_legacy_audit_source_ip_hashes()
    SET search_path = pg_catalog, public, pg_temp;

GRANT bankpropensity_definer TO CURRENT_USER;
GRANT CREATE ON SCHEMA public TO bankpropensity_definer;
ALTER FUNCTION lookup_user_for_login(citext) OWNER TO bankpropensity_definer;
ALTER FUNCTION purge_expired_idempotency_keys(integer) OWNER TO bankpropensity_definer;
ALTER FUNCTION claim_next_queued_job(text) OWNER TO bankpropensity_definer;
ALTER FUNCTION reclaim_stale_jobs(integer) OWNER TO bankpropensity_definer;
ALTER FUNCTION bankpropensity_backfill_legacy_audit_source_ip_hashes()
    OWNER TO bankpropensity_definer;
GRANT EXECUTE ON FUNCTION bankpropensity_backfill_legacy_audit_source_ip_hashes()
    TO CURRENT_USER;

-- Perform the legacy raw-IP privacy backfill through the scoped function owner
-- before the migration executor drops its temporary execution privilege.
SELECT bankpropensity_backfill_legacy_audit_source_ip_hashes();

REVOKE EXECUTE ON FUNCTION bankpropensity_backfill_legacy_audit_source_ip_hashes()
    FROM CURRENT_USER;
REVOKE CREATE ON SCHEMA public FROM bankpropensity_definer;
REVOKE bankpropensity_definer FROM CURRENT_USER;

-- Remove identity data access from the shared runtime group. Only the web
-- group can inspect organization/membership metadata or call login lookup.
REVOKE SELECT ON organizations, memberships, users FROM bankpropensity_runtime;
REVOKE UPDATE (display_name, last_login_at, password_hash, password_changed_at, is_active)
    ON users FROM bankpropensity_runtime;
REVOKE UPDATE (session_version) ON users FROM bankpropensity_runtime;
REVOKE ALL ON FUNCTION lookup_user_for_login(citext) FROM PUBLIC;
REVOKE ALL ON FUNCTION lookup_user_for_login(citext)
    FROM bankpropensity_runtime, bankpropensity_worker_runtime;
GRANT SELECT ON organizations, memberships TO bankpropensity_web_runtime;
GRANT SELECT (id, email, display_name, is_active, password_changed_at, session_version)
    ON users TO bankpropensity_web_runtime;
GRANT UPDATE (last_login_at, session_version) ON users TO bankpropensity_web_runtime;
GRANT EXECUTE ON FUNCTION lookup_user_for_login(citext) TO bankpropensity_web_runtime;

-- The worker can perform queue maintenance only through these SECURITY DEFINER
-- functions. The function owner has table-specific RLS policies and no global RLS bypass.
REVOKE ALL ON FUNCTION claim_next_queued_job(text)
    FROM PUBLIC, bankpropensity_runtime, bankpropensity_web_runtime;
REVOKE ALL ON FUNCTION reclaim_stale_jobs(integer)
    FROM PUBLIC, bankpropensity_runtime, bankpropensity_web_runtime;
GRANT EXECUTE ON FUNCTION claim_next_queued_job(text)
    TO bankpropensity_worker_runtime;
GRANT EXECUTE ON FUNCTION reclaim_stale_jobs(integer)
    TO bankpropensity_worker_runtime;

-- Expiry cleanup is reserved for an operator/maintenance connection.
REVOKE ALL ON FUNCTION purge_expired_idempotency_keys(integer)
    FROM PUBLIC, bankpropensity_runtime, bankpropensity_web_runtime,
         bankpropensity_worker_runtime;

