# Security and Responsible Use

## Public portfolio demo

The public Render deployment is a free, anonymous utility demo. Each browser session receives an isolated guest workspace; visitors are not required to register or log in. Guest workspace creation is capped by client IP and a global active-workspace limit. Upload, training, and batch scoring have a second IP-keyed limit layered over the per-workspace limits. A guest workspace can hold at most three active datasets by default.

Guest sessions default to an eight-hour lifetime. A bounded cleanup pass runs opportunistically during incoming requests and removes guest datasets, models, exports, staged batch inputs, jobs, idempotency records, and memberships after a 24-hour retention period. Minimal disabled organization/user records and append-only audit events remain as tombstones because audit records reference those identities.

The demo uses SQLite, one free web instance, a same-container worker, ephemeral local filesystem storage, and in-memory Flask-Limiter state for request limits. The per-IP guest creation counter is stored in SQLite, but is lost when the ephemeral service filesystem is lost. Guest cleanup is opportunistic, not a scheduled retention guarantee.

**Do not upload real bank records, personal information, customer data, credentials, or other sensitive datasets.** Uploaded files and SQLite pages are not encrypted at rest. The demo's filesystem, database, jobs, and exports can be lost when the free service spins down, restarts, or redeploys. It has no managed backups, restore guarantee, high availability, durable queue, cross-instance Redis rate limits, or service-level agreement.

## Self-managed production mode

The production startup path requires PostgreSQL over verified TLS, a dedicated web login, a separate restricted worker login, PostgreSQL RLS/FORCE RLS, secure Redis/Valkey rate-limit storage, secure cookies, CSRF protection, and a configured artifact-signing key. PostgreSQL integration tests exercise tenant isolation and worker-role boundaries. The filesystem backend is single-node; multi-replica hosting requires an encrypted object-storage implementation.

These controls do not constitute a full security review or supply managed encryption/key lifecycle, backup/restore drills, incident response, privacy and retention governance, or legal agreements. SSO, MFA, self-service password recovery, enterprise identity federation, and a customer-facing DPA are not implemented.

## Implemented application controls

- Passwords use Werkzeug's scrypt password hashing.
- Server-side role checks and organization-scoped resource queries protect datasets, models, jobs, and exports.
- PostgreSQL production tables use row-level security with FORCE RLS; worker-only maintenance operations are separated from the web role.
- State-changing browser requests require CSRF tokens.
- Resource identifiers are opaque random values and filesystem paths are validated before use.
- Model artifacts are verified against an HMAC-signed manifest before joblib loading. The signing key must be protected separately from artifact files.
- CSV/XLSX ingestion is bounded by request, row, column, and cell limits and validated before profiling.
- Security headers, no-store application responses, request IDs, audit events, rate limits, and bounded asynchronous jobs are enabled.
- Dataset and model deletion use a recoverable deleting state before final deletion.

## Model limitations and responsible use

The product estimates historical binary outcome propensity, such as the likelihood of a customer subscribing to a bank product. It is not a creditworthiness, credit approval, loan default, fraud, solvency, or causal uplift model. A high propensity score does not estimate the incremental effect of contacting a customer.

The default training workflow uses stratified random train/validation/test partitions. Group-aware and out-of-time validation are not implemented. Automated subgroup fairness reporting, drift monitoring, uplift estimation, campaign ROI/cost optimisation, and customer-specific calibration are also not implemented. These are material blockers for operational financial-services use. Review temporal availability, repeated-customer grouping, proxy variables, subgroup errors, calibration, and campaign economics independently before any operational use. Human review is required.

The application automatically excludes a limited set of known post-interaction fields, such as call duration and result-after-call, from pre-contact predictors. This is not a general-purpose leakage detector: review every field's availability at the moment the prediction would be made.

The profiler's sensitive-field warnings are heuristic and cannot reliably identify all protected attributes or proxies. Model explanations describe fitted associations and local model sensitivity; they do not establish causes or intervention effects.

## Customer data and operational governance

Before processing real customer data, establish a lawful processing basis, data minimisation, a retention schedule, a data-subject request process, access reviews, encryption at rest and in transit, key management, hosting/vendor review, incident response, backup policy, restore testing, and audit retention. Do not log raw customer rows, passwords, tokens, or secrets. Prefer synthetic or de-identified data during development.

The public demo is for synthetic or non-sensitive data only. Ephemeral storage is not a backup or privacy control.
