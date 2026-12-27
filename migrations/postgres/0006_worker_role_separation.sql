-- Separate cross-tenant queue-maintenance capabilities from the web runtime login.
-- The web process must not be able to claim/recover jobs across organizations.
-- Run this migration as the privileged migration owner used for revisions 0001-0003.

REVOKE CREATE ON SCHEMA public FROM PUBLIC;

DO $$
DECLARE
    runtime_role pg_roles%ROWTYPE;
BEGIN
    SELECT * INTO runtime_role FROM pg_roles WHERE rolname = 'bankpropensity_runtime';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'bankpropensity_runtime does not exist; apply migrations 0001-0003 first.';
    END IF;
    IF runtime_role.rolsuper OR runtime_role.rolbypassrls OR runtime_role.rolcreaterole
       OR runtime_role.rolcreatedb OR runtime_role.rolcanlogin OR runtime_role.rolinherit THEN
        RAISE EXCEPTION
            'bankpropensity_runtime has unsafe role attributes; require NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS.';
    END IF;
END
$$;

DO $$
BEGIN
    CREATE ROLE bankpropensity_worker_runtime
        NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS;
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
DECLARE
    worker_role pg_roles%ROWTYPE;
BEGIN
    SELECT * INTO worker_role FROM pg_roles WHERE rolname = 'bankpropensity_worker_runtime';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'bankpropensity_worker_runtime role was not created.';
    END IF;
    IF worker_role.rolsuper OR worker_role.rolbypassrls OR worker_role.rolcreaterole
       OR worker_role.rolcreatedb OR worker_role.rolcanlogin OR NOT worker_role.rolinherit THEN
        RAISE EXCEPTION
            'bankpropensity_worker_runtime has unsafe role attributes; require NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS.';
    END IF;
END
$$;

-- Worker group inherits the ordinary tenant-scoped application privileges.
GRANT bankpropensity_runtime TO bankpropensity_worker_runtime;

-- Remove global queue operations from the web/runtime group.
REVOKE ALL ON FUNCTION claim_next_queued_job(text) FROM bankpropensity_runtime;
REVOKE ALL ON FUNCTION reclaim_stale_jobs(integer) FROM bankpropensity_runtime;
REVOKE ALL ON FUNCTION purge_expired_idempotency_keys(integer) FROM bankpropensity_runtime;

-- Grant only the claim/recovery functions needed by the worker. Expiry purge remains
-- an administrative operation and is intentionally unavailable to both web and worker.
GRANT EXECUTE ON FUNCTION claim_next_queued_job(text) TO bankpropensity_worker_runtime;
GRANT EXECUTE ON FUNCTION reclaim_stale_jobs(integer) TO bankpropensity_worker_runtime;

-- Harden SECURITY DEFINER search paths without rewriting checksummed historical migrations.
ALTER FUNCTION lookup_user_for_login(citext)
    SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION purge_expired_idempotency_keys(integer)
    SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION claim_next_queued_job(text)
    SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION reclaim_stale_jobs(integer)
    SET search_path = pg_catalog, public, pg_temp;
