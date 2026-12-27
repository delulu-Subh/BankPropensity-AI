-- Track the most recent guest request, not just workspace creation time, for expiry.
ALTER TABLE organizations ADD COLUMN last_activity_at timestamptz;
CREATE INDEX IF NOT EXISTS organizations_guest_activity_idx
    ON organizations(last_activity_at) WHERE slug LIKE 'guest-%';
