# BankPropensity AI - Implementation Roadmap

## Completed in the current source package

- [x] NumPy logistic regression from scratch with stable sigmoid, binary cross-entropy, L2 regularisation, prediction probabilities, and gradient tests.
- [x] CSV/XLSX intake with size, row, column, and schema checks.
- [x] Dataset profiling: shape, types, missingness, duplicates, cardinality, numeric summaries, categorical frequencies, identifier/sensitive-field/leakage heuristics.
- [x] Leakage-safe numeric and categorical preprocessing fitted on training data only.
- [x] Stratified train/validation/test workflow.
- [x] Three-model comparison: scratch logistic regression, reference logistic regression, and random forest.
- [x] Validation-based threshold selection and validation-based champion selection.
- [x] Held-out test metrics: accuracy, balanced accuracy, precision, recall, F1, ROC-AUC, average precision, log-loss, Brier score, and confusion matrix.
- [x] Single-customer and batch propensity scoring.
- [x] Global feature importance and local explanations for linear and tree models.
- [x] CSV, XLSX, and PDF exports.
- [x] Flask interface, CSRF form protection, local-only default binding, browser security headers, filesystem persistence, and CI workflow.
- [x] Automated mathematical, data, model, persistence, export, and report tests.

## Remaining before a public or operational deployment

- [ ] Execute Flask route tests in an environment with the declared Flask dependencies installed.
- [ ] Review the interface in real desktop/mobile browsers and run accessibility checks.
- [ ] Add authentication, per-user authorisation, and tenant-isolated storage if hosted for more than one trusted operator.
- [ ] Add encrypted storage, secrets management, general rate limiting, audit logging, backups/restore drills, retention/deletion controls, and monitoring.
- [ ] Add time-based/out-of-time and group-aware validation for temporally structured or repeated-customer data.
- [ ] Add calibration curves, subgroup metrics/fairness diagnostics, drift monitoring, and model version/data fingerprint registry.
- [ ] Conduct security, privacy, legal, and model-risk review using approved data before any operational use.
- [ ] Publish the repository and deploy only after the above controls are completed.

## Explicit product boundary

The initial use case is bank-product subscription propensity. Credit default, creditworthiness, lending decisions, fraud detection, and autonomous financial decisions are not implemented.
