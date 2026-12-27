# Changelog

## 2.3.19 — 2026-12-27 · Audit remediation

- Add new SQLite and PostgreSQL migrations to support the model deletion transition without modifying applied migration history.
- Rate-limit guest workspace creation by client IP and global active capacity; add IP-keyed operation limits and a three-dataset guest workspace cap.
- Add bounded cleanup for expired guest workspace files, staged inputs, exports, and job records while retaining disabled audit tombstones.
- Correct mixed-format and numeric date normalization and use the same date schema for tree-model explanations.
- Automatically exclude known post-interaction fields from pre-contact propensity predictors.
- Verify repository/package migration parity, test populated SQLite upgrades and PostgreSQL deletion-state constraints, build Docker in CI, and audit production dependency extras.
- Configure Render auto-deployment to wait for passing GitHub checks and update security/model-methodology documentation.

## 2.3.18 — 2026-12-26 · Security and reliability remediation

- Normalize PostgreSQL datetime/UUID values at the database result boundary for template/API compatibility.
- Fail readiness when the migration directory is missing or empty; include SQL migrations in wheel package data.
- Strictly pre-validate every CSV row width, cell length, and row count before pandas parsing.
- Harden customer JSON scoring against oversized/deep/duplicate-key/non-finite JSON and non-scalar feature values.
- Bound pagination, reject backslash-based redirects, and index export lookup instead of scanning all successful jobs.
- Remove inline styles and `javascript:` navigation so the strict Content Security Policy is compatible with templates.
- Add confirmation to destructive forms, idempotency to asynchronous report jobs, and improve job polling backoff/session handling.
- Supervise worker iteration failures and correct the Docker worker health-check/restart policy.
- Add per-user session-version revocation for logout and local-only automatic SQLite workspace access on loopback.
- Complete dataset/model file cleanup with a recoverable deleting state and an explicit cleanup command.
- Harden storage-root symlink validation and PostgreSQL runtime-role privilege validation.
- Separate web and worker PostgreSQL logins; restrict cross-tenant claim/recovery functions to the worker-only role.
- Add psycopg connection pooling as a production requirement and fail startup if the pool extra is absent.
- Make source archives portable and exclude generated/runtime files.
- Preserve previously applied migrations 0001–0003 byte-for-byte; add all schema changes as new numbered migrations.


## 2.3.17 — Reliability and upgrade follow-up

- Give PostgreSQL cross-tenant maintenance functions a dedicated non-login BYPASSRLS owner, while keeping the web/worker runtime role restricted.
- Add a safe, dry-run-first importer for datasets from the previous filesystem-only release; it backs up metadata, removes persisted raw samples, and registers datasets in the selected organization.
- Reject symlinked storage parent directories before reading or writing resource files.
- Fix shared in-memory SQLite semantics so application transactions use the same test database.

## 2.3.16 — Remediation follow-up

- Persist a stable local-development artifact signing key shared by the web and worker processes.
- Add PostgreSQL-safe stale-job reclamation and periodic worker heartbeats for long-running jobs.
- Keep staged batch inputs until the job reaches a committed terminal state; make batch idempotency independent of temporary file paths.
- Resolve database migrations from an explicit deployment path in installed/container deployments.
- Separate production administrative database credentials from the web/worker runtime DSN.
- Correct metrics admin-session authentication and avoid trusting forwarded host headers.
- Add follow-up migration indexes and update deployment and project documentation.


## 1.0.2

- Corrected the alternative-target route test to check the semantic flash-message content rather than a literal apostrophe in raw HTML. Jinja correctly HTML-escapes apostrophes in rendered messages, so the previous assertion was brittle and failed despite the route displaying the recommendation.
- No model-training, prediction, persistence, or report-generation behaviour changed in this patch.

## 1.0.1

- Added a recommended campaign-outcome target for banking propensity datasets.
- Added explicit confirmation before training a different binary outcome.
- Excluded recognised alternative outcome/label fields from predictors when they are not the selected target.

## Unreleased PostgreSQL security hardening

- Add migration `0007_web_worker_identity_privileges.sql` to separate web identity
  permissions from worker job-processing permissions.
- Move organization, membership, limited user-column reads, user session updates,
  and login lookup execution to `bankpropensity_web_runtime`.
- Remove direct identity-table reads and login lookup access from the shared runtime
  role so the worker cannot read password hashes or invoke login lookup.
- Strengthen startup role validation and live PostgreSQL integration tests for the
  web/worker identity privilege boundary.
