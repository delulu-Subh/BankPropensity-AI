# BankPropensity AI

**Domain-agnostic structured data intelligence, automated analysis, and predictive modelling workspace**

[![CI](https://github.com/delulu-Subh/BankPropensity-AI/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/delulu-Subh/BankPropensity-AI/actions/workflows/tests.yml)
[![CodeQL](https://github.com/delulu-Subh/BankPropensity-AI/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/delulu-Subh/BankPropensity-AI/actions/workflows/codeql.yml)

**Current source release:** `2.3.36` · **Verified merge commit:** [`4c2a87d`](https://github.com/delulu-Subh/BankPropensity-AI/commit/4c2a87d7fc24cfb41b3ad7defc70a9f6e41fafaa)

The original 2.3.36 release passed **9/9 CI jobs** and **2/2 CodeQL analyses**. The separately deployed application commit also passed **9/9 CI jobs** and **2/2 CodeQL analyses**. [Original release CI evidence](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52698482519) · [Deployed application commit CI](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52702884934) · [Deployed application commit CodeQL](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52702884917).

**Live deployment verified:** The public Render demo is running application package `2.3.36` from [main commit `9ef0866`](https://github.com/delulu-Subh/BankPropensity-AI/commit/9ef0866ac31e810e4be8d96840f9bb6a9646d12a). Render marked deployment [`dep-dcqb5snule7c73es34d0`](https://dashboard.render.com/web/srv-dcockdsipgvc73f1kmug) **live** on 2026-12-30. The homepage returned HTTP 200 and the configured `/health/ready` endpoint repeatedly returned HTTP 200 on the new instance.


BankPropensity AI is a Flask application for analysing structured tabular datasets across business domains. It accepts bounded CSV, TSV, XLSX, flat JSON, JSONL/NDJSON and optional PyArrow Parquet inputs. It profiles data quality and feature roles, detects supported prediction tasks, queues applicable supervised and target-free analyses, compares models, explains computed results, scores new records, and exports reports. Banking propensity is the original use case, not a hard-coded schema requirement. The current application includes login, organization-scoped access control, a database-backed job queue, and signed model-artifact manifests.

The initial modelling task is **bank-product subscription propensity** (for example, term-deposit subscription). It is not a credit-default, creditworthiness, loan-approval, fraud, solvency, or causal-uplift model.

## Live demo

Try the deployed application: **[Open BankPropensity AI](https://bankpropensity-ai-free-kcwr.onrender.com/)**. The demo runs on Render's free tier, so the first request may take a little time while the service wakes up. Use synthetic or non-confidential data only; see the limitations below before uploading anything.

## Recruiter quick tour

**Best way to evaluate the project:** use the [5–7 minute recruiter walkthrough](docs/RECRUITER_DEMO_GUIDE.md) and the ready-to-upload [1,500-row synthetic demo dataset](examples/recruiter_demo_synthetic.csv).

1. Open the live demo and start an anonymous guest workspace.
2. Upload the synthetic CSV and inspect its automated data-quality profile, feature roles, target candidates and warnings.
3. Run binary classification using `subscribed` as the target; inspect the validation design, metrics and feature handling.
4. Open the completed model, try an individual prediction or batch scoring, and inspect the generated report.
5. Review the source and tests to see the Flask/Python application, task-aware ML workflows, background job processing, model lineage, artifact integrity, tenant controls and automated QA.

The sample is **artificially generated data**, not real banking data. Its target is deliberately learnable so the workflow can be demonstrated; its metrics must not be represented as evidence of real-world predictive performance. The guide includes an interview pitch, technical talking points and questions to prepare for.

**Portfolio positioning:** this is an end-to-end applied ML engineering project. The strongest demonstration is the complete data-to-model-to-prediction workflow and the engineering decisions behind it—not a claim of enterprise production certification.

For a concise explanation of the problem, architecture, technical decisions, test evidence and resume-ready project bullets, see the [BankPropensity AI project case study](docs/PROJECT_CASE_STUDY.md).


## Storage security and public demo limitations

Dataset file contents and metadata, trained model artifacts and metadata, exports, and staged batch inputs are encrypted using authenticated AES-256-GCM file encryption. The separate `BANKPROPENSITY_STORAGE_ENCRYPTION_KEY` is shared by web and worker processes and must be backed up securely and kept stable. The SQLite database itself is not application-encrypted and the free Render filesystem is ephemeral; file encryption does not provide database encryption, backups, durable storage, or a restore guarantee. Do not upload real bank customer records, credentials, regulated data, or confidential datasets to the free demo.

## Main workflow

1. In local loopback SQLite development, the application opens a private local workspace automatically without an administrator password or login page. Remote and production deployments require authenticated user accounts; there is no public self-registration.
2. An authenticated user uploads a bounded CSV, TSV, XLSX, flat JSON, JSONL/NDJSON or optional Parquet file. The reader enforces a 50,000-row and 200-column limit, cell-size and text-content bounds, plus workbook/Parquet expansion safeguards. Parquet requires the optional `parquet` extra. Nested JSON and direct database imports are not supported.
3. The upload request saves the source dataset and computes a bounded, deterministic profile. It inventories every original column, infers value types and likely roles, checks missingness, duplicates, identifiers, sensitive attributes and target leakage, and produces descriptive statistics. Numeric correlations, Cramér's V categorical associations, bounded association rules (support/confidence/lift), and aggregate-only free-text quality diagnostics use bounded samples; category labels are anonymized in rule metadata and raw text tokens/samples are never stored. Expensive model fitting runs outside the upload request.
4. The planner queues each workflow that is supported by the dataset and whose choices are defensible: binary/multiclass classification, regression, clustering, anomaly detection, or forecasting. Suitable jobs run independently in the background and expose status/progress on the dataset page. A dataset can have several compatible jobs at once.
5. The application does not guess when a material choice is ambiguous. It requests a target or positive class when unclear, and requests a date axis or measure/aggregation when forecasting evidence is insufficient. Numeric-looking values are parsed for analysis when appropriate without rewriting the original uploaded values. Missing/blank target rows are omitted from supervised fits and their counts are reported.
6. Supervised jobs compare task-compatible estimators using validation data and report metrics on a held-out test partition. Validation can be stratified-random, chronological/out-of-time, or customer/group-disjoint. Feature inclusion and exclusions are disclosed in the model result. Optional subgroup diagnostics are descriptive only; they are not a fairness certification.
7. Target-free jobs can run Mini-batch K-Means segmentation or Isolation Forest anomaly detection when enough usable, non-sensitive features and records exist. Their XLSX workbooks include method details, a summary, and row-level cluster/anomaly labels.
8. Forecasting aggregates a selected numeric measure by day, week, or month and supports horizons of up to 24 periods. The worker compares a last-value baseline, Ridge autoregression, and a seasonal-naive baseline when enough history exists, using three expanding-window backtests. Forecast workbooks include historical series, fold predictions, model comparison, and empirical forecast ranges.
9. Users can download a consolidated dataset PDF combining profile findings, schema/feature handling, automated workflow recommendations, association rules, text-quality diagnostics, model-run metrics, and job history. Once a supervised model exists, users can score individual records or batches, review explanations, and download model/report exports, including a generated model card with reproducibility fingerprints and lineage. Job and export access is organization-scoped and report downloads are audited.
10. Model pages can compare a new dataset with training-only feature references. The drift report checks schema, missingness, unseen categories and population stability index (PSI). Fresh predictive metrics are calculated only when the comparison dataset includes valid target labels; unlabeled data cannot establish performance drift.


## Reproducible ML experiments and monitoring

Supervised model bundles record SHA-256 dataset/schema fingerprints, a run fingerprint built from training configuration and dependency versions, and lineage to the source dataset and training job. A portable JSON model card describes intended use, validation design, target coverage, feature inclusion/exclusion, subgroup diagnostics, held-out performance, limitations and review status. It is generated from training evidence and is not an independent fairness or model-risk approval.

The on-demand drift comparison uses reference distributions from the training partition only. Numeric and categorical feature shifts, missingness and levels outside the top-50 retained training categories are reported with heuristic PSI signals. The categorical tail is pooled, so an outside-top-50 value may be a previously rare training level rather than a genuinely new value. If the comparison file contains actual target labels, the system also computes task-appropriate fresh metrics and compares them with the original held-out baseline. Without labels, performance drift remains unknown.

The repository includes `scripts/run_ml_benchmarks.py`, which runs fixed-seed estimator comparisons on bundled scikit-learn binary, multiclass and regression datasets plus a deterministic synthetic imbalanced dataset. CI retains the machine-readable JSON benchmark artifact and runs five fixed seeds. The binary trainer compares unweighted, class-weighted and (when the training-fit minority share is below 40%) random-oversampled logistic candidates; resampling is restricted to the training-fit partition. Target-free anomaly analysis compares Isolation Forest with a bounded Local Outlier Factor sample and a robust numeric median/MAD baseline. These small benchmarks support engineering regression checks; they do not prove generalization to external populations or production capacity.

## Dataset compatibility and preparation

BankPropensity AI works with **structured, tabular data** from many domains. Banking is the original use case, not a required dataset schema. Education, telecom, retail, sales, HR, insurance, operational healthcare, universities, and other domains may be suitable when their data supports one or more of the analysis types below.

**A dataset does not need to support every workflow.** Classification and regression require a meaningful outcome column; clustering and anomaly detection do not; forecasting requires a date axis and a numeric measure. The application should run only analyses for which the data provides the required evidence. A workflow marked unavailable or unsuitable does not mean that every other analysis is invalid.

### Upload formats and hard limits

| Requirement | Current application behaviour |
| --- | --- |
| Accepted formats | CSV (`.csv`), tab-separated text (`.tsv`), Excel Open XML (`.xlsx`), flat JSON records (`.json`), JSON Lines (`.jsonl` / `.ndjson`), and Parquet (`.parquet`, optional engine) |
| Optional Parquet engine | Install the optional extra with `pip install bankpropensity-ai[parquet]` |
| Not currently accepted | Legacy Excel (`.xls`), nested JSON values, and direct database imports |
| Header | A header row is required |
| Column names | Must be non-empty and unique after trimming whitespace |
| Maximum rows | 50,000 |
| Maximum columns | 200 |
| Cell text | Text cells are limited to 4,096 characters |
| Text safety limit | 64 MiB of accumulated text content |
| XLSX safety checks | Expanded workbook content is limited to 128 MiB, with ZIP-entry and compression-ratio safeguards |

These are upload and resource-safety limits, **not** recommendations for statistical sample size. A file can satisfy every upload limit and still be unsuitable for a particular model.

Structured JSON must be a non-empty top-level array of flat row objects; JSONL/NDJSON must contain one flat object per non-empty line. Nested object/array cells are rejected until a field is explicitly flattened. The Parquet reader requires the optional PyArrow extra and enforces row/column/cell plus compressed/expanded-size bounds. TSV uses the same strict rectangular-row validation as CSV.

### Recommended table structure

Use one row per observation and one column per variable. An observation could be a customer, student, employee, transaction, product, claim, property, or dated business measurement. Keep each column's meaning and units consistent.

| customer_id | age | region | monthly_charges | contract_type | churn |
| --- | ---: | --- | ---: | --- | ---: |
| C001 | 25 | Kolkata | 499 | Monthly | 0 |
| C002 | 34 | Delhi | 899 | Annual | 1 |
| C003 | 29 | Mumbai | 649 | Monthly | 0 |
| C004 | 42 | Kolkata | 1,099 | Annual | 1 |

The example is illustrative only. The identifier can help users trace records, but identifier-like columns are generally excluded from predictors by default because they can encourage memorisation rather than generalisation.

### Requirements by analysis type

The minimums below are **technical eligibility checks implemented by the application**. They are not statistical guarantees, recommended sample sizes, or evidence that a model will perform well on new data. Larger, representative datasets are normally needed for reliable conclusions.

| Analysis | Target required? | Minimum technical eligibility |
| --- | --- | --- |
| Binary classification | Yes | At least 20 non-empty labelled rows; exactly 2 target classes; at least 10 rows in each class; at least 1 predictor besides the target |
| Multiclass classification | Yes | At least 30 non-empty labelled rows; 3–12 target classes; at least 10 rows in every class; at least 1 predictor |
| Regression | Yes | At least 30 finite numeric target values and at least 10 distinct target values; at least 1 predictor |
| Clustering / segmentation | No | At least 10 records and at least 1 usable feature after feature exclusions |
| Anomaly detection | No | At least 20 records and at least 1 usable feature after feature exclusions |
| Time-series forecasting | Date and numeric measure | At least 20 rows with valid date and numeric values, and at least 20 periods after aggregation |

**Supervised learning examples by domain**

| Domain | Example target |
| --- | --- |
| Banking | Deposit subscription, loan repayment outcome |
| Telecom | Customer churn |
| Education | Student result category, final marks |
| Healthcare operations | Readmission indicator, length of stay |
| Retail | Purchase conversion, sales amount |
| HR | Employee attrition |
| Insurance | Claim outcome, claim amount |
| Real estate | Property price |

Use targets that are defined consistently and are known at the time the prediction is meant to be made. Do not include columns that directly reveal the target or contain information recorded only after the outcome.

**Clustering / segmentation** can group records by their usable characteristics without a target label. The current implementation uses Mini-batch K-Means and evaluates candidate cluster counts where possible. It needs enough non-constant, informative features to distinguish groups; merely meeting the row minimum does not guarantee meaningful segments.

**Anomaly detection** also works without target labels. The current implementation uses Isolation Forest. Its default expected anomaly share is 5% (configurable from 1% to 20%); this is a modelling parameter, **not** a measured fraud rate or proof that flagged records are actually anomalous.

**Time-series forecasting** needs two different columns: an interpretable date/time field and a numeric measure such as daily sales, weekly enrolments, monthly revenue, or transaction volume. The supported frequencies are daily, weekly, and monthly; period aggregation can use sum, mean, or last; the forecast horizon is 1–24 periods. At least 20 valid source rows and 20 periods after aggregation are required. Only gaps of up to two consecutive periods between observed values are interpolated; long gaps and missing periods at the beginning or end must be corrected before forecasting. A date column by itself, or a numeric column without a usable date axis, is not enough.

### Missing values, identifiers, and unsuitable features

A dataset does not have to be perfectly complete. The application profiles missingness and applies task-specific preprocessing where supported. However, preprocessing cannot make every poor-quality field useful.

- Missing or blank target values are excluded from supervised training, and the number of excluded rows is reported. A target needs enough valid labels and class/value diversity for the selected task.
- Missing predictor values may be imputed by the applicable preprocessing pipeline. Entirely missing, constant, non-numeric where numeric is required, or otherwise unusable columns may be excluded or cause an analysis to be rejected.
- Identifier-like columns, constant columns, suspected target copies, post-outcome fields, and other leakage candidates may be excluded from predictors. Review the feature-inclusion and exclusion details in the result.
- Sensitive or potentially protected attributes are flagged for review. Target-free feature analysis excludes fields identified as sensitive by its feature-selection rules. Name-based flags are precautionary and are not a legal classification or fairness assessment.
- Duplicate records, inconsistent units, incorrect labels, selection bias, repeated-entity leakage, and time leakage still require human review. Profiling can report data-quality signals; it does not guarantee that the underlying data is correct.

### Why a workflow may be unavailable or fail

| Dataset condition | Expected interpretation |
| --- | --- |
| No target column or no valid target labels | Supervised learning is not applicable until a target is selected and valid labels are supplied; target-free analyses may still be possible |
| Only one target class, too few examples per class, or too few distinct numeric target values | The selected supervised task does not meet its eligibility checks |
| No usable predictors after exclusions | The affected model cannot be trained meaningfully |
| No valid date field and numeric measure | Forecasting is not applicable; other compatible analyses may still run |
| Too few aggregated periods or long/edge gaps | Forecasting needs more or corrected time-series history |
| Constant, identifier-only, mostly unusable, or extremely high-cardinality fields | Some or all fields may be excluded; add informative predictors where appropriate |

Jobs run independently. A failure in one optional workflow does not, by itself, invalidate a successfully completed training, clustering, or anomaly-detection result. Read the failed job's message and the dataset profile to identify the specific data or processing issue. A workflow's eligibility check is not a promise of model quality, and deeper validation can still reject a dataset after a job starts.

### Practical pre-upload checklist

- [ ] Upload a CSV or XLSX file within the documented row, column, and content limits.
- [ ] Include a clear header with non-empty, unique column names.
- [ ] Keep one observation per row and consistent meanings/units within each column.
- [ ] For classification or regression, identify a valid target with sufficient examples or numeric variation.
- [ ] Include at least one informative predictor apart from the target.
- [ ] Remove or review post-outcome fields, duplicate target copies, and leakage risks.
- [ ] For forecasting, include a separate date/time field and numeric measure with enough regular history.
- [ ] Review missingness, duplicates, identifiers, sensitive fields, and the feature exclusions in the report.
- [ ] Use representative data; passing a minimum row threshold does not establish that the sample is adequate.
- [ ] Use synthetic or appropriately de-identified, non-confidential data in the public demo.

If a workflow is shown as available but fails on a dataset that appears to meet these requirements, retain the job identifier and exact error message when reporting the issue. This helps distinguish an unsupported dataset from a validation or worker defect.

Unsupervised analysis does not have a target or predictive-accuracy claim: cluster quality uses a bounded silhouette sample, and anomaly scores are relative to the fitted dataset rather than verified fraud labels. Review segment meaning and anomaly cases before operational action. Forecasts use chronological validation; their empirical residual ranges are exploratory and are not guaranteed prediction intervals. Forecast quality should be compared with the last-value baseline, and long gaps in the historical series must be resolved rather than silently filled.

Model selection and decision thresholds use validation data. The final test partition is reserved for evaluation. Expected-cost thresholds use relative false-positive/false-negative cost inputs supplied by the operator; they are assumptions, not measured monetary values. Historical classification propensity does not establish incremental campaign impact; causal uplift requires treatment/control data and a suitable causal design.

The public Render demo uses isolated anonymous guest workspaces. Guest creation and resource-intensive actions have IP/session/service budgets. Guest last activity is refreshed while a browser session is active; inactive workspace data is removed after 24 hours when the demo worker is running, while minimal audit history remains. The free Render filesystem is still ephemeral and may lose data earlier after a restart or redeployment. Visitors can read the [privacy notice](https://bankpropensity-ai-free-kcwr.onrender.com/privacy) and [terms of use](https://bankpropensity-ai-free-kcwr.onrender.com/terms).

## Technology

- Python 3.10+; Flask and Werkzeug.
- Jinja templates, HTML, CSS, and JavaScript.
- Pandas and NumPy for data handling and the from-scratch logistic regression implementation.
- scikit-learn for classification/regression estimators, Mini-batch K-Means, Isolation Forest, preprocessing, and evaluation metrics.
- SciPy sparse matrices for memory-aware unsupervised feature representations.
- SQLite for local development and tests; PostgreSQL with Row-Level Security for production.
- Local filesystem storage for single-node development; not suitable for horizontally scaled production without an encrypted object-storage adapter.
- Redis/Valkey-backed Flask-Limiter for production rate limits.
- Fast upload-time statistical profiling with deterministic bounded sampling for pairwise and segment insights; no model fitting occurs in this step.
- Database-polled background worker for training, batch scoring, report generation, clustering, forecasting and anomaly-detection jobs.
- joblib model bundles protected by HMAC-SHA256 manifests; this protects artifact integrity only while the signing key and runtime remain trusted.
- ReportLab PDF reports and openpyxl XLSX exports.
- Pytest and Ruff for automated testing and linting.

## Local development on Windows PowerShell

From the project root:

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

Start the application and worker in **two separate PowerShell terminals**:

```powershell
python run.py
```

```powershell
python -m bankpropensity.worker
```

Open `http://127.0.0.1:5000` or `http://localhost:5000`. On the first loopback request, the development server creates a private local SQLite workspace and owner identity automatically. Existing active local workspace membership is reused. The bypass is restricted to `BANKPROPENSITY_ENV=development`, SQLite, an unproxied loopback client, and an exact loopback Host; it is disabled for tests and rejected for PostgreSQL or production. Do not bind the development server to a public interface. `python -m bankpropensity.cli bootstrap-dev` remains available when you explicitly want a password-protected development account.

The local artifact signing key is created once at `instance/.artifact-signing-key`. Keep the entire `instance/` directory private and backed up. Do not delete or regenerate this key while retaining model artifacts: existing signed models will no longer verify.

### Import datasets from the previous filesystem-only version

The database-backed release does not automatically register datasets from a prior filesystem-only version. Open the local application once so the loopback-only SQLite workspace is initialized. Retrieve the active local organization and owner IDs without exposing customer data using this read-only command:

```powershell
python -c "import sqlite3; c=sqlite3.connect('instance/bankpropensity.db'); print('Organizations:', c.execute('SELECT id,name,slug FROM organizations').fetchall()); print('Users:', c.execute('SELECT id,email,display_name FROM users WHERE is_active=1').fetchall())"
```

Run the importer first without `--apply` using the intended local organization and user IDs:

```powershell
python scripts/import_legacy_datasets.py --instance instance --org-id "<organization-uuid>" --user-id "<user-uuid>"
```

After checking the report, add `--apply` to back up legacy metadata, rebuild privacy-preserving profiles, and register the existing CSV files in the selected organization. The script does not delete dataset files. Legacy model bundles remain on disk but are not automatically imported because joblib uses pickle deserialization; retrain from the imported datasets in this release.

## Tests and quality checks

```powershell
python -m pytest -q
python -m ruff check src tests scripts
python -m compileall -q src tests scripts run.py wsgi.py
python -m bankpropensity.cli migrate --dry-run
```

The dependency audit runs in CI with `pip-audit`. A passing local test suite does not establish PostgreSQL RLS correctness, Redis failover, browser compatibility, or production capacity.

## Production boundary

Production startup fails closed unless configured with a secret-manager-provided Flask secret, a separate artifact-signing key, HTTPS-secure cookies, PostgreSQL, Redis/Valkey, and the `psycopg-pool` production extra. Use a TLS-terminating trusted reverse proxy and set the exact `BANKPROPENSITY_TRUSTED_PROXIES` hop count. Only trust forwarded client IP and scheme headers; forwarded host is not trusted by the application.

Run database migrations with a separate PostgreSQL superuser/migration DSN (`BANKPROPENSITY_ADMIN_DATABASE_URL`) because migration 0003 provisions the isolated `NOLOGIN BYPASSRLS` function-owner role. Use that DSN only for migration/provisioning commands; never expose it to web or worker. At startup, the application verifies the web login is a non-owner, `NOSUPERUSER`, `NOBYPASSRLS` member of `bankpropensity_runtime`, cannot execute global queue functions, and cannot create objects in `public`. The worker uses a separate `BANKPROPENSITY_WORKER_DATABASE_URL` login inheriting `bankpropensity_worker_runtime`; it can claim/recover jobs but cannot perform administrative idempotency purges. Both application logins are checked at startup and must remain `NOBYPASSRLS` and non-owners of tenant tables.

The included Docker Compose file is a reference single-node stack. Configure TLS termination, PostgreSQL roles, persistent encrypted storage, backups, restore testing, monitoring, and operational alerts before using sensitive customer data. The current filesystem artifact store does not support multi-replica deployment safely.

## Known limitations

- PostgreSQL RLS, role separation, migration execution, connection pooling and queue-function grants must be tested against a real PostgreSQL instance using the required superuser migration role, restricted web role and restricted worker role. The runtime performs fail-closed checks on these role attributes at startup.
- Redis rate-limit outage behaviour must be validated against a real Redis/Valkey service.
- Sustained load, soak, failover, and 100,000-concurrent-user capacity tests still require a dedicated staging environment; the browser E2E workflow is not a capacity benchmark.
- Local filesystem artifact storage is single-node only. Use encrypted tenant-aware object storage before horizontal scaling.
- joblib/pickle deserialization remains a trust boundary. HMAC verification does not protect against compromise of the signing key or runtime.
- SSO, MFA, self-service password reset, automated drift monitoring, formal fairness certification, and a full campaign ROI/uplift workflow are not implemented. Chronological/group validation and descriptive subgroup diagnostics are available but do not replace operational model governance.
- Propensity predictions estimate historical association, not causal uplift or treatment effect. They must not be the sole basis for consequential financial decisions.

Use synthetic or appropriately de-identified data during development. Before operational use, establish lawful data processing, data minimization, retention/deletion, encryption, backup and restore, model governance, fairness assessment, and meaningful human oversight.
