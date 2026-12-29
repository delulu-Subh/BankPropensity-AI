"""Integration tests for multiclass and regression AutoML training and scoring."""

from __future__ import annotations

from io import BytesIO

import numpy as np
import pandas as pd
from openpyxl import load_workbook

from bankpropensity.modeling.exports import metrics_xlsx_bytes
from bankpropensity.modeling.trainer import score_frame, train_models
from bankpropensity.reporting import build_decision_report
from bankpropensity.storage import Storage, new_id


def make_multiclass_frame(rows_per_class: int = 140, seed: int = 17) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    labels = np.repeat(["low", "medium", "high"], rows_per_class)
    class_value = np.repeat([0.0, 1.0, 2.0], rows_per_class)
    frame = pd.DataFrame(
        {
            "risk_signal": class_value + rng.normal(0, 0.45, len(labels)),
            "account_age": rng.integers(1, 180, len(labels)),
            "region": rng.choice(["north", "south", "east", "west"], len(labels)),
            "credit_utilization": np.clip(
                0.18 + 0.25 * class_value + rng.normal(0, 0.12, len(labels)),
                0.01,
                0.99,
            ),
            "risk_grade": labels,
            "risk_grade_copy": labels,
        }
    )
    return frame.sample(frac=1.0, random_state=seed).reset_index(drop=True)


def make_regression_frame(rows: int = 420, seed: int = 23) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    age = rng.integers(18, 76, rows)
    balance = rng.normal(2_000, 900, rows)
    tenure = rng.integers(1, 25, rows)
    segment = rng.choice(["retail", "premium", "business"], rows)
    noise = rng.normal(0, 18, rows)
    revenue = (
        120
        + age * 1.6
        + balance * 0.12
        + tenure * 4.8
        + (segment == "premium") * 65
        + (segment == "business") * 95
        + noise
    )
    return pd.DataFrame(
        {
            "customer_age": age,
            "account_balance": balance.round(2),
            "relationship_years": tenure,
            "segment": segment,
            "revenue": revenue.round(2),
            "revenue_copy": revenue.round(2),
        }
    )


def test_multiclass_training_metrics_scoring_and_artifact_roundtrip(tmp_path):
    frame = make_multiclass_frame()
    bundle = train_models(
        frame,
        "risk_grade",
        None,
        task_type="multiclass_classification",
        test_size=0.2,
        rf_estimators=25,
        random_state=17,
    )

    assert bundle["task_type"] == "multiclass_classification"
    assert len(bundle["estimators"]) == 3
    assert bundle["champion_name"] in bundle["estimators"]
    assert set(bundle["target_classes"]) == {"low", "medium", "high"}
    assert set(bundle["champion_test_metrics"]) >= {
        "accuracy",
        "balanced_accuracy",
        "macro_precision",
        "macro_recall",
        "macro_f1",
        "macro_roc_auc_ovr",
        "log_loss",
        "per_class",
        "confusion_matrix",
    }
    assert (
        bundle["split"]["train_rows"]
        + bundle["split"]["validation_rows"]
        + bundle["split"]["test_rows"]
        == len(frame)
    )
    assert len(bundle["champion_test_metrics"]["per_class"]) == 3
    assert len(bundle["champion_test_metrics"]["confusion_matrix"]) == 3
    assert "thresholds" in bundle and bundle["thresholds"] == {}
    assert "risk_grade_copy" in bundle["excluded_target_proxy_columns"]

    signing_key = "test-artifact-signing-key-with-at-least-32-chars"
    store = Storage(tmp_path, signing_key=signing_key)
    run_id = new_id()
    store.save_model(
        run_id,
        bundle,
        {
            "task_type": bundle["task_type"],
            "target_column": bundle["target_column"],
            "champion_name": bundle["champion_name"],
        },
        organization_id="org-multiclass",
    )
    restored = store.load_model(
        run_id, organization_id="org-multiclass", require_signature=True
    )

    scored = score_frame(restored, frame.drop(columns=["risk_grade"]).head(12))
    probability_columns = [
        column for column in scored.columns if column.startswith("class_probability__")
    ]
    assert len(probability_columns) == 3
    assert scored["predicted_class"].isin({"low", "medium", "high"}).all()
    assert scored["prediction_confidence"].between(0, 1).all()
    np.testing.assert_allclose(
        scored[probability_columns].sum(axis=1).to_numpy(),
        np.ones(len(scored)),
        atol=1e-6,
    )
    assert "propensity_probability" not in scored.columns


def test_regression_training_metrics_and_numeric_scoring(tmp_path):
    frame = make_regression_frame()
    bundle = train_models(
        frame,
        "revenue",
        None,
        task_type="regression",
        test_size=0.2,
        rf_estimators=25,
        random_state=23,
    )

    assert bundle["task_type"] == "regression"
    assert len(bundle["estimators"]) == 3
    assert bundle["champion_name"] in bundle["estimators"]
    assert set(bundle["champion_test_metrics"]) >= {
        "mae",
        "rmse",
        "median_absolute_error",
        "r2",
        "mape_pct",
        "target_mean",
    }
    assert bundle["champion_test_metrics"]["mae"] >= 0
    assert bundle["champion_test_metrics"]["rmse"] >= 0
    assert bundle["champion_test_metrics"]["r2"] is not None
    assert bundle["thresholds"] == {}
    assert "revenue_copy" in bundle["excluded_target_proxy_columns"]

    scored = score_frame(bundle, frame.drop(columns=["revenue"]).head(10))
    assert np.isfinite(scored["predicted_value"]).all()
    assert np.isfinite(scored["prediction"]).all()
    assert "propensity_probability" not in scored.columns

    store = Storage(
        tmp_path,
        signing_key="test-artifact-signing-key-with-at-least-32-chars",
    )
    run_id = new_id()
    store.save_model(
        run_id,
        bundle,
        {"task_type": "regression", "target_column": "revenue"},
        organization_id="org-regression",
    )
    restored = store.load_model(
        run_id, organization_id="org-regression", require_signature=True
    )
    restored_scored = score_frame(
        restored, frame.drop(columns=["revenue"]).head(3)
    )
    assert np.isfinite(restored_scored["predicted_value"]).all()


def test_multitask_excel_workbook_and_pdf_report_are_task_aware():
    frame = make_multiclass_frame(rows_per_class=80)
    bundle = train_models(
        frame,
        "risk_grade",
        None,
        task_type="multiclass_classification",
        rf_estimators=25,
        random_state=17,
    )
    metadata = {
        "filename": "risk-segments.csv",
        "target_column": "risk_grade",
        "task_type": "multiclass_classification",
    }

    workbook_bytes = metrics_xlsx_bytes(bundle, metadata)
    workbook = load_workbook(BytesIO(workbook_bytes), read_only=True)
    assert workbook.sheetnames == [
        "Test metrics",
        "Feature importance",
        "Target distribution",
    ]
    metric_rows = list(workbook["Test metrics"].values)
    assert any("Macro F1" in row for row in metric_rows if row)
    assert len(list(workbook["Target distribution"].values)) >= 4

    pdf_bytes = build_decision_report(metadata, bundle)
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 2_000

    regression_frame = make_regression_frame(rows=180)
    regression_bundle = train_models(
        regression_frame,
        "revenue",
        None,
        task_type="regression",
        rf_estimators=25,
        random_state=23,
    )
    regression_metadata = {
        "filename": "revenue.csv",
        "target_column": "revenue",
        "task_type": "regression",
    }
    regression_workbook = load_workbook(
        BytesIO(metrics_xlsx_bytes(regression_bundle, regression_metadata)),
        read_only=True,
    )
    assert regression_workbook.sheetnames == [
        "Test metrics",
        "Feature importance",
        "Target distribution",
    ]
    regression_pdf = build_decision_report(regression_metadata, regression_bundle)
    assert regression_pdf.startswith(b"%PDF-")


def test_multiclass_training_omits_missing_and_blank_outcome_rows():
    frame = make_multiclass_frame(rows_per_class=80, seed=41)
    frame.loc[[0, 4, 8, 12, 16], "risk_grade"] = None
    frame.loc[[20, 24, 28], "risk_grade"] = "   "

    bundle = train_models(
        frame,
        "risk_grade",
        None,
        task_type="multiclass_classification",
        rf_estimators=25,
        random_state=41,
    )

    assert bundle["row_count"] == len(frame)
    assert bundle["target_rows_used"] == len(frame) - 8
    assert bundle["target_rows_dropped"] == 8
    assert (
        bundle["split"]["train_rows"]
        + bundle["split"]["validation_rows"]
        + bundle["split"]["test_rows"]
        == len(frame) - 8
    )


def test_regression_training_coerces_numeric_text_and_omits_invalid_targets():
    frame = make_regression_frame(rows=360, seed=81)
    frame["revenue"] = frame["revenue"].map(lambda value: f"{value:.2f}")
    frame.loc[[0, 7, 14], "revenue"] = None
    frame.loc[[21, 28], "revenue"] = "not-reported"

    bundle = train_models(
        frame,
        "revenue",
        None,
        task_type="regression",
        rf_estimators=25,
        random_state=81,
    )

    assert bundle["row_count"] == 360
    assert bundle["target_rows_used"] == 355
    assert bundle["target_rows_dropped"] == 5
    assert (
        bundle["split"]["train_rows"]
        + bundle["split"]["validation_rows"]
        + bundle["split"]["test_rows"]
        == 355
    )
    assert np.isfinite(bundle["champion_test_metrics"]["mae"])


def test_multiclass_training_excludes_secondary_binary_outcomes_by_default():
    frame = make_multiclass_frame()
    frame["churn"] = np.where(np.arange(len(frame)) % 3 == 0, "yes", "no")

    bundle = train_models(
        frame,
        "risk_grade",
        None,
        task_type="multiclass_classification",
        test_size=0.2,
        rf_estimators=25,
        random_state=17,
    )

    assert "churn" not in bundle["input_columns"]
    assert "churn" in bundle["excluded_secondary_outcome_columns"]
    assert "risk_grade_copy" in bundle["excluded_target_proxy_columns"]
