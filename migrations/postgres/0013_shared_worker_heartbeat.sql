-- Shared process heartbeat for a separately deployed web and worker service.
-- This table contains operational identifiers only, not tenant/customer data.
-- Access is mediated by SECURITY DEFINER functions owned by bankpropensity_definer.

CREATE TABLE worker_heartbeats (
    worker_id text PRIMARY KEY CHECK (length(worker_id) BETWEEN 3 AND 200),
    last_seen_at timestamptz NOT NULL DEFAULT now()
);

REVOKE ALL ON TABLE worker_heartbeats FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE worker_heartbeats
    TO bankpropensity_definer;

CREATE OR REPLACE FUNCTION record_worker_heartbeat(p_worker_id text)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF p_worker_id IS NULL
       OR length(trim(p_worker_id)) < 3
       OR length(p_worker_id) > 200
       OR p_worker_id !~ '^[A-Za-z0-9_.:-]+$'
    THEN
        RAISE EXCEPTION 'Invalid worker identity.';
    END IF;

    INSERT INTO public.worker_heartbeats(worker_id, last_seen_at)
    VALUES (p_worker_id, now())
    ON CONFLICT (worker_id)
    DO UPDATE SET last_seen_at = EXCLUDED.last_seen_at;

    DELETE FROM public.worker_heartbeats
    WHERE last_seen_at < now() - interval '2 days';
END;
$$;

CREATE OR REPLACE FUNCTION worker_heartbeat_is_fresh(p_max_age_seconds integer DEFAULT 90)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.worker_heartbeats
        WHERE last_seen_at >= now()
            - make_interval(secs => GREATEST(1, LEAST(p_max_age_seconds, 3600)))
    );
$$;

ALTER FUNCTION record_worker_heartbeat(text) OWNER TO bankpropensity_definer;
ALTER FUNCTION worker_heartbeat_is_fresh(integer) OWNER TO bankpropensity_definer;

REVOKE ALL ON FUNCTION record_worker_heartbeat(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION worker_heartbeat_is_fresh(integer) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION record_worker_heartbeat(text)
    TO bankpropensity_worker_runtime;
GRANT EXECUTE ON FUNCTION worker_heartbeat_is_fresh(integer)
    TO bankpropensity_web_runtime;

ALTER FUNCTION record_worker_heartbeat(text)
    SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION worker_heartbeat_is_fresh(integer)
    SET search_path = pg_catalog, public, pg_temp;
