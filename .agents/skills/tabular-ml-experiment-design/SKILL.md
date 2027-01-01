---
name: tabular-ml-experiment-design
description: Use when designing, reviewing or modifying BankPropensity AI classification, regression, clustering, anomaly detection, propensity or supported forecasting workflows; especially when comparing models or making claims from metrics.
---

# Tabular ML experiment design

1. State the prediction/analysis task, target semantics, unit of observation, intended decision and permitted point-in-time feature set.
2. Inspect the dataset profile, target quality, identifiers, sensitive fields, missingness, duplicates, post-outcome fields and leakage candidates. Never infer an ambiguous target silently.
3. Choose a split aligned to the data-generating process: chronological/out-of-time when time matters, customer/group-disjoint when entities repeat, otherwise a defensible stratified split. Keep preprocessing fit on training data only.
4. Separate model selection and threshold selection from untouched final evaluation. Use repeated/nested validation where required by the risk level.
5. Select metrics appropriate to the task and prevalence. For classification, examine PR-AUC, ROC-AUC, calibration, precision/recall, threshold utility, class prevalence and uncertainty. For regression, inspect scale-aware errors and residual behavior. For clustering/anomaly detection, explain that scores are not labels.
6. Compare a simple baseline before complex models. Use ablations and leakage probes; do not declare a champion solely from one metric or a single split.
7. For forecasting, preserve chronological ordering, use expanding/rolling-origin evaluation, compare naive/seasonal baselines and prevent future information from entering features.
8. Record dataset fingerprint, feature list, exclusions, split boundaries, seeds, package versions, estimator settings and evaluation evidence.
9. Explain limitations, subgroup coverage and whether results support the intended use. Do not claim causality, fairness certification or business uplift from predictive metrics alone.
10. For agent-assisted research, have the agent draft a typed experiment plan; the existing validated pipeline performs all calculations. Require user confirmation before submitting expensive or state-changing jobs.

Return a reproducible experiment matrix and explicit unresolved decisions, not a model recommendation without evidence.
