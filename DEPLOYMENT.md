# BankPropensity AI — Setup and Deployment (2.3.30)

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
| `BANKPROPENSITY_INSTANCE` | Persistent private single-node storage path |
| `BANKPROPENSITY_WORKER_HEARTBEAT_FILE` | Optional override; defaults to `<BANKPROPENSITY_INSTANCE>/.worker-heartbeat`. Web and worker must see the same private volume. Production readiness returns 503 if the heartbeat is missing or older than 90 seconds. |
| `BANKPROPENSITY_MIGRATIONS_DIR` | Directory containing `sqlite/` and `postgres/` migration folders; Docker sets `/app/migrations` |
| `BANKPROPENSITY_METRICS_TOKEN` | Optional scrape token for `/metrics` |

`BANKPROPENSITY_STORAGE_ENCRYPTION_KEY` protects stored dataset CSVs/metadata, trained model artifacts/metadata, exports, and staged batch inputs using AES-256-GCM. It is a separate key from the Flask session and model-signing secrets and must be identical in the web and worker processes. Back it up in a secret manager. Loss of the key makes ciphertext unreadable; rotating it requires a controlled decrypt/re-encrypt procedure. The application does not encrypt SQLite database pages, so this is file-level encryption and not a complete database encryption-at-rest guarantee.

`BANKPROPENSITY_ADMIN_DATABASE_URL` is for one-off CLI migration and provisioning commands only. Do not set it in the web/worker runtime. In production, `bankpropensity-cli` refuses to use the runtime DSN for administrative commands unless an admin DSN is supplied.

### PostgreSQL roles

Run the canonical migrations as a PostgreSQL superuser. Migration `0003_security_definer_role.sql` creates a separate `NOLOGIN BYPASSRLS` function-owner role because PostgreSQL `FORCE ROW LEVEL SECURITY` also applies to ordinary table owners. The role receives only the table privileges needed by the narrowly scoped login, queue-claim, and stale-job-recovery functions. Idempotency-key expiry purge remains an administrative operation. The web login must inherit `bankpropensity_web_runtime`, which in turn inherits `bankpropensity_runtime`. It receives limited identity-table access and the scoped `lookup_user_for_login(citext)` function, but no direct access to password hashes. Migration `0006_worker_role_separation.sql` creates `bankpropensity_worker_runtime`, which alone receives execute rights for cross-tenant queue claim/recovery. Migration `0007_web_worker_identity_privileges.sql` removes identity-table reads and login lookup from the shared runtime role; the worker login must inherit only `bankpropensity_worker_runtime`, not `bankpropensity_web_runtime`. Do not grant worker privileges to the web login. Neither application login may be a tenant-table owner, inherit `bankpropensity_definer`, or create objects in the `public` schema. Both application logins remain `NOBYPASSRLS` and are validated at application startup.

After the migrations have completed, example SQL to be adapted by the database administrator:

```sql
CREATE ROLE bp_web LOGIN PASSWORD '<use-a-secret-manager-generated-password>' IN ROLE bankpropensity_web_runtime;
CREATE ROLE bp_worker LOGIN PASSWORD '<use-a-different-secret-manager-generated-password>' IN ROLE bankpropensity_worker_runtime;
```

For an existing deployment with a pre-existing web login, grant the new web group after migration 0007:

```sql
GRANT bankpropensity_web_runtime TO bp_web;
```

Replace `bp_web` with the exact web login role name. The existing web login must not inherit `bankpropensity_worker_runtime`; the worker login must not inherit `bankpropensity_web_runtime`. Restart each process only after the role memberships have been verified.

Set `BANKPROPENSITY_DATABASE_URL` to the `bp_web` DSN in the web container and `BANKPROPENSITY_WORKER_DATABASE_URL` to the separate `bp_worker` DSN in the worker container. Set `BANKPROPENSITY_ADMIN_DATABASE_URL` only in the shell running the administrative CLI/migration service. The superuser migration creates and assigns ownership of the narrowly scoped `SECURITY DEFINER` functions to `bankpropensity_definer`; do not grant membership in that role to either application login. Startup fails if the web or worker DSN does not have its expected role membership, forced RLS, or exact queue-function privileges.

The production readiness probe checks the web service dependencies and the worker heartbeat. The web and worker processes must share the configured heartbeat path on the same private instance volume. The worker refreshes it while polling; if the worker stops or loses access to the shared volume, `/health/ready` returns HTTP 503. Do not deploy the web and worker onto isolated filesystems while relying on this local heartbeat file.

Run the migrations:

```powershell
$env:BANKPROPENSITY_ENV = "production"
$env:BANKPROPENSITY_ADMIN_DATABASE_URL = "<migration-owner-dsn>"
python -m bankpropensity.cli migrate --dry-run
python -m bankpropensity.cli migrate
```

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

Run migrations and user provisioning separately with the admin DSN before starting web traffic. Web and worker must share the same persistent `BANKPROPENSITY_INSTANCE` volume and the same external `BANKPROPENSITY_ARTIFACT_SIGNING_KEY`.


## Encrypted production backup and restore

The backup commands capture the PostgreSQL database and the complete private artifact instance directory (datasets, model artifacts, exports and staged batch files). The resulting archive is checksummed and encrypted with AES-256-GCM using a separate `BANKPROPENSITY_BACKUP_ENCRYPTION_KEY`. PostgreSQL credentials are passed to `pg_dump` / `pg_restore` through libpq environment variables, not command-line arguments. PostgreSQL TLS must use `sslmode=verify-full` and a trusted CA.

**Backup procedure**

1. Stop public ingress, the web service and every worker. Confirm no upload, training, scoring, export, deletion or migration is in progress. The command cannot independently prove the system is quiesced.
2. Set the admin database DSN and backup key from a secret manager. Do not use a web/worker runtime DSN.

```powershell
$env:BANKPROPENSITY_ADMIN_DATABASE_URL = "<verified-TLS backup admin DSN>"
$env:BANKPROPENSITY_POSTGRES_CA_FILE = "C:\secure\postgres-ca.crt"
$env:BANKPROPENSITY_BACKUP_ENCRYPTION_KEY = "<separate secret-manager backup key>"
python scripts/backup_production.py --confirm-quiesced --instance "D:\BankPropensity\instance" --output-dir "D:\EncryptedBackups" --s3-uri "s3://YOUR-BACKUP-BUCKET/bankpropensity"
```

The S3 upload uses server-side KMS encryption in addition to the client-side AES-GCM envelope. Configure bucket versioning, restricted IAM access, lifecycle retention and (where required) S3 Object Lock separately. Keep the client-side backup key outside the bucket and outside the application database.

**Restore procedure**

1. Download the encrypted backup from S3 to a restricted host (for example, `aws s3 cp s3://YOUR-BACKUP-BUCKET/bankpropensity/<backup-file> .`).
2. Prepare a new PostgreSQL database on the target cluster. Run the full production migrations once against that database using the migration-owner DSN so the cluster-level roles (including `bankpropensity_definer`, `bankpropensity_runtime`, `bankpropensity_web_runtime` and `bankpropensity_worker_runtime`) exist before objects are restored. Create the target web/worker LOGIN roles and grant them to the correct runtime groups. Keep their passwords in a secret manager; the restore does not export or restore role passwords. Use a new instance path that does not already exist.
3. Set the same backup key and a verified-TLS admin DSN. The explicit database confirmation is mandatory because `pg_restore --clean` replaces objects in the named database.

```bash
export BANKPROPENSITY_ADMIN_DATABASE_URL='<verified-TLS restore admin DSN>'
export BANKPROPENSITY_POSTGRES_CA_FILE='/etc/bankpropensity/postgres-ca.crt'
export BANKPROPENSITY_BACKUP_ENCRYPTION_KEY='<same separate backup key>'
python scripts/restore_production.py \
  --backup-file ./bankpropensity-<timestamp>.bpbackup \
  --target-instance /srv/bankpropensity/restored-instance \
  --confirm-database-name bankpropensity \
  --runtime-uid 10001 \
  --runtime-gid 10001
```

The restore tool verifies AES-GCM authenticity and archive SHA-256 checksums, rejects unsafe archive paths and links, preserves PostgreSQL object owners and ACLs from the dump, restores PostgreSQL in a single transaction, and writes artifacts to a new instance directory. It assigns the restored artifact tree to the non-root container identity (Docker default UID/GID `10001:10001`) while retaining private directory/file modes `0700/0600`. Run the restore on a POSIX host with permission to `chown` to that identity (typically as root); override `--runtime-uid` and `--runtime-gid` only when the deployed image uses different IDs. Windows hosts cannot perform this ownership operation and must use a Linux maintenance host or the target container. Do not remove the owner/ACL data from a custom dump: the `SECURITY DEFINER` functions must retain `bankpropensity_definer` ownership and table/function grants must be preserved. After restoration, verify database migration checksums, runtime role memberships, the original application signing/encryption keys, dataset/model counts and model artifact loading before enabling ingress or workers.

The scripts are recovery tooling, not proof of a completed backup or restore drill. A production release still requires an actual encrypted off-site backup, object-retention configuration, a successful restore in an isolated environment, and recorded RPO/RTO results. Install PostgreSQL client tools (`pg_dump`, `pg_restore`) and AWS CLI on the operator host when using S3.

## Release verification

The CI workflow builds the production Docker image, exercises upload/profile/delete in Chromium, checks SQLite and PostgreSQL migrations, verifies repository/package migration copies, and audits the full production dependency extra. The Render demo is configured to deploy from main after successful GitHub checks and uses /health/ready; this does not make the free ephemeral filesystem suitable for durable production data.

## Remaining production verification

- Execute PostgreSQL migrations 0001-0011 and cross-tenant negative tests against the exact production PostgreSQL version and dedicated web/worker runtime roles. Existing web logins must be granted membership in `bankpropensity_web_runtime` before deploying this revision.
- Validate Redis/Valkey outage handling and shared rate-limit behaviour.
- Verify web and worker logins are distinct, the web login cannot execute cross-tenant queue functions, and the worker login can execute only the maintenance routines it requires.
- Run browser E2E tests and repeatable load tests in staging.
- Configure encrypted object storage before multi-replica deployment.
- Establish backups, restore drills, retention/deletion, key rotation, alerting, and incident response.

A local SQLite test suite and a small `/health` load smoke test do not demonstrate high availability or 100,000-user capacity.
