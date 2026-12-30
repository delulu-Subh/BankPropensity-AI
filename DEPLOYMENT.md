# BankPropensity AI — Setup and Deployment (2.3.36)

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
| `BANKPROPENSITY_MONITOR_DATABASE_URL` | Scheduled Cron only; dedicated `bankpropensity_monitor_login` in `bankpropensity_monitor_runtime`; do not reuse web, worker or admin DSNs |
| `BANKPROPENSITY_RATE_LIMIT_STORAGE_URI` | Production requires `rediss://` with certificate and hostname verification; unavailable store fails requests closed with 503 |
| `BANKPROPENSITY_POSTGRES_CA_FILE` | Required in production; readable trusted CA file for PostgreSQL `sslmode=verify-full` |
| `BANKPROPENSITY_REDIS_CA_FILE` | Optional production CA file for Redis/Valkey; system trust is used when omitted |
| `BANKPROPENSITY_INSTANCE` | Private local cache/staging path. With `BANKPROPENSITY_STORAGE_BACKEND=filesystem`, this must be durable and shared by web/worker. With `s3`, it is only a per-instance cache and may be ephemeral. |
| `BANKPROPENSITY_WORKER_HEARTBEAT_BACKEND` | `file` (default) or `redis`; use `redis` when web and worker run as separate services/instances. |
| `BANKPROPENSITY_WORKER_HEARTBEAT_FILE` | File-mode only. Optional override; defaults to `<BANKPROPENSITY_INSTANCE>/.worker-heartbeat`. Web and worker must see the same private volume. |
| Redis heartbeat | Redis mode uses the verified `BANKPROPENSITY_RATE_LIMIT_STORAGE_URI` and the key `bankpropensity:worker:heartbeat` with a 180-second TTL. Readiness considers heartbeats older than 90 seconds stale and fails closed on Redis errors. |
| `BANKPROPENSITY_MIGRATIONS_DIR` | Directory containing `sqlite/` and `postgres/` migration folders; Docker sets `/app/migrations` |
| `BANKPROPENSITY_METRICS_TOKEN` | Optional scrape token for `/metrics` |
| `BANKPROPENSITY_STORAGE_BACKEND` | `filesystem` (default) or `s3`; use `s3` for horizontally scaled production web/worker services |
| `BANKPROPENSITY_S3_BUCKET` | Required when backend is `s3`; private application-artifact bucket name |
| `BANKPROPENSITY_S3_REGION` | Required S3 region; defaults to `AWS_REGION` when omitted |
| `BANKPROPENSITY_S3_PREFIX` | Optional object prefix; defaults to `bankpropensity` |
| `BANKPROPENSITY_S3_ENDPOINT_URL` | Optional S3-compatible endpoint; production requires HTTPS |
| `BANKPROPENSITY_S3_KMS_KEY_ID` | Optional KMS key ID; when absent uploads use S3-managed AES256 server-side encryption |
| AWS identity | Prefer workload IAM/OIDC identity scoped per service. Render's workload OIDC integration is available only on Pro workspaces and above; the currently connected workspace is Free. Until the workspace is eligible, use a dedicated, restricted service-specific IAM key as a secret (not in the repository), rotate it, and never reuse backup-bucket credentials. The drift-monitor Cron identity must be read-only for its configured artifact prefix and must not inherit web/worker or backup permissions. |

`BANKPROPENSITY_STORAGE_ENCRYPTION_KEY` protects stored dataset CSVs/metadata, trained model artifacts/metadata, exports, and staged batch inputs using AES-256-GCM. It is a separate key from the Flask session and model-signing secrets and must be identical in the web and worker processes. Back it up in a secret manager. Loss of the key makes ciphertext unreadable; rotating it requires a controlled decrypt/re-encrypt procedure. The application does not encrypt SQLite database pages, so this is file-level encryption and not a complete database encryption-at-rest guarantee.

For split web/worker deployments (for example, Render web and background-worker services), set `BANKPROPENSITY_WORKER_HEARTBEAT_BACKEND=redis` on both services. Do not set a file heartbeat path in this topology: Render services do not share their container filesystems. The worker refreshes a Redis key with a 180-second TTL; web readiness returns 503 when the key is missing, older than 90 seconds, malformed, or Redis is unavailable. The existing Docker Compose deployment may keep the default `file` backend because web and worker intentionally mount the same private named volume.

**Render TLS detail:** Render's Key Value Blueprint `connectionString` property is an internal `redis://` URL, which does not satisfy this application's production Redis TLS requirement. The production candidate therefore deliberately uses a manual `BANKPROPENSITY_RATE_LIMIT_STORAGE_URI` on both services. After provisioning Key Value, enable its external TLS connection, obtain its `rediss://` URL, and set that URL as the manual secret value for web and worker. Keep the Key Value external access allowlist empty until the Render web/worker outbound IP ranges are known; then add only those required egress CIDRs. Do not replace it with an internal `redis://` URL or disable certificate/hostname verification.

### Shared S3 artifact storage

The production package includes a boto3-backed S3-compatible storage adapter. Set `BANKPROPENSITY_STORAGE_BACKEND=s3` identically on the web and worker services, and set the same bucket, region and object prefix on both. Dataset CSVs, metadata, model artifacts, signed model manifests and exports are encrypted by the application's AES-256-GCM envelope before upload. Uploads also request S3 server-side encryption (`AES256` by default, or `aws:kms` when `BANKPROPENSITY_S3_KMS_KEY_ID` is configured). Every read fetches the authoritative object; the local `BANKPROPENSITY_INSTANCE` path is only a cache/staging directory in S3 mode.

Configure the application-artifact bucket outside the application before deploying:

1. Block all public access and enable bucket versioning. Add a lifecycle policy for noncurrent versions and incomplete multipart uploads. Keep the separate encrypted backup bucket under a different IAM identity.
2. Grant the application role `s3:ListBucket` on the bucket with an `s3:prefix` condition restricted to the configured prefix (the adapter only lists `BANKPROPENSITY_S3_PREFIX/`). Grant `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:AbortMultipartUpload`, and `s3:ListMultipartUploadParts` only on objects under that prefix. Do not grant bucket-wide object access. When using a customer-managed KMS key, grant only `kms:GenerateDataKey` and `kms:Decrypt` on that key. The adapter's startup probe lists at most one key under the configured prefix instead of using a bucket-wide `HeadBucket` check.
3. Set `BANKPROPENSITY_STORAGE_BACKEND=s3`, `BANKPROPENSITY_S3_BUCKET`, `BANKPROPENSITY_S3_REGION`, the same `BANKPROPENSITY_S3_PREFIX` on web and worker, and the restricted credentials/role. Use an HTTPS endpoint for S3-compatible providers.
4. Deploy both web and worker with the same signing and storage-encryption keys. Upload a synthetic dataset, confirm its objects exist in the configured prefix, read it from a separate worker/web instance, train and load a synthetic model, download an export, then delete the test records and verify the bucket reflects the expected object lifecycle.

The adapter's tests use a fake S3 client and do not prove access to a real bucket, its IAM policy, versioning, lifecycle or KMS configuration. Do not mark OPS-001 closed until those are configured and a cross-instance read/write test has passed.

`BANKPROPENSITY_ADMIN_DATABASE_URL` is for one-off CLI migration and provisioning commands only. Do not set it in the web/worker runtime. In production, `bankpropensity-cli` refuses to use the runtime DSN for administrative commands unless an admin DSN is supplied.

### PostgreSQL roles

The final PostgreSQL security model uses a distinct `NOLOGIN NOSUPERUSER NOBYPASSRLS` function-owner role. Its `SECURITY DEFINER` functions receive explicit per-table RLS policies only for the exact global login lookup, queue claim/recovery, and expiry-cleanup operations. The function owner does not own tenant tables and cannot bypass row-level security. Migration `0013_managed_postgres_function_roles.sql` enforces this model for both self-hosted and managed PostgreSQL installations. The web login inherits `bankpropensity_web_runtime`, which inherits the limited `bankpropensity_runtime` group and has scoped identity access plus `lookup_user_for_login(citext)`. The worker login inherits `bankpropensity_worker_runtime`, which alone receives execute rights for cross-tenant queue claim/recovery. Neither runtime login can access the other process's functions, inherit `bankpropensity_definer`, own tenant tables, bypass RLS, or create objects in `public`. Application startup validates these constraints. Historical migrations `0003` and `0007` remain checksum-pinned and unchanged.

Provision the runtime logins using the operator-only script. Store these values in a secret manager and expose them only to the one-off operator shell:

- BANKPROPENSITY_ADMIN_DATABASE_URL: verified-TLS DSN for a PostgreSQL migration owner. Self-hosted bootstrap uses superuser. Render-managed PostgreSQL uses the `--managed-postgres-no-superuser` profile and requires CREATEROLE but not superuser.
- BANKPROPENSITY_POSTGRES_CA_FILE: readable CA file used by sslmode=verify-full.
- BANKPROPENSITY_WEB_DB_PASSWORD and BANKPROPENSITY_WORKER_DB_PASSWORD: two distinct, independently generated passwords, each at least 32 characters.
- BANKPROPENSITY_MONITOR_DB_PASSWORD: a third, distinct 32+ character password when scheduled drift monitoring is enabled.

The script creates or rotates `bankpropensity_web_login` and `bankpropensity_worker_login`, validates their attributes and exact group memberships, and refuses existing roles with extra memberships or unsafe attributes. It checks privileges before applying migrations. In managed mode it sets the managed migration profile only for the migration call, then restores the previous process environment. It never prints passwords or connection strings.

PowerShell operator sequence for a Render-managed database:

    $env:BANKPROPENSITY_ENV = "production"
    $env:BANKPROPENSITY_ADMIN_DATABASE_URL = "<verified-TLS-external-managed-Postgres-DSN>"
    $env:BANKPROPENSITY_POSTGRES_CA_FILE = "C:\\secure\\postgres-ca.crt"
    # Populate both password variables from your secret manager; never put them in command arguments.
    python scripts/provision_postgres_runtime_roles.py --managed-postgres-no-superuser --include-monitor
    python scripts/provision_postgres_runtime_roles.py --managed-postgres-no-superuser --include-monitor --apply

The first command is a no-write preflight. The second requires `CREATEROLE` (or superuser), registers the original checksums for legacy migrations `0003` and `0007` without executing their superuser-only SQL, applies `0013` to create the scoped `NOBYPASSRLS` function owner, and provisions the web, worker and monitor login roles when `--include-monitor` is supplied. Do not use this profile on an existing database that already ran the legacy BYPASSRLS migrations unless you have verified the new `0013` conversion path against a restorable copy first. For self-hosted PostgreSQL, omit `--managed-postgres-no-superuser` and run with a superuser migration DSN.

The script can rotate the login passwords on a rerun, so refresh the corresponding secret-manager entries before reconfiguring services. The two runtime users must never inherit each other's groups. Neither application login may inherit `bankpropensity_definer`.

Set BANKPROPENSITY_DATABASE_URL to the bankpropensity_web_login DSN in the web service, BANKPROPENSITY_WORKER_DATABASE_URL to the separate bankpropensity_worker_login DSN in the worker service, and BANKPROPENSITY_MONITOR_DATABASE_URL to bankpropensity_monitor_login on each scheduled monitor Cron service. Keep BANKPROPENSITY_ADMIN_DATABASE_URL out of all long-running services. Startup fails if the web or worker DSN does not have its expected role membership, forced RLS, or exact queue-function privileges. On Render, use each database's external hostname/URL with sslmode=verify-full and a trusted CA bundle; the internal URL uses self-signed TLS and cannot satisfy the application's hostname-verification requirement. Keep the Postgres external IP allowlist empty until you obtain the Render web and worker outbound CIDRs, then add only those CIDRs. Do not use sslmode=require or disable verification to make an internal URL work.

For an existing login that you deliberately retain, do not reuse it until a database administrator has removed unintended inherited roles and verified it cannot execute the other process's capabilities. The new script intentionally refuses logins with unexpected direct privilege-group memberships.

**Render Postgres TLS detail:** Render's internal Postgres URL uses self-signed certificates and does not support sslmode=verify-full. This application intentionally requires full certificate and hostname verification, so the production candidate uses operator-supplied external Render Postgres URLs with sslmode=verify-full and a trusted CA file. Its Postgres ipAllowList starts empty. Before enabling either service, add only the current outbound CIDRs shown for the production web and worker services. Render's regional outbound ranges are shared by services unless dedicated outbound IPs are purchased; dedicated IPs are optional and carry a separate charge.

The production readiness probe checks web dependencies and worker heartbeat freshness. For separate web and worker services (such as Render), set BANKPROPENSITY_WORKER_HEARTBEAT_BACKEND=redis on both services. It uses the verified rediss:// rate-limit store so no shared container filesystem is required; missing, stale or unavailable Redis heartbeat returns HTTP 503. Docker Compose can retain file mode because web and worker intentionally mount the same private instance volume.

For a manual review of pending SQL before applying it, the normal CLI remains available. On managed PostgreSQL, set the profile so the dry-run reports the two deferred legacy migrations:

    $env:BANKPROPENSITY_ENV = "production"
    $env:BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE = "managed-no-superuser"
    $env:BANKPROPENSITY_ADMIN_DATABASE_URL = "<verified-TLS-managed-Postgres-DSN>"
    python -m bankpropensity.cli migrate --dry-run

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

The backup commands capture the PostgreSQL database and all application artifacts. With `BANKPROPENSITY_STORAGE_BACKEND=filesystem`, the complete private instance directory is archived. With `BANKPROPENSITY_STORAGE_BACKEND=s3`, the command enumerates every object under the configured application bucket/prefix and materializes the complete prefix into a temporary snapshot before archiving; it does not rely on the per-instance local cache. The resulting archive is checksummed and encrypted with AES-256-GCM using a separate `BANKPROPENSITY_BACKUP_ENCRYPTION_KEY`. PostgreSQL credentials are passed to `pg_dump` / `pg_restore` through libpq environment variables, not command-line arguments. PostgreSQL TLS must use `sslmode=verify-full` and a trusted CA.

**Backup procedure**

1. Stop public ingress, the web service and every worker. Confirm no upload, training, scoring, export, deletion or migration is in progress. The command cannot independently prove the system is quiesced.
2. Set the admin database DSN and backup key from a secret manager. Do not use a web/worker runtime DSN.

When `BANKPROPENSITY_STORAGE_BACKEND=s3`, run the command from an operator host with read/list access to the application artifact bucket/prefix and write access to the separate backup bucket. Set the same application bucket, region, prefix and S3-compatible endpoint used by web/worker, plus the application storage-encryption key. Use operator credentials that are separate from the long-running application role; they must be able to read the source prefix and write only to the backup destination.

```powershell
$env:BANKPROPENSITY_ADMIN_DATABASE_URL = "<verified-TLS backup admin DSN>"
$env:BANKPROPENSITY_POSTGRES_CA_FILE = "C:\secure\postgres-ca.crt"
$env:BANKPROPENSITY_BACKUP_ENCRYPTION_KEY = "<separate secret-manager backup key>"
python scripts/backup_production.py --confirm-quiesced --instance "D:\BankPropensity\instance" --output-dir "D:\EncryptedBackups" --s3-uri "s3://YOUR-BACKUP-BUCKET/bankpropensity"
```

The S3 upload uses server-side KMS encryption in addition to the client-side AES-GCM envelope. Configure the backup destination bucket's versioning, restricted IAM access, lifecycle retention and (where required) S3 Object Lock separately. Keep the client-side backup key outside the bucket and outside the application database. In S3 artifact mode, the source object prefix is downloaded completely before the encrypted backup is generated; the backup file is then uploaded to the separate backup destination.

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

The restore tool verifies AES-GCM authenticity and archive SHA-256 checksums, rejects unsafe archive paths and links, preserves PostgreSQL object owners and ACLs from the dump, restores PostgreSQL in a single transaction, and writes artifacts to a new instance directory. In S3 mode, it verifies that the destination object prefix is empty before restoring the database, then publishes the complete artifact snapshot to S3 with model manifests uploaded last. If S3 publication fails after database restore, the local artifact snapshot is preserved and `scripts/publish_s3_restore_snapshot.py --instance <restored-path>` can retry publication while services remain stopped. It assigns the restored artifact tree to the non-root container identity (Docker default UID/GID `10001:10001`) while retaining private directory/file modes `0700/0600`. Run the restore on a POSIX host with permission to `chown` to that identity (typically as root); override `--runtime-uid` and `--runtime-gid` only when the deployed image uses different IDs. Windows hosts cannot perform this ownership operation and must use a Linux maintenance host or the target container. Do not remove the owner/ACL data from a custom dump: the `SECURITY DEFINER` functions must retain `bankpropensity_definer` ownership and table/function grants must be preserved. After restoration, verify database migration checksums, runtime role memberships, the original application signing/encryption keys, dataset/model counts and model artifact loading before enabling ingress or workers.

If `restore_production.py` reports that PostgreSQL and the local artifact restore completed but the S3 publish failed, leave web and worker stopped and retry the S3 object publication from the preserved restored directory:

    python scripts/publish_s3_restore_snapshot.py --instance /var/lib/bankpropensity-restored

The retry command refuses a non-empty target prefix; remove/inspect any partial object import through the storage administrator before retrying. Do not point it at the live production prefix unless the intended restore target is a separate, empty prefix.

The scripts are recovery tooling, not proof of a completed backup or restore drill. A production release still requires an actual encrypted off-site backup, object-retention configuration, a successful restore in an isolated environment, and recorded RPO/RTO results. Install PostgreSQL client tools (`pg_dump`, `pg_restore`) and AWS CLI on the operator host when using S3.



## Scheduled drift and delayed-outcome monitoring

The scheduled monitor is a tenant-scoped command, not a cross-tenant administrator scan. Configure one scheduler invocation per organization so PostgreSQL row-level security remains active and the job can only inspect that organization's promoted models and uploaded datasets.

Apply PostgreSQL migrations through `0018_model_drift_alert_outbox.sql` before enabling the scheduler. The task uses the dedicated `bankpropensity_monitor_login` (not the web, worker or migration-owner login), the same artifact signing/encryption keys as the web service, and the same object-storage backend and prefix. Its database group is a separate `NOLOGIN`, `NOBYPASSRLS` role with tenant-scoped read access to datasets/models/registry, drift-report/outbox writes, and audit inserts only. For S3, give the monitor service a separate read-only artifact-prefix IAM identity; on the current Free/Hobby workspace this is a dedicated key pair using `production-monitor-readonly-policy.json`, while a future Pro/OIDC deployment may use a service-specific IAM role. It does not need object writes or deletes. The script requires a valid organization UUID and caps a single invocation at 500 model/dataset pairs.

Example Linux/Render Cron environment (store values in secret environment settings, not in this file):

```bash
export BANKPROPENSITY_ENV=production
export BANKPROPENSITY_MONITOR_DATABASE_URL='<dedicated monitor-runtime PostgreSQL DSN with verified TLS>'
export BANKPROPENSITY_POSTGRES_CA_FILE='/etc/bankpropensity/postgres-ca.crt'
export BANKPROPENSITY_ORG_ID='<one organization UUID>'
export BANKPROPENSITY_INSTANCE='/var/lib/bankpropensity'
export BANKPROPENSITY_ARTIFACT_SIGNING_KEY='<same external signing key as web>'
export BANKPROPENSITY_STORAGE_ENCRYPTION_KEY='<same application storage key as web>'
export BANKPROPENSITY_STORAGE_BACKEND=s3
export BANKPROPENSITY_S3_BUCKET='<application artifact bucket>'
export BANKPROPENSITY_S3_REGION='<bucket region>'
export BANKPROPENSITY_S3_PREFIX='bankpropensity'
python scripts/run_scheduled_drift_monitor.py --max-pairs 250
```

Schedule this command at an approved interval (for example, daily) using a persistent scheduled-job host with network access to PostgreSQL and the artifact store. On Render, a Cron Job is a separately provisioned service and may incur plan charges; this repository change does not create or activate a paid service. Do not schedule it on the public Free demo or use its ephemeral local filesystem for durable model artifacts.

The monitor compares new, ready datasets uploaded after a registry version was promoted. It persists the feature-drift report and emits immutable audit events for moderate/high drift signals. A feature-only upload does not establish predictive-performance drift. When outcomes mature, upload a target-labelled follow-up dataset; the next scheduled scan then evaluates the actual labels against the model. Repeated scans of an unchanged dataset fingerprint are skipped. A changed fingerprint is re-evaluated and the report check count is incremented.

Moderate/high alerts are persisted in a tenant-scoped outbox in the same transaction as the drift report and audit event. When `BANKPROPENSITY_ALERT_WEBHOOK_URL` and a 32+ character `BANKPROPENSITY_ALERT_WEBHOOK_SECRET` are configured, the scheduler sends HTTPS-only HMAC-SHA256 signed JSON with a stable idempotency key, a two-minute lease, exponential retry and dead-lettering after eight attempts. The receiver must verify the HMAC over the exact raw body and deduplicate by `Idempotency-Key`. Until these variables are configured, alerts remain durably queued, not delivered.

## Release verification

The CI workflow builds the production Docker image, exercises upload/profile/delete in Chromium, checks SQLite and PostgreSQL migrations, verifies repository/package migration copies, and audits the full production dependency extra. The Render demo is configured to deploy from main after successful GitHub checks and uses /health/ready; this does not make the free ephemeral filesystem suitable for durable production data.

## Remaining production verification

- Execute all PostgreSQL migrations through 0018 and cross-tenant negative tests against the exact production PostgreSQL version and dedicated web/worker/monitor runtime roles. Existing web logins must be granted membership in `bankpropensity_web_runtime` before deploying this revision.
- Validate Redis/Valkey outage handling and shared rate-limit behaviour.
- Verify web and worker logins are distinct, the web login cannot execute cross-tenant queue functions, and the worker login can execute only the maintenance routines it requires.
- Run browser E2E tests and repeatable load tests in staging.
- Configure encrypted object storage before multi-replica deployment.
- Configure a separate versioned S3/KMS backup destination and IAM identity, execute a real encrypted offsite backup, restore to a clean isolated PostgreSQL + S3 target, verify tenant/model/artifact counts and ownership, and record measured RPO/RTO.

A local SQLite test suite and a small `/health` load smoke test do not demonstrate high availability or 100,000-user capacity.


## CI backup/restore recovery evidence

The PostgreSQL integration workflow boots two isolated PostgreSQL 16 clusters with certificate-verified TLS, migrates both, and provisions the same runtime roles. It inserts a known database marker and artifact marker, creates an AES-256-GCM encrypted backup from the source cluster, restores it to the separate recovery cluster and a new artifact directory, then verifies both markers. The workflow uploads `ci_backup_restore_drill.json` with observed backup/restore timings and backup size.

This is an automated recovery-code integration test in disposable CI infrastructure. It does **not** prove off-site durability, AWS S3/KMS/IAM access, production traffic recovery, operational RPO, or production RTO. The measured restore timing excludes infrastructure provisioning, service warm-up, DNS, secret retrieval, external storage latency and traffic cutover. Production RPO/RTO remain unmeasured until the same exercise is run against an approved isolated production-equivalent environment and the full recovery process is timed.


## Local CI readiness load baseline

The container build job sends four concurrent workers to the loopback-only readiness endpoint for 45 seconds and stores request rate, error rate and p50/p95/p99 response latency in `ci_local_load_baseline.json`. This is an inexpensive regression signal for the containerized demo process. It is not authenticated traffic, an ML workload, a sustained soak test or a production-equivalent capacity test; it must not be used to set customer-facing SLA limits.


## Scheduled drift-monitor database identity

Production drift monitoring must run with a dedicated PostgreSQL login, not the web or worker login. Apply migrations `0017_scheduled_monitor_runtime.sql` and `0018_model_drift_alert_outbox.sql`, then set a third, distinct password from the secret manager in `BANKPROPENSITY_MONITOR_DB_PASSWORD`. Run the operator script with `--include-monitor`; it provisions `bankpropensity_monitor_login` as a member of `bankpropensity_monitor_runtime` and validates the role boundary. Do not hand-create a different monitor login or grant it shared runtime memberships.

Set `BANKPROPENSITY_MONITOR_DATABASE_URL` on each scheduled job to this login's external PostgreSQL URL with `sslmode=verify-full` and the configured CA bundle. The scheduled process rejects the web, worker, shared-runtime and definer identities. Its privileges are limited to reading tenant-scoped datasets, trained models and approved registry entries, writing drift reports, and appending audit alerts. It cannot read user identities, jobs, audit history, or enumerate organizations.

Each cron instance is pinned to exactly one tenant using `BANKPROPENSITY_ORG_ID`. Provision one job per tenant; do not grant the monitor role cross-tenant enumeration. The checked-in production Blueprint declares a six-hour schedule for one tenant and serves as a template to duplicate for each additional tenant. Do not approve its sync until the tenant ID, monitor DB login, dedicated read-only S3 key pair/role, outbound network allowlists and alert destination have been configured.

### Durable external drift alerts

Every high/moderate drift event is written to `model_drift_alert_outbox` in the same tenant transaction as its drift report and audit event. The scheduler delivers pending events with HTTPS-only HMAC-SHA256 signed JSON, an `Idempotency-Key`, two-minute delivery leases, exponential retry, and a dead-letter state after eight attempts. A failed send does not erase the alert.

Configure `BANKPROPENSITY_ALERT_WEBHOOK_URL` and a random 32+ character `BANKPROPENSITY_ALERT_WEBHOOK_SECRET` on each tenant's cron resource. The receiver must verify `X-BankPropensity-Signature: sha256=<hex HMAC>` over the exact raw request body and de-duplicate by `Idempotency-Key`. The payload contains organization/model/dataset identifiers, drift status, label availability and a source fingerprint; it does not include customer rows or features. An HTTPS incident gateway can fan out to email, Slack, Teams or PagerDuty. Until those two variables are configured, alerts remain durably queued and are not represented as delivered.


See docs/DEPENDENCY_SECURITY_EXCEPTIONS.md for the temporary one-CVE Pillow exception and mandatory 2027-01-02 revalidation.


## Production model approval and release separation

The model registry enforces two-person maker/checker controls:

- A model creator cannot approve, promote or roll back their own model.
- The user who approved a registry version cannot promote or roll back that same version.
- Approval and production promotion are recorded as separate lifecycle events with distinct user IDs.
- Production release managers must review the recorded validation/model-card evidence before promotion. Rollback is also an audited state transition.

This is an application-level separation-of-duties control, not an independent model-risk audit. Production must additionally require an authorized model-risk reviewer, documented approval evidence, and a periodic revalidation sign-off under the operator's model-risk policy.

### Render production candidate — prerequisites

The checked-in `render-production.yaml` is a separate candidate Blueprint; it does not replace the public Free demo's `render.yaml`. A production Blueprint registration/initial-planning attempt was blocked because the connected Render workspace requires payment information. A successful planned sync was not confirmed, so do not treat the Blueprint as registered or applied. No resource was provisioned.

Before planning a sync, enable the necessary Render billing, verify the exact plan and monthly cost for each proposed service, and establish the production AWS identity and S3/KMS resources. The workspace currently uses the Free plan; Render workload OIDC requires Pro or higher. See the [Render OIDC documentation](https://render.com/docs/oidc) before choosing the Pro OIDC route or a separately scoped secret-based AWS identity.

The production Blueprint deliberately leaves PostgreSQL and Key Value IP allowlists empty. After the new web/worker services exist, copy their exact outbound CIDRs from their Render Connect settings and allow only those ranges. Do not use `0.0.0.0/0`. The Postgres/Key Value external URLs must use verified TLS. The production S3 bucket, KMS key ID, bucket policy, IAM identity, monitor login, tenant organization UUID and alert receiver URL/signing secret are manual prerequisites; do not deploy with placeholders.

The scheduled drift Cron expression `0 */6 * * *` is interpreted in UTC by Render. Cron instances do not have persistent disks; the monitor uses S3 as the durable artifact store and only its local path as cache/staging. Provision one Cron service per tenant with one `BANKPROPENSITY_ORG_ID`; do not create a single cross-tenant monitor login.
