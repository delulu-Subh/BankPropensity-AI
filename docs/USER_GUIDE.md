# User Guide

## 1. Prepare a dataset

Use one row per customer or campaign observation. Columns should represent information available at the moment a campaign decision would be made. If training, include a binary outcome such as `subscribed` with two values (`yes` and `no`). Keep customer identifiers out of the predictor set unless they have a documented purpose; high-cardinality identifiers can encourage memorisation and leakage.

Accepted uploads are CSV and XLSX. The current application limits uploads to 20 MB, 50,000 rows, and 200 columns.

## 2. Upload and inspect

Choose **Upload data**, select a file, and inspect the resulting profile. Review missingness, duplicates, unique counts, data types, and warnings. Warnings are prompts for human review, not automatic proof that a column is invalid.

## 3. Train

Select the binary target and choose which of its two labels represents the positive outcome. For a `subscribed` column with `yes` and `no`, choose `yes` if the business question is the likelihood of subscription. The app requires at least ten observations per class.

Three estimators are trained:

- Logistic regression implemented from scratch with NumPy.
- Scikit-learn logistic regression as an implementation reference.
- Random forest as a nonlinear tree-based comparison.

The application separates training, validation, and test data using stratified random splits. Imputation, scaling, and one-hot encoding are learned only from the training data. Model thresholds are selected from validation predictions; the champion is selected by validation ROC-AUC. Final displayed comparisons use the held-out test partition.

## 4. Interpret evaluation

Precision answers: among predicted positives, what fraction were positive? Recall answers: among actual positives, what fraction were identified? F1 balances precision and recall. ROC-AUC describes ranking across thresholds, while average precision summarises the precision-recall curve and is useful when classes are imbalanced. Brier score and log-loss evaluate probability error; lower is better.

Do not compare accuracy alone. Review the false-positive and false-negative counts against the campaign's actual costs and capacity.

## 5. Score customers

Single scoring accepts a JSON object with the model's input columns. The form starts with a typical training row; replace its values with the desired record. If a field is omitted, the fitted imputer supplies a training-only statistic.

Batch scoring accepts a CSV/XLSX file containing all required input columns. Extra columns are retained in the result but not used by the model. The downloaded CSV includes the original uploaded fields plus probability, percent, predicted class, decision threshold, and model name.

## 6. Read explanations

For logistic regression, displayed effects are additive contributions to the fitted log-odds. Positive values raise the model score relative to the model's intercept/baseline; negative values lower it. For random forest, explanations are one-field-at-a-time sensitivity checks against a training reference record. Neither is a causal explanation. Correlated fields can make attributions unstable.

## 7. Export

Use the model page to download:

- PDF validation report: data split, metrics, confusion matrix, feature importance, and limitations.
- XLSX workbook: test metrics, grouped feature importance, and split statistics.
- Batch CSV: customer propensity scores and predicted classes.


## Selecting the correct prediction target

For the bundled bank campaign sample, use `subscribed` as the target and `yes` as the positive class. The dataset profile page preselects `subscribed` when the column exists. Do not select `housing_loan` or `personal_loan` for the subscription-propensity task: those fields describe customer attributes and answer a different question. The application asks for an explicit confirmation before training a different binary outcome.

Other recognised outcome-like fields are excluded from the predictor columns when they are not the selected target. The model evaluation page identifies any such exclusions. Before operational scoring, verify that each remaining predictor is available at the moment the score would be generated.
