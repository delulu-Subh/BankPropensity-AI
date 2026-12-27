-- Monotonic user session version: logout invalidates previously issued signed cookies.
ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 1 CHECK (session_version >= 1);
