-- Index used by the SQLite stale-worker recovery query.
CREATE INDEX IF NOT EXISTS jobs_stale_heartbeat_idx
    ON jobs(status, heartbeat_at) WHERE status = 'running';
