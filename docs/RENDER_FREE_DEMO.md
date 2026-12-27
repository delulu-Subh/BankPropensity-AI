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
- The worker expires inactive guest workspaces after 24 hours. It removes their uploaded datasets, trained model files, exports, staged batch inputs, and job payload/result references. Append-only audit events remain.
- A cleanup run is skipped when the workspace still has queued or running jobs. Failed file cleanup is logged and retried on a later worker cycle.
- In-memory rate-limit counters are process-local and reset when the process restarts; the database-backed guest-creation budget remains until the ephemeral database is lost.
- Source IPs are converted to one-way SHA-256 hashes before being stored in guest-creation audit events for rate-limit enforcement. Raw client IP addresses are not persisted by this mechanism.

## Important limitations

- This is a public portfolio/demo deployment, not production hosting.
- The free web service has an ephemeral filesystem. SQLite data, uploaded datasets, trained model files, exports, and guest workspace records can be lost when the service spins down, restarts, or redeploys; the 24-hour cleanup is an upper retention bound, not a durability guarantee.
- Render free web services spin down after 15 minutes without inbound traffic and can take about a minute to wake.
- The job worker runs in the same container as Gunicorn because the free service does not provide a separate always-on worker.
- SQLite and in-memory rate limiting do not provide PostgreSQL row-level security, Redis-backed shared rate limiting, backups, durable jobs across restarts, multi-replica operation, or a production availability guarantee.
- The worker and web process share one resource budget. Long-running model training can affect request latency and availability.
- Do not upload real bank records, personal information, customer data, credentials, or other sensitive datasets.

## Runtime

The Blueprint generates independent Flask session and model-signing secrets. The startup script applies SQLite migrations and starts one worker plus one Gunicorn web process. It does not create a demo administrator or require visitor credentials.

Guest access is restricted to SQLite by startup validation. Do not enable this mode against the PostgreSQL production role model. For durable multi-user hosting, deploy managed PostgreSQL with correctly provisioned roles, Redis/Valkey, encrypted tenant-aware object storage, a persistent queue or durable database queue, and separate worker compute.
