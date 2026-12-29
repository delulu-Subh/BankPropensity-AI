# BankPropensity AI

**Domain-agnostic structured data intelligence, automated analysis, and predictive modelling workspace**

BankPropensity AI is a Flask application for analysing structured CSV and XLSX datasets across business domains. It profiles data quality and feature roles, detects supported prediction tasks, queues applicable supervised and target-free analyses, compares models, explains computed results, scores new records, and exports reports. Banking propensity is the original use case, not a hard-coded schema requirement. The current application includes login, organization-scoped access control, a database-backed job queue, and signed model-artifact manifests.

The initial modelling task is **bank-product subscription propensity** (for example, term-deposit subscription). It is not a credit-default, creditworthiness, loan-approval, fraud, solvency, or causal-uplift model.

## Live demo

Try the deployed application: **[Open BankPropensity AI](https://bankpropensity-ai-free-kcwr.onrender.com/)**. The demo runs on Render's free tier, so the first request may take a little time while the service wakes up. Use synthetic or non-confidential data only; see the limitations below before uploading anything.

## Storage security and public demo limitations

Dataset file contents and metadata, trained model artifacts and metadata, exports, and staged batch inputs are encrypted using authenticated AES-256-GCM file encryption. The separate `BANKPROPENSITY_STORAGE_ENCRYPTION_KEY` is shared by web and worker processes and must be backed up securely and kept stable. The SQLite database itself is not application-encrypted and the free Render filesystem is ephemeral; file encryption does not provide database encryption, backups, durable storage, or a restore guarantee. Do not upload real bank customer records, credentials, regulated data, or confidential datasets to the free demo.

## Dataset requirements and analysis compatibility

BankPropensity AI works with **structured, tabular data across industries**. Banking is the original use case, not a required schema. Datasets about students, employees, customers, sales, inventory, telecom usage, insurance operations, service activity, and other business processes can be analysed when their columns and observations meet the requirements of a supported task.

A dataset does **not** need to contain every kind of column, a predefined set of names, or a target label for every analysis. Requirements are task-specific: a dataset may be suitable for profiling, segmentation, and anomaly detection while being unsuitable for supervised prediction or time-series forecasting.

### Upload format and structure

| Requirement | Current reader boundary |
|---|---|
| Accepted formats | CSV (.csv) and Excel (.xlsx) |
| Maximum data rows | 50,000 |
| Maximum columns | 200 |
| Header | Required |
| Column names | Must be non-empty and unique after trimming whitespace |
| Data records | At least one non-empty record |
| CSV structure | Every non-empty record must have the same number of fields as the header |
| Text/cell safeguards | 4,096 characters per cell and 64 MiB of total text content |
| Excel safeguards | One worksheet is read per import; expanded workbook limit and ZIP safeguards are enforced |

CSV files must be valid UTF-8. For XLSX files, the active worksheet is used by default unless a worksheet is selected. Parquet, JSON/NDJSON, TSV, and direct database imports are not supported by the current upload reader.

Use one row per observation (for example, one customer, student, employee, transaction, product-period, or service event) and one column per attribute. Keep column headers descriptive and stable. Numeric, categorical, Boolean, and date/time values can be useful, depending on the analysis.

Example:

| customer_id | age | region | monthly_charges | contract_type | churn |
|---|---:|---|---:|---|---:|
| C001 | 25 | Kolkata | 499 | Monthly | 0 |
| C002 | 34 | Delhi | 899 | Annual | 1 |
| C003 | 29 | Mumbai | 699 | Monthly | 0 |
| C004 | 42 | Kolkata | 1,099 | Annual | 1 |

Here, **churn** is the supervised target, while the other columns describe each customer. An identifier such as **customer_id** is useful for record tracking but should not normally be a model predictor.

### Requirements by analysis type

#### 1. Supervised machine learning — target required

Supervised learning uses a target column containing the outcome the model should learn. At least one additional usable predictor column is required.

| Task | Target requirements enforced by the trainer |
|---|---|
| Binary classification | Exactly 2 non-empty classes; at least 20 labelled rows in total and at least 10 rows in each class |
| Multiclass classification | 3–12 classes; at least 30 non-empty labelled rows in total and at least 10 rows in each class |
| Regression | At least 30 finite numeric target values and at least 10 distinct target values after invalid/missing target values are removed |

For binary classification, select the positive class when it cannot be inferred unambiguously. Missing or blank target rows are excluded from supervised fitting and their counts are reported. These are minimum technical eligibility checks, not recommendations for statistically adequate sample size. A dataset that only just meets a minimum can produce unstable estimates, especially when classes are imbalanced or records are dependent.

Examples of possible targets:

| Domain | Classification target | Regression target |
|---|---|---|
| Banking | Deposit subscription, delinquency indicator | Transaction amount |
| Telecom | Customer churn | Monthly usage or revenue |
| Education | Pass/fail, performance category | Final marks |
| HR | Employee attrition | Tenure or performance measure |
| Retail | Purchase conversion | Sales revenue |
| Insurance | Claim outcome | Claim amount |
| Real estate | Property category | Property price |

These are examples, not preconfigured industry schemas. Choose a target whose meaning is clear and whose value would genuinely be known at the time the prediction is made.

#### 2. Segmentation / clustering — no target required

Mini-batch K-Means clustering requires at least **10 records** and enough usable feature variation to form at least two distinct groups. Use descriptive columns such as spending, usage, attendance, tenure, service preferences, or operational measures.

A target label is not needed. Identifier-like, sensitive/protected, selected outcome, constant, and otherwise unusable columns are excluded from the target-free feature matrix. A dataset can pass the row-count check and still be unsuitable if no useful features or distinct structure remain.

#### 3. Anomaly detection — no target required

Isolation Forest anomaly detection requires at least **20 records** and at least one usable feature after feature screening. The expected anomaly share is configurable from 1% to 20%; the default is **5%**.

The flagged share is a modelling setting, not a measured fraud rate or proof that a record is erroneous. Anomaly scores are relative to the supplied dataset. Review flagged records in context before acting on them.

#### 4. Time-series forecasting — date/time and numeric measure required

Forecasting requires two distinct columns:

- A date/time column whose values can be interpreted consistently.
- A numeric measure to aggregate over time (for example, sales, revenue, attendance count, demand, usage, or transaction volume).

The worker requires at least **20 source rows with valid date and numeric values** and at least **20 periods after aggregation**. Supported frequencies are daily, weekly, and monthly. Supported period aggregations are **sum**, **mean**, and **last**. The forecast horizon is 1–24 periods.

Only short interior gaps of up to two consecutive periods are interpolated. Long gaps and missing periods at the beginning or end of the series are rejected rather than silently fabricated. Forecasting is not applicable to a plain customer snapshot with no usable time axis and measure. A date-looking column by itself is not enough.

### Missing values, column handling, and data-quality warnings

A dataset does not need to be perfectly clean, but missingness and inconsistent values can reduce the amount and quality of usable evidence.

- **Missing predictor values:** supervised numeric predictors use median imputation; categorical predictors use most-frequent imputation and categorical encoding. Target-free preprocessing also imputes numeric and categorical features.
- **Missing or invalid target values:** rows without a usable target are excluded from supervised fitting and counted in the run diagnostics.
- **Numeric-looking text:** values may be coerced to numeric for analysis when appropriate; the uploaded source values are not rewritten.
- **Categorical and Boolean fields:** supported through preprocessing and encoding/normalisation. Previously unseen categories at scoring time are handled through the configured infrequent-category behaviour.
- **Identifiers and constant fields:** identifier-like fields are normally excluded from model predictors to reduce memorisation; constant or entirely missing fields cannot contribute useful variation. Review the model's feature-inclusion/exclusion report.
- **Potential target leakage:** profiling and training checks look for suspicious outcome or post-outcome fields. These checks are heuristic; users must still ensure that every predictor would be available at the intended prediction time.
- **Sensitive attributes:** the application can flag fields based on column names and profile evidence. Such flags are precautionary, not a definitive legal classification or fairness assessment. Review lawful basis, necessity, proxy risk, and subgroup performance before operational use.

Do not put customer IDs, names, phone numbers, email addresses, account numbers, or other direct identifiers into a public demo dataset. Prefer synthetic or appropriately de-identified data.

### What happens when a workflow is not suitable?

The upload can still be valid even when one analysis is unavailable. For example:

| Dataset characteristics | Suitable analyses |
|---|---|
| Customer snapshot with a labelled churn column, no date column | Supervised churn prediction; clustering; anomaly detection; profiling and statistics |
| Customer snapshot with no target column | Clustering; anomaly detection; profiling and statistics |
| Dated sales observations with a numeric sales measure | Forecasting; profiling and statistics; other tasks only if their own requirements are met |
| Student records with a labelled pass/fail or marks column | Supervised classification or regression; clustering; anomaly detection when feature requirements are met |

An analysis that lacks its required target, class support, usable features, or time axis should be reported as **not applicable**, with the missing requirement explained. It should not be treated as proof that the entire dataset is bad. If an ineligible workflow is nevertheless queued and fails, inspect the job's failure detail: that may indicate an eligibility/routing or worker issue that needs investigation, rather than a general upload/data-quality failure.

Likewise, a job failure after a dataset has passed upload validation does not automatically mean the user supplied bad data. Use the job error, selected columns, profiling report, and data-quality diagnostics to distinguish invalid input, an unsuitable analysis, and an application defect.

### Dataset preparation checklist

Before uploading, confirm that:

- The file is CSV or XLSX and within the row, column, cell, and workbook limits.
- It has a clear header with unique, non-empty column names.
- Each row represents one observation and the records have a consistent structure.
- The selected target exists, is meaningful, and has enough labelled examples for the intended supervised task.
- There is at least one useful predictor apart from the target.
- Date and numeric measure columns are available when forecasting is intended.
- Identifiers, post-outcome fields, leakage risks, and sensitive attributes have been reviewed.
- Missing values, class imbalance, duplicate records, and unusual values are understood.
- The data is synthetic or appropriately de-identified when using the public demo.

**Do not force every dataset through every algorithm.** BankPropensity AI should run the analyses supported by the evidence in the uploaded data, explain which workflows are applicable, and state why an analysis cannot run when its requirements are not met. Meeting a minimum threshold only makes a run technically eligible; it does not guarantee reliable predictions, causal conclusions, or suitability for consequential decisions.

## Main workflow

1. In local loopback SQLite development, the application opens a private local workspace automatically without an administrator password or login page. Remote and production deployments require authenticated user accounts; there is no public self-registration.
2. An authenticated user uploads a bounded CSV or XLSX file. The current reader enforces a 50,000-row and 200-column limit, plus cell-size and expanded-workbook safeguards. Parquet, JSON/NDJSON, TSV and direct database imports are not supported yet.
3. The upload request saves the source dataset and computes a bounded, deterministic profile. It inventories every original column, infers value types and likely roles, checks missingness, duplicates, identifiers, sensitive attributes and target leakage, and produces descriptive statistics. Numeric correlations, Cramér's V categorical associations, bounded association rules (support/confidence/lift), and aggregate-only free-text quality diagnostics use bounded samples; category labels are anonymized in rule metadata and raw text tokens/samples are never stored. Expensive model fitting runs outside the upload request.
4. The planner queues each workflow that is supported by the dataset and whose choices are defensible: binary/multiclass classification, regression, clustering, anomaly detection, or forecasting. Suitable jobs run independently in the background and expose status/progress on the dataset page. A dataset can have several compatible jobs at once.
5. The application does not guess when a material choice is ambiguous. It requests a target or positive class when unclear, and requests a date axis or measure/aggregation when forecasting evidence is insufficient. Numeric-looking values are parsed for analysis when appropriate without rewriting the original uploaded values. Missing/blank target rows are omitted from supervised fits and their counts are reported.
6. Supervised jobs compare task-compatible estimators using validation data and report metrics on a held-out test partition. Validation can be stratified-random, chronological/out-of-time, or customer/group-disjoint. Feature inclusion and exclusions are disclosed in the model result. Optional subgroup diagnostics are descriptive only; they are not a fairness certification.
7. Target-free jobs can run Mini-batch K-Means segmentation or Isolation Forest anomaly detection when enough usable, non-sensitive features and records exist. Their XLSX workbooks include method details, a summary, and row-level cluster/anomaly labels.
8. Forecasting aggregates a selected numeric measure by day, week, or month and supports horizons of up to 24 periods. The worker compares a last-value baseline, Ridge autoregression, and a seasonal-naive baseline when enough history exists, using three expanding-window backtests. Forecast workbooks include historical series, fold predictions, model comparison, and empirical forecast ranges.
9. Users can download a consolidated dataset PDF combining profile findings, schema/feature handling, automated workflow recommendations, association rules, text-quality diagnostics, model-run metrics, and job history. Once a supervised model exists, users can also score individual records or batches, review explanations, and download model/report exports. Job and export access is organization-scoped and report downloads are audited.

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
