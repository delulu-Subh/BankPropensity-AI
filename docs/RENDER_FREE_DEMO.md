# Render free demo deployment

This profile deploys BankPropensity AI as a single free Render Docker web service.

## Important limitations

- This is a portfolio/demo deployment, not production hosting.
- The free web service has an ephemeral filesystem. SQLite data, uploaded datasets, trained model files, exports, and the generated demo workspace are lost when the service spins down, restarts, or redeploys.
- Render free web services spin down after 15 minutes without inbound traffic and can take about a minute to wake.
- The job worker runs in the same container as Gunicorn because Render does not offer a free continuously running background-worker plan.
- SQLite and in-memory rate limiting are used. This does not provide PostgreSQL row-level security, Redis-backed shared rate limiting, backups, durable jobs across restarts, multi-replica operation, or a production availability guarantee.
- Render shares 750 free instance-hours per calendar month across the workspace. Existing free services such as DataForge also consume this allocation while running.
- Do not upload real bank records, personal information, customer data, credentials, or other sensitive datasets.

## Initial setup

The Blueprint generates independent Flask session and model-signing secrets. During the first Blueprint sync, set `BANKPROPENSITY_DEMO_ADMIN_PASSWORD` in the Render Dashboard to a strong password of at least 12 characters. The login email is `owner@bankpropensity-demo.invalid` unless changed in `render.yaml`.

The startup script safely creates the initial demo organization and owner account, runs the SQLite migrations, and starts one worker plus one Gunicorn web process. It does not print the password.

For durable multi-user hosting, this free profile must be replaced with a production architecture using managed PostgreSQL with compatible role provisioning, a durable shared object store, persistent queue/rate-limit services, and separate worker compute.
