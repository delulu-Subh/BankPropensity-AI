# Production operations: durable storage, backup, restore, and worker topology

The public free Render demo remains a disposable portfolio demo. It uses guest workspaces and ephemeral SQLite. Never place real customer or bank data in that demo.

## Production topology

Run the web process and background worker as separate Render services. Both use the same PostgreSQL database and the same S3-compatible object-storage bucket/prefix, but different PostgreSQL runtime logins:

- Web: `BANKPROPENSITY_DATABASE_URL` using the restricted web runtime role.
- Worker: `BANKPROPENSITY_WORKER_DATABASE_URL` using the restricted worker runtime role.
- Both: `BANKPROPENSITY_ENV=production`, `BANKPROPENSITY_POSTGRES_CA_FILE`, `BANKPROPENSITY_ARTIFACT_SIGNING_KEY`, `BANKPROPENSITY_STORAGE_ENCRYPTION_KEY`, and identical object-storage configuration.
- Production web readiness checks PostgreSQL for a shared worker heartbeat. Worker heartbeat writes are mediated by a worker-only PostgreSQL function; the web role has read-only access through a boolean freshness function.
- Production object storage is mandatory. The application fails closed if `BANKPROPENSITY_OBJECT_STORAGE_BUCKET` is missing.

A Render persistent disk is attached to only one service and is not shared between web and worker containers. The application uses object storage as the durable source of truth and a local filesystem cache as a performance aid. The free demo does not have an attached persistent disk.

## S3-compatible object storage configuration

Set the following variables identically on web and worker:

| Variable | Purpose |
|---|---|
| `BANKPROPENSITY_OBJECT_STORAGE_BUCKET` | Private bucket name |
| `BANKPROPENSITY_OBJECT_STORAGE_PREFIX` | Object namespace; defaults to `bankpropensity` |
| `BANKPROPENSITY_OBJECT_STORAGE_REGION` | Region used by the SDK |
| `BANKPROPENSITY_OBJECT_STORAGE_ENDPOINT_URL` | Optional HTTPS S3-compatible endpoint |
| `BANKPROPENSITY_OBJECT_STORAGE_ACCESS_KEY_ID` / `BANKPROPENSITY_OBJECT_STORAGE_SECRET_ACCESS_KEY` | Optional static credentials; use workload identity/IAM role where available |
| `BANKPROPENSITY_OBJECT_STORAGE_SESSION_TOKEN` | Optional short-lived session token |
| `BANKPROPENSITY_OBJECT_STORAGE_SSE` | Server-side encryption: `AES256` (default), `aws:kms`, or `none` |
| `BANKPROPENSITY_OBJECT_STORAGE_KMS_KEY_ID` | Required when SSE is `aws:kms` |

Application AES-GCM encryption remains enabled independently of S3 server-side encryption. Keep the application encryption key and artifact-signing key stable across web/worker deploys and backups. Store secrets in Render environment settings or an external secret manager, never in Git or a Blueprint literal.

The bucket must be private, block public access, require TLS, and have versioning enabled. Grant only the configured prefix:
- Web and worker: list prefix, get objects, put objects, delete objects.
- Backup identity: list/get objects under the prefix; it must not modify application objects.
- Restore identity: write only to the dedicated empty restore bucket/prefix.

Use separate credentials/roles for runtime, backup and restore. Configure lifecycle rules and object version retention to match the data-retention policy. **Important:** with bucket versioning enabled, application deletes create delete markers; prior object versions remain recoverable until lifecycle expiration or an explicit version purge. Treat this as retained customer data, not immediate physical erasure. If a legal or contractual erasure request requires immediate purge, run a separately authorized version-purge procedure and verify it before closing the request. The restore script checks current versions and delete markers before accepting a destination prefix. The application stores encrypted object bodies; object names contain only opaque resource IDs and known file names.

## PostgreSQL backup

Use a dedicated read-only backup identity. The backup script exports PostgreSQL in custom format, synchronizes the encrypted object-storage prefix, archives the local cache for operational completeness, age-encrypts all backup payloads, and writes SHA-256 checksums.

Before running the script, pause web uploads and background workers so the PostgreSQL dump and object-store sync describe one quiescent application state. Set `BANKPROPENSITY_BACKUP_QUIESCED=1` only after confirming writes are paused. Then set `BANKPROPENSITY_DATABASE_URL`, `BANKPROPENSITY_INSTANCE`, `BANKPROPENSITY_OBJECT_STORAGE_BUCKET`, `BANKPROPENSITY_OBJECT_STORAGE_PREFIX`, `BANKPROPENSITY_BACKUP_DIR`, and `BANKPROPENSITY_BACKUP_AGE_RECIPIENT`. Configure the AWS CLI credential chain with read-only access to the bucket. Keep the backup directory on encrypted storage with independent retention and off-region copies.

```bash
BANKPROPENSITY_DATABASE_URL='postgresql://…' \
BANKPROPENSITY_INSTANCE='/srv/bankpropensity-cache' \
BANKPROPENSITY_OBJECT_STORAGE_BUCKET='bankpropensity-production' \
BANKPROPENSITY_OBJECT_STORAGE_PREFIX='bankpropensity' \
BANKPROPENSITY_BACKUP_DIR='/srv/backups/bankpropensity' \
BANKPROPENSITY_BACKUP_AGE_RECIPIENT='age1…' \
BANKPROPENSITY_BACKUP_QUIESCED='1' \
bash scripts/backup_production.sh
```

Required commands: `pg_dump`, `tar`, `sha256sum`, `realpath`, `date`, `age`, `aws`, and `mktemp`. The restore path additionally requires `pg_restore`, `psql`, and `python3`. Backup artifacts are encrypted before being retained in the backup directory. Protect the age recipient identity separately; never store its private key alongside backups.

## Restore drill

Restore only into a newly created empty PostgreSQL database, a new local cache directory, and a different empty S3 bucket/prefix. The restore script verifies SHA-256 checksums, decrypts into a private temporary directory, checks that the database and target bucket are empty, and refuses to restore over the original object-storage source. It never drops existing database objects and never uses the production bucket as a destination.

Set `BANKPROPENSITY_RESTORE_DATABASE_URL`, `BANKPROPENSITY_BACKUP_DIR`, `BANKPROPENSITY_RESTORE_INSTANCE`, `BANKPROPENSITY_RESTORE_OBJECT_STORAGE_BUCKET`, `BANKPROPENSITY_RESTORE_OBJECT_STORAGE_PREFIX`, and `AGE_IDENTITY_FILE`. Use a restore-only identity authorized to write only into the new restore bucket/prefix.

```bash
BANKPROPENSITY_RESTORE_DATABASE_URL='postgresql://…/bankpropensity_restore' \
BANKPROPENSITY_BACKUP_DIR='/srv/backups/bankpropensity/<backup-id>' \
BANKPROPENSITY_RESTORE_INSTANCE='/srv/restore/bankpropensity-cache' \
BANKPROPENSITY_RESTORE_OBJECT_STORAGE_BUCKET='bankpropensity-restore' \
BANKPROPENSITY_RESTORE_OBJECT_STORAGE_PREFIX='drills/<restore-id>' \
AGE_IDENTITY_FILE='/secure/restore-identity.txt' \
bash scripts/restore_production.sh
```

After restore, configure a test deployment to use the restored database and object prefix. Apply any pending migrations, verify signed model loads and dataset round trips, then run a training/scoring smoke test. Record restore duration, achieved RPO/RTO, and any errors. Never point the restore app at the live bucket or production database.

## Operational acceptance criteria

- Daily PostgreSQL dumps and S3 object snapshots/syncs, encrypted at rest and retained in a separate account or region.
- Quarterly restore drills, measured RPO/RTO, and application-level validation.
- Alerts on shared worker heartbeat age, queue age, retry exhaustion, database connectivity, object-store failures, backup age, and disk/cache pressure.
- Separate web and worker deployments using the same PostgreSQL database and object prefix.
- No production customer data on the public free demo.
- Before restarting or deploying any service that still has ephemeral local state, export user-owned datasets and reports.
