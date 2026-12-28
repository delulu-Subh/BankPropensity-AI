-- Lease-based cross-tenant claims for interrupted resource-deletion recovery.
-- Only the worker may call these SECURITY DEFINER functions. The runtime worker
-- receives returned tenant IDs, then performs filesystem/object cleanup and final
-- tenant-scoped status updates with its ordinary RLS-bound connection.

ALTER TABLE datasets
    ADD COLUMN cleanup_claimed_at timestamptz;
ALTER TABLE datasets
    ADD COLUMN cleanup_claimed_by text;
ALTER TABLE model_runs
    ADD COLUMN cleanup_claimed_at timestamptz;
ALTER TABLE model_runs
    ADD COLUMN cleanup_claimed_by text;

CREATE INDEX datasets_deleting_cleanup_idx
    ON datasets(status, cleanup_claimed_at, created_at)
    WHERE status = 'deleting';
CREATE INDEX model_runs_deleting_cleanup_idx
    ON model_runs(status, cleanup_claimed_at, created_at)
    WHERE status = 'deleting';

GRANT SELECT ON datasets, model_runs, jobs TO bankpropensity_definer;
GRANT UPDATE (cleanup_claimed_at, cleanup_claimed_by)
    ON datasets TO bankpropensity_definer;
GRANT UPDATE (cleanup_claimed_at, cleanup_claimed_by)
    ON model_runs TO bankpropensity_definer;

CREATE OR REPLACE FUNCTION claim_deleting_datasets(
    p_worker_id text,
    p_limit integer DEFAULT 50,
    p_lease_seconds integer DEFAULT 300
)
RETURNS TABLE(resource_id char(32), organization_id uuid)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF p_worker_id IS NULL OR length(trim(p_worker_id)) < 3 OR length(p_worker_id) > 200 THEN
        RAISE EXCEPTION 'Invalid worker identity.';
    END IF;
    IF p_limit < 1 OR p_limit > 500 OR p_lease_seconds < 30 OR p_lease_seconds > 3600 THEN
        RAISE EXCEPTION 'Invalid cleanup claim bounds.';
    END IF;

    RETURN QUERY
    WITH candidates AS (
        SELECT d.id, d.organization_id
        FROM public.datasets AS d
        WHERE d.status = 'deleting'
          AND (
              d.cleanup_claimed_at IS NULL
              OR d.cleanup_claimed_at < now() - make_interval(secs => p_lease_seconds)
          )
          AND NOT EXISTS (
              SELECT 1
              FROM public.jobs AS j
              WHERE j.organization_id = d.organization_id
                AND j.status IN ('queued', 'running')
                AND (
                    j.dataset_id = d.id
                    OR j.model_run_id IN (
                        SELECT m.id
                        FROM public.model_runs AS m
                        WHERE m.organization_id = d.organization_id
                          AND m.dataset_id = d.id
                    )
                )
          )
        ORDER BY d.created_at, d.id
        LIMIT p_limit
        FOR UPDATE OF d SKIP LOCKED
    ),
    claimed AS (
        UPDATE public.datasets AS d
        SET cleanup_claimed_at = now(), cleanup_claimed_by = p_worker_id
        FROM candidates AS c
        WHERE d.id = c.id AND d.organization_id = c.organization_id
        RETURNING d.id, d.organization_id
    )
    SELECT claimed.id, claimed.organization_id FROM claimed;
END;
$$;

CREATE OR REPLACE FUNCTION claim_deleting_models(
    p_worker_id text,
    p_limit integer DEFAULT 50,
    p_lease_seconds integer DEFAULT 300
)
RETURNS TABLE(resource_id char(32), organization_id uuid)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF p_worker_id IS NULL OR length(trim(p_worker_id)) < 3 OR length(p_worker_id) > 200 THEN
        RAISE EXCEPTION 'Invalid worker identity.';
    END IF;
    IF p_limit < 1 OR p_limit > 500 OR p_lease_seconds < 30 OR p_lease_seconds > 3600 THEN
        RAISE EXCEPTION 'Invalid cleanup claim bounds.';
    END IF;

    RETURN QUERY
    WITH candidates AS (
        SELECT m.id, m.organization_id
        FROM public.model_runs AS m
        WHERE m.status = 'deleting'
          AND (
              m.cleanup_claimed_at IS NULL
              OR m.cleanup_claimed_at < now() - make_interval(secs => p_lease_seconds)
          )
          AND NOT EXISTS (
              SELECT 1 FROM public.datasets AS d
              WHERE d.organization_id = m.organization_id
                AND d.id = m.dataset_id
                AND d.status = 'deleting'
          )
          AND NOT EXISTS (
              SELECT 1 FROM public.jobs AS j
              WHERE j.organization_id = m.organization_id
                AND j.model_run_id = m.id
                AND j.status IN ('queued', 'running')
          )
        ORDER BY m.created_at, m.id
        LIMIT p_limit
        FOR UPDATE OF m SKIP LOCKED
    ),
    claimed AS (
        UPDATE public.model_runs AS m
        SET cleanup_claimed_at = now(), cleanup_claimed_by = p_worker_id
        FROM candidates AS c
        WHERE m.id = c.id AND m.organization_id = c.organization_id
        RETURNING m.id, m.organization_id
    )
    SELECT claimed.id, claimed.organization_id FROM claimed;
END;
$$;

ALTER FUNCTION claim_deleting_datasets(text, integer, integer)
    OWNER TO bankpropensity_definer;
ALTER FUNCTION claim_deleting_models(text, integer, integer)
    OWNER TO bankpropensity_definer;

REVOKE ALL ON FUNCTION claim_deleting_datasets(text, integer, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION claim_deleting_models(text, integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_deleting_datasets(text, integer, integer)
    TO bankpropensity_worker_runtime;
GRANT EXECUTE ON FUNCTION claim_deleting_models(text, integer, integer)
    TO bankpropensity_worker_runtime;

ALTER FUNCTION claim_deleting_datasets(text, integer, integer)
    SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION claim_deleting_models(text, integer, integer)
    SET search_path = pg_catalog, public, pg_temp;
