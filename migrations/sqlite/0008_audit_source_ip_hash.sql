-- Store one-way source-IP hashes separately from the legacy raw-IP field.
-- The raw source_ip column remains present for compatibility but new application
-- writes set it to NULL and populate source_ip_hash.
ALTER TABLE audit_events
    ADD COLUMN source_ip_hash TEXT
    CHECK (source_ip_hash IS NULL OR length(source_ip_hash) = 64);
