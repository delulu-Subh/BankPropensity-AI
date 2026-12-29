# BankPropensity AI — Product Capability Roadmap

## Product objective

Build a dependable, general-purpose **structured tabular data intelligence and AutoML platform**, with banking propensity as its first domain rather than its only use case.

The product contract is: upload a supported dataset, understand its structure and quality, recommend suitable analysis paths, run the selected workflow, validate the output, explain the result, and export it. It must state unsupported formats, ambiguous targets, data-quality problems, and resource limits explicitly. It must never claim to support every possible file or ML problem.

This roadmap describes the candidate implementation in PR #25 and the remaining product work. These changes are not part of the live production application until the pull request is reviewed, merged, and safely deployed.

## Candidate capabilities in PR #25 — pending review, merge, and safe deployment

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

**Release state:** these capabilities remain a candidate until the combined pull request passes all required CI gates, is reviewed, and is deliberately merged and deployed. Passing tests do not by themselves establish production capacity or suitability for consequential decisions.

## Remaining product work

### Implemented in the PR #25 candidate — automatic analysis planner

- [x] Profile supported uploads immediately and retain a complete original-column inventory.
- [x] Recommend/queue binary or multiclass classification and regression when a target and task are defensible.
- [x] Queue clustering and anomaly detection when the dataset has enough usable records and features, excluding identifiers, explicit labels, and sensitive attributes by default.
- [x] Queue forecasts when one defensible date axis and named numeric measure/aggregation can be inferred.
- [x] Create pending decisions for ambiguous targets, positive classes, time axes, or measure/aggregation choices rather than silently guessing.
- [x] Run compatible jobs independently in the background and expose their status, progress, results, and errors on the dataset page.
- [x] Permit multiple analysis jobs for the same uploaded dataset.

**Acceptance evidence:** automated tests cover CSV upload, the upload-to-worker path, binary and other supervised-target selection, feature selection, numeric-text handling, clustering, anomaly detection, forecasting, and tenant-scoped result downloads. The planner remains bounded by supported formats, the 50,000-row/200-column reader limits, worker resource limits, and conservative semantic heuristics.

Categorical pairwise association is summarized with bias-corrected Cramer's V; frequent-itemset mining and association-rule discovery (for example, support/confidence/lift rule generation) remain a separate future capability.

### Implemented in this PR #25 candidate — recent intelligence/reporting additions

- [x] Mine bounded pairwise association rules and report support, confidence, and lift using anonymized category levels.
- [x] Profile free-text fields using aggregate-only length, token, repetition, placeholder, and contact-like-content diagnostics; do not persist words, phrases, or examples.
- [x] Generate a single dataset PDF combining profile, schema, findings, analysis plan, rules, text diagnostics, model-run summaries, and analysis-job history.
- [x] Audit report downloads and enforce organization scope, export permission, and a request rate limit.
- [x] Preserve SQLite export lookup performance when the unsupervised-job migration rebuilds the jobs table; accept the `Sept` date abbreviation.

**Still not implemented:** semantic sentiment/topic/entity extraction, multi-item frequent-itemset mining, ongoing production drift monitoring, model retirement/rollback automation, durable shared object storage, automated off-site backups, restore drills, and production-scale capacity validation.

### Phase 2 — Broader ingestion and larger datasets

- [ ] Add validated Parquet, JSON/NDJSON, and TSV ingestion.
- [ ] Add controlled database imports through read-only, tenant-scoped connectors; do not accept arbitrary SQL credentials without a secure connection workflow.
- [ ] Move large-file profiling and preprocessing toward streaming/chunked execution and bounded-memory column processing.
- [ ] Add explicit per-plan file, row, column, runtime, and memory budgets, with clear upgrade/limit messages.
- [ ] Add encrypted tenant-aware object storage before multi-replica deployment.
- [ ] Test malformed files, encoding problems, duplicate headers, very wide tables, sparse columns, oversized cells, archive bombs, and interrupted uploads.

**Acceptance:** every supported format has parity tests for schema preservation, missing values, date parsing, target selection, scoring, and export. Memory and runtime are measured on documented reference hardware.

### Phase 3 — Stronger AutoML and execution speed

- [ ] Expand estimator families and add time-budgeted hyperparameter search with early stopping and a reproducible search budget.
- [ ] Add explicit class-imbalance strategies and compare them without contaminating validation or test partitions.
- [x] Bound fit-row sampling, encoded feature count, dense-memory estimates, and batch-scoring chunk size; use sparse matrices for supported unsupervised workflows. Broader sparse supervised estimators still need work.
- [ ] Add a benchmark suite for profiling, preprocessing, training, scoring, report generation, and concurrent worker throughput.
- [ ] Add job cancellation, queue back-pressure, retry visibility, and resource-aware worker limits where missing.
- [ ] Keep quick profile insights independent of expensive model fitting.

**Acceptance:** performance is reported against fixed synthetic and public benchmark datasets. Model quality, memory use, wall-clock time, and sampling decisions are recorded together; speed improvements must not silently change the evaluation contract.

### Phase 4 — Deeper unsupervised and forecasting methods

- [ ] Add additional clustering families where justified, such as density-based or probabilistic clustering, with suitability checks rather than offering every algorithm for every dataset.
- [ ] Add cluster stability, separation, segment profiling, and sensible warnings for weak or unseparated clusters.
- [ ] Compare anomaly methods and make clear that anomaly scores are not fraud labels.
- [ ] Extend forecasting with seasonality diagnostics, additional validated baselines/models, optional exogenous regressors, and clearer handling of irregular/intermittent series.
- [ ] Report forecast errors by horizon and compare every model with a naive baseline.

**Acceptance:** each method must have dataset suitability checks, deterministic tests, task-specific metrics, baseline comparisons, and documented failure modes.

### Phase 5 — Evaluation, explainability, and model governance

- [x] Add equal-width probability reliability bins, expected calibration error, Brier score, and log loss for binary classification; retain the calibration caveat in reports.
- [x] Add optional binary-classification subgroup diagnostics on held-out test rows, suppressing groups with fewer than 20 rows and explicitly distinguishing diagnostics from fairness certification. Multiclass/regression subgroup parity and legal fairness assessment remain future work.
- [ ] Add model cards, data fingerprints, reproducible run metadata, model lineage, and versioned model registry.
- [ ] Add drift checks for schema, feature distributions, target prevalence, and model performance when outcome labels become available.
- [ ] Add configurable review alerts and model retirement/rollback workflows.
- [ ] Preserve holdout isolation, leakage checks, and a human approval gate for high-impact use.

**Acceptance:** governance reports must state the data window, population, limitations, metrics, subgroup support, known risks, and reviewer decision. No automated fairness or causal claim without an appropriate, documented design.

### Phase 6 — Scoring, serving, and operational workflows

- [ ] Add versioned inference APIs with authentication, tenant scoping, rate limits, schema validation, and model-version pinning.
- [ ] Add repeatable scheduled batch scoring and delivery of approved outputs.
- [ ] Add score monitoring, data-quality alerts, and controlled model promotion/rollback.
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
