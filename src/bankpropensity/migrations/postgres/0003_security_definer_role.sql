-- Own the narrowly scoped cross-tenant worker/login maintenance functions with a
-- non-login role. FORCE ROW LEVEL SECURITY applies to ordinary table owners too,
-- so SECURITY DEFINER alone is not sufficient unless the function owner bypasses RLS.
-- This migration intentionally requires a superuser to provision a NOLOGIN BYPASSRLS
-- role; the web/worker runtime role remains NOBYPASSRLS.

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_roles
        WHERE rolname = current_user
          AND rolsuper
    ) THEN
        RAISE EXCEPTION
            'Migration 0003 must run as a PostgreSQL superuser to create the isolated BYPASSRLS function-owner role. The application runtime role must never have BYPASSRLS.';
    END IF;
END
$$;

CREATE ROLE bankpropensity_definer
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT BYPASSRLS;

GRANT USAGE ON SCHEMA public TO bankpropensity_definer;
GRANT SELECT ON users, organizations, memberships TO bankpropensity_definer;
GRANT SELECT, UPDATE ON jobs, job_outbox TO bankpropensity_definer;
GRANT SELECT, DELETE ON idempotency_keys TO bankpropensity_definer;

-- PostgreSQL requires the new function owner to have CREATE on the containing
-- schema. Grant temporarily, transfer ownership, then immediately revoke it.
GRANT CREATE ON SCHEMA public TO bankpropensity_definer;
ALTER FUNCTION lookup_user_for_login(citext) OWNER TO bankpropensity_definer;
ALTER FUNCTION purge_expired_idempotency_keys(integer) OWNER TO bankpropensity_definer;
ALTER FUNCTION claim_next_queued_job(text) OWNER TO bankpropensity_definer;
ALTER FUNCTION reclaim_stale_jobs(integer) OWNER TO bankpropensity_definer;
REVOKE CREATE ON SCHEMA public FROM bankpropensity_definer;

REVOKE ALL ON FUNCTION lookup_user_for_login(citext) FROM PUBLIC;
REVOKE ALL ON FUNCTION purge_expired_idempotency_keys(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION claim_next_queued_job(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION reclaim_stale_jobs(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lookup_user_for_login(citext) TO bankpropensity_runtime;
GRANT EXECUTE ON FUNCTION purge_expired_idempotency_keys(integer) TO bankpropensity_runtime;
GRANT EXECUTE ON FUNCTION claim_next_queued_job(text) TO bankpropensity_runtime;
GRANT EXECUTE ON FUNCTION reclaim_stale_jobs(integer) TO bankpropensity_runtime;
