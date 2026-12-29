"""Dataset-compatibility smoke tests for training and scoring."""

from __future__ import annotations

from importlib import import_module

import numpy as np
import pandas as pd
import pytest

from bankpropensity.data.column_detection import is_date_like
from bankpropensity.modeling.preprocessing import _date_to_days
from bankpropensity.modeling.trainer import score_frame, train_models

MONTHS = np.array(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
)


@pytest.mark.parametrize("column_name", ["month", "campaign_month", "signup_date"])
def test_month_only_labels_never_become_datetime_features(column_name: str) -> None:
    values = pd.Series(["aug", "feb", "dec", "jan"] * 20)

    assert is_date_like(values, column_name) is False
    assert is_date_like(values.str.upper(), column_name) is False


def test_month_only_parser_returns_missing_values_without_datetime_overflow() -> None:
    values = pd.Series(["jan", "February", "AUG", "Sept", "dec", None])

    parsed = _date_to_days(values)

    assert parsed.isna().all()


def _bank_marketing_frame(rows: int = 50_000, seed: int = 20261229) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    pdays = np.where(
        rng.random(rows) < 0.80,
        -1,
        rng.integers(1, 501, size=rows),
    )
    previous = np.where(
        pdays < 0,
        0,
        rng.integers(1, 11, size=rows),
    )
    poutcome = np.where(
        pdays < 0,
        "unknown",
        rng.choice(["success", "failure", "other"], size=rows),
    )
    return pd.DataFrame(
        {
            "age": rng.integers(18, 95, size=rows),
            "job": rng.choice(
                [
                    "admin.",
                    "blue-collar",
                    "entrepreneur",
                    "housemaid",
                    "management",
                    "retired",
                    "self-employed",
                    "services",
                    "student",
                    "technician",
                    "unemployed",
                    "unknown",
                ],
                size=rows,
            ),
            "marital": rng.choice(["married", "single", "divorced"], size=rows),
            "education": rng.choice(
                ["primary", "secondary", "tertiary", "unknown"], size=rows
            ),
            "default": rng.choice(["yes", "no"], size=rows, p=[0.02, 0.98]),
            "balance": rng.normal(1_500, 2_400, size=rows).round(2),
            "housing": rng.choice(["yes", "no"], size=rows),
            "loan": rng.choice(["yes", "no"], size=rows, p=[0.15, 0.85]),
            "contact": rng.choice(["cellular", "telephone", "unknown"], size=rows),
            "day": rng.integers(1, 32, size=rows),
            "month": rng.choice(MONTHS, size=rows),
            "duration": rng.integers(5, 2_907, size=rows),
            "campaign": rng.integers(1, 11, size=rows),
            "pdays": pdays,
            "previous": previous,
            "poutcome": poutcome,
            "y": np.where(rng.random(rows) < 0.114, "yes", "no"),
        }
    )


def test_50k_bank_marketing_shape_trains_and_scores_with_month_as_category() -> None:
    frame = _bank_marketing_frame()

    bundle = train_models(
        frame,
        "y",
        "yes",
        scratch_epochs=200,
        rf_estimators=25,
        max_fit_rows=1_500,
    )

    assert bundle["row_count"] == 50_000
    assert "month" not in bundle["date_columns"]
    assert "month" in bundle["categorical_columns"]
    assert "day" in bundle["numeric_columns"]
    assert "duration" not in bundle["input_columns"]
    assert "duration" in bundle["excluded_post_outcome_columns"]
    assert bundle["training_sample"]["sampled"] is True
    assert bundle["training_sample"]["fit_rows"] == 1_500
    assert bundle["champion_test_metrics"]["roc_auc"] is not None

    scored = score_frame(bundle, frame.drop(columns=["y"]).head(12))
    assert len(scored) == 12
    assert scored["propensity_probability"].between(0, 1).all()


def test_titanic_style_mixed_data_with_missing_predictors_trains_and_scores() -> None:
    rng = np.random.default_rng(714)
    rows = 891
    survived = np.where(rng.random(rows) < 0.38, "yes", "no")
    age = rng.normal(31, 14, rows).clip(0.5, 80)
    age[rng.random(rows) < 0.18] = np.nan
    fare = rng.lognormal(3.0, 0.9, rows)
    embarked = rng.choice(["C", "Q", "S"], size=rows).astype(object)
    embarked[rng.random(rows) < 0.03] = None
    cabin = rng.choice(["A", "B", "C", "D", "E", "F", None], size=rows)

    frame = pd.DataFrame(
        {
            "passenger_id": np.arange(1, rows + 1),
            "pclass": rng.choice([1, 2, 3], size=rows),
            "sex": rng.choice(["female", "male"], size=rows),
            "age": age,
            "sibsp": rng.integers(0, 5, size=rows),
            "parch": rng.integers(0, 4, size=rows),
            "fare": fare.round(2),
            "embarked": embarked,
            "cabin_deck": cabin,
            "booking_date": pd.date_range("2024-01-01", periods=rows, freq="D").astype(str),
            "survived": survived,
        }
    )

    bundle = train_models(
        frame,
        "survived",
        "yes",
        scratch_epochs=200,
        rf_estimators=25,
    )

    assert "passenger_id" in bundle["excluded_identifier_columns"]
    assert "booking_date" in bundle["date_columns"]
    assert "age" in bundle["numeric_columns"]
    assert "sex" in bundle["categorical_columns"]
    scored = score_frame(bundle, frame.drop(columns=["survived"]).head(10))
    assert scored["propensity_probability"].between(0, 1).all()


def test_bundled_sklearn_benchmark_datasets_train_and_score() -> None:
    from sklearn.datasets import load_breast_cancer, load_diabetes, load_wine

    # Binary classification: local scikit-learn breast-cancer benchmark.
    datasets = import_module("sklearn.datasets")
    breast = datasets.load_breast_cancer(as_frame=True)
    binary_frame = breast.data.copy()
    binary_frame["diagnosis"] = np.where(
        breast.target.to_numpy() == 0, "malignant", "benign"
    )
    binary_bundle = train_models(
        binary_frame,
        "diagnosis",
        "malignant",
        scratch_epochs=200,
        rf_estimators=25,
    )
    assert binary_bundle["champion_test_metrics"]["roc_auc"] is not None
    binary_scores = score_frame(
        binary_bundle, binary_frame.drop(columns=["diagnosis"]).head(8)
    )
    assert binary_scores["propensity_probability"].between(0, 1).all()

    # Multiclass classification: local scikit-learn wine benchmark.
    wine = datasets.load_wine(as_frame=True)
    multiclass_frame = wine.data.copy()
    multiclass_frame["wine_class"] = wine.target.map(
        {0: "class_0", 1: "class_1", 2: "class_2"}
    )
    multiclass_bundle = train_models(
        multiclass_frame,
        "wine_class",
        None,
        task_type="multiclass_classification",
        rf_estimators=25,
    )
    assert len(multiclass_bundle["target_classes"]) == 3
    multiclass_scores = score_frame(
        multiclass_bundle, multiclass_frame.drop(columns=["wine_class"]).head(8)
    )
    assert multiclass_scores["predicted_class"].notna().all()

    # Regression: local scikit-learn diabetes benchmark.
    diabetes = datasets.load_diabetes(as_frame=True)
    regression_frame = diabetes.data.copy()
    regression_frame["disease_progression"] = diabetes.target
    regression_bundle = train_models(
        regression_frame,
        "disease_progression",
        None,
        task_type="regression",
        rf_estimators=25,
    )
    assert regression_bundle["champion_test_metrics"]["mae"] >= 0
    regression_scores = score_frame(
        regression_bundle,
        regression_frame.drop(columns=["disease_progression"]).head(8),
    )
    assert np.isfinite(regression_scores["predicted_value"]).all()
