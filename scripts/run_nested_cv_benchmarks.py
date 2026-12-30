"""Repeated nested-CV benchmarks with inner tuning and untouched outer folds.

These are local reproducibility experiments, not evidence of production throughput,
external validity, or model suitability for regulated decisions.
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
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    balanced_accuracy_score,
    f1_score,
    mean_absolute_error,
    mean_squared_error,
    r2_score,
    roc_auc_score,
)
from sklearn.model_selection import (
    GridSearchCV,
    KFold,
    RepeatedKFold,
    RepeatedStratifiedKFold,
    StratifiedKFold,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from bankpropensity import __version__ as APP_VERSION
from bankpropensity.modeling.governance import dataset_fingerprint


def build_nested_cv_suite() -> list[dict[str, Any]]:
    """Return reproducible public-reference and synthetic classification/regression tasks."""
    suite: list[dict[str, Any]] = []

    breast = load_breast_cancer(as_frame=True)
    suite.append({
        "name": "sklearn_breast_cancer",
        "task": "binary_classification",
        "X": breast.data,
        "y": (breast.target == 0).astype(int),
        "selection_metric": "roc_auc",
        "scope_note": "Reference dataset only; not clinical validation.",
    })

    wine = load_wine(as_frame=True)
    suite.append({
        "name": "sklearn_wine",
        "task": "multiclass_classification",
        "X": wine.data,
        "y": wine.target.astype(int),
        "selection_metric": "balanced_accuracy",
        "scope_note": "Small bundled reference dataset.",
    })

    diabetes = load_diabetes(as_frame=True)
    suite.append({
        "name": "sklearn_diabetes_regression",
        "task": "regression",
        "X": diabetes.data,
        "y": pd.Series(diabetes.target, name="target"),
        "selection_metric": "neg_root_mean_squared_error",
        "scope_note": "Reference regression benchmark; not clinical decision evidence.",
    })

    x, y = make_classification(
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
    suite.append({
        "name": "synthetic_imbalanced_97_3",
        "task": "binary_classification",
        "X": pd.DataFrame(x, columns=[f"feature_{i:02d}" for i in range(x.shape[1])]),
        "y": pd.Series(y, name="target"),
        "selection_metric": "roc_auc",
        "scope_note": "Artificial 97:3 outcome distribution; not a population sample.",
    })
    return suite


def _candidate_searches(
    task: str, *, random_state: int
) -> dict[str, tuple[Pipeline, dict[str, list[Any]]]]:
    """Define bounded, task-appropriate estimator families and inner-CV search spaces."""
    if task in {"binary_classification", "multiclass_classification"}:
        logistic = Pipeline([
            ("imputer", SimpleImputer(strategy="median")),
            ("scale", StandardScaler()),
            ("model", LogisticRegression(max_iter=2_000, random_state=random_state)),
        ])
        logistic_grid: dict[str, list[Any]] = {"model__C": [0.25, 1.0, 4.0]}
        if task == "binary_classification":
            logistic_grid["model__class_weight"] = [None, "balanced"]

        forest = Pipeline([
            ("imputer", SimpleImputer(strategy="median")),
            ("model", RandomForestClassifier(
                n_estimators=80,
                max_features="sqrt",
                random_state=random_state,
                n_jobs=1,
            )),
        ])
        forest_grid: dict[str, list[Any]] = {
            "model__max_depth": [None, 8],
            "model__min_samples_leaf": [1, 3],
        }
        if task == "binary_classification":
            forest_grid["model__class_weight"] = [None, "balanced_subsample"]
        return {
            "logistic_regression": (logistic, logistic_grid),
            "random_forest": (forest, forest_grid),
        }

    ridge = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scale", StandardScaler()),
        ("model", Ridge()),
    ])
    forest_regression = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("model", RandomForestRegressor(
            n_estimators=80,
            max_features=1.0,
            random_state=random_state,
            n_jobs=1,
        )),
    ])
    return {
        "ridge": (ridge, {"model__alpha": [0.1, 1.0, 10.0]}),
        "random_forest_regressor": (
            forest_regression,
            {
                "model__max_depth": [None, 8],
                "model__min_samples_leaf": [1, 3],
            },
        ),
    }


def _outer_metrics(
    task: str,
    y_true: np.ndarray,
    predictions: np.ndarray,
    probabilities: np.ndarray | None,
) -> dict[str, float]:
    if task == "binary_classification":
        if probabilities is None:
            raise ValueError("Binary classification outer evaluation requires probabilities.")
        return {
            "roc_auc": float(roc_auc_score(y_true, probabilities)),
            "pr_auc": float(average_precision_score(y_true, probabilities)),
            "f1": float(f1_score(y_true, predictions, zero_division=0)),
            "balanced_accuracy": float(balanced_accuracy_score(y_true, predictions)),
            "accuracy": float(accuracy_score(y_true, predictions)),
        }
    if task == "multiclass_classification":
        return {
            "balanced_accuracy": float(balanced_accuracy_score(y_true, predictions)),
            "macro_f1": float(f1_score(y_true, predictions, average="macro", zero_division=0)),
            "accuracy": float(accuracy_score(y_true, predictions)),
        }
    return {
        "rmse": float(np.sqrt(mean_squared_error(y_true, predictions))),
        "mae": float(mean_absolute_error(y_true, predictions)),
        "r2": float(r2_score(y_true, predictions)),
    }


def _aggregate_trials(trials: list[dict[str, Any]], task: str) -> dict[str, Any]:
    metric_names = sorted({
        metric for trial in trials for metric in trial["metrics"]
    })
    metrics: dict[str, dict[str, float | None]] = {}
    for metric in metric_names:
        values = [float(trial["metrics"][metric]) for trial in trials if metric in trial["metrics"]]
        metrics[metric] = {
            "mean": round(statistics.mean(values), 6),
            "sample_std": round(statistics.stdev(values), 6) if len(values) > 1 else 0.0,
            "minimum": round(min(values), 6),
            "maximum": round(max(values), 6),
        }
    primary = "roc_auc" if task == "binary_classification" else (
        "balanced_accuracy" if task == "multiclass_classification" else "rmse"
    )
    selection_rank = (
        metrics[primary]["mean"]
        if primary == "rmse"
        else -metrics[primary]["mean"]
    )
    return {
        "outer_fold_count": len(trials),
        "primary_metric": primary,
        "metrics": metrics,
        "mean_fit_and_search_seconds": round(
            statistics.mean(float(trial["search_seconds"]) for trial in trials), 4
        ),
        "selection_rank_value": round(selection_rank, 6) if primary in metrics else None,
    }


def run_nested_cv_benchmark(
    suite: list[dict[str, Any]] | None = None,
    *,
    outer_splits: int = 5,
    outer_repeats: int = 2,
    inner_folds: int = 3,
    seed: int = 29,
) -> dict[str, Any]:
    """Tune each model family inside each outer training fold and score its untouched test fold."""
    if not 3 <= outer_splits <= 10:
        raise ValueError("outer_splits must be between 3 and 10.")
    if not 1 <= outer_repeats <= 5:
        raise ValueError("outer_repeats must be between 1 and 5.")
    if not 2 <= inner_folds <= 5:
        raise ValueError("inner_folds must be between 2 and 5.")

    output: dict[str, Any] = {
        "benchmark_version": 1,
        "application_version": APP_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "software": {
            "python": platform.python_version(),
            "scikit_learn": sklearn.__version__,
            "numpy": np.__version__,
            "pandas": pd.__version__,
        },
        "design": {
            "outer_splits": outer_splits,
            "outer_repeats": outer_repeats,
            "inner_folds": inner_folds,
            "seed": seed,
            "selection_boundary": (
                "Hyperparameter selection occurs only inside inner CV on each outer "
                "training fold. The outer fold is untouched until final per-fold scoring."
            ),
        },
        "datasets": [],
    }

    for dataset in suite or build_nested_cv_suite():
        task = str(dataset["task"])
        frame = pd.DataFrame(dataset["X"]).copy()
        target = pd.Series(dataset["y"]).reset_index(drop=True)
        frame = frame.reset_index(drop=True)
        if len(frame) != len(target):
            raise ValueError(f"Dataset {dataset['name']} has mismatched feature/target rows.")
        fingerprint_frame = frame.copy()
        fingerprint_frame["__target__"] = target
        fingerprint = dataset_fingerprint(fingerprint_frame)

        if task in {"binary_classification", "multiclass_classification"}:
            if task == "binary_classification" and target.nunique() != 2:
                raise ValueError(f"Dataset {dataset['name']} must contain two classes.")
            outer = RepeatedStratifiedKFold(
                n_splits=outer_splits,
                n_repeats=outer_repeats,
                random_state=seed,
            )
            outer_iterator = outer.split(frame, target)
            inner_class = StratifiedKFold
            scorer = str(dataset["selection_metric"])
        elif task == "regression":
            outer = RepeatedKFold(
                n_splits=outer_splits,
                n_repeats=outer_repeats,
                random_state=seed,
            )
            outer_iterator = outer.split(frame, target)
            inner_class = KFold
            scorer = "neg_root_mean_squared_error"
        else:
            raise ValueError(f"Unsupported nested CV task: {task}")

        families: dict[str, list[dict[str, Any]]] = {}
        for fold_index, (train_indices, test_indices) in enumerate(outer_iterator):
            x_train = frame.iloc[train_indices]
            x_test = frame.iloc[test_indices]
            y_train = target.iloc[train_indices]
            y_test = target.iloc[test_indices]
            split_seed = seed + fold_index + 1
            if task in {"binary_classification", "multiclass_classification"}:
                inner = inner_class(
                    n_splits=inner_folds, shuffle=True, random_state=split_seed
                )
                inner_cv = list(inner.split(x_train, y_train))
            else:
                inner = inner_class(
                    n_splits=inner_folds, shuffle=True, random_state=split_seed
                )
                inner_cv = list(inner.split(x_train, y_train))

            for family, (pipeline, parameter_grid) in _candidate_searches(
                task, random_state=split_seed
            ).items():
                search = GridSearchCV(
                    estimator=pipeline,
                    param_grid=parameter_grid,
                    scoring=scorer,
                    cv=inner_cv,
                    refit=True,
                    n_jobs=1,
                    error_score="raise",
                    return_train_score=False,
                )
                started = time.perf_counter()
                search.fit(x_train, y_train)
                elapsed = time.perf_counter() - started
                predictions = np.asarray(search.best_estimator_.predict(x_test))
                probabilities: np.ndarray | None = None
                if task == "binary_classification":
                    probabilities = np.asarray(
                        search.best_estimator_.predict_proba(x_test)[:, 1],
                        dtype=float,
                    )
                metrics = _outer_metrics(
                    task,
                    y_test.to_numpy(),
                    predictions,
                    probabilities,
                )
                families.setdefault(family, []).append({
                    "outer_fold": fold_index + 1,
                    "outer_train_rows": int(len(train_indices)),
                    "outer_test_rows": int(len(test_indices)),
                    "inner_best_score": float(search.best_score_),
                    "best_params": search.best_params_,
                    "search_seconds": round(elapsed, 4),
                    "metrics": metrics,
                })

        summaries = {
            family: _aggregate_trials(trials, task)
            for family, trials in families.items()
        }
        primary = "roc_auc" if task == "binary_classification" else (
            "balanced_accuracy" if task == "multiclass_classification" else "rmse"
        )
        best_family = min(
            summaries,
            key=lambda family: summaries[family]["selection_rank_value"],
        )
        output["datasets"].append({
            "name": dataset["name"],
            "task": task,
            "scope_note": dataset.get("scope_note", ""),
            "row_count": int(len(frame)),
            "feature_count": int(frame.shape[1]),
            "dataset_fingerprint_sha256": fingerprint["sha256"],
            "schema_fingerprint_sha256": fingerprint["schema_sha256"],
            "primary_metric": primary,
            "selected_family_by_mean_outer_metric": best_family,
            "family_summaries": summaries,
            "fold_trials": families,
            "interpretation": (
                "Repeated nested CV estimates performance under the specified split design. "
                "It does not replace an external temporal, group, geographic, or prospective "
                "validation study; fold scores are not independent observations."
            ),
        })
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="artifacts/nested_cv_benchmark.json")
    parser.add_argument("--outer-splits", type=int, default=5)
    parser.add_argument("--outer-repeats", type=int, default=2)
    parser.add_argument("--inner-folds", type=int, default=3)
    parser.add_argument("--seed", type=int, default=29)
    args = parser.parse_args()

    report = run_nested_cv_benchmark(
        outer_splits=args.outer_splits,
        outer_repeats=args.outer_repeats,
        inner_folds=args.inner_folds,
        seed=args.seed,
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    for dataset in report["datasets"]:
        print(
            f"{dataset['name']}: {dataset['selected_family_by_mean_outer_metric']} "
            f"({dataset['primary_metric']})"
        )
    print(f"Wrote nested CV report to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
