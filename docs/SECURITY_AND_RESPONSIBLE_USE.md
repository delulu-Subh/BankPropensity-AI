# Security and Responsible Use

## Current application security design

BankPropensity AI now includes user authentication, organization-scoped role-based authorization, CSRF protection, secure session revalidation, audit events, request IDs, security headers, bounded CSV/XLSX ingestion, server-side resource-ID validation, and signed model-artifact manifests.

The production architecture supports PostgreSQL with Row-Level Security and FORCE ROW LEVEL SECURITY, TLS-verified database connections, separate restricted web and worker roles, Redis/Valkey-backed rate limits, and production startup checks. Those production controls are not all active in the free public demo.

The application also uses a database-backed job queue with idempotency, worker heartbeats, stale-job recovery, and append-only audit records. Model files are application-generated trusted artifacts; HMAC verification protects integrity only while the signing key, host, and runtime remain trusted. Never accept arbitrary user-supplied joblib/pickle files.

## Deployment profiles

### Local development

Automatic local workspace access is limited to development + SQLite + an unproxied loopback request with an exact loopback Host. Do not bind the development server to a public interface.

### Public Render demo

The public demo uses SQLite and an anonymous guest workspace per browser session. Resource queries remain organization-scoped, but SQLite does not provide PostgreSQL RLS. Guest creation is bounded by source-IP and service budgets; upload, training, scoring, and batch scoring also have additional IP/service limits beyond per-session limits.

Guest workspace data is scheduled for deletion after 24 hours without browser activity while the demo worker is running. Guest requests refresh a database-backed last-activity timestamp, and cleanup rechecks it under a database write lock before disabling the workspace. Cleanup removes dataset files, model artifacts, exports, staged batch inputs, and job payload/result references; minimal append-only audit history and deletion-status metadata remain. Render's free filesystem is ephemeral, so demo data can disappear earlier after a restart, spin-down, or redeploy. In-memory rate-limit state is not durable across process restarts.

Uploaded CSV contents, dataset metadata, trained model artifacts, model metadata, generated exports, and staged batch inputs are now encrypted with authenticated AES-256-GCM file envelopes using a separate `BANKPROPENSITY_STORAGE_ENCRYPTION_KEY`, shared by the web process and worker. Legacy plaintext files are migrated when accessed; legacy model manifests are verified before files are encrypted and manifests re-signed. The key must remain stable and safely backed up. Losing the key makes encrypted files unreadable; key rotation requires a controlled re-encryption procedure.

**The SQLite database file itself is not encrypted by this application.** Database pages can contain workspace identities, audit history, job metadata, and model/operational metadata. File encryption is not a complete database encryption-at-rest or data-residency guarantee. Render's free filesystem is also ephemeral and has no backup/restore guarantee.

The demo is for synthetic or non-sensitive data only. Do not upload real bank records, personal information, confidential business data, credentials, or regulated datasets.

### Production architecture

Production startup fails closed unless configured with HTTPS-secure cookies, strong independent Flask and artifact-signing secrets, PostgreSQL with verified TLS, the correct restricted runtime role, Redis/Valkey with verified TLS, and a separate worker role. The included filesystem store is single-node only. Horizontal scale requires a tenant-aware encrypted object-storage adapter and a compatible shared job/storage design.

## Data handling

The application limits uploads to 20 MB and validates CSV/XLSX shape, row/column counts, cell lengths, archive entry counts, and decompressed workbook size. Dataset metadata stores aggregate profiles rather than raw customer previews. Request logs include request identifiers, paths, status codes, timing, and available workspace/user identifiers; audit events retain deterministic SHA-256 source-IP digests in a dedicated text column for rate-limit enforcement; new writes leave the raw-IP column NULL. The migration backfills legacy raw-IP values to digests and clears the historical raw values. These digests are pseudonymous, not anonymous, and may be vulnerable to candidate-IP enumeration.

Before processing real customer data, an operator must establish a lawful processing basis, data minimization, retention and deletion obligations, encryption at rest, vendor/subprocessor review, data residency, backup and restore, key rotation, incident response, and access/audit procedures. These operational and legal controls are not supplied automatically by this application.

## Model governance and intended use

The initial modelling objective is historical binary propensity, such as bank-product subscription. It is not a creditworthiness, credit-default, lending, fraud, solvency, or causal-uplift model.

The profiler flags common sensitive-field names and identifier-like fields, but cannot identify every sensitive attribute, proxy, target leakage path, or feature unavailable at prediction time. Chronological and customer/group-disjoint validation reduce specific leakage risks; they do not guarantee generalization. Optional subgroup metrics are descriptive test-set diagnostics, not a legal fairness assessment or certification. Small groups are suppressed.

Expected-cost thresholds use operator-supplied relative error costs. They are not automatically calibrated to a bank's real contact costs, revenue, capacity, or regulatory obligations. Drift monitoring, a complete probability-calibration report, and automated campaign ROI/uplift evaluation are not implemented.

Predictions and explanations describe fitted model associations. They are not causal evidence, guarantees, or a substitute for meaningful human oversight. Do not use outputs as the sole basis for consequential financial decisions.
