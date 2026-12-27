-- Monotonic user session version: logout invalidates previously issued signed cookies.
ALTER TABLE users ADD COLUMN IF NOT EXISTS session_version integer NOT NULL DEFAULT 1 CHECK (session_version >= 1);
GRANT UPDATE (session_version) ON users TO bankpropensity_runtime;
