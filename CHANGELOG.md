# Changelog

## 2.3.36 — 2026-12-30 · Model lifecycle, scheduled monitoring and recovery evidence

- Add a tenant-scoped versioned model registry with registered, approved, production and retired states, audited approvals/promotions, rollback to approved versions, immutable event history, and database-enforced single-production-version constraints.
- Add a scheduled per-organization drift monitor that stores reports, emits moderate/high drift audit events, skips unchanged dataset fingerprints, and rechecks changed or outcome-enriched data; production scheduler provisioning and external notification delivery remain deployment tasks.
- Add repeated nested cross-validation with five outer folds repeated twice and three inner folds, keeping hyperparameter selection inside each outer training partition and reporting untouched outer-fold metrics.
- Add a bounded Elliptic Envelope robust-covariance anomaly comparison to the Isolation Forest, LOF and robust MAD diagnostics.
- Add CI-only two-cluster PostgreSQL 16 encrypted backup/restore verification using TLS and AES-256-GCM; attach observed backup/restore timings while explicitly leaving off-site durability and production RPO/RTO unverified.
- Add a four-worker, 45-second local container readiness baseline and publish latency/error/throughput evidence; this is not authenticated production load or a production SLA.
- Add authenticated browser E2E coverage for model registry registration, approval, promotion and persisted lifecycle history.
- Retain a narrowly scoped, temporary `pip-audit` exception for CVE-2026-137940 while Pillow 13.1.0 remains unreleased; add a source guard against direct Pillow/ImageMath use and upload-format expansion. Reassess the exception on or after 2027-01-02 and remove it only after a verified patched release is available.
- Keep production managed database/object storage/KMS/IAM provisioning, independent penetration testing, external DAST sign-off and manual assistive-technology testing as explicit release gates.

## 2.3.35 — 2026-12-30 · Training-only imbalance comparison

- Add a deterministic random-oversampled Logistic Regression candidate when the training-fit minority class share is below 40%.
- Restrict duplication to the training-fit partition; validation and test rows retain their original distributions.
- Record original/resampled fit class counts, row counts, scope and strategy in model bundles, run fingerprints and model cards.
- Include oversampling memory overhead in the per-job dense-memory estimate and add regression tests for leakage boundaries.

## 2.3.34 — 2026-12-30 · Multi-method anomaly comparison and benchmark dispersion

- Compare Isolation Forest rankings with bounded Local Outlier Factor rankings on a deterministic sample and report rank correlation/top-k overlap alongside the robust numeric baseline.
- Surface LOF comparison evidence on completed anomaly-analysis jobs.
- Expand CI ML benchmark from two to five fixed seeds and record median/minimum/maximum as well as mean and sample standard deviation.

## 2.3.33 — 2026-12-30 · Drift monitoring and reproducible ML benchmarks

- Capture numeric and hashed-categorical feature distributions from the training partition and compare new data with missingness, unseen-category, schema and PSI drift diagnostics.
- Add an authorized model-page drift check; evaluate new performance only when valid target labels are supplied.
- Compare unweighted and class-weighted logistic regression candidates on the same validation split.
- Add a fixed-seed benchmark runner for public scikit-learn datasets and a synthetic imbalanced dataset, with CI artifact reporting for metrics, runtime, fingerprints and library versions.

## 2.3.32 — 2026-12-30 · Model governance and structured ingestion

- Attach deterministic SHA-256 dataset/schema fingerprints and run fingerprints including configuration and dependency versions to supervised model bundles.
- Generate model cards with intended use, validation design, held-out metrics, training coverage, included/excluded predictors, limitations, reproducibility and lineage metadata; expose an authorized, audited JSON download.
- Expand bounded dataset ingestion to TSV, flat JSON records, JSONL/NDJSON and optional PyArrow Parquet; reject duplicate keys, nested records and non-finite values.
- Add repeated-fit adjusted-Rand cluster stability diagnostics and an Isolation Forest versus robust median/MAD numeric anomaly-ranking comparison.
- Add a balanced Logistic Regression candidate to the binary model comparison; select it only when it wins the existing validation ranking.
- Add regression tests for model fingerprints/cards, input-format parsing and unsupervised diagnostic outputs.

## 2.3.31 — 2026-12-30 · Forecast eligibility and STLC closeout

- Validate actual date/value history, resampling gaps and minimum aggregated periods before automatic or manual forecast jobs are enqueued; return actionable validation feedback instead of creating guaranteed-to-fail background jobs.
- Add a regression proving long time-series gaps are rejected synchronously and no forecast job is created.
- Expand the CI interpreter matrix to Python 3.13.
- Add scheduled CodeQL security analysis for Python source and GitHub Actions workflows.
- Add an authenticated k6 workflow covering login, dataset upload/profile, supervised training, job polling, single-record scoring, metrics workbook export and logout; keep execution scoped to isolated HTTPS staging.
- Refresh current QA and enterprise audit status; retain the live production-infrastructure and restore blockers as open.

## 2.3.30 — 2026-12-29 to 2026-12-30 · Enterprise STLC and production Compose hardening

- Verify decoded PostgreSQL login identities, not only DSN string inequality, in the Compose release contract.
- Add adversarial tests for cross-tenant model/job/export/API IDs, concurrent idempotency replays and simultaneous worker claims.
- Add AES-GCM encrypted PostgreSQL + artifact backup/restore tooling with SHA-256 manifests, TLS-verified libpq settings, S3 KMS upload and safe archive extraction.
- Expand CI browser coverage to Chromium, Firefox and WebKit; correct the Pillow advisory note to match the upstream no-patched-version status.
- Add an authenticated k6 baseline for dashboard, list and API read workloads.

- Fence every worker job mutation by both worker ID and monotonically increasing claim generation; reset progress and prior-attempt error metadata when SQLite/PostgreSQL reclaims a job.
- Fix nonlinear/tree-model single-record explanations under pandas 3.1 when HTML form inputs arrive as strings and training-reference values are numeric.
- Clear transient job-polling warnings after a successful reconnect and add an offline/reconnect polling regression.
- Extend isolated Chromium CI coverage to authenticated upload → training → worker polling → single/batch scoring → CSV/XLSX/PDF export, logout session revocation, anonymous denial and cross-tenant resource isolation.
- Add browser checks for accessible names on training/prediction/batch controls and narrow-viewport overflow; update QA/enterprise audit evidence and record the current Render production provisioning gap.

- Supply the mandatory AES-GCM storage-encryption key to both production Compose web and worker services.
- Align web and worker heartbeat files with the shared persistent artifact volume.
- Add a resolved Docker Compose contract validator and regression tests for shared secrets, distinct web/worker PostgreSQL roles and shared artifact/heartbeat storage.
- Gate CI on the production Compose contract and add the enterprise STLC findings, adversarial test matrix, performance and chaos plan.

## 2.3.29 — 2026-12-29 · QA release hardening

- Fail production readiness when the shared worker heartbeat is missing, stale, invalid, or unavailable; keep the public free demo profile unchanged.
- Default web and worker heartbeat paths to the same private instance volume and document the shared-volume deployment requirement.
- Recursively redact sensitive fields inside nested dictionaries, lists and tuples; redact bearer tokens and common credentialed database/cache URLs.
- Sanitize formatted exception tracebacks before structured logs are emitted.
- Add regression tests for worker liveness, nested log redaction, exception leakage, cross-tenant IDOR, viewer RBAC, CSRF rotation, malformed ingestion, idempotency and prediction input validation.
- Add a source-based STLC/security report and a readiness-only k6 profile; full ML workload performance and backup/restore verification remain release gates.

## 2.3.28 — 2026-12-29 · Advanced dataset intelligence and consolidated reporting

- Add bounded association-rule mining with support, confidence, and lift; category values are mapped to anonymized frequency levels and never persisted.
- Add aggregate-only free-text diagnostics for content length, token density/diversity, repetition, placeholders, and email/URL-like content; no words, phrases, or row examples are stored.
- Add an authenticated, permission-checked, rate-limited consolidated dataset PDF covering profile findings, workflow recommendations, schema handling, association rules, text diagnostics, model summaries, and job history.
- Record a tenant-scoped audit event for every consolidated dataset report export.
- Accept the common `Sept` month abbreviation in date parsing and restore the SQLite export lookup index after the unsupervised-job migration rebuilds the jobs table.
- Add regression tests for association rules, privacy-safe text diagnostics, date parsing, migration index preservation, PDF generation, and the report download route.

## 2.3.27 — 2026-12-29 · Forecast planner ambiguity fix

- Require explicit review when a measure name contains conflicting sum and mean semantics; do not select an aggregation just because one heuristic score is larger.
- Add regression tests for ambiguous measure labels and fields with no defensible aggregation cue.


## 2.3.26 — 2026-12-29 · Supervised training target coverage and robustness

- Align target discovery with trainer requirements: binary, multiclass and regression candidates report usable labelled rows and rows that will be omitted.
- Train binary and multiclass models using non-empty outcome labels, excluding null and blank target rows instead of failing the entire job.
- Accept numeric regression targets stored as text when at least 95% of non-empty values parse as finite numbers; omit missing, blank and non-numeric target rows.
- Align regression target discovery with the trainer's 30-row / 10-distinct-value minimum.
- Persist target rows used and omitted in the model bundle, job result and model metadata; show the exclusion count on the job and model pages.
- Explain that supervised training requires an outcome label and show target-free analysis choices when no supported target is detected.
- Add profiler, direct trainer and authenticated upload-to-worker regression tests for incomplete binary/multiclass targets and numeric-text regression targets.

## 2.3.25 — 2026-12-29 · Faster statistical and business-oriented dataset intelligence

## 2.3.24 — 2026-12-29 · Chronological time-series forecasting

## 2.3.23 — 2026-12-29 · Target-free customer segmentation and anomaly detection

## 2.3.22 — 2026-12-29 · Dataset preprocessing and scoring hardening

- Replace unsafe Pandas nanosecond datetime assignment with scalar-safe parsing for ISO dates, older dates, Excel serials, and Unix timestamp units.
- Surface invalid and ambiguous date values in profiling and model metadata; allow validated date values in single-record scoring.
- Require explicit target selection when multiple outcome-like columns exist and prevent sensitive/identifier-like candidates from automatic target recommendation.
- Separate boolean fields in the profile schema and render their distributions using boolean-specific summaries.
- Align batch scoring inputs to the trained schema, disclose absent features, and process binary, multiclass, and regression scoring in bounded chunks with progress updates.


## 2.3.21 — 2026-12-27 · Gunicorn startup hardening

- Disable the optional Gunicorn control socket in Render and Docker runtime commands because the service does not use the separate `gunicornc` management interface.
- Require Gunicorn 25.1 or newer, which supports `--no-control-socket`.
- Extend the public-demo Docker smoke test to fail if Gunicorn emits a control-server permission error.


## 2.3.20 — 2026-12-27 · Encrypted file storage

- Encrypt dataset CSV contents and metadata, trained model artifacts and metadata, generated exports, and staged batch-scoring inputs with authenticated AES-256-GCM envelopes.
- Require a separately generated storage-encryption key in public demo and production web/worker processes; share the same key across web and worker.
- Verify legacy model HMAC manifests before encrypting old model files, then rebuild the manifest against the encrypted payloads.
- Transparently migrate legacy dataset and export files on access; keep the SQLite database itself explicitly outside the application file-encryption claim.
- Add regression tests for ciphertext privacy, wrong-key rejection, tamper detection, and legacy dataset/model migration.
- Align the Docker health probe with the Render readiness endpoint.

## 2.3.19 — 2026-12-27 · Commercial-readiness remediation

- Add forward-only SQLite and PostgreSQL migrations allowing model runs to enter the recoverable deleting state; fix dataset and model deletion workflows.
- Enforce guest-workspace creation budgets by source IP and service activity so clearing browser cookies does not reset creation limits.
- Expire SQLite demo guest workspaces after 24 hours without browser activity using database-backed last-activity tracking and a race-safe disable/delete/retry flow; remove their dataset/model files, exports and staged inputs, scrub job payloads, and retain audit events.
- Store source-IP hashes in a dedicated cross-database audit column; migrate historical raw IP values to hashes and clear the legacy raw-IP field while restoring SQLite append-only triggers.
- Report test-set probability reliability bins and expected calibration error without implying that the model has been recalibrated.

- Add IP and service-level request budgets to uploads, training, single scoring, and batch scoring in addition to per-session limits.
- Parse mixed date strings, YYYYMMDD values, Excel serial dates, and common Unix timestamp units; apply date normalization consistently in random-forest explanations.
- Add chronological and customer/group-disjoint train/validation/test strategies.
- Add optional subgroup diagnostics with small-group suppression and an explicit expected-cost decision-threshold objective.
- Add deletion, abuse-control, guest-retention, public privacy/terms, date, validation-split, cost-threshold, and subgroup regression tests.
- Build the production Docker image in CI, run a real-browser upload/profile/delete smoke test, audit the complete production dependency extra, and verify packaged migration copies.
- Publish visitor-facing privacy and terms pages, keep those pages outside guest provisioning, configure Render deploys to wait for successful GitHub checks, and use the readiness endpoint for health checks.

## 2.3.18 — 2026-12-26 · Security and reliability remediation

- Normalize PostgreSQL datetime/UUID values at the database result boundary for template/API compatibility.
- Fail readiness when the migration directory is missing or empty; include SQL migrations in wheel package data.
- Strictly pre-validate every CSV row width, cell length, and row count before pandas parsing.
- Harden customer JSON scoring against oversized/deep/duplicate-key/non-finite JSON and non-scalar feature values.
- Bound pagination, reject backslash-based redirects, and index export lookup instead of scanning all successful jobs.
- Remove inline styles and `javascript:` navigation so the strict Content Security Policy is compatible with templates.
- Add confirmation to destructive forms, idempotency to asynchronous report jobs, and improve job polling backoff/session handling.
- Supervise worker iteration failures and correct the Docker worker health-check/restart policy.
- Add per-user session-version revocation for logout and local-only automatic SQLite workspace access on loopback.
- Complete dataset/model file cleanup with a recoverable deleting state and an explicit cleanup command.
- Harden storage-root symlink validation and PostgreSQL runtime-role privilege validation.
- Separate web and worker PostgreSQL logins; restrict cross-tenant claim/recovery functions to the worker-only role.
- Add psycopg connection pooling as a production requirement and fail startup if the pool extra is absent.
- Make source archives portable and exclude generated/runtime files.
- Preserve previously applied migrations 0001–0003 byte-for-byte; add all schema changes as new numbered migrations.


## 2.3.17 — Reliability and upgrade follow-up

- Give PostgreSQL cross-tenant maintenance functions a dedicated non-login BYPASSRLS owner, while keeping the web/worker runtime role restricted.
- Add a safe, dry-run-first importer for datasets from the previous filesystem-only release; it backs up metadata, removes persisted raw samples, and registers datasets in the selected organization.
- Reject symlinked storage parent directories before reading or writing resource files.
- Fix shared in-memory SQLite semantics so application transactions use the same test database.

## 2.3.16 — Remediation follow-up

- Persist a stable local-development artifact signing key shared by the web and worker processes.
- Add PostgreSQL-safe stale-job reclamation and periodic worker heartbeats for long-running jobs.
- Keep staged batch inputs until the job reaches a committed terminal state; make batch idempotency independent of temporary file paths.
- Resolve database migrations from an explicit deployment path in installed/container deployments.
- Separate production administrative database credentials from the web/worker runtime DSN.
- Correct metrics admin-session authentication and avoid trusting forwarded host headers.
- Add follow-up migration indexes and update deployment and project documentation.


## 1.0.2

- Corrected the alternative-target route test to check the semantic flash-message content rather than a literal apostrophe in raw HTML. Jinja correctly HTML-escapes apostrophes in rendered messages, so the previous assertion was brittle and failed despite the route displaying the recommendation.
- No model-training, prediction, persistence, or report-generation behaviour changed in this patch.

## 1.0.1

- Added a recommended campaign-outcome target for banking propensity datasets.
- Added explicit confirmation before training a different binary outcome.
- Excluded recognised alternative outcome/label fields from predictors when they are not the selected target.

## Unreleased PostgreSQL security hardening

- Add migration `0007_web_worker_identity_privileges.sql` to separate web identity
  permissions from worker job-processing permissions.
- Move organization, membership, limited user-column reads, user session updates,
  and login lookup execution to `bankpropensity_web_runtime`.
- Remove direct identity-table reads and login lookup access from the shared runtime
  role so the worker cannot read password hashes or invoke login lookup.
- Strengthen startup role validation and live PostgreSQL integration tests for the
  web/worker identity privilege boundary.
