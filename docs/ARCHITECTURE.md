# Architecture

```text
Browser
  |
  v
Flask web application
  |-- Authentication and session revalidation
  |-- Organization-scoped RBAC and resource queries
  |-- CSRF, per-user/IP/service rate limits, security headers, request IDs
  |-- CSV/XLSX upload, profiling, model review, prediction UI
  |-- Job submission, job status, export authorization
  |-- Anonymous SQLite guest workspaces in the public demo, with 24-hour cleanup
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

Raw tabular data is validated and profiled, then split using stratified-random, chronological, or customer/group-disjoint training, validation, and test partitions. Preprocessing is fitted only on training rows. The application compares the from-scratch NumPy logistic regression, scikit-learn logistic regression, and random forest. Decision thresholds and champion selection use validation data; test metrics are held out for final evaluation.

The result bundle includes the fitted preprocessor and estimators so inference applies the same transformations as training. Decision thresholds can be selected by validation F1 or operator-supplied expected error cost. Optional subgroup metrics are descriptive and exclude the selected subgroup field from predictors. Linear-model explanations are additive log-odds contributions. Random-forest explanations use one-feature-at-a-time sensitivity against a reference row. Neither explanation establishes causation.

## Security and persistence contract

All data/model/job/report routes require an authenticated user and organization-scoped authorization. PostgreSQL production deployments use RLS and a runtime role without `BYPASSRLS`. SQLite is used for local development, tests, and the disposable public guest demo; it does not provide database-level RLS. The demo adds guest creation budgets and periodic 24-hour cleanup, but remains ephemeral and is not production hosting.

Dataset CSVs and metadata, model artifacts and metadata, generated exports, and staged batch inputs are encrypted as AES-256-GCM envelopes by the storage adapter. The storage-encryption key is independent of the Flask session and model-signing keys, and must be shared between web and worker processes. The SQLite database file itself is not application-encrypted; encrypted file payloads do not protect the database pages that contain operational metadata.

Model artifacts are written by the application and verified against a signed manifest before joblib deserialization. The HMAC signing key must remain separate from the artifact store. Local development stores a persistent key under `instance/`; production must use an external secret manager.

The included filesystem backend is single-node. Multi-replica production requires a tenant-aware encrypted object-storage implementation and explicit lifecycle, backup, restore, and access-control policies. The free Render filesystem is ephemeral and does not provide backups or restore guarantees.

## Background job model

The database `jobs` table is the durable queue. Job rows and an outbox record are committed atomically. The worker polls and claims rows directly in a database transaction; PostgreSQL claims use `FOR UPDATE SKIP LOCKED` via a bounded `SECURITY DEFINER` function. Redis is used for shared rate-limit state, not job dispatch. The PostgreSQL web login cannot execute global claim/recovery routines; the separate worker login inherits the worker-only role. Worker heartbeats prevent long model fits from being mistaken for abandoned jobs. Stale jobs are requeued up to their attempt limit, then failed.
