-- Recover abandoned jobs without granting the worker BYPASSRLS.
-- This function is SECURITY DEFINER and bounded to at most one day of stale time.
CREATE INDEX IF NOT EXISTS jobs_stale_heartbeat_idx
    ON jobs(status, heartbeat_at) WHERE status = 'running';

CREATE OR REPLACE FUNCTION reclaim_stale_jobs(p_stale_seconds integer DEFAULT 300)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    reclaimed_count integer;
BEGIN
    WITH stale AS (
        SELECT organization_id, id, attempt_count, max_attempts
        FROM jobs
        WHERE status = 'running'
          AND heartbeat_at IS NOT NULL
          AND heartbeat_at < now() - make_interval(secs => GREATEST(1, LEAST(p_stale_seconds, 86400)))
        FOR UPDATE SKIP LOCKED
    ), updated AS (
        UPDATE jobs AS j
        SET status = CASE WHEN stale.attempt_count < stale.max_attempts THEN 'queued' ELSE 'failed' END,
            worker_id = NULL,
            heartbeat_at = NULL,
            completed_at = CASE WHEN stale.attempt_count < stale.max_attempts THEN NULL ELSE now() END,
            error_code = CASE WHEN stale.attempt_count < stale.max_attempts
                              THEN 'worker_timeout' ELSE 'max_attempts_exceeded' END,
            error_message = CASE WHEN stale.attempt_count < stale.max_attempts
                                 THEN 'Worker stopped responding; retrying.'
                                 ELSE 'Job exceeded maximum retry attempts after worker failure.' END
        FROM stale
        WHERE j.organization_id = stale.organization_id AND j.id = stale.id
        RETURNING j.organization_id, j.id, j.status
    ), outbox AS (
        UPDATE job_outbox AS o
        SET status = 'pending', dispatched_at = NULL, available_at = now()
        FROM updated AS u
        WHERE o.organization_id = u.organization_id AND o.job_id = u.id
          AND u.status = 'queued'
        RETURNING o.id
    )
    SELECT count(*) INTO reclaimed_count FROM updated;

    RETURN reclaimed_count;
END;
$$;

REVOKE ALL ON FUNCTION reclaim_stale_jobs(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reclaim_stale_jobs(integer) TO bankpropensity_runtime;
