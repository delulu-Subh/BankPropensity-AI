# Render free public demo

This Blueprint deploys BankPropensity AI as a public, browser-based utility website on one free Render Docker web service.

## Visitor experience

- No login page, account registration, email address, or password is required.
- Each browser session receives a separately provisioned anonymous guest workspace.
- Datasets, models, jobs, and exports are queried using that workspace's organization ID. Opaque resource IDs are not treated as authorization.
- Guest workspaces use tenant-scoped application authorization and CSRF protections; anonymous access does not mean shared access.
- The homepage presents dataset profiling, model training/comparison, customer scoring, prediction explanations, and report exports.

## Abuse controls and data lifecycle

- Guest workspace creation is limited by source IP and by an overall service budget; clearing a browser cookie does not reset the database-backed creation budget.
- Upload, training, single scoring, and batch scoring also use per-session and additional IP/service rate limits.
- The worker expires guest workspaces after 24 hours without browser activity. Guest requests refresh a database-backed last-activity timestamp; the worker rechecks the timestamp under a write lock before disabling the workspace. It removes dataset/model files, exports, staged inputs, and job payload/result references. Append-only audit events and deletion-status metadata remain.
- A cleanup run is skipped when the workspace still has queued or running jobs. Failed file cleanup is logged and retried on a later worker cycle.
- In-memory rate-limit counters are process-local and reset when the process restarts; the database-backed guest-creation budget remains until the ephemeral database is lost.
- Guest-creation audit events store a deterministic SHA-256 digest of the client IP rather than its raw value. This is pseudonymization, not anonymity: candidate IP addresses can potentially be tested against the digest.

## Important limitations

- This is a public portfolio/demo deployment, not production hosting.
- The free web service has an ephemeral filesystem. SQLite data, uploaded datasets, trained model files, exports, and guest workspace records can be lost when the service spins down, restarts, or redeploys; the 24-hour cleanup is an upper retention bound, not a durability guarantee.
- Render free web services spin down after 15 minutes without inbound traffic and can take about a minute to wake.
- The job worker runs in the same container as Gunicorn because the free service does not provide a separate always-on worker.
- Uploaded dataset contents and metadata, model artifacts and metadata, generated exports, and staged batch inputs use authenticated AES-256-GCM file encryption with a Blueprint-generated `BANKPROPENSITY_STORAGE_ENCRYPTION_KEY` shared by the web and worker processes.
- The SQLite database itself is **not encrypted by the application**. It contains workspace identities, audit events, job metadata, and model/operational metadata. File encryption is not a substitute for database encryption at rest.
- The encryption key must remain stable and backed up independently. Losing the key makes encrypted files permanently unreadable; rotation requires a controlled re-encryption procedure.
- SQLite and in-memory rate limiting do not provide PostgreSQL row-level security, Redis-backed shared rate limiting, backups, durable jobs across restarts, multi-replica operation, or a production availability guarantee.
- The worker and web process share one resource budget. Long-running model training can affect request latency and availability.
- Do not upload real bank records, personal information, customer data, credentials, or other sensitive datasets.

## Runtime

The Blueprint generates independent Flask session and model-signing secrets. The startup script applies SQLite migrations and starts one worker plus one Gunicorn web process. It does not create a demo administrator or require visitor credentials.

Guest access is restricted to SQLite by startup validation. Do not enable this mode against the PostgreSQL production role model. For durable multi-user hosting, deploy managed PostgreSQL with correctly provisioned roles, Redis/Valkey, encrypted tenant-aware object storage, a persistent queue or durable database queue, and separate worker compute.
