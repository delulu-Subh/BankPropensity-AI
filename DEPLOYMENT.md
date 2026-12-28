# BankPropensity AI — Setup and Deployment (2.3.19)

## Local development (Windows PowerShell)

From the project root:

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

Run in separate terminals:

```powershell
python run.py
```

```powershell
python -m bankpropensity.worker
```

On first access through `http://127.0.0.1:5000` or `http://localhost:5000`, the development application creates a private local SQLite workspace and owner identity without a login page or password prompt. Existing active local memberships are reused. Automatic access is restricted to development + SQLite + unproxied loopback + exact loopback Host, and is disabled for tests and production. Do not bind the development server to a public interface. `bootstrap-dev` remains available for an explicitly password-protected local account. The app generates `instance/.artifact-signing-key` once; keep it private and persistent across web/worker restarts.

For an upgrade from the previous filesystem-only release, dataset files are not lost but must be registered in the new database. Run `python scripts/import_legacy_datasets.py --instance instance --org-id "<organization-uuid>" --user-id "<user-uuid>"` first without `--apply`; inspect the summary, then rerun with `--apply` to back up legacy metadata, rebuild privacy-preserving profiles, and register those datasets. The importer never deletes the original CSV files. Legacy model `.joblib` files are preserved but not automatically registered; retrain models from the imported datasets rather than silently deserializing old pickle artifacts.

## Production configuration

Production startup requires:

| Variable | Requirement |
|---|---|
| `BANKPROPENSITY_ENV` | `production` |
| `BANKPROPENSITY_SECRET_KEY` | Secret-manager value, at least 32 characters |
| `BANKPROPENSITY_ARTIFACT_SIGNING_KEY` | Separate secret-manager value, at least 32 characters |
| `BANKPROPENSITY_STORAGE_ENCRYPTION_KEY` | Separate secret-manager value, at least 32 characters; keep stable and share with web and worker |
| `BANKPROPENSITY_COOKIE_SECURE` | `1`; serve behind HTTPS |
| `BANKPROPENSITY_TRUSTED_PROXIES` | Exact trusted hop count, `0`–`5` |
| `BANKPROPENSITY_DATABASE_URL` | PostgreSQL DSN for the web-only restricted runtime login |
| `BANKPROPENSITY_WORKER_DATABASE_URL` | Separate PostgreSQL DSN for `bankpropensity_worker_runtime`; never share with web |
| `BANKPROPENSITY_RATE_LIMIT_STORAGE_URI` | Production requires `rediss://` with certificate and hostname verification; unavailable store fails requests closed with 503 |
| `BANKPROPENSITY_POSTGRES_CA_FILE` | Required in production; readable trusted CA file for PostgreSQL `sslmode=verify-full` |
| `BANKPROPENSITY_REDIS_CA_FILE` | Optional production CA file for Redis/Valkey; system trust is used when omitted |
| `BANKPROPENSITY_INSTANCE` | Private local working/cache directory; production durability comes from object storage, not this path |
| `BANKPROPENSITY_MIGRATIONS_DIR` | Directory containing `sqlite/` and `postgres/` migration folders; Docker sets `/app/migrations` |
| `BANKPROPENSITY_OBJECT_STORAGE_BUCKET` | Mandatory S3-compatible durable object bucket in production |
| `BANKPROPENSITY_OBJECT_STORAGE_PREFIX` | Object key namespace; defaults to `bankpropensity` |
| `BANKPROPENSITY_OBJECT_STORAGE_REGION` | S3 region (or provider-required region string) |
| `BANKPROPENSITY_OBJECT_STORAGE_ENDPOINT_URL` | Optional HTTPS endpoint for S3-compatible providers |
| `BANKPROPENSITY_OBJECT_STORAGE_ACCESS_KEY_ID` / `BANKPROPENSITY_OBJECT_STORAGE_SECRET_ACCESS_KEY` | Optional credentials; prefer workload identity/IAM when supported |
| `BANKPROPENSITY_OBJECT_STORAGE_SESSION_TOKEN` | Optional short-lived session token |
| `BANKPROPENSITY_OBJECT_STORAGE_SSE` | Server-side encryption: `AES256` default, `aws:kms`, or `none` |
| `BANKPROPENSITY_OBJECT_STORAGE_KMS_KEY_ID` | Required when using `aws:kms` |
| `BANKPROPENSITY_METRICS_TOKEN` | Optional scrape token for `/metrics` |

`BANKPROPENSITY_STORAGE_ENCRYPTION_KEY` protects stored dataset CSVs/metadata, trained model artifacts/metadata, exports, and staged batch inputs using AES-256-GCM. It is a separate key from the Flask session and model-signing secrets and must be identical in the web and worker processes. Back it up in a secret manager. Loss of the key makes ciphertext unreadable; rotating it requires a controlled decrypt/re-encrypt procedure. The application does not encrypt SQLite database pages, so this is file-level encryption and not a complete database encryption-at-rest guarantee.

`BANKPROPENSITY_ADMIN_DATABASE_URL` is for one-off CLI migration and provisioning commands only. Do not set it in the web/worker runtime. In production, `bankpropensity-cli` refuses to use the runtime DSN for administrative commands unless an admin DSN is supplied.

### PostgreSQL roles

Run the canonical migrations as a PostgreSQL superuser. Migration `0003_security_definer_role.sql` creates a separate `NOLOGIN BYPASSRLS` function-owner role because PostgreSQL `FORCE ROW LEVEL SECURITY` also applies to ordinary table owners. The role receives only the table privileges needed by the narrowly scoped login, queue-claim, and stale-job-recovery functions. Idempotency-key expiry purge remains an administrative operation. The web login must inherit `bankpropensity_web_runtime`, which in turn inherits `bankpropensity_runtime`. It receives limited identity-table access and the scoped `lookup_user_for_login(citext)` function, but no direct access to password hashes. Migration `0006_worker_role_separation.sql` creates `bankpropensity_worker_runtime`, which alone receives execute rights for cross-tenant queue claim/recovery. Migration `0007_web_worker_identity_privileges.sql` removes identity-table reads and login lookup from the shared runtime role; the worker login must inherit only `bankpropensity_worker_runtime`, not `bankpropensity_web_runtime`. Do not grant worker privileges to the web login. Neither application login may be a tenant-table owner, inherit `bankpropensity_definer`, or create objects in the `public` schema. Both application logins remain `NOBYPASSRLS` and are validated at application startup.

After applying migrations 0001-0013 as a database administrator, create the two separate runtime logins with the helper script. Supply unique random passwords from a secret manager through environment variables; the script does not print them:

```bash
BANKPROPENSITY_ADMIN_DATABASE_URL='postgresql://…' \
BANKPROPENSITY_WEB_RUNTIME_ROLE_PASSWORD='[secret-from-secret-manager]' \
BANKPROPENSITY_WORKER_RUNTIME_ROLE_PASSWORD='[different-secret]' \
bash scripts/provision_postgres_runtime_roles.sh
```

The script creates or updates the web and worker logins, grants only their corresponding runtime group memberships, revokes cross-membership, and forces both login roles to remain `NOSUPERUSER NOBYPASSRLS`. Run it from a protected admin shell after migrations. Do not set the admin DSN or runtime-role passwords on the application services. Store each runtime DSN in its respective service secret store.

Set `BANKPROPENSITY_DATABASE_URL` to the `bp_web` DSN in the web container and `BANKPROPENSITY_WORKER_DATABASE_URL` to the separate `bp_worker` DSN in the worker container. Set `BANKPROPENSITY_ADMIN_DATABASE_URL` only in the shell running the administrative CLI/migration service. Migrations 0012 and 0013 add worker-only deletion-reconciliation claims and a shared PostgreSQL heartbeat. The worker can execute the cleanup-claim and heartbeat-write functions; the web role can execute only the heartbeat freshness function. Neither application role can access the heartbeat table directly, owns tenant tables, or inherits `bankpropensity_definer`. Startup fails if role membership, the expected function privileges, or forced RLS do not match the intended web/worker separation.

Run the migrations in a protected admin shell, not in the web or worker service environment:

```powershell
$env:BANKPROPENSITY_ENV = "production"
$env:BANKPROPENSITY_ADMIN_DATABASE_URL = "<migration-owner-dsn>"
python -m bankpropensity.cli migrate --dry-run
python -m bankpropensity.cli migrate
```

For the S3-backed production deployment, set the object-storage environment group on both services and upload the trusted PostgreSQL CA certificate as a Render secret file at `/etc/secrets/postgres-ca.pem`. Use the same object bucket/prefix, encryption key, signing key, and TLS trust configuration for web and worker; use different PostgreSQL DSNs. Redis/Valkey rate limiting must use a `rediss://` URI with certificate and hostname validation.

The worker and web start scripts wait for all migrations, role validation, and object-store readiness before launching their processes. This permits safe manual provisioning after the database is created without placing an admin DSN in a running application container.

Then provision an organization and owner account using the same admin DSN:

```powershell
python -m bankpropensity.cli create-org --name "Example Bank" --slug "example-bank"
python -m bankpropensity.cli provision-user --org-id "<organization-uuid>" --email "admin@example.com" --name "Workspace Owner" --role owner
```

The provisioning command prompts for the password. Do not put passwords in shell history or command-line arguments.

After provisioning, unset the admin DSN from the application environment. Web and worker must use only the restricted runtime DSN.

## Migration lookup

Source checkouts search the current project directory for `migrations/`. Production containers set `BANKPROPENSITY_MIGRATIONS_DIR=/app/migrations`. For a custom installation, set `BANKPROPENSITY_MIGRATIONS_DIR` to the absolute migrations root.

Never edit an already-applied migration. Add a new numbered migration instead; the migration runner checks SHA-256 checksums and fails if an applied migration was modified.

## Docker

The Dockerfile builds a non-root Gunicorn image. Docker Compose is a single-node reference stack with TLS-enabled PostgreSQL and Redis, web, and worker services. Supply `POSTGRES_TLS_DIR` with `server.crt`, `server.key`, and `ca.crt`, and `REDIS_TLS_DIR` with the same files; certificates must contain the service DNS names (`postgres` and `redis`) in their SANs. Application startup forces PostgreSQL `sslmode=verify-full` and Redis certificate and hostname verification. Add a TLS reverse proxy and configure the exact trusted proxy hop count for internet-facing use. Do not set `BANKPROPENSITY_TRUSTED_PROXIES` to a nonzero value unless a proxy actually exists and overwrites the trusted forwarded headers.

Run migrations and runtime-role provisioning separately in a protected admin shell before enabling traffic. Web and worker must use the same PostgreSQL database and S3-compatible bucket/prefix, and share the same artifact-signing and storage-encryption keys. Their local `BANKPROPENSITY_INSTANCE` paths are independent disposable caches and must not be treated as shared storage.

## Release verification

The CI workflow builds the production Docker image, exercises upload/profile/delete in Chromium, checks SQLite and PostgreSQL migrations, verifies repository/package migration copies, and audits the full production dependency extra. Render is configured to deploy after successful GitHub checks and uses /health/ready.

## Remaining production verification

- Execute PostgreSQL migrations 0001-0013 and cross-tenant negative tests against the production PostgreSQL version and dedicated web/worker runtime roles.
- Validate Redis/Valkey outage handling and shared rate-limit behaviour.
- Verify web and worker logins are distinct, the web login cannot execute cross-tenant queue functions, and the worker login can execute only the maintenance routines it requires.
- Run browser E2E tests and repeatable load tests in staging.
- Configure and test the S3-compatible bucket, KMS/SSE settings, runtime IAM permissions, and secret files.
- Run the encrypted PostgreSQL + object-storage backup and isolated restore scripts; record measured RPO/RTO.
- Establish backup retention, object versioning, lifecycle rules, key rotation, alerting, and incident response.

A local SQLite test suite and a small `/health` load smoke test do not demonstrate high availability or 100,000-user capacity.
