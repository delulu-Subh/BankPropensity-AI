# Render free public demo

This Blueprint deploys BankPropensity AI as a public, browser-based utility website on one free Render Docker web service.

## Visitor experience

- No login page, account registration, email address, or password is required.
- Every browser session receives a separately provisioned guest workspace.
- Datasets, models, jobs, and exports are queried using that workspace's organization ID. Random resource IDs alone are not treated as authorization.
- Guest workspaces use the existing tenant-scoped authorization and CSRF protections; anonymous access does not mean shared access.
- The homepage presents the available tools directly: dataset profiling, model training/comparison, customer scoring, prediction explanations, and report exports.

## Important limitations

- This is a public portfolio/demo deployment, not production hosting.
- The free web service has an ephemeral filesystem. SQLite data, uploaded datasets, trained model files, exports, and guest workspace records can be lost when the service spins down, restarts, or redeploys.
- Render free web services spin down after 15 minutes without inbound traffic and can take about a minute to wake.
- The job worker runs in the same container as Gunicorn because Render does not offer a free continuously running background-worker plan.
- SQLite and in-memory rate limiting are used. This does not provide PostgreSQL row-level security, Redis-backed shared rate limiting, backups, durable jobs across restarts, multi-replica operation, or a production availability guarantee.
- Render shares 750 free instance-hours per calendar month across the workspace. Existing free services such as DataForge also consume this allocation.
- Do not upload real bank records, personal information, customer data, credentials, or other sensitive datasets.

## Runtime

The Blueprint generates independent Flask session and model-signing secrets. The startup script applies SQLite migrations and starts one worker plus one Gunicorn web process. It does not create a demo administrator or require visitor credentials.

Guest access is intentionally restricted to SQLite by application startup validation. Do not enable this mode against the PostgreSQL production role model. For durable multi-user hosting, build a separate production architecture with managed PostgreSQL and compatible role provisioning, durable object storage, persistent queue/rate-limit services, and separate worker compute.
