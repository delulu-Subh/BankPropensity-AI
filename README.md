# BankPropensity AI

**Domain-agnostic structured data intelligence, automated analysis, and predictive modelling workspace**

BankPropensity AI is a Flask application for analysing structured CSV and XLSX datasets across business domains. It profiles data quality and feature roles, detects supported prediction tasks, queues applicable supervised and target-free analyses, compares models, explains computed results, scores new records, and exports reports. Banking propensity is the original use case, not a hard-coded schema requirement. The current application includes login, organization-scoped access control, a database-backed job queue, and signed model-artifact manifests.

The initial modelling task is **bank-product subscription propensity** (for example, term-deposit subscription). It is not a credit-default, creditworthiness, loan-approval, fraud, solvency, or causal-uplift model.

## Live demo

Try the deployed application: **[Open BankPropensity AI](https://bankpropensity-ai-free-kcwr.onrender.com/)**. The demo runs on Render's free tier, so the first request may take a little time while the service wakes up. Use synthetic or non-confidential data only; see the limitations below before uploading anything.

## Storage security and public demo limitations

Dataset file contents and metadata, trained model artifacts and metadata, exports, and staged batch inputs are encrypted using authenticated AES-256-GCM file encryption. The separate `BANKPROPENSITY_STORAGE_ENCRYPTION_KEY` is shared by web and worker processes and must be backed up securely and kept stable. The SQLite database itself is not application-encrypted and the free Render filesystem is ephemeral; file encryption does not provide database encryption, backups, durable storage, or a restore guarantee. Do not upload real bank customer records, credentials, regulated data, or confidential datasets to the free demo.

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
