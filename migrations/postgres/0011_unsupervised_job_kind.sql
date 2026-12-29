-- Permit target-free analysis jobs while retaining tenant/resource integrity.
ALTER TABLE jobs
    DROP CONSTRAINT IF EXISTS jobs_kind_check;

ALTER TABLE jobs
    ADD CONSTRAINT jobs_kind_check
    CHECK (
        kind IN (
            'train',
            'batch_score',
            'report_pdf',
            'metrics_xlsx',
            'unsupervised_analysis',
            'time_series_forecast'
        )
    );

-- Replace the original resource-kind constraint with one that accepts dataset-scoped
-- supervised training and dataset-scoped unsupervised analysis jobs.
ALTER TABLE jobs
    DROP CONSTRAINT IF EXISTS jobs_check;

ALTER TABLE jobs
    DROP CONSTRAINT IF EXISTS jobs_target_resource_check;

ALTER TABLE jobs
    ADD CONSTRAINT jobs_target_resource_check
    CHECK (
        (kind IN ('train', 'unsupervised_analysis', 'time_series_forecast') AND dataset_id IS NOT NULL)
        OR (kind IN ('batch_score', 'report_pdf', 'metrics_xlsx') AND model_run_id IS NOT NULL)
    );
