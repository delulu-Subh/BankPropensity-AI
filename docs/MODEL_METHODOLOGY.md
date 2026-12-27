# Model Methodology

## Prediction objective

The initial target is binary bank-product subscription propensity. For input vector x, the classifier estimates P(Y=1 | x), where the user explicitly chooses which target label maps to Y=1.

## Logistic regression from scratch

The linear score is z = Xw + b; the positive-class probability is p = sigmoid(z). The optimised objective is mean binary cross-entropy plus an L2 penalty on the weights (not the intercept):

J(w,b) = mean(log(1 + exp(z)) - y*z) + (lambda/2) * ||w||^2

The gradients are:

dJ/dw = X.T @ (p-y)/n + lambda*w

dJ/db = mean(p-y)

The estimator applies full-batch gradient descent. Stable sigmoid branches avoid overflow, and numpy.logaddexp evaluates the data-loss term stably. A finite-difference unit test checks the analytical gradient.

## Preprocessing

Numeric columns use median imputation and standard scaling. Categorical columns use most-frequent imputation and one-hot encoding with unknown categories handled safely. Mixed date strings, YYYYMMDD fields, common Unix timestamp units, and Excel serial dates are normalized to UTC epoch days. All transformations are fitted on training rows only and reused unchanged for validation, test, and new-customer scoring.

The application limits one-hot output to 600 dense features to keep the NumPy estimator's memory use predictable. High-cardinality columns should be reviewed, not blindly discarded. Identifier-like fields are excluded automatically.

## Split design and selection

Three validation strategies are available:

1. Stratified random: reserves a random holdout and assumes rows are independent and identically distributed.
2. Chronological: partitions distinct dates into earlier training, later validation, and latest test windows. This reduces future-to-past leakage and is preferred when the intended deployment is on future campaigns.
3. Customer/group-disjoint: assigns each customer/group to exactly one partition to reduce leakage when customers have repeated rows.

Every partition must contain both target classes. Chronological validation requires enough distinct time values; grouped validation requires enough distinct groups. Neither strategy eliminates all possible leakage or proves future performance.

Each estimator is trained on training rows. The champion is selected by validation ROC-AUC, with average precision as a tie-break. Decision thresholds are selected on validation data, either by F1 or by an operator-supplied weighted false-positive/false-negative error cost. Test rows are used only for final held-out evaluation.

## Models compared

1. NumPy LogisticRegressionScratch: linear decision surface.
2. Scikit-learn LogisticRegression: reference implementation.
3. RandomForestClassifier: nonlinear tree ensemble.

The initial prototype uses fixed hyperparameters. No automated hyperparameter search is performed. Known post-contact fields, including call duration and result-after-call fields, are excluded from pre-contact predictors. This is a limited known-field safeguard, not a general-purpose leakage detector; review all features against the timestamp when a prediction would be made.

## Metrics and subgroup diagnostics

Accuracy, balanced accuracy, precision, recall, F1, ROC-AUC, average precision, log-loss, Brier score, expected calibration error, equal-width reliability bins, and the confusion matrix are reported. Thresholded metrics depend on the validation-selected cutoff. Ranking metrics assess ordering; probability metrics assess probability error. Reliability bins and expected calibration error are descriptive diagnostics, not a probability-calibration correction.

Optional subgroup diagnostics report test-set positive rate, selection rate, true-positive rate, false-positive rate, and precision for groups with at least 20 records. The selected subgroup field is excluded from model predictors. These descriptive metrics are not a formal fairness certification; they are sensitive to sample size and do not identify all proxies or legal risks.

## Explainability

Linear explanations compute transformed-feature-value times model coefficient and group encoded categorical columns back to their source field. This is an additive contribution on the model's log-odds scale. Random-forest explanations compare the original row's probability with one-field-at-a-time replacements by training-set reference values, using the same date normalization as scoring. Global tree importance uses impurity-based feature importance. These values are descriptive associations, not causes. They can be distorted by correlated inputs, proxy variables, rare categories, and model misspecification.

## Explicit limitations

Historical propensity is not causal uplift. The product does not currently provide automated uplift estimation, campaign ROI optimization, time-series model families, live drift monitoring, a complete probability-calibration report, or automated fairness certification. Use out-of-time validation, human review, and appropriate governance for any operational decision.
