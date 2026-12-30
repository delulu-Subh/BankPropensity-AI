-- Dedicated least-privilege identity for one-tenant-per-run drift monitoring.
-- This role is deliberately not a member of bankpropensity_runtime, web_runtime,
-- worker_runtime or definer. Create a separate LOGIN after applying this migration.

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'bankpropensity_monitor_runtime'
    ) THEN
        CREATE ROLE bankpropensity_monitor_runtime
            NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS;
    END IF;
END
$$;

DO $$
DECLARE
    monitor_role pg_roles%ROWTYPE;
BEGIN
    SELECT * INTO monitor_role
    FROM pg_roles
    WHERE rolname = 'bankpropensity_monitor_runtime';

    IF NOT FOUND
       OR monitor_role.rolsuper
       OR monitor_role.rolbypassrls
       OR monitor_role.rolcreaterole
       OR monitor_role.rolcreatedb
       OR monitor_role.rolcanlogin
       OR NOT monitor_role.rolinherit THEN
        RAISE EXCEPTION
            'bankpropensity_monitor_runtime must be NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS.';
    END IF;
    IF pg_has_role('bankpropensity_monitor_runtime', 'bankpropensity_runtime', 'MEMBER')
       OR pg_has_role('bankpropensity_monitor_runtime', 'bankpropensity_web_runtime', 'MEMBER')
       OR pg_has_role('bankpropensity_monitor_runtime', 'bankpropensity_worker_runtime', 'MEMBER')
       OR pg_has_role('bankpropensity_monitor_runtime', 'bankpropensity_definer', 'MEMBER') THEN
        RAISE EXCEPTION
            'The monitor role must not inherit shared runtime, web, worker or definer privileges.';
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO bankpropensity_monitor_runtime;
REVOKE ALL PRIVILEGES ON TABLE
    datasets, model_runs, model_registry_versions, model_drift_monitor_runs, audit_events
    FROM bankpropensity_monitor_runtime;

GRANT SELECT ON datasets, model_runs, model_registry_versions
    TO bankpropensity_monitor_runtime;
GRANT SELECT, INSERT, UPDATE ON model_drift_monitor_runs
    TO bankpropensity_monitor_runtime;
GRANT INSERT ON audit_events TO bankpropensity_monitor_runtime;
GRANT USAGE, SELECT ON SEQUENCE public.audit_events_id_seq TO bankpropensity_monitor_runtime;
