# Production infrastructure bootstrap and restore drill

This runbook is for the separate production candidate in `render-production.yaml`. It does not modify the public Free demo in `render.yaml`.

## 1. Current account state and deployment gate

**Owner decision recorded 2026-12-30:** Render billing is not available, no AWS account exists yet, the monthly budget is undecided, and independent assurance is deferred. Do not provision paid resources, create cloud credentials, merge the application PR, or deploy without a later explicit owner decision.

The separate Render production candidate Blueprint has now been created as `exs-dcqa6ltg1s2s73fmq42g`, sourced from `fix/enterprise-stlc-closeout-20261230/render-production.yaml`, with `autoSync=false`. Its first plan failed with `need_payment_info` for the database, Key Value, web, worker and monitor Cron. The Blueprint remains unapproved with zero managed resources. No AWS resources or credentials exist. The public Free demo remains separate and unchanged.


The connected Render workspace currently has no PostgreSQL instance. Its Redis-compatible test instance is suspended and Free. The public demo is a separate Free web service on `main`. The production Blueprint must use `create_new` and remain separate.

A previous Render planning attempt returned `need_payment_info` for the paid production database, web, worker and persistent Key Value resources. No paid resource has been created. Do not approve a Blueprint sync until billing is enabled and the full plan is reviewed. No application should be deployed with the current empty network allowlists or missing external credentials.

## 2. Provision Render resources without exposing the demo

1. Enable billing on the intended Render workspace.
2. Create/plan the production Blueprint from `render-production.yaml` using the reviewed feature branch `fix/enterprise-stlc-closeout-20261230` as the Blueprint source, `create_new`, and automatic deployment disabled. The production service definitions inside that Blueprint remain pinned to `main`; do not approve a deploy until the reviewed application changes have been merged to `main`.
3. Review the proposed database, Key Value, web and worker resources, regions, compute plans and recurring charges. Confirm no resource adopts or changes the public demo.
4. Approve only after reviewing the exact plan and required manual values. Keep production web and worker deploys off until the network and secrets below are configured.

The initial plan selects Singapore for all Render resources and an AWS S3/KMS region of `ap-southeast-1`.

## 3. Configure verified TLS and private-network access

The application deliberately requires PostgreSQL `sslmode=verify-full` and Redis `rediss://` with certificate and hostname validation.

**PostgreSQL:** use the Render database's external TLS connection string, not its internal connection string. Render's internal database endpoint uses a self-signed certificate and does not work with `verify-full`; the external endpoint has a publicly trusted certificate. Set:

- `BANKPROPENSITY_DATABASE_URL` to the web runtime role's external DSN
- `BANKPROPENSITY_WORKER_DATABASE_URL` to the worker runtime role's external DSN
- Include `sslmode=verify-full` and `sslrootcert=/etc/ssl/certs/ca-certificates.crt` in both URLs.

**Key Value:** use the external TLS `rediss://` connection URL, including the credentials shown by the Render Connect panel, with `ssl_cert_reqs=required` and `ssl_check_hostname=true`. Use the same connection value for `BANKPROPENSITY_RATE_LIMIT_STORAGE_URI` on web and worker.

**Critical network order:** the production Postgres and Key Value entries currently use `ipAllowList: []`, which is default-deny for external clients. After the web and worker resources are created, inspect each service's Render Dashboard **Connect → Outbound** tab and copy the exact CIDR ranges shown there. Render's shared egress ranges are regional and shared across services; the public docs do not provide a single static list to hardcode safely. Add those exact ranges to both the Postgres and Key Value `ipAllowList` fields in `render-production.yaml`, commit and push the updated Blueprint, then plan/review/approve that sync. Do not rely only on a Dashboard-only edit: a later Blueprint sync can restore the YAML allowlist. Do not use `0.0.0.0/0`. Keep service auto-deploy disabled until the allowlist update is applied. Re-check it whenever Render changes the service region or egress configuration.

The Postgres and Key Value resources must permit both web and worker egress because both processes connect directly to their external TLS endpoints. An empty allowlist is a safe initial state, not a working production configuration.

## 4. Provision S3, KMS and IAM

Follow `infra/aws/README.md` and apply the least-privilege policy templates:

- One artifact bucket for `bankpropensity-production/`, with public access blocked, versioning, SSE-KMS, HTTPS-only policy and a lifecycle rule for old object versions.
- A separate backup bucket for `bankpropensity-backups/`, with public access blocked, versioning, SSE-KMS and Object Lock if immutable retention is required. Object Lock must be enabled when the bucket is created.
- A customer-managed KMS key for the artifact bucket and a separate key for the backup bucket.
- A limited application principal and a separate backup-operator principal.

The application principal must not read or write the backup bucket. The backup operator needs to read the application artifact prefix for snapshotting/restoring and create/read encrypted objects in the backup bucket.

**Credential option A — Render OIDC:** preferred when the workspace is upgraded to Render Pro. Add the workspace-specific AWS identity provider with provider URL `oidc.render.com/<WORKSPACE_ID>` and audience `sts.amazonaws.com`. Create a separate IAM role/trust policy for the web and worker service IDs, restricted to each exact `sub` value `workspace:<WORKSPACE_ID>:environment:<ENVIRONMENT_ID>:service:<SERVICE_ID>`. For services outside an environment, Render uses `default` as the environment ID. Set each role ARN as `AWS_ROLE_ARN` on its matching Render service. Do not set `AWS_WEB_IDENTITY_TOKEN_FILE` manually; Render creates and rotates it automatically. Remove any stale static AWS key variables so boto3 does not select them ahead of the OIDC provider.

**Credential option B — IAM access key:** for the currently connected Free/Hobby workspace, create separate web and worker IAM principals with only `production-app-role-policy.json` permissions. Set each principal's key pair as `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` on its matching Render service. The monitor Cron must receive a third, separate read-only principal governed by `production-monitor-readonly-policy.json`. These three key pairs are dashboard-supplied fields in `render-production.yaml`; never put values in Git. Rotate each key independently. The backup/restore operator must use separate credentials with `production-backup-operator-policy.json`.

No AWS resources or credentials are created by these repository changes.

## 5. Create PostgreSQL runtime identities

After the managed database is ready and the external verified-TLS DSN works, use the repository's operator role-provisioning script with the database-owner/admin DSN. Create distinct web and worker login roles and verify the migration profile `managed-no-superuser`. Do not put the database owner DSN in the web or worker environment.

Before deploying services, verify:

- web role has only the web permissions and tenant RLS is forced on all nine tenant tables;
- worker role can claim/maintain jobs only through approved functions and has no web identity privileges;
- the migration runner has already applied the production migrations;
- web and worker DSNs both pass hostname and CA verification.

## 6. Create the first encrypted backup

Stop incoming web traffic and scale/stop every worker. Confirm no requests, scheduled tasks or jobs are writing. Take a database-consistent encrypted backup with the operator environment and command:

```powershell
$env:BANKPROPENSITY_STORAGE_BACKEND = "s3"
$env:BANKPROPENSITY_BACKUP_S3_KMS_KEY_ID = "<backup-kms-key-arn>"
$env:BANKPROPENSITY_BACKUP_S3_REGION = "ap-southeast-1"
python scripts/backup_production.py --confirm-quiesced --s3-uri "s3://<backup-bucket>/bankpropensity-backups"
```

The script requires `BANKPROPENSITY_ADMIN_DATABASE_URL`, `BANKPROPENSITY_BACKUP_ENCRYPTION_KEY`, the application storage encryption/signing keys, and S3 access via the separate operator credential chain. The backup package is checksummed and AES-GCM encrypted before its SSE-KMS upload.

Record the exact S3 object key, backup ID, checksum, timestamp, database name, KMS key IDs and key versions. Keep the backup-encryption secret and KMS recovery controls outside the backup bucket.

## 7. Isolated restore and RPO/RTO proof

Create a **separate empty PostgreSQL database/instance** and a new empty artifact cache path. Do not point the restore at the production database or the live artifact prefix.

```powershell
$env:BANKPROPENSITY_STORAGE_BACKEND = "s3"
$env:BANKPROPENSITY_BACKUP_S3_KMS_KEY_ID = "<backup-kms-key-arn>"
$env:BANKPROPENSITY_BACKUP_S3_REGION = "ap-southeast-1"
python scripts/restore_production.py --backup-s3-uri "s3://<backup-bucket>/bankpropensity-backups/<backup-file>.bpbackup" --target-instance "D:\\restore-drill\\instance" --confirm-database-name "<exact-target-database-name>"
```

The script downloads the encrypted backup atomically, verifies/decrypts it, restores PostgreSQL and artifacts into the new target, assigns runtime UID/GID 10001, and imports the artifact snapshot into the empty S3 prefix. If S3 import fails after the database restore, keep services stopped and use `scripts/publish_s3_restore_snapshot.py` to retry from the preserved local snapshot.

After restore, verify:

- backup manifest, database dump and artifact checksums;
- database migrations, tenant RLS and web/worker role grants;
- dataset listing/open, model loading, scoring and export;
- signed model manifest integrity and AES-GCM decryption;
- S3 object count, prefix and KMS key/version;
- UID/GID 10001 and private file/directory modes;
- web/worker readiness and queue processing in the isolated environment.

Measure actual elapsed recovery time and the age of the last recoverable committed write. Record the measured RTO and RPO; do not assign targets based on estimates.

## 8. Approval evidence

Production approval requires all of the following evidence attached to the release:

- Render resources provisioned and healthy in the separate production environment;
- restricted outbound CIDRs configured for Postgres and Key Value;
- external Postgres and Key Value TLS verification passed from both web and worker;
- S3/KMS bucket policy, IAM policy simulation and access tests passed;
- successful encrypted backup and isolated restore with checksums;
- RPO/RTO measured and accepted;
- authenticated staging load, worker interruption/recovery and accessibility tests passed.

Until then, the candidate remains **CI-verified but not production-approved**.
