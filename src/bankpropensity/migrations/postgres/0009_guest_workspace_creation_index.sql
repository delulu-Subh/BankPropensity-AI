CREATE INDEX IF NOT EXISTS guest_workspace_creation_ip_idx
    ON audit_events(source_ip, created_at) WHERE action = 'workspace.guest_created';
