# AWS storage and IAM bootstrap

This directory contains least-privilege policy templates. They are **templates, not deployed AWS resources**. Replace every `REPLACE_WITH_...` value in the AWS console or your own infrastructure-as-code repository. Do not commit access keys, account credentials, or populated secret files to this repository.

## Separate the data planes

Create two buckets in `ap-southeast-1`:

1. **Artifact bucket**: application data under `bankpropensity-production/`. The web and worker role needs access only to this prefix. Object deletion is required by dataset/model deletion, so do not enable Object Lock on this bucket.
2. **Backup bucket**: encrypted backup packages under `bankpropensity-backups/`. Enable versioning and Object Lock at bucket creation if immutable retention is required. Give the application role no access to this bucket.

For both buckets, enable S3 Block Public Access (all four settings), disable ACLs with bucket-owner-enforced Object Ownership, require HTTPS, and use SSE-KMS with a dedicated customer-managed KMS key. Enable bucket versioning. Configure lifecycle rules for noncurrent versions and incomplete multipart uploads. Set a documented retention period based on operational/legal requirements; do not invent one.

Apply `artifact-bucket-policy.json` to the artifact bucket and `backup-bucket-policy.json` to the backup bucket after substituting the exact bucket names, account ID, and KMS key ARNs. Set each bucket's default encryption to its matching KMS key as well. Both policies reject insecure transport and uploads that do not explicitly request the matching key.

## IAM principals

- Attach `production-app-role-policy.json` to the Render application principal. This principal can read, write and delete only the artifact prefix and use only the artifact KMS key through S3. It must not read the backup bucket.
- Attach `production-backup-operator-policy.json` to a separate operator role. It can read the artifact prefix for snapshots, publish restored artifacts, and create/read encrypted backup objects in the backup bucket. It cannot delete backup objects. Keep its credentials separate from the web and worker runtime.

The backup scripts use the standard boto3 credential chain. For a local operator workstation, use an AWS profile/assumed role; for a controlled operator runner, use a separate role. Do not copy operator credentials into the web or worker service.

## Render OIDC versus IAM access keys

Preferred: use Render's AWS OIDC integration. In AWS IAM, add an OIDC provider with URL `oidc.render.com/<WORKSPACE_ID>` and audience `sts.amazonaws.com`. Create separate application roles for web and worker with trust policies restricted to each exact subject: `workspace:<WORKSPACE_ID>:environment:<ENVIRONMENT_ID>:service:<SERVICE_ID>`. For services outside an environment, Render uses `default` as the environment ID. Use `render-oidc-trust-policy.json` as the trust-policy template and create one role per service ID. Attach `production-app-role-policy.json` to both roles. Set the matching role ARN as `AWS_ROLE_ARN` on each Render service. Render automatically sets and rotates `AWS_WEB_IDENTITY_TOKEN_FILE`; do not set that path yourself. Remove static AWS key variables if switching to OIDC so the SDK selects web identity. OIDC requires a Render Pro workspace or higher. Do not use a wildcard subject.

Fallback for the currently connected Free/Hobby workspace: create separately scoped IAM principals for web and worker, each with only the application policy above, and enter each access key ID/secret only in the matching service's Render Environment UI as `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. The production Blueprint declares these as required dashboard-supplied fields; no credential value is committed. Rotate keys and do not share the worker/web keys with the monitor or backup operator. The monitor Cron requires a separate read-only principal with only `production-monitor-readonly-policy.json`; set its own access-key pair on that Cron service.

## Required Render application environment

For both web and worker:

- `BANKPROPENSITY_STORAGE_BACKEND=s3`
- `BANKPROPENSITY_S3_BUCKET=<artifact bucket>`
- `BANKPROPENSITY_S3_REGION=ap-southeast-1`
- `BANKPROPENSITY_S3_PREFIX=bankpropensity-production`
- `BANKPROPENSITY_S3_KMS_KEY_ID=<artifact KMS key ARN>`
- `AWS_REGION=ap-southeast-1`

The current production Blueprint represents the key-based fallback: `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` are required dashboard-supplied secrets on web, worker and monitor. Use a unique principal/key pair per service; attach the application policy to web/worker and the read-only monitor policy to Cron. If the workspace is upgraded to Pro and OIDC is configured, replace the corresponding key pair with that service's `AWS_ROLE_ARN` and remove both static key variables so boto3 selects web identity.

## Operator backup environment

For a backup or restore operator, set:

- `BANKPROPENSITY_ADMIN_DATABASE_URL`: verified-TLS DSN for an operator database role
- `BANKPROPENSITY_BACKUP_ENCRYPTION_KEY`: strong secret from an independent secret manager
- `BANKPROPENSITY_STORAGE_BACKEND=s3`, the artifact bucket/region/prefix/KMS variables above
- `BANKPROPENSITY_BACKUP_S3_KMS_KEY_ID`: backup bucket KMS key ARN
- `BANKPROPENSITY_BACKUP_S3_REGION=ap-southeast-1`

Run `scripts/backup_production.py --confirm-quiesced --s3-uri s3://<backup-bucket>/bankpropensity-backups` only after web ingress and all workers are stopped and no writes are in flight. The script creates a checksummed, AES-GCM encrypted package before uploading it with SSE-KMS. Record its object key, manifest/checksums, timestamp, and the key-version IDs needed for recovery.

Restore into a separate, empty PostgreSQL target and a new artifact path using `scripts/restore_production.py --backup-s3-uri s3://<backup-bucket>/bankpropensity-backups/<object>.bpbackup --target-instance <new-path> --confirm-database-name <exact-db-name>`. Keep services stopped until data checks, key/role checks, ownership (UID/GID 10001), and model/dataset read tests pass. Record measured RPO/RTO. Do not restore over the current production database or live artifact prefix.

## Explicitly unconfigured

No AWS bucket, KMS key, IAM user/role, OIDC trust relationship, or backup object was created by this repository change. All values in the policy files are placeholders. Apply the policies in the AWS account and verify them with AWS IAM Access Analyzer / policy simulation before use.


## Dedicated scheduled-monitor IAM role

Do not attach the web/worker application policy to the scheduled monitor. The monitor only reads model and dataset artifacts; its database role owns the report/outbox writes. On the current Free/Hobby workspace, create a separate IAM principal for each tenant monitor Cron service and store its access key ID/secret as `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` on that Cron service. Attach only `production-monitor-readonly-policy.json` to the principal. For a future Render Pro/OIDC deployment, use a service-specific IAM role restricted to the exact service subject and set its ARN as `AWS_ROLE_ARN` instead of static keys. The policy grants only `s3:ListBucket` scoped to the application prefix, `s3:GetObject` under that prefix, and `kms:Decrypt` on the artifact KMS key. It cannot upload, overwrite, delete, change bucket policy or access the backup bucket.

Use the same customer-managed KMS key for server-side encrypted artifact reads. The monitor role must not receive backup-bucket access, backup-operator permissions, `s3:PutObject`, `s3:DeleteObject`, or KMS key administration privileges.
