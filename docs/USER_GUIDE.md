# User Guide — BankPropensity AI 2.3.27

## 1. What the application analyses

BankPropensity AI is a structured tabular-data analysis workspace. It is not restricted to banking fields: CSV and XLSX datasets from education, retail, sales, HR, healthcare operations, universities, and other business domains can be profiled and analysed when they meet the data and task requirements.

Accepted upload formats are **CSV** and **XLSX**. The current reader enforces a 20 MB upload limit, 50,000 rows, and 200 columns, along with cell-size and expanded-workbook safeguards. Parquet, JSON/NDJSON, TSV, PDF, images, and direct database imports are not supported by this release.

Use one record per observation and give columns meaningful names. Preserve the original source file; profiling and parsing do not rewrite the uploaded values. Do not upload confidential, regulated, or identifiable personal data to the public free demo.

## 2. Upload, profile, and review

Choose **Upload data** and select a CSV or XLSX file. After the source file is saved, the application creates a bounded, deterministic profile and displays:

- Row and column counts, missing values, duplicate rows, unique counts, and inferred value types.
- Likely identifiers, dates, Boolean fields, constants, free-text columns, and potentially sensitive fields.
- Numeric distribution summaries, quantiles, zero/negative values, skew, outliers, and numeric relationships.
- Category concentration and rare-category summaries, categorical association strength, and bounded group comparisons.
- Candidate prediction targets and a plan for supervised, clustering, anomaly, and forecasting workflows.

Pairwise and segment analysis uses a deterministic bounded sample for large files; the upload request does not fit ML models. The profile is a set of statistical observations, not a semantic guarantee about what a field means.

Review the feature inventory. Identifier-like, constant, and plausible additional outcome/label fields start excluded from default predictors. Potentially sensitive fields are visibly flagged. A name-based sensitive flag is a warning, not a legal classification or fairness certification.

## 3. Automatic analysis

After profiling, the application independently queues analyses when it can make a defensible plan:

- **Binary classification** when a supported two-class outcome is identified and its positive class is unambiguous.
- **Multiclass classification** when a supported categorical outcome has enough classes and observations.
- **Regression** when a numeric target has sufficient finite observations and variation.
- **Clustering** when enough records and usable non-constant features remain.
- **Anomaly detection** when enough records and usable features remain.
- **Forecasting** when there is a defensible date/time axis, numeric measure, period aggregation, and sufficient history.

The dataset page shows automatic jobs and their current statuses. Open a job to see its actual progress, result, or error. Jobs are independent: one workflow can fail or be unavailable while other suitable analyses still complete.

The planner does not fabricate certainty. It asks for a user decision when it cannot safely choose a target, positive class, date axis, or forecast measure/aggregation. A pending decision means that the application did not start that particular analysis automatically.

## 4. Train a supervised model

Open the dataset page and use the supervised-model section. Select the target that answers the prediction question. For a bank-product subscription example, choose `subscribed` and select `yes` as the positive class. For another domain, use the actual outcome you want to predict, not whichever column happens to look most correlated.

The current supervised task types and model families are:

| Task | Estimators compared | Main evaluation |
|---|---|---|
| Binary classification | NumPy logistic regression, scikit-learn logistic regression, random forest | ROC-AUC, PR-AUC, precision, recall, F1, calibration diagnostics, confusion matrix |
| Multiclass classification | Multinomial logistic regression, random forest, histogram gradient boosting | Accuracy, balanced accuracy, macro precision/recall/F1, multiclass ROC-AUC where defined, log loss, confusion matrix |
| Regression | Ridge regression, random forest regressor, histogram gradient boosting regressor | MAE, RMSE, median absolute error, R-squared, MAPE on non-zero targets |

The trainer uses validation data to compare models and choose the champion; the held-out test partition is reserved for final evaluation. Binary decision thresholds are selected on validation data using F1 or operator-supplied relative false-positive/false-negative costs. Those cost inputs are assumptions, not measured monetary values.

The validation strategy can be:
- **Stratified random** for data where records can reasonably be treated as independent.
- **Chronological/out-of-time** when the intended use is predicting future records.
- **Customer/group-disjoint** when multiple rows belong to the same customer or entity.

Choose the split that reflects how new records will arrive. The application validates required time/group columns and reports the split used. No split strategy can compensate for a feature that contains information from after the prediction point.

Rows with missing, blank, or invalid target labels/values are excluded from supervised fitting. The result reports how many rows were used and dropped.

### Feature selection and leakage

Every original column remains visible in the feature inventory. Eligible fields are included by default; constants, identifiers, and likely separate outcome fields start excluded. You can explicitly include an excluded field after checking its suitability and availability at scoring time. The selected target itself is never a predictor.

The trainer separately reports user exclusions, target proxies, additional outcomes, identifiers, post-event fields, group fields, and time-only fields. A field excluded by default is not deleted from the uploaded dataset. Do not re-enable a field merely because it improves a score: verify that it would exist at the exact moment predictions are made.

## 5. Target-free analysis

### Clustering

Choose **Customer segmentation** to run Mini-batch K-Means. The application prepares a bounded feature matrix, checks whether sufficient structure exists, compares a limited cluster-count range when automatic selection is chosen, and reports the silhouette diagnostic when it can be calculated. The export contains a summary and row-level cluster assignments.

Clusters are mathematical groupings, not ground-truth customer segments. Review cluster profiles and stability before assigning business meaning.

### Anomaly detection

Choose **Anomaly detection** to run Isolation Forest. It ranks rows that differ from the learned baseline. The configured contamination value is an expected share of rows to flag, not a measured incident or fraud rate. Anomaly scores are not fraud labels.

Sensitive fields, identifiers, target labels, post-outcome fields, and constant fields are excluded from unsupervised feature matrices by default. The original source values remain in the exported scored-record sheet where permitted.

## 6. Forecast a measure over time

Forecasting requires repeated observations over a valid date/time axis and a numeric measure. Choose the date field, numeric target, frequency (daily, weekly, or monthly), aggregation (sum, mean, or last), and forecast horizon (1–24 periods).

The worker compares a last-value baseline and Ridge autoregression; a seasonal-naive baseline is added when there is enough history. It uses three expanding-window chronological backtests. At most two missing interior periods may be interpolated; long or edge gaps are rejected. Forecast intervals are empirical residual-based ranges, not guaranteed prediction intervals.

Check the chosen aggregation carefully: sum is appropriate for additive totals, mean for average levels, and last for end-of-period values. When column semantics are ambiguous, the automatic planner asks for review rather than guessing.

The forecast workbook contains the overview, historical series, backtest results, model comparison, and forecast values with residual-based ranges.

## 7. Score new records

After a supervised model has completed, open its model page.

- **Single-record scoring** accepts the fields required by that fitted model and returns a task-specific result: a positive-class probability for binary classification, a predicted class and per-class probabilities for multiclass classification, or a numeric prediction for regression.
- **Batch scoring** accepts CSV/XLSX data aligned to the model's fitted feature schema. Required fields are validated, compatible input columns are transformed with the saved preprocessor, and missing-feature handling is disclosed. Extra columns are not silently used as model features.
- The model page links to the appropriate scoring form and available reports/exports.

A missing value imputed by the fitted preprocessing pipeline is not the same as a field that was absent at model training. Review scoring-schema warnings before using the output.

## 8. Interpret results and explanations

Read the target type, selected model, validation method, held-out test metrics, class balance or target distribution, feature importance, and all exclusion warnings together. For linear models, grouped feature contributions are on the model's transformed scale. Tree-model feature importance and one-feature-at-a-time sensitivity checks describe model reliance; neither is causal.

For subgroup diagnostics, minimum-support rules suppress small groups. These descriptive comparisons are not a legal fairness assessment, causal analysis, or fairness certification. Potential proxies may remain even when a sensitive field is excluded.

Historical classification propensity estimates association under the observed data and model. It does not estimate incremental campaign uplift or treatment effect. Do not use the output as the sole basis for creditworthiness, lending, employment, healthcare, or other consequential decisions.

## 9. Exports and data access

Use the relevant job or model page to download the generated report/workbook or scored records. Access is scoped to the user's organization. Each analysis produces its own result/export; this release does not combine every workflow from an upload into one consolidated report.

## 10. Data handling and deployment warning

The public Render demo is a disposable portfolio demo. It uses SQLite and an ephemeral filesystem; datasets, models, exports, and database metadata can disappear after a restart or redeploy. Guest workspaces are also subject to inactivity cleanup. Use synthetic or non-confidential data only.

A production deployment requires PostgreSQL with the restricted web and worker roles, TLS-verified PostgreSQL and Redis/Valkey connections, stable external secrets, durable encrypted artifact storage, backups, restore drills, monitoring, and a tested retention/deletion process. The current filesystem artifact backend is single-node and is not safe for horizontal scaling.

For technical setup, read [DEPLOYMENT.md](../DEPLOYMENT.md), [Security and Responsible Use](SECURITY_AND_RESPONSIBLE_USE.md), and [the Product Capability Roadmap](PROJECT_ROADMAP.md).
