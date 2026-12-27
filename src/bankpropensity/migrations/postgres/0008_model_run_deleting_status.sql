-- Permit model records to enter the deletion workflow before file cleanup.
-- Existing migration files are immutable; this change is applied as a new version.
ALTER TABLE model_runs DROP CONSTRAINT IF EXISTS model_runs_status_check;
ALTER TABLE model_runs
    ADD CONSTRAINT model_runs_status_check
    CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'deleting', 'deleted'));
