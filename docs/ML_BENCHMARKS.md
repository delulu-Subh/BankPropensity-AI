# Reproducible ML benchmark suite

Run locally from the repository root:

```powershell
python -m pip install -e ".[dev,parquet]"
python scripts/run_ml_benchmarks.py --seeds 11,29,47 --output artifacts/ml_benchmark.json
```

The runner compares task-specific estimator families on the scikit-learn breast-cancer binary dataset, wine multiclass dataset, diabetes regression dataset, and a deterministic synthetic 97:3 imbalanced classification dataset. CI runs five fixed seeds (11, 29, 47, 71, 89). The report records each trial's held-out metrics, validation-selected champion, split sizes, training sample, run fingerprint, dataset fingerprint, dependency versions and training wall-clock time. Aggregate metrics include mean, median, minimum, maximum and sample standard deviation; the JSON report is retained as a workflow artifact.

The benchmark is designed for reproducible regression comparisons, not claims of external validity. The bundled datasets are small; the synthetic minority distribution is deliberately artificial; and runner timings vary with hardware and shared load. Production throughput, memory capacity and Render Free service latency are separate measurements and must not be inferred from this report.

For a defensible comparison, retain the JSON artifacts, compare estimator metrics within each dataset/task, inspect the mean and sample standard deviation across seeds, and investigate any champion changes. The final test partitions are not used for estimator selection inside a trial.


## Recorded CI result — application 2.3.35

The 2.3.35 CI artifact was produced on Python 3.12.16, scikit-learn 1.10.0, NumPy 2.6.0 and pandas 3.1.2 over five fixed seeds. The table reports mean held-out metrics over those repeated stratified holdout trials for the deterministic 97:3 synthetic dataset.

| Estimator | ROC-AUC | PR-AUC | Recall | Precision | F1 | Balanced accuracy |
|---|---:|---:|---:|---:|---:|---:|
| Logistic Regression (from scratch) | 0.8447 | 0.4552 | 0.4300 | 0.6410 | 0.5105 | 0.7109 |
| Logistic Regression (reference) | 0.8391 | 0.4321 | 0.3600 | 0.6859 | 0.4581 | 0.6769 |
| Logistic Regression (balanced) | 0.8349 | 0.3531 | 0.2900 | 0.4946 | 0.3540 | 0.6402 |
| Logistic Regression (random oversampled) | 0.8336 | 0.3545 | 0.2900 | 0.5107 | 0.3561 | 0.6407 |
| Random Forest | 0.8643 | 0.4784 | 0.4700 | 0.4644 | 0.4270 | 0.7228 |

Validation-selected champions varied across the five seeds: Random Forest won three runs, random-oversampled Logistic Regression one run, and class-weighted Logistic Regression one run. The scratch logistic model had the highest mean F1, while Random Forest had the highest mean ROC-AUC, PR-AUC and recall. This is evidence against hard-coding one universal imbalance strategy. The results are synthetic, dataset-specific and averaged across only five repeated holdout splits; they are not population estimates or production performance guarantees.



## Repeated nested cross-validation

The CI benchmark also runs `scripts/run_nested_cv_benchmarks.py` with five outer folds repeated twice and three inner folds. Each estimator family is tuned only within the inner folds of an outer training partition; the untouched outer fold is used once for that trial's metric calculation. The artifact records each fold's train/test sizes, selected inner parameters, inner selection score, outer metrics, timings, input fingerprints and dependency versions.

This closes the earlier repeated-random-holdout validation gap for the included public-reference and synthetic datasets. It remains a controlled software benchmark, not external validation: the folds share one source population, repeated fold scores are dependent, and time-, group-, site- and prospective validation may still be required for a particular deployment.
