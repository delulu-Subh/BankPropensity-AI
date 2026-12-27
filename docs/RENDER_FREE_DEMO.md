# Render free public demo

This Blueprint deploys BankPropensity AI as a public browser-based utility website on one free Render Docker web service.

## Visitor experience

- No login page, account registration, email address, or password is required.
- Each browser session receives a separately provisioned, isolated guest workspace.
- Guest workspace creation is capped at 10 per client IP per hour and 100 active guest workspaces globally by default.
- Upload, training, and batch scoring have an additional IP-keyed rate limit layered over the per-workspace limits.
- A guest workspace can hold at most three active datasets by default.
- Guest sessions default to an eight-hour lifetime. Incoming requests trigger one bounded cleanup pass per process interval; guest data is eligible for removal after a 24-hour retention buffer.
- Cleanup removes guest dataset/model files, exports, staged batch inputs, job records, idempotency records, and memberships. Disabled identity and audit tombstones remain for referential integrity.

## Important limitations

- This is a public portfolio/demo deployment, not production hosting.
- The free web service has an ephemeral filesystem. SQLite data, uploaded datasets, trained model files, exports, staged inputs, and guest workspace records can be lost when the service spins down, restarts, or redeploys.
- The application does not encrypt uploaded dataset files or SQLite pages at rest. HTTPS does not provide at-rest encryption.
- The per-IP guest creation counter is stored in SQLite and is also lost if the ephemeral filesystem is reset. Flask-Limiter counters use in-memory storage and reset on process restart.
- Cleanup is opportunistic on incoming requests, not a scheduled job. Deletion cannot be guaranteed while the demo receives no traffic.
- The job worker runs in the same container as Gunicorn because the free plan does not provide a continuously running background-worker service.
- SQLite and in-memory rate-limit storage do not provide PostgreSQL row-level security, cross-instance shared quotas, managed backups, durable jobs across restarts, multi-replica operation, or an availability guarantee.
- Do not upload real bank records, personal information, customer data, credentials, or other sensitive datasets.

## Runtime

The Blueprint generates separate Flask-session and model-signing secrets. Startup applies SQLite migrations and starts one worker alongside the Gunicorn web process. It does not create a demo administrator or require visitor credentials.

Guest access is intentionally restricted to SQLite. Do not enable it against the PostgreSQL production role model. Durable multi-user hosting requires managed PostgreSQL with least-privilege role provisioning, encrypted object storage, persistent queue/rate-limit services, separate worker compute, backup/restore procedures, and an approved privacy/retention programme.
