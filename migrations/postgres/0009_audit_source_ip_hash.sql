-- Store one-way source-IP hashes separately from the legacy inet field.
-- New application audit writes leave source_ip NULL and populate source_ip_hash.
ALTER TABLE audit_events
    ADD COLUMN source_ip_hash char(64)
    CHECK (source_ip_hash IS NULL OR source_ip_hash ~ '^[a-f0-9]{64}$');
