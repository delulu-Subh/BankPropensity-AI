-- A fresh worker attempt must not inherit the previous attempt's timeout/error
-- state or progress. CREATE OR REPLACE preserves the function owner and ACLs
-- established by earlier migrations (bankpropensity_definer / worker-only EXECUTE).
CREATE OR REPLACE FUNCTION claim_next_queued_job(p_worker_id text)
RETURNS SETOF jobs
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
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
        progress = 0,
        attempt_count = attempt_count + 1,
        worker_id = p_worker_id,
        heartbeat_at = now(),
        started_at = COALESCE(started_at, now()),
        error_code = NULL,
        error_message = NULL
    WHERE organization_id = v_job.organization_id AND id = v_job.id
    RETURNING * INTO v_job;

    UPDATE job_outbox
    SET status = 'dispatched',
        dispatched_at = now()
    WHERE organization_id = v_job.organization_id AND job_id = v_job.id AND status = 'pending';

    RETURN NEXT v_job;
END;
$$;
