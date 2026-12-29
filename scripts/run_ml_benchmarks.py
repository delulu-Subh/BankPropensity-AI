"""Reproducible multi-seed benchmark suite for BankPropensity AI estimators.

The suite uses local scikit-learn reference datasets and a deterministic synthetic
imbalanced dataset. Timings are measurements of the machine running the script;
they are not transferable capacity guarantees.
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import sklearn
from sklearn.datasets import (
    load_breast_cancer,
    load_diabetes,
    load_wine,
    make_classification,
)

from bankpropensity import __version__ as APP_VERSION
from bankpropensity.modeling.governance import dataset_fingerprint
from bankpropensity.modeling.trainer import train_models


def build_benchmark_suite() -> list[dict[str, Any]]:
    """Build small, locally available public-reference and imbalanced datasets."""
    suite: list[dict[str, Any]] = []

    breast = load_breast_cancer(as_frame=True)
    binary = breast.data.copy()
    binary["diagnosis"] = np.where(
        breast.target.to_numpy() == 0, "malignant", "benign"
    )
    suite.append({
        "name": "sklearn_breast_cancer",
        "task_type": "binary_classification",
        "target_column": "diagnosis",
        "positive_label": "malignant",
        "frame": binary,
        "scope_note": "Bundled scikit-learn reference dataset; not a clinical validation study.",
    })

    wine = load_wine(as_frame=True)
    multiclass = wine.data.copy()
    multiclass["wine_class"] = wine.target.map(
        {0: "class_0", 1: "class_1", 2: "class_2"}
    )
    suite.append({
        "name": "sklearn_wine",
        "task_type": "multiclass_classification",
        "target_column": "wine_class",
        "positive_label": None,
        "frame": multiclass,
        "scope_note": (
            "Bundled scikit-learn reference dataset; small benchmark, not a commercial "
            "deployment sample."
        ),
    })

    diabetes = load_diabetes(as_frame=True)
    regression = diabetes.data.copy()
    regression["disease_progression"] = diabetes.target
    suite.append({
        "name": "sklearn_diabetes_regression",
        "task_type": "regression",
        "target_column": "disease_progression",
        "positive_label": None,
        "frame": regression,
        "scope_note": "Bundled scikit-learn regression benchmark; not a clinical decision system.",
    })

    X, y = make_classification(
        n_samples=3_000,
        n_features=16,
        n_informative=7,
        n_redundant=3,
        n_repeated=0,
        n_classes=2,
        weights=[0.97, 0.03],
        class_sep=0.85,
        flip_y=0.01,
        random_state=20261230,
    )
    imbalanced = pd.DataFrame(X, columns=[f"feature_{index:02d}" for index in range(X.shape[1])])
    imbalanced["outcome"] = np.where(y == 1, "yes", "no")
    suite.append({
        "name": "synthetic_imbalanced_97_3",
        "task_type": "binary_classification",
        "target_column": "outcome",
        "positive_label": "yes",
        "frame": imbalanced,
        "scope_note": (
            "Deterministic synthetic dataset with approximately 3% positive class; useful "
            "for regression comparisons, not external validity."
        ),
    })
    return suite


def _finite_metrics(metrics: dict[str, Any]) -> dict[str, float | None]:
    clean: dict[str, float | None] = {}
    for key, value in metrics.items():
        if isinstance(value, (int, float, np.number)) and not isinstance(value, bool):
            numeric = float(value)
            clean[str(key)] = numeric if np.isfinite(numeric) else None
    return clean


def _aggregate_trials(trials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_model: dict[str, dict[str, list[float]]] = {}
    for trial in trials:
        for model_name, metrics in trial["test_metrics"].items():
            model_values = by_model.setdefault(str(model_name), {})
            for metric_name, value in metrics.items():
                if value is None:
                    continue
                model_values.setdefault(str(metric_name), []).append(float(value))
    result = []
    for model_name, metric_map in sorted(by_model.items()):
        metrics_summary = {}
        for metric_name, values in sorted(metric_map.items()):
            metrics_summary[metric_name] = {
                "mean": float(statistics.fmean(values)),
                "sample_std": float(statistics.stdev(values)) if len(values) > 1 else 0.0,
                "median": float(statistics.median(values)),
                "minimum": float(min(values)),
                "maximum": float(max(values)),
                "trial_count": len(values),
            }
        result.append({"model": model_name, "test_metrics": metrics_summary})
    return result


def run_benchmarks(
    *,
    seeds: list[int],
    scratch_epochs: int = 200,
    rf_estimators: int = 25,
    max_fit_rows: int = 8_000,
) -> dict[str, Any]:
    """Run each supported task across fixed seeds and aggregate held-out metrics."""
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Provide at least one unique random seed.")
    dataset_results = []
    for item in build_benchmark_suite():
        frame = item["frame"]
        fingerprint = dataset_fingerprint(frame)
        trials = []
        for seed in seeds:
            started = time.perf_counter()
            bundle = train_models(
                frame,
                item["target_column"],
                item["positive_label"],
                task_type=item["task_type"],
                random_state=int(seed),
                scratch_epochs=scratch_epochs,
                rf_estimators=rf_estimators,
                max_fit_rows=max_fit_rows,
            )
            elapsed = time.perf_counter() - started
            trials.append({
                "seed": int(seed),
                "training_wall_seconds": round(float(elapsed), 4),
                "champion": bundle["champion_name"],
                "run_fingerprint_sha256": (
                    bundle.get("reproducibility") or {}
                ).get("run_fingerprint_sha256"),
                "split": bundle.get("split", {}),
                "training_sample": bundle.get("training_sample", {}),
                "test_metrics": {
                    name: _finite_metrics(metrics)
                    for name, metrics in bundle.get("test_metrics", {}).items()
                },
            })
        wall_times = [item["training_wall_seconds"] for item in trials]
        dataset_results.append({
            "dataset": item["name"],
            "task_type": item["task_type"],
            "row_count": int(len(frame)),
            "column_count": int(len(frame.columns)),
            "target_column": item["target_column"],
            "dataset_fingerprint": fingerprint,
            "scope_note": item["scope_note"],
            "trials": trials,
            "aggregate_test_metrics": _aggregate_trials(trials),
            "training_wall_seconds": {
                "mean": float(statistics.fmean(wall_times)),
                "sample_std": float(statistics.stdev(wall_times)) if len(wall_times) > 1 else 0.0,
            },
        })
    return {
        "benchmark_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "application_version": APP_VERSION,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "scikit_learn": sklearn.__version__,
            "numpy": np.__version__,
            "pandas": pd.__version__,
        },
        "configuration": {
            "seeds": [int(seed) for seed in seeds],
            "scratch_epochs": int(scratch_epochs),
            "rf_estimators": int(rf_estimators),
            "max_fit_rows": int(max_fit_rows),
            "selection_rule": (
                "Each trial selects its champion on validation metrics; the final test "
                "partition is used only for evaluation."
            ),
        },
        "limitations": [
            (
                "These small bundled and synthetic datasets are regression benchmarks, not "
                "evidence of generalization to arbitrary customer datasets."
            ),
            (
                "Wall-clock times depend on runner hardware, software versions and concurrent "
                "load; they are not a production service-level objective."
            ),
            (
                "Metrics are aggregated across fixed-seed holdout trials, not a substitute "
                "for external validation or nested cross-validation."
            ),
            (
                "The synthetic imbalanced dataset is generated with a fixed seed and is not "
                "a real-world population."
            ),
        ],
        "datasets": dataset_results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run BankPropensity AI repeatable ML benchmarks.")
    parser.add_argument("--seeds", default="11,29,47", help="Comma-separated unique integer seeds.")
    parser.add_argument("--scratch-epochs", type=int, default=200)
    parser.add_argument("--rf-estimators", type=int, default=25)
    parser.add_argument("--max-fit-rows", type=int, default=8_000)
    parser.add_argument("--output", type=Path, default=Path("artifacts/ml_benchmark.json"))
    args = parser.parse_args()
    seeds = [int(part.strip()) for part in args.seeds.split(",") if part.strip()]
    report = run_benchmarks(
        seeds=seeds,
        scratch_epochs=args.scratch_epochs,
        rf_estimators=args.rf_estimators,
        max_fit_rows=args.max_fit_rows,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(args.output),
        "dataset_count": len(report["datasets"]),
        "trial_count": sum(len(item["trials"]) for item in report["datasets"]),
        "seeds": seeds,
    }, indent=2))


if __name__ == "__main__":
    main()
