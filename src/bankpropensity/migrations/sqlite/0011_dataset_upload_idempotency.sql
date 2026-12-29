-- Persist a per-user upload idempotency token and canonical content fingerprint.
-- Existing datasets remain valid with NULL keys; new uploads get one unique claim per user.
ALTER TABLE datasets
    ADD COLUMN upload_request_key TEXT
    CHECK (
        upload_request_key IS NULL
        OR (
            length(upload_request_key) = 32
            AND upload_request_key NOT GLOB '*[^a-f0-9]*'
        )
    );

ALTER TABLE datasets
    ADD COLUMN upload_request_fingerprint TEXT
    CHECK (
        upload_request_fingerprint IS NULL
        OR (
            length(upload_request_fingerprint) = 64
            AND upload_request_fingerprint NOT GLOB '*[^a-f0-9]*'
        )
    );

CREATE UNIQUE INDEX datasets_upload_request_unique_idx
    ON datasets(organization_id, created_by, upload_request_key)
    WHERE upload_request_key IS NOT NULL;
