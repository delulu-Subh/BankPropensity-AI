# Architecture

```text
Browser
  |
  v
Flask web application
  |-- Authentication and session revalidation
  |-- Organization-scoped RBAC and resource queries
  |-- CSRF, rate limits, security headers, request IDs
  |-- CSV/XLSX upload, profiling, model review, prediction UI
  |-- Job submission, job status, export authorization
  |
  +--> Database
  |     |-- SQLite in local development/tests
  |     +-- PostgreSQL with RLS/FORCE RLS in production
  |           |-- organizations, users, memberships
  |           |-- datasets, model_runs, jobs
  |           |-- job_outbox, idempotency_keys, audit_events
  |
  +--> Private single-node filesystem storage
  |     |-- datasets/{dataset_id}/data.csv + metadata.json
  |     |-- models/{run_id}/model.joblib + metadata.json + manifest.json
  |     +-- exports/{export_id}.{csv,pdf,xlsx}
  |
  +--> Redis/Valkey for production rate-limit state only

Separate worker process
  |-- Polls and atomically claims queued database jobs
  |-- Maintains job heartbeats and recovers abandoned jobs
  |-- Performs training, batch scoring, PDF and XLSX generation
  +-- Writes job result and audit state transactionally
```

## Model training contract

Raw tabular data is validated and profiled, then split into stratified training, validation, and test partitions. Preprocessing is fitted only on training rows. The application compares the from-scratch NumPy logistic regression, scikit-learn logistic regression, and random forest. Decision thresholds and champion selection use validation data; test metrics are held out for final evaluation.

The result bundle includes the fitted preprocessor and estimators so inference applies the same transformations as training. Linear-model explanations are additive log-odds contributions. Random-forest explanations use one-feature-at-a-time sensitivity against a reference row. Neither explanation establishes causation.

## Security and persistence contract

All data/model/job/report routes require an authenticated user and organization-scoped authorization. PostgreSQL production deployments use RLS and a runtime role without `BYPASSRLS`. SQLite is intended only for local development and tests; it does not provide database-level RLS.

Model artifacts are written by the application and verified against a signed manifest before joblib deserialization. The HMAC signing key must remain separate from the artifact store. Local development stores a persistent key under `instance/`; production must use an external secret manager.

The included filesystem backend is single-node. Multi-replica production requires an encrypted object-storage implementation and explicit lifecycle, backup, restore, and access-control policies.

## Background job model

The database `jobs` table is the durable queue. Job rows and an outbox record are committed atomically. The worker polls and claims rows directly in a database transaction; PostgreSQL claims use `FOR UPDATE SKIP LOCKED` via a bounded `SECURITY DEFINER` function. Redis is used for shared rate-limit state, not job dispatch. The PostgreSQL web login cannot execute global claim/recovery routines; the separate worker login inherits the worker-only role. Worker heartbeats prevent long model fits from being mistaken for abandoned jobs. Stale jobs are requeued up to their attempt limit, then failed.
