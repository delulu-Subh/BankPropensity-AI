# Reproducible ML benchmark suite

Run locally from the repository root:

```powershell
python -m pip install -e ".[dev,parquet]"
python scripts/run_ml_benchmarks.py --seeds 11,29,47 --output artifacts/ml_benchmark.json
```

The runner compares the current task-specific estimator families over three fixed random seeds on the scikit-learn breast-cancer binary dataset, wine multiclass dataset, diabetes regression dataset, and a deterministic synthetic 97:3 imbalanced classification dataset. It records each trial's held-out metrics, validation-selected champion, split sizes, training sample, run fingerprint, dataset fingerprint, dependency versions and training wall-clock time. The CI job runs the same suite with five fixed seeds and uploads the JSON report as a workflow artifact.

The benchmark is designed for reproducible regression comparisons, not claims of external validity. The bundled datasets are small; the synthetic minority distribution is deliberately artificial; and runner timings vary with hardware and shared load. Production throughput, memory capacity and Render Free service latency are separate measurements and must not be inferred from this report.

For a defensible comparison, retain the JSON artifacts, compare estimator metrics within each dataset/task, inspect the mean and sample standard deviation across seeds, and investigate any champion changes. The final test partitions are not used for estimator selection inside a trial.
