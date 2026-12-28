-- Track the single model promoted as each organization's active champion.
ALTER TABLE model_runs
    ADD COLUMN is_promoted boolean NOT NULL DEFAULT false;
ALTER TABLE model_runs
    ADD COLUMN promoted_at timestamptz;
ALTER TABLE model_runs
    ADD COLUMN promoted_by uuid REFERENCES users(id) ON DELETE RESTRICT;

CREATE UNIQUE INDEX model_runs_one_promoted_per_org_idx
    ON model_runs(organization_id) WHERE is_promoted IS TRUE;
