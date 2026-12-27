# BankPropensity AI 2.3.18 — PostgreSQL role hardening patch

This patch closes an identity-privilege gap in the PostgreSQL web/worker role split.

## Finding

Before migration 0007, `bankpropensity_worker_runtime` inherited `bankpropensity_runtime`.
The shared runtime role had `SELECT` on `users`, `organizations`, and `memberships`, plus
`EXECUTE` on `lookup_user_for_login(citext)`. The login function returns password hashes.
A worker login therefore inherited identity access it does not need to execute jobs.

## Correction

Migration `0007_web_worker_identity_privileges.sql` introduces
`bankpropensity_web_runtime`, which inherits the shared runtime role. Identity access is
removed from the shared runtime role and assigned only to the web group:

- Web gets organization and membership reads.
- Web gets column-level reads for `id`, `email`, `display_name`, `is_active`,
  `password_changed_at`, and `session_version`.
- Web gets updates only for `last_login_at` and `session_version`.
- Web gets execute on `lookup_user_for_login(citext)`; password hashes remain available
  only through this narrowly scoped function, not direct table reads.
- Worker keeps queue claim/recovery and ordinary job-processing permissions, but has no
  user/organization/membership reads and no login-lookup permission.
- Startup role validation checks the new memberships and sensitive privileges fail-closed.

## Files

- `migrations/postgres/0007_web_worker_identity_privileges.sql`
- `src/bankpropensity/migrations/postgres/0007_web_worker_identity_privileges.sql`
- `src/bankpropensity/db.py`
- `tests/test_postgres_ci.py`
- `tests/test_runtime_hardening.py`
- `.github/workflows/tests.yml`
- `DEPLOYMENT.md`
- `CHANGELOG.md`

## Application notes

This is a PostgreSQL-only migration. It does not modify the local SQLite database or its
migration history. It must be applied as a PostgreSQL superuser after migrations 0001–0006.
The migration runner will record checksum `0007` like the earlier migrations.

For a new deployment, create the web login as a member of `bankpropensity_web_runtime`
and the worker login as a member of `bankpropensity_worker_runtime`.

For an existing deployment, after applying migration 0007, grant the web role group to
the existing web login, for example:

```sql
GRANT bankpropensity_web_runtime TO bp_web;
```

Replace `bp_web` with the actual web login. Do not grant `bankpropensity_web_runtime` to
the worker login. Do not grant `bankpropensity_worker_runtime` to the web login. Restart
web and worker only after verifying those memberships.

## Verification boundary

Static compilation and the focused local regression tests were run while preparing this
patch. The focused result was `14 passed, 1 skipped`; the skipped live PostgreSQL test
requires `psycopg` and the three PostgreSQL DSNs. A real PostgreSQL 16 integration run is
still mandatory before production approval. This patch is not a production signoff.
