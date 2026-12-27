-- PostgreSQL-only security-definer ownership migration. SQLite enforces tenant
-- scoping in application queries and has no role/RLS equivalent.
SELECT 1;
