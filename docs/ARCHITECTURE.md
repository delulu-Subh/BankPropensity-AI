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
  |-- Runs binary/multiclass/regression training and scoring
  |-- Runs Mini-batch K-Means and Isolation Forest analysis
  |-- Runs chronological forecasting and batch scoring
  |-- Generates task-specific PDF/XLSX/CSV outputs
  +-- Writes job result and audit state transactionally
```

## Data and analysis contract

The upload layer accepts bounded CSV and XLSX files, validates workbook expansion and field/row limits, preserves the source dataset, and builds a deterministic profile. Value-based detection identifies likely numeric, Boolean, date, categorical, free-text, identifier, constant, and potentially sensitive fields. Profiling computes bounded statistical observations; it does not claim to understand arbitrary semantic meaning.

The upload planner queues compatible workflows independently: binary classification, multiclass classification, regression, clustering, anomaly detection, and forecasting. Ambiguous targets, positive classes, time axes, and aggregation semantics become pending user decisions rather than silent guesses. Every original column remains visible in the feature inventory.

## Supervised model training contract

Supervised data is split using stratified-random, chronological/out-of-time, or customer/group-disjoint training, validation, and test partitions. Preprocessing is fitted only on training rows. Missing/blank/invalid target rows are excluded and counted. The binary trainer compares NumPy logistic regression, scikit-learn logistic regression, and random forest. The multiclass trainer compares multinomial logistic regression, random forest, and histogram gradient boosting. The regression trainer compares Ridge, random forest, and histogram gradient boosting.

The model bundle persists the fitted preprocessing pipeline and task-specific estimators so inference applies the same transformations. Validation data selects the model and binary decision threshold; the final test partition is held out for evaluation. Training sample, encoded-feature and memory bounds protect the worker from unbounded dense fits. Secondary outcome fields, target proxies, known post-event fields, identifiers, constants, and user-selected exclusions are disclosed in model metadata; selected columns can be overridden where the UI permits.

## Target-free analysis and forecasting

Clustering uses Mini-batch K-Means with bounded feature representations and silhouette diagnostics. Anomaly detection uses Isolation Forest; anomaly scores are relative to the fitted dataset and are not fraud labels. Both workflows exclude identifiers, sensitive fields, constants, and recognized target/outcome fields by default.

Forecasting aggregates one selected numeric measure over a date axis at daily, weekly, or monthly frequency. It compares a last-value baseline, Ridge autoregression, and seasonal-naive baseline when enough history is available, using expanding-window chronological backtests. Forecast residual ranges are exploratory and are not guaranteed prediction intervals.

## Explanations and reports

Model pages show metrics appropriate to binary classification, multiclass classification, or regression. Explanations and feature importance describe model association/reliance, not causation. Subgroup diagnostics are descriptive and do not certify fairness. Each supported workflow creates its own result/export; this release does not generate one consolidated report containing every analysis for an upload.

## Security and persistence contract

All data/model/job/report routes require an authenticated user and organization-scoped authorization. PostgreSQL production deployments use RLS and a runtime role without `BYPASSRLS`. SQLite is used for local development, tests, and the disposable public guest demo; it does not provide database-level RLS. The demo adds guest creation budgets and periodic 24-hour cleanup, but remains ephemeral and is not production hosting.

Dataset CSVs and metadata, model artifacts and metadata, generated exports, and staged batch inputs are encrypted as AES-256-GCM envelopes by the storage adapter. The storage-encryption key is independent of the Flask session and model-signing keys, and must be shared between web and worker processes. The SQLite database file itself is not application-encrypted; encrypted file payloads do not protect the database pages that contain operational metadata.

Model artifacts are written by the application and verified against a signed manifest before joblib deserialization. The HMAC signing key must remain separate from the artifact store. Local development stores a persistent key under `instance/`; production must use an external secret manager.

The included filesystem backend is single-node. Multi-replica production requires a tenant-aware encrypted object-storage implementation and explicit lifecycle, backup, restore, and access-control policies. The free Render filesystem is ephemeral and does not provide backups or restore guarantees.

## Background job model

The database `jobs` table is the durable queue. Job rows and an outbox record are committed atomically. The worker polls and claims rows directly in a database transaction; PostgreSQL claims use `FOR UPDATE SKIP LOCKED` via a bounded `SECURITY DEFINER` function. Redis is used for shared rate-limit state, not job dispatch. The PostgreSQL web login cannot execute global claim/recovery routines; the separate worker login inherits the worker-only role. Worker heartbeats prevent long model fits from being mistaken for abandoned jobs. Stale jobs are requeued up to their attempt limit, then failed.
