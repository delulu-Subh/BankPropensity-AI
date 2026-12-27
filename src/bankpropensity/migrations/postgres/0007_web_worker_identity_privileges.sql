-- Split web identity access from the worker's shared job-processing runtime.
-- Workers must never read password hashes or invoke the login lookup function.
-- Apply as the privileged migration owner after migrations 0001-0006.

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = current_user AND rolsuper
    ) THEN
        RAISE EXCEPTION
            'Migration 0007 must run as a PostgreSQL superuser to change runtime role grants safely.';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bankpropensity_runtime') THEN
        RAISE EXCEPTION 'bankpropensity_runtime does not exist; apply migrations 0001-0006 first.';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bankpropensity_worker_runtime') THEN
        RAISE EXCEPTION 'bankpropensity_worker_runtime does not exist; apply migration 0006 first.';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bankpropensity_definer') THEN
        RAISE EXCEPTION 'bankpropensity_definer does not exist; apply migration 0003 first.';
    END IF;
END
$$;

DO $$
BEGIN
    CREATE ROLE bankpropensity_web_runtime
        NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS;
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
DECLARE
    web_role pg_roles%ROWTYPE;
BEGIN
    SELECT * INTO web_role
    FROM pg_roles
    WHERE rolname = 'bankpropensity_web_runtime';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'bankpropensity_web_runtime role was not created.';
    END IF;
    IF web_role.rolsuper OR web_role.rolbypassrls OR web_role.rolcreaterole
       OR web_role.rolcreatedb OR web_role.rolcanlogin OR NOT web_role.rolinherit THEN
        RAISE EXCEPTION
            'bankpropensity_web_runtime has unsafe attributes; require NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS.';
    END IF;
END
$$;

-- Web inherits the ordinary runtime privileges plus narrowly scoped identity reads.
-- Worker inherits only the ordinary runtime privileges and worker queue functions.
GRANT bankpropensity_runtime TO bankpropensity_web_runtime;

-- Remove identity table access and user mutations from the shared runtime group.
REVOKE SELECT ON organizations, memberships, users FROM bankpropensity_runtime;
REVOKE UPDATE (display_name, last_login_at, password_hash, password_changed_at, is_active)
    ON users FROM bankpropensity_runtime;
REVOKE UPDATE (session_version) ON users FROM bankpropensity_runtime;
REVOKE ALL ON FUNCTION lookup_user_for_login(citext) FROM bankpropensity_runtime;

-- Web needs memberships/organization metadata and non-secret user columns for session checks.
GRANT SELECT ON organizations, memberships TO bankpropensity_web_runtime;
GRANT SELECT (id, email, display_name, is_active, password_changed_at, session_version)
    ON users TO bankpropensity_web_runtime;
GRANT UPDATE (last_login_at, session_version) ON users TO bankpropensity_web_runtime;
GRANT EXECUTE ON FUNCTION lookup_user_for_login(citext) TO bankpropensity_web_runtime;

-- Explicitly keep login lookup unavailable to worker runtime. Its inherited runtime
-- role no longer has the function grant or identity-table SELECT privileges.
REVOKE ALL ON FUNCTION lookup_user_for_login(citext) FROM bankpropensity_worker_runtime;
REVOKE SELECT ON organizations, memberships, users FROM bankpropensity_worker_runtime;
REVOKE UPDATE (display_name, last_login_at, password_hash, password_changed_at, is_active)
    ON users FROM bankpropensity_worker_runtime;
REVOKE UPDATE (session_version) ON users FROM bankpropensity_worker_runtime;
