"""Tests for the repeated nested-CV benchmark contract."""

from __future__ import annotations

import numpy as np
import pandas as pd

from scripts.run_nested_cv_benchmarks import run_nested_cv_benchmark


def test_nested_cv_keeps_outer_fold_separate_and_records_all_candidates():
    rng = np.random.default_rng(16)
    x = pd.DataFrame({
        "x1": rng.normal(size=180),
        "x2": rng.normal(size=180),
        "x3": rng.normal(size=180),
    })
    y = pd.Series((x["x1"] + 0.4 * x["x2"] > 0).astype(int), name="target")
    report = run_nested_cv_benchmark(
        [{
            "name": "small_test_binary",
            "task": "binary_classification",
            "X": x,
            "y": y,
            "selection_metric": "roc_auc",
        }],
        outer_splits=3,
        outer_repeats=1,
        inner_folds=2,
        seed=17,
    )
    dataset = report["datasets"][0]
    assert dataset["row_count"] == 180
    assert dataset["primary_metric"] == "roc_auc"
    assert set(dataset["family_summaries"]) == {
        "logistic_regression",
        "random_forest",
    }
    for family, summary in dataset["family_summaries"].items():
        assert summary["outer_fold_count"] == 3
        assert summary["metrics"]["roc_auc"]["mean"] >= 0.5
        assert len(dataset["fold_trials"][family]) == 3
        assert all(
            trial["outer_train_rows"] + trial["outer_test_rows"] == 180
            for trial in dataset["fold_trials"][family]
        )
        assert all(
            trial["best_params"]
            for trial in dataset["fold_trials"][family]
        )
