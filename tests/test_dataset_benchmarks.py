"""Model-training smoke benchmarks across varied tabular dataset shapes."""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.datasets import load_breast_cancer

from bankpropensity.data.profiling import profile_dataset
from bankpropensity.modeling.trainer import score_frame, train_models


def make_bank_marketing_frame(rows: int = 50_000, seed: int = 2026) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    age = rng.integers(18, 95, rows)
    job = rng.choice(
        ["admin.", "blue-collar", "entrepreneur", "housemaid", "management", "retired",
         "self-employed", "services", "student", "technician", "unemployed", "unknown"],
        rows,
    )
    marital = rng.choice(["married", "single", "divorced"], rows)
    education = rng.choice(["primary", "secondary", "tertiary", "unknown"], rows)
    default = rng.choice(["yes", "no"], rows, p=[0.02, 0.98])
    balance = rng.normal(1_400, 2_200, rows).round(2)
    housing = rng.choice(["yes", "no"], rows)
    loan = rng.choice(["yes", "no"], rows, p=[0.15, 0.85])
    contact = rng.choice(["cellular", "telephone", "unknown"], rows, p=[0.65, 0.1, 0.25])
    day = rng.integers(1, 32, rows)
    month = rng.choice(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        rows,
    )
    duration = rng.integers(5, 2_907, rows)
    campaign = rng.integers(1, 11, rows)
    pdays = rng.choice([-1, 5, 12, 30, 90, 180, 365], rows)
    previous = rng.integers(0, 11, rows)
    poutcome = rng.choice(
        ["unknown", "success", "failure", "other"],
        rows,
        p=[0.8, 0.05, 0.1, 0.05],
    )

    probability = np.clip(
        0.055 + 0.0008 * (age - 18) + 0.035 * (job == "retired")
        + 0.025 * (contact == "cellular") + 0.07 * (poutcome == "success"),
        0.03,
        0.30,
    )
    target = np.where(rng.random(rows) < probability, "yes", "no")
    return pd.DataFrame(
        {
            "age": age,
            "job": job,
            "marital": marital,
            "education": education,
            "default": default,
            "balance": balance,
            "housing": housing,
            "loan": loan,
            "contact": contact,
            "day": day,
            "month": month,
            "duration": duration,
            "campaign": campaign,
            "pdays": pdays,
            "previous": previous,
            "poutcome": poutcome,
            "y": target,
        }
    )


def test_50k_bank_marketing_shape_profiles_and_trains_binary_model():
    frame = make_bank_marketing_frame()
    profile = profile_dataset(frame)

    assert frame.shape == (50_000, 17)
    assert "month" not in profile["date_columns"]
    assert "month" in profile["categorical_columns"]
    assert "day" in profile["numeric_columns"]

    bundle = train_models(
        frame,
        "y",
        "yes",
        test_size=0.2,
        rf_estimators=25,
        max_fit_rows=4_000,
        random_state=2026,
    )

    assert bundle["row_count"] == 50_000
    assert bundle["date_columns"] == []
    assert "month" in bundle["categorical_columns"]
    assert "day" in bundle["numeric_columns"]
    assert "duration" in bundle["excluded_post_outcome_columns"]
    assert bundle["training_sample"]["sampled"] is True
    assert bundle["training_sample"]["fit_rows"] == 4_000
    assert np.isfinite(bundle["champion_test_metrics"]["roc_auc"])

    scored = score_frame(bundle, frame.drop(columns=["y"]).head(25))
    assert len(scored) == 25
    assert scored["propensity_probability"].between(0, 1).all()


def test_public_breast_cancer_benchmark_trains_and_scores():
    dataset = load_breast_cancer()
    frame = dataset.data.copy()
    frame["diagnosis"] = pd.Series(dataset.target).map({0: "malignant", 1: "benign"})

    bundle = train_models(
        frame,
        "diagnosis",
        "malignant",
        test_size=0.2,
        rf_estimators=25,
        random_state=17,
    )

    assert bundle["row_count"] == 569
    assert bundle["champion_name"] in bundle["estimators"]
    assert np.isfinite(bundle["champion_test_metrics"]["roc_auc"])
    scored = score_frame(bundle, frame.drop(columns=["diagnosis"]).head(15))
    assert scored["propensity_probability"].between(0, 1).all()


def test_mixed_customer_data_handles_missing_values_dates_and_month_codes():
    rng = np.random.default_rng(41)
    rows = 800
    age = rng.integers(18, 80, rows)
    balance = rng.normal(1_500, 900, rows)
    job = rng.choice(["admin", "services", "retired", "technician", "unknown"], rows)
    probability = 1 / (1 + np.exp(-(-2.3 + 0.025 * (age - 40) + 0.0005 * balance
                                   + 0.55 * (job == "retired"))))
    target = np.where(rng.random(rows) < probability, "yes", "no")
    dates = pd.date_range("2021-01-01", periods=rows, freq="D").astype(str).to_numpy(dtype=object)
    dates[0] = "0001-08-01"
    dates[1] = "1-08-01"
    balance[rng.random(rows) < 0.04] = np.nan
    frame = pd.DataFrame(
        {
            "customer_id": [f"C-{index:05d}" for index in range(rows)],
            "age": age,
            "balance": balance,
            "job": job,
            "has_loan": rng.choice([True, False], rows),
            "month": rng.integers(1, 13, rows).astype(str).tolist(),
            "opened_at": dates,
            "subscribed": target,
        }
    )

    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        test_size=0.2,
        rf_estimators=25,
        max_fit_rows=600,
        random_state=41,
    )

    assert bundle["date_columns"] == ["opened_at"]
    assert "month" in bundle["categorical_columns"]
    assert "customer_id" in bundle["excluded_identifier_columns"]
    assert np.isfinite(bundle["champion_test_metrics"]["roc_auc"])
    scored = score_frame(bundle, frame.drop(columns=["subscribed"]).tail(20))
    assert len(scored) == 20
    assert scored["propensity_probability"].between(0, 1).all()


def test_public_iris_multiclass_benchmark_trains_and_scores():
    from sklearn.datasets import load_iris

    dataset = load_iris()
    frame = pd.DataFrame(dataset.data, columns=dataset.feature_names)
    frame["species"] = pd.Series(dataset.target).map(
        {0: "setosa", 1: "versicolor", 2: "virginica"}
    )

    bundle = train_models(
        frame,
        "species",
        None,
        task_type="multiclass_classification",
        test_size=0.2,
        rf_estimators=25,
        random_state=31,
    )

    assert bundle["task_type"] == "multiclass_classification"
    assert set(bundle["target_classes"]) == {"setosa", "versicolor", "virginica"}
    assert np.isfinite(bundle["champion_test_metrics"]["macro_f1"])
    scored = score_frame(bundle, frame.drop(columns=["species"]).head(12))
    assert len(scored) == 12
    assert scored["predicted_class"].isin(
        {"setosa", "versicolor", "virginica"}
    ).all()


def test_public_diabetes_regression_benchmark_trains_and_scores():
    from sklearn.datasets import load_diabetes

    dataset = load_diabetes()
    frame = pd.DataFrame(dataset.data, columns=dataset.feature_names)
    frame["disease_progression"] = dataset.target

    bundle = train_models(
        frame,
        "disease_progression",
        None,
        task_type="regression",
        test_size=0.2,
        rf_estimators=25,
        random_state=37,
    )

    assert bundle["task_type"] == "regression"
    assert np.isfinite(bundle["champion_test_metrics"]["rmse"])
    scored = score_frame(
        bundle, frame.drop(columns=["disease_progression"]).head(12)
    )
    assert len(scored) == 12
    assert np.isfinite(scored["predicted_value"]).all()
