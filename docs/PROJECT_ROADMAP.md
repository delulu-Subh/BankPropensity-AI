# BankPropensity AI — Product Capability Roadmap

## Product objective

Build a dependable, general-purpose **structured tabular data intelligence and AutoML platform**, with banking propensity as its first domain rather than its only use case.

The product contract is: upload a supported dataset, understand its structure and quality, recommend suitable analysis paths, run the selected workflow, validate the output, explain the result, and export it. It must state unsupported formats, ambiguous targets, data-quality problems, and resource limits explicitly. It must never claim to support every possible file or ML problem.

PR #25 was merged to `main` and its dataset-intelligence and reporting capabilities are part of the current codebase. The public Render demo's latest live deployment serves commit `20117f3` from PR #25; the current `main` branch and the 2.3.30 hardening candidate are newer. The demo remains Free-tier, ephemeral and synthetic-data-only. PR #27 carries additional release/security hardening; durable production infrastructure and a real backup/restore exercise remain separate operational release gates.

## Implemented capabilities merged from PR #25

- [x] Bounded CSV and XLSX ingestion with schema, row, column, cell-size, and archive-expansion safeguards. Current data-reader limits include 50,000 rows and 200 columns.
- [x] Dataset profiling for types, missingness, duplicates, cardinality, identifiers, sensitive fields, leakage candidates, and date fields.
- [x] Fast, deterministic upload-time observations for numeric distributions, outliers, zero/negative values, categorical concentration, date coverage, numeric-looking text, numeric correlations, Cramer's V categorical associations, and bounded segment comparisons.
- [x] Target assessment for binary classification, multiclass classification, and regression, with conservative recommendations and explicit handling of ambiguous targets.
- [x] Supervised training that excludes unusable target rows, supports numeric-text regression targets under defined quality thresholds, and records used/dropped row counts.
- [x] Task-specific model comparison for binary classification, multiclass classification, and regression, using validation-based selection and held-out evaluation.
- [x] Leakage-aware preprocessing for numeric, categorical, boolean, and date values; schema-aligned, chunked scoring with missing-feature disclosure.
- [x] Target-free Mini-batch K-Means segmentation and Isolation Forest anomaly detection, with row-level results and XLSX exports.
- [x] Daily, weekly, and monthly time-series aggregation and exploratory forecasting for horizons of 1–24 periods, with chronological expanding-window backtests and baseline comparisons.
- [x] Tenant-scoped background jobs, progress/result tracking, audit integration, and organization-scoped report downloads for the supported workflows.
- [x] Regression tests for target handling, month/date parsing, diverse tabular datasets, unsupervised jobs, forecasting, and tenant boundaries.

**Release state:** these capabilities are merged to `main` and covered by regression/CI tests. The live Free demo is still not a production deployment, and passing tests do not establish production capacity or suitability for consequential decisions.

## Remaining product work

### Automatic analysis planner — implemented on `main`

- [x] Profile supported uploads immediately and retain a complete original-column inventory.
- [x] Recommend/queue binary or multiclass classification and regression when a target and task are defensible.
- [x] Queue clustering and anomaly detection when the dataset has enough usable records and features, excluding identifiers, explicit labels, and sensitive attributes by default.
- [x] Queue forecasts when one defensible date axis and named numeric measure/aggregation can be inferred.
- [x] Create pending decisions for ambiguous targets, positive classes, time axes, or measure/aggregation choices rather than silently guessing.
- [x] Run compatible jobs independently in the background and expose their status, progress, results, and errors on the dataset page.
- [x] Permit multiple analysis jobs for the same uploaded dataset.

**Acceptance evidence:** automated tests cover CSV upload, the upload-to-worker path, binary and other supervised-target selection, feature selection, numeric-text handling, clustering, anomaly detection, forecasting, and tenant-scoped result downloads. The planner remains bounded by supported formats, the 50,000-row/200-column reader limits, worker resource limits, and conservative semantic heuristics.

Categorical pairwise association is summarized with bias-corrected Cramer's V. Bounded pairwise association rules with support, confidence and lift have also been implemented using anonymized category levels; multi-item frequent-itemset mining remains future work.

### Recent intelligence/reporting additions — implemented on `main`

- [x] Mine bounded pairwise association rules and report support, confidence, and lift using anonymized category levels.
- [x] Profile free-text fields using aggregate-only length, token, repetition, placeholder, and contact-like-content diagnostics; do not persist words, phrases, or examples.
- [x] Generate a single dataset PDF combining profile, schema, findings, analysis plan, rules, text diagnostics, model-run summaries, and analysis-job history.
- [x] Audit report downloads and enforce organization scope, export permission, and a request rate limit.
- [x] Preserve SQLite export lookup performance when the unsupervised-job migration rebuilds the jobs table; accept the `Sept` date abbreviation.

**Still not operationally complete:** semantic sentiment/topic/entity extraction, multi-item frequent-itemset mining, production scheduler provisioning and external alert delivery, external model-risk sign-off, live S3/KMS/IAM provisioning, an off-site backup/restore drill, measured RPO/RTO, independent penetration testing, manual assistive-technology testing, and production-scale capacity validation. The current remediation branch adds a tenant-scoped model registry, auditable approval/promotion/rollback, persisted scheduled-drift monitoring, delayed-outcome rechecks, nested-CV benchmarks and Elliptic Envelope comparisons; these are code changes awaiting CI and deployment validation, not proof that operational services have been provisioned.

### Phase 2 — Broader ingestion and larger datasets

- [x] Add bounded TSV, flat JSON records, JSONL/NDJSON and optional PyArrow Parquet ingestion; Parquet requires the `parquet` extra.
- [ ] Add controlled database imports through read-only, tenant-scoped connectors; do not accept arbitrary SQL credentials without a secure connection workflow.
- [ ] Move large-file profiling and preprocessing toward streaming/chunked execution and bounded-memory column processing.
- [ ] Add explicit per-plan file, row, column, runtime, and memory budgets, with clear upgrade/limit messages.
- [ ] Add encrypted tenant-aware object storage before multi-replica deployment.
- [ ] Test malformed files, encoding problems, duplicate headers, very wide tables, sparse columns, oversized cells, archive bombs, and interrupted uploads.

**Acceptance:** every supported format has parity tests for schema preservation, missing values, date parsing, target selection, scoring, and export. Memory and runtime are measured on documented reference hardware.

### Phase 3 — Stronger AutoML and execution speed

- [ ] Expand estimator families and add time-budgeted hyperparameter search with early stopping and a reproducible search budget.
- [x] Compare unweighted and class-weighted binary logistic regression candidates on the same validation partition; the multiclass family also uses balanced class weighting.
- [x] Add a deterministic random-oversampled Logistic Regression candidate when the training-fit minority share is below 40%. Resampling is confined to the training-fit partition; validation/test distributions remain untouched. SMOTE-like synthetic sampling and broader calibration analysis remain future work.
- [x] Bound fit-row sampling, encoded feature count, dense-memory estimates, and batch-scoring chunk size; use sparse matrices for supported unsupervised workflows. Broader sparse supervised estimators still need work.
- [x] Add a fixed-seed ML estimator benchmark across public scikit-learn and synthetic imbalanced datasets, recording per-trial held-out metrics, runtime, fingerprints and software versions.
- [x] Add repeated nested cross-validation (5 outer folds × 2 repeats, 3 inner folds) with hyperparameter selection confined to inner folds and untouched outer-fold metrics; the CI artifact records fold-level timings, fingerprints and software versions. External temporal/group/prospective validation remains separate.
- [ ] Add profiling, scoring, report and concurrent-worker throughput benchmarks against production-equivalent infrastructure.
- [ ] Add job cancellation, queue back-pressure, retry visibility, and resource-aware worker limits where missing.
- [ ] Keep quick profile insights independent of expensive model fitting.

**Acceptance:** performance is reported against fixed synthetic and public benchmark datasets. Model quality, memory use, wall-clock time, and sampling decisions are recorded together; speed improvements must not silently change the evaluation contract.

### Phase 4 — Deeper unsupervised and forecasting methods

- [ ] Add additional clustering families where justified, such as density-based or probabilistic clustering, with suitability checks rather than offering every algorithm for every dataset.
- [x] Add repeated-initialization adjusted-Rand cluster stability diagnostics alongside silhouette separation, with explicit limitations.
- [x] Compare Isolation Forest rankings with a robust numeric median/MAD z-score baseline; agreement is descriptive rather than ground truth.
- [x] Add a bounded Local Outlier Factor comparison against Isolation Forest with rank correlation and top-k overlap, alongside the robust median/MAD baseline.
- [x] Add a bounded Elliptic Envelope robust-covariance comparison against Isolation Forest, with suitability failure reporting and explicit elliptical-distribution assumptions.
- [ ] Add temporal cluster stability, richer segment profiling, and supervised validation of alternative anomaly families.
- [ ] Extend forecasting with seasonality diagnostics, additional validated baselines/models, optional exogenous regressors, and clearer handling of irregular/intermittent series.
- [ ] Report forecast errors by horizon and compare every model with a naive baseline.

**Acceptance:** each method must have dataset suitability checks, deterministic tests, task-specific metrics, baseline comparisons, and documented failure modes.

### Phase 5 — Evaluation, explainability, and model governance

- [x] Add equal-width probability reliability bins, expected calibration error, Brier score, and log loss for binary classification; retain the calibration caveat in reports.
- [x] Add optional binary-classification subgroup diagnostics on held-out test rows, suppressing groups with fewer than 20 rows and explicitly distinguishing diagnostics from fairness certification. Multiclass/regression subgroup parity and legal fairness assessment remain future work.
- [x] Add model cards, SHA-256 dataset/schema fingerprints, reproducible run metadata, and source-dataset/model lineage.
- [x] Add a tenant-scoped versioned model registry with registered/approved/production/retired lifecycle, explicit approval, promotion, rollback, supersession history, audit reasons and DB-enforced single-production-version constraints.
- [x] Add training-partition feature references, PSI/outside-top-50 category-level/schema diagnostics, and optional labelled performance comparison for binary, multiclass and regression models.
- [x] Add a tenant-scoped scheduled-monitor command with persistent per-model/dataset reports, audit alerts, unchanged-fingerprint suppression and re-evaluation when dataset content changes or mature labels are provided. Production cron provisioning and external notification delivery remain operational tasks.
- [x] Add an auditable model approval, promotion, retirement and rollback lifecycle; external model-risk approval and independent review remain required.
- [ ] Add external notification delivery and an independently operated model-risk review process.
- [ ] Preserve holdout isolation, leakage checks, and a human approval gate for high-impact use.

**Acceptance:** governance reports must state the data window, population, limitations, metrics, subgroup support, known risks, and reviewer decision. No automated fairness or causal claim without an appropriate, documented design.

### Phase 6 — Scoring, serving, and operational workflows

- [ ] Add versioned inference APIs with authentication, tenant scoping, rate limits, schema validation, and model-version pinning.
- [ ] Add repeatable scheduled batch scoring and delivery of approved outputs.
- [x] Add persisted scheduled feature-drift and delayed-outcome monitoring with audit alerts for registered production models; configure the scheduler per tenant.
- [x] Add controlled model promotion and rollback through the tenant-scoped model registry.
- [ ] Add versioned inference APIs and external notification delivery.
- [ ] Keep single-record and batch scoring aligned with the exact training feature schema.
- [ ] Add export provenance and traceability from every report to its dataset and run.

**Acceptance:** inference API and scheduled batch tests must cover authorization, malformed inputs, missing/extra columns, model version changes, idempotency, and audit events.

### Phase 7 — Production SaaS reliability and security

- [ ] Add MFA/SSO and self-service credential recovery where appropriate.
- [ ] Add durable encrypted object storage, automated backups, restore drills, retention controls, and deletion verification.
- [ ] Add service health, structured logs, traces, queue metrics, worker saturation alerts, and incident runbooks.
- [ ] Validate PostgreSQL RLS, web/worker role separation, Redis/Valkey outage behaviour, and secrets rotation in staging.
- [ ] Run sustained load, soak, failover, and recovery tests before advertising production-scale capacity.
- [ ] Review privacy, security, accessibility, and model-risk controls before handling regulated or confidential data.

**Acceptance:** production readiness requires tested recovery, tenant-isolation evidence, monitored service objectives, documented operational ownership, and a completed security/privacy review.

## Non-negotiable engineering rules

1. Never silently guess a target, drop a feature, reinterpret a date, or change a dataset's meaning.
2. Never fit preprocessing, select models, or tune hyperparameters using the final test partition.
3. Every task must have its own suitability checks, metrics, baseline, explanation, and export contract.
4. All expensive work must be bounded, observable, tenant-scoped, and recoverable.
5. A passing unit suite is necessary but not sufficient: database integration, browser E2E, dependency audit, production-container boot, and staging capacity checks remain separate release gates.
6. Predictions are not causal effects; clusters are not ground-truth segments; anomaly scores are not verified fraud; forecast ranges are not guaranteed intervals.
7. Keep the banking propensity use case strong while clearly labeling features that are generic versus domain-specific.

## Explicit scope boundary

The target product is a structured tabular analytics and ML platform. It is not an arbitrary parser for PDFs, images, audio, video, or unrestricted unstructured content. It does not promise every algorithm for every dataset, and it does not make autonomous lending, creditworthiness, fraud, or other consequential decisions. Unsupported input or task combinations must fail safely with an actionable explanation.


## Independent security and accessibility closeout (2.3.36)

- [x] Add authenticated dynamic security regression probes in an isolated CI browser environment for session rotation, secure cookie attributes, CSRF rejection, open redirects, reflected XSS output encoding, security headers and cross-tenant dataset/job lookups.
- [x] Expand axe-core checks to authenticated workspace, dataset, model, job and audit collection views in addition to the existing upload/training/prediction/batch/model-registry pages.
- [x] Prepare an independent security-assessment scope with explicit staging-only boundaries, test identities, prohibited tests, evidence and retest requirements.
- [x] Prepare a manual assistive-technology test plan covering NVDA, Narrator, VoiceOver, keyboard, dynamic announcements, contrast, forced-colors and actual 200%/400% zoom.
- [ ] Execute a formal independent penetration test and authenticated DAST against an authorized isolated staging environment.
- [ ] Execute human assistive-technology testing and record signed browser/AT results.
- [ ] Resolve the Pillow CVE-2026-137940 when upstream publishes an installable patched Pillow release; keep the dependency audit finding visible until then.
