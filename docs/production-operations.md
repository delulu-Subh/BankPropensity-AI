# Production operations: backup, restore, and worker topology

This document is an operational template for a production deployment. It does not make the public free Render demo durable: that demo uses SQLite and an ephemeral filesystem. Do not store real customer or bank data in that demo.

## Required production topology

Run the web process and the background worker as separate services. Both must use the same PostgreSQL database and the same durable object-storage bucket/prefix, but different PostgreSQL runtime roles:

- Web: `BANKPROPENSITY_DATABASE_URL` using the restricted web runtime role.
- Worker: `BANKPROPENSITY_WORKER_DATABASE_URL` using the dedicated worker runtime role.
- Both: `BANKPROPENSITY_ENV=production`, `BANKPROPENSITY_POSTGRES_CA_FILE`, `BANKPROPENSITY_ARTIFACT_SIGNING_KEY`, `BANKPROPENSITY_STORAGE_ENCRYPTION_KEY`, and identical object-storage configuration.
- Web readiness: `BANKPROPENSITY_REQUIRE_WORKER_HEARTBEAT=1` only when the heartbeat is written to a shared durable/observable location. A local heartbeat file is not shared across separate containers; use a worker heartbeat table or external health signal before enabling this across services.

The current `Storage` implementation is filesystem-backed. The public demo does not have persistent disk. Before a production split across web and worker services, replace the local storage adapter with an encrypted object-storage adapter (S3-compatible or equivalent) and share its bucket/prefix across both services. Do not point two containers at independent local filesystems.

## PostgreSQL backup

Use a dedicated backup identity with the minimum read privileges needed for a consistent dump. Set `BANKPROPENSITY_DATABASE_URL` to the backup connection string and `BANKPROPENSITY_BACKUP_DIR` to a protected directory. The backup script creates a custom-format dump, a storage archive, and SHA-256 checksums. Keep backup encryption and retention controls in the storage platform; do not commit backup artifacts or credentials.

Run:

```bash
BANKPROPENSITY_DATABASE_URL='postgresql://…' \
BANKPROPENSITY_INSTANCE='/srv/bankpropensity-data' \
BANKPROPENSITY_BACKUP_DIR='/srv/backups/bankpropensity' \
bash scripts/backup_production.sh
```

The script requires `pg_dump`, `tar`, and `sha256sum`. It fails closed if the database URL or storage directory is missing.

## Restore drill

Restore into a newly created, empty PostgreSQL database, never over the live database. The restore script validates the archive checksum and archive directory, then restores with `pg_restore --exit-on-error`. It also verifies the storage archive checksum and extracts it into a new destination. After restore, run migrations/status checks and an application smoke test against the restored environment.

```bash
BANKPROPENSITY_RESTORE_DATABASE_URL='postgresql://…/bankpropensity_restore' \
BANKPROPENSITY_BACKUP_DIR='/srv/backups/bankpropensity/<backup-id>' \
BANKPROPENSITY_RESTORE_INSTANCE='/srv/restore/bankpropensity' \
bash scripts/restore_production.sh
```

The restore destination must not already exist. Never use a production URL as the restore target.

## Operational acceptance criteria

- Daily automated PostgreSQL backups, encrypted at rest, with retention and off-region copies.
- Object-storage versioning or immutable backup copies, lifecycle rules, and least-privilege access.
- A restore drill at least quarterly, with measured RPO/RTO and application-level validation.
- Alerts on worker heartbeat age, queued-job age, retry exhaustion, database connectivity, object-store failures, and backup age.
- Separate web and worker deploys, rolling restart tests, and no local per-container state.
- Before any deploy that may restart the public demo, export user-owned datasets and reports. The free demo remains disposable until persistent storage is configured.
