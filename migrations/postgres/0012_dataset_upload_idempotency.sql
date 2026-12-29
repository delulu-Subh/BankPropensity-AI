-- Persist a per-user upload idempotency token and canonical content fingerprint.
-- Existing datasets remain valid with NULL keys; RLS and role grants still apply.
ALTER TABLE datasets
    ADD COLUMN upload_request_key text
    CHECK (
        upload_request_key IS NULL
        OR upload_request_key ~ '^[a-f0-9]{32}$'
    );

ALTER TABLE datasets
    ADD COLUMN upload_request_fingerprint text
    CHECK (
        upload_request_fingerprint IS NULL
        OR upload_request_fingerprint ~ '^[a-f0-9]{64}$'
    );

CREATE UNIQUE INDEX datasets_upload_request_unique_idx
    ON datasets(organization_id, created_by, upload_request_key)
    WHERE upload_request_key IS NOT NULL;
