-- The web workflow marks a model run as deleting before removing its files.
ALTER TABLE model_runs
    DROP CONSTRAINT IF EXISTS model_runs_status_check;

ALTER TABLE model_runs
    ADD CONSTRAINT model_runs_status_check
    CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'deleting', 'deleted'));
