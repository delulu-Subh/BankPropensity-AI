# Model Methodology

## Prediction objective

The initial target is binary bank-product subscription propensity. For input vector `x`, the classifier estimates `P(Y=1 | x)`, where the user explicitly chooses which target label maps to `Y=1`.

## Logistic regression from scratch

The linear score is `z = Xw + b`; the positive-class probability is `p = sigmoid(z)`. The optimised objective is mean binary cross-entropy plus an L2 penalty on the weights (not the intercept):

`J(w,b) = mean(log(1 + exp(z)) - y*z) + (lambda/2) * ||w||^2`

The gradients are:

`dJ/dw = X.T @ (p-y)/n + lambda*w`

`dJ/db = mean(p-y)`

The estimator applies full-batch gradient descent. Stable sigmoid branches avoid overflow, and `numpy.logaddexp` evaluates the data-loss term stably. A finite-difference unit test checks the analytical gradient.

## Preprocessing

Numeric columns use median imputation and standard scaling. Categorical columns use most-frequent imputation and one-hot encoding with unknown categories handled safely. All transformations are fitted on training rows only and reused unchanged for validation, test, and new-customer scoring.

The application limits one-hot output to 600 dense features to keep the NumPy estimator's memory use predictable. High-cardinality columns should be reviewed, not blindly discarded.

## Split design and selection

A stratified holdout is first reserved for testing. The remaining rows are split into training and validation partitions. Each estimator is trained on training rows, its classification threshold is selected by validation F1, and the champion is chosen by validation ROC-AUC with average precision as a tie-break. Test rows are used only to estimate final held-out performance.

This random split assumes rows are independently and identically distributed. The application does not yet implement out-of-time or group-aware splitting. Campaign data often has temporal effects and repeated-customer rows; do not treat a random row split as sufficient evidence of generalisation. Use a campaign-specific time and customer-group validation design before deployment.

## Models compared

1. NumPy `LogisticRegressionScratch`: interpretable linear decision surface.
2. Scikit-learn `LogisticRegression`: reference implementation.
3. `RandomForestClassifier`: nonlinear tree ensemble.

The initial prototype uses fixed hyperparameters. No automated hyperparameter search is performed. Identifier-like fields and known post-interaction fields (for example call duration and result-after-call) are excluded automatically because they are not available at pre-contact scoring time. This exclusion list is not a general leakage detector; review all fields against the actual prediction timestamp.

## Metrics

Accuracy, balanced accuracy, precision, recall, F1, ROC-AUC, average precision, log-loss, Brier score, and the confusion matrix are reported. Thresholded metrics depend on the validation-selected cutoff. Ranking metrics assess ordering; probability metrics assess probability error. Review all metrics together and compare to a simple business baseline.

## Explainability

Linear explanations compute `transformed_feature_value * model_coefficient` and group encoded categorical columns back to their source field. This is an additive contribution on the model's log-odds scale. Random-forest local explanations compare the original row's probability with a one-field-at-a-time replacement by the training median/mode. Global tree importance uses impurity-based feature importance. These values are descriptive associations, not causes. They can be distorted by correlated inputs, proxy variables, rare categories, and model misspecification. The current product does not implement automated subgroup fairness reporting, drift monitoring, campaign uplift estimation, ROI/cost optimisation, or customer-specific calibration.
