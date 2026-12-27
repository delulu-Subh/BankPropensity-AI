-- Index the export identifier embedded in successful job results.
CREATE INDEX IF NOT EXISTS jobs_export_lookup_idx
    ON jobs(organization_id, status, json_extract(result, '$.export_id'));
