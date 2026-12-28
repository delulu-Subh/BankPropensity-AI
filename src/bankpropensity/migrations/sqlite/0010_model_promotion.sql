-- Track the single model promoted as each organization's active champion.
ALTER TABLE model_runs
    ADD COLUMN is_promoted INTEGER NOT NULL DEFAULT 0 CHECK (is_promoted IN (0, 1));
ALTER TABLE model_runs ADD COLUMN promoted_at TEXT;
ALTER TABLE model_runs
    ADD COLUMN promoted_by TEXT REFERENCES users(id) ON DELETE RESTRICT;

CREATE UNIQUE INDEX IF NOT EXISTS model_runs_one_promoted_per_org_idx
    ON model_runs(organization_id) WHERE is_promoted = 1;
