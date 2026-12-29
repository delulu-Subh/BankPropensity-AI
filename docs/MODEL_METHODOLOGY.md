# Model Methodology — BankPropensity AI 2.3.33

## Scope and prediction contract

The application analyses structured CSV and XLSX tables across domains. It supports three supervised problem types—binary classification, multiclass classification, and regression—and two target-free row-analysis workflows—clustering and anomaly detection—plus univariate time-series forecasting.

The software does not infer causal effects. A model estimates patterns present in the supplied data under its selected validation design. Historical propensity is not incremental uplift, an anomaly score is not a verified incident, a cluster is not a ground-truth segment, and a forecast interval is not a guarantee.

All preprocessing is fitted on training partitions only for supervised tasks. Validation data is used for model/decision selection, while the final test partition is reserved for held-out evaluation. Data rows with missing, blank, or invalid target values are omitted from supervised fitting and their counts are recorded.

## Type inference and feature handling

Value-based detection distinguishes numeric values (including supported numeric text), Boolean labels, dates, identifiers, categorical fields, and longer free-text-like fields. Source values are not rewritten in the uploaded file. The trainer applies task-appropriate preprocessing to selected fields.

- Numeric predictors use training-only median imputation and standard scaling.
- Categorical predictors use training-only most-frequent imputation and one-hot encoding with bounded category handling.
- Boolean values are normalized for profiling and model preprocessing.
- Date predictors use the application's date parser and are transformed to numeric temporal values.
- Constants and identifier-like fields are excluded by default.
- Sensitive fields are flagged for human review and are excluded from target-free feature matrices by default; supervised inclusion is surfaced to the user.
- Plausible secondary outcome fields are excluded from default supervised predictors because they may not exist when new records are scored. Users can explicitly include a field after verifying prediction-time availability.
- Exact target copies/proxies and known post-event fields are separately identified and excluded by default. These safeguards are not a proof that every possible leakage relationship has been found.

Feature selection is user-overridable where the workflow permits. The complete source-column inventory remains visible, and the model bundle records important exclusions and explicit inclusions.

## Binary classification

The binary trainer compares:

1. **LogisticRegressionScratch** — a NumPy full-batch logistic regression implementation.
2. **Logistic Regression (reference)** — unweighted scikit-learn logistic regression.
3. **Logistic Regression (balanced)** — scikit-learn logistic regression with class weights inversely related to class frequencies.
4. **Random Forest** — a tree-ensemble comparison with balanced subsample weights.
5. **Logistic Regression (random oversampled)** — included when the training-fit minority share is below 40%; minority records are sampled with replacement to balance the fit partition.

For input matrix (X), weights (w), and intercept (b), the linear score and probability are:

[
z = Xw + b, qquad p = sigma(z) = rac{1}{1+e^{-z}}.
]

The data objective is mean binary cross-entropy with L2 regularization on weights:

[
J(w,b)=rac{1}{n}sum_{i=1}^{n}
left(log(1+e^{z_i})-y_i z_iight)
+rac{lambda}{2}lVert wVert_2^2.
]

The gradients are:

[
rac{partial J}{partial w} =
rac{X^	op(p-y)}{n}+lambda w,
qquad
rac{partial J}{partial b} =
rac{1}{n}sum_{i=1}^{n}(p_i-y_i).
]

The implementation uses numerically stable sigmoid/loss calculations. Its analytical gradient is checked by finite differences in the test suite.

The default champion criterion is validation ROC-AUC, with average precision as a tie-break. The balanced logistic candidate and the random-oversampled logistic candidate are compared with unweighted candidates on the same validation split; neither is automatically preferred. Random oversampling is applied only to the bounded training-fit partition after the split. Validation and test class proportions are never resampled. Both class weighting and oversampling alter the training objective/distribution and may worsen probability calibration, so threshold and probability diagnostics remain separately reported. Class weighting changes the fitted objective and may improve minority-class recall while worsening probability calibration, so threshold and probability diagnostics remain separately reported. The binary decision threshold is selected on validation predictions using either F1 or an operator-specified expected-error-cost objective. False-positive and false-negative costs are relative assumptions, not observed monetary loss. Final metrics are calculated on the held-out test data.

## Multiclass classification

The multiclass trainer compares:

1. Multinomial logistic regression.
2. RandomForestClassifier.
3. HistGradientBoostingClassifier.

It reports accuracy, balanced accuracy, macro-averaged precision/recall/F1, multiclass ROC-AUC when defined, log loss, per-class results, and a confusion matrix. Multiclass predictions include the predicted class and per-class probabilities. A binary positive-class threshold is not applied to multiclass classification.

Class counts and per-class validation feasibility are checked before fitting. Small or unsupported class structures are rejected rather than silently collapsed.

## Regression

The regression trainer compares:

1. Ridge regression.
2. RandomForestRegressor.
3. HistGradientBoostingRegressor.

It reports MAE, RMSE, median absolute error, R-squared, and MAPE on non-zero actual target values. Numeric targets stored as text are parsed under a defined quality threshold; invalid/missing target rows are excluded and counted. R-squared can be negative when predictions perform worse than the test-set mean.

## Validation design and resource limits

Supervised workflows support:

- **Stratified random split:** suitable only when observations can reasonably be treated as independent and identically distributed.
- **Chronological/out-of-time split:** keeps earlier periods for training and later periods for validation/test.
- **Group-disjoint split:** keeps all rows for a customer/entity group in one partition.

Every split has explicit feasibility checks. Chronological splitting needs a valid time field and adequate distinct periods; group splitting needs enough groups. These designs reduce particular leakage risks but do not prove that the full data-generation process is leakage-free.

To bound runtime and memory, training can use a reproducible bounded sample of training rows while retaining full validation and test partitions. Model families cap estimators/iterations for larger datasets, encoded feature counts are limited, and dense-memory estimates are checked against the configured per-job budget. Results disclose when a training fit used a subset. These are safety/performance limits, not a claim that an arbitrary dataset size can be processed.

## Clustering

The segmentation workflow uses **MiniBatchKMeans** on a bounded numeric and categorical feature representation. Numeric values are median-imputed and scaled; categorical values are imputed and one-hot encoded with rare-level/category limits. Identifiers, sensitive fields, constants, known outcome labels, and post-event fields are excluded from unsupervised features by default.

When cluster count is automatic, a bounded range of candidate values is compared using silhouette diagnostics on a deterministic sample. The final result contains row-level cluster assignments and cluster summaries. Silhouette is an internal separation diagnostic; a high score does not prove that clusters are stable, useful, or meaningful to a business.

## Anomaly detection

The anomaly workflow uses **IsolationForest** with a bounded maximum sample count and a user-configurable contamination parameter. It returns an anomaly score/label relative to the dataset on which it was fitted.

The contamination parameter is a modelling setting, not an estimate of actual fraud, abuse, defects, or risk prevalence. Review flagged rows with domain knowledge and an independent process before taking action.

## Time-series forecasting

Forecasting first aggregates one numeric measure over a selected date axis at daily, weekly, or monthly frequency using sum, mean, or last-value aggregation. The supported horizon is 1–24 periods. At least 20 valid aggregated observations are required. Up to two short interior gaps can be interpolated; long and edge gaps are rejected.

Candidate forecasting methods are:

1. **Last value baseline** — projects the latest observed value.
2. **Ridge autoregression** — uses lagged values with scaled Ridge regression.
3. **Seasonal naive** — repeats the last observed seasonal pattern when enough history exists for every backtest origin.

The candidates are compared using three expanding-window chronological backtests. The selected candidate is refit on the available history for the requested horizon. Forecast lower/upper ranges are derived from empirical residuals; they are not calibrated statistical prediction intervals and should not be interpreted as guaranteed coverage.

The application reports model error and the last-value baseline error. Compare the selected method with that baseline before using the forecast. A method that does not beat the baseline has not demonstrated useful incremental forecasting value on the available backtests.

## Model cards, fingerprints, and lineage

Every supervised training bundle now records a SHA-256 fingerprint of the ordered input rows and schema, a run fingerprint covering the recorded configuration and library versions, and lineage to the source dataset and training job. A downloadable JSON model card states intended use, excluded/included predictors, validation design, held-out metrics, training coverage and known limitations. The card is generated from recorded evidence; it is not an independent model-risk approval or fairness certification.

## Drift references and monitoring

Supervised model bundles retain aggregate feature-distribution references computed from the training partition only. A comparison dataset is checked for missing/unexpected columns, numeric population stability index (PSI), categorical unseen levels and missingness-rate changes. Categorical reference levels are stored as hashes rather than raw level strings. The commonly used PSI bands of 0.10 and 0.25 are heuristic review signals, not statistical tests or proof of harmful drift.

Fresh performance metrics are calculated only when the comparison file includes the original target and enough valid labels. Unlabelled data can support feature-drift screening, but it cannot establish accuracy, recall or error-rate drift. The current workflow is an on-demand diagnostic, not a scheduled alerting or model-retirement system.

## Metrics, explanations, and interpretation

Binary classification reports ranking, thresholded, and probability-error diagnostics, including ROC-AUC, PR-AUC, precision, recall, F1, confusion matrix, Brier score, log loss, and descriptive reliability/calibration summaries. Multiclass and regression metrics are task-specific and described above.

Grouped linear contributions describe model effects on the transformed/log-odds scale. Tree feature importance describes model reliance; one-feature-at-a-time sensitivity explanations compare predictions to reference values. Correlated predictors, proxies, rare categories, and misspecification can make importance unstable. None of these explanations establishes cause.

Optional subgroup summaries use minimum-support rules and are descriptive. They are not legal fairness certification, a causal analysis, or a guarantee against proxy discrimination. An omitted sensitive field can still be represented by correlated predictors.

## Explicit limitations and safe use

- No causal uplift/treatment-effect estimator is implemented.
- No formal fairness certification or automated legal compliance assessment is implemented.
- No automated feature-semantic NLP/embedding pipeline is implemented for long free text.
- No frequent-itemset or association-rule mining is implemented; categorical association strength uses Cramer's V.
- No automated model drift monitoring, model registry lifecycle, or external inference API is implemented in this release.
- File inputs are CSV/XLSX only, within the documented upload/row/column/resource bounds.
- Fixed estimator families and bounded settings are not an exhaustive AutoML search or a guarantee of a good model for every dataset.

Use predictions only with appropriate human review, lawful data processing, validation appropriate to the deployment population, and domain-specific governance. Do not use this application as the sole basis for lending, creditworthiness, employment, healthcare, or other high-impact decisions.
