"""Regression tests for domain-agnostic feature intelligence and selection."""

from __future__ import annotations

import numpy as np
import pandas as pd

from bankpropensity.data.column_detection import (
    infer_boolean_columns,
    infer_identifier_columns,
    infer_numeric_columns,
    is_text_like,
)
from bankpropensity.data.profiling import profile_dataset
from bankpropensity.modeling.trainer import train_models


def test_value_based_type_detection_handles_numeric_text_boolean_and_free_text():
    rows = 80
    frame = pd.DataFrame(
        {
            "amount_text": [f"${(index + 1) * 125:,}" for index in range(rows)],
            "completion_rate": [f"{(index % 90) + 10}%" for index in range(rows)],
            "active": ["yes" if index % 2 else "no" for index in range(rows)],
            "remote_flag": [index % 2 for index in range(rows)],
            "student_name": [
                f"Learner {index} studies applied computing and business analytics"
                for index in range(rows)
            ],
            "student_id": [f"STU-{index:06d}" for index in range(rows)],
            "opaque_token": [f"{index:024x}" for index in range(rows)],
        }
    )

    numeric = infer_numeric_columns(frame)
    boolean = infer_boolean_columns(frame)
    identifiers = infer_identifier_columns(frame)

    assert "amount_text" in numeric
    assert "completion_rate" in numeric
    assert "active" in boolean
    assert "remote_flag" in boolean
    assert "student_id" in identifiers
    assert "opaque_token" in identifiers
    assert "student_name" not in identifiers
    assert is_text_like(frame["student_name"]) is True


def test_profile_exposes_type_and_training_treatment_for_every_original_column():
    frame = pd.DataFrame(
        {
            "student_id": [f"STU-{index:04d}" for index in range(40)],
            "age_text": [str(18 + index % 10) for index in range(40)],
            "passed": ["yes" if index % 2 else "no" for index in range(40)],
            "department": ["computing", "business"] * 20,
            "constant_note": ["same"] * 40,
            "student_bio": [
                f"Student {index} enjoys software development and applied mathematics"
                for index in range(40)
            ],
            "gender": ["female", "male"] * 20,
        }
    )

    profile = profile_dataset(frame)
    columns = {item["name"]: item for item in profile["columns"]}

    assert set(columns) == set(frame.columns)
    assert columns["age_text"]["detected_type"] == "numeric"
    assert columns["passed"]["detected_type"] == "boolean"
    assert columns["department"]["detected_type"] == "categorical"
    assert columns["student_bio"]["detected_type"] == "text"
    assert columns["student_id"]["training_action"] == "excluded"
    assert columns["constant_note"]["training_action"] == "excluded"
    assert columns["department"]["training_action"] == "included"
    assert columns["gender"]["feature_role"] == "sensitive"
    assert columns["gender"]["training_action"] == "excluded"
    assert columns["student_bio"]["processing"]


def test_numeric_text_regression_target_is_detected_and_trained():
    rows = 180
    rng = np.random.default_rng(31)
    study_hours = rng.uniform(1, 12, rows)
    attendance = rng.uniform(55, 100, rows)
    amount = 500 + study_hours * 65 + attendance * 8 + rng.normal(0, 15, rows)
    frame = pd.DataFrame(
        {
            "study_hours": study_hours.round(2),
            "attendance": attendance.round(1),
            "department": rng.choice(["computing", "business", "science"], rows),
            "amount": [f"${value:,.2f}" for value in amount],
        }
    )

    profile = profile_dataset(frame)
    assessment = profile["automl"]

    assert "amount" in profile["numeric_columns"]
    assert assessment["problem_type"] == "regression"
    assert assessment["recommended_target"] == "amount"

    bundle = train_models(
        frame,
        "amount",
        None,
        task_type="regression",
        rf_estimators=25,
    )

    assert bundle["task_type"] == "regression"
    assert bundle["target_counts"]["count"] == rows
    assert "study_hours" in bundle["input_columns"]
    assert "attendance" in bundle["input_columns"]


def test_user_can_override_identifier_exclusion_and_keep_domain_named_features():
    rows = 240
    rng = np.random.default_rng(37)
    target = np.where(rng.random(rows) < 0.5, "yes", "no")
    frame = pd.DataFrame(
        {
            "student_id": [f"STU-{index:06d}" for index in range(rows)],
            "attendance": rng.uniform(40, 100, rows),
            "default": rng.choice(["yes", "no"], rows),
            "duration": rng.integers(1, 500, rows),
            "department": rng.choice(["computing", "business", "science"], rows),
            "graduated": target,
        }
    )

    selected = [
        "student_id",
        "attendance",
        "default",
        "duration",
        "department",
    ]
    bundle = train_models(
        frame,
        "graduated",
        "yes",
        scratch_epochs=200,
        rf_estimators=25,
        include_columns=selected,
    )

    assert set(selected).issubset(set(bundle["input_columns"]))
    assert "student_id" in bundle["included_identifier_columns"]
    assert "student_id" not in bundle["excluded_identifier_columns"]
    assert "default" in bundle["input_columns"]
    assert "duration" in bundle["input_columns"]
    assert bundle["excluded_user_columns"] == []


def test_sensitive_attributes_are_excluded_by_default_but_can_be_explicitly_selected():
    rows = 180
    rng = np.random.default_rng(41)
    frame = pd.DataFrame(
        {
            "age": rng.integers(18, 65, rows),
            "gender": rng.choice(["female", "male"], rows),
            "attendance": rng.uniform(40, 100, rows),
            "department": rng.choice(["computing", "business", "science"], rows),
            "graduated": np.where(rng.random(rows) > 0.5, "yes", "no"),
        }
    )

    default_bundle = train_models(
        frame,
        "graduated",
        "yes",
        scratch_epochs=200,
        rf_estimators=25,
    )
    assert "age" not in default_bundle["input_columns"]
    assert "gender" not in default_bundle["input_columns"]
    assert set(default_bundle["excluded_sensitive_columns"]) == {"age", "gender"}

    selected_bundle = train_models(
        frame,
        "graduated",
        "yes",
        scratch_epochs=200,
        rf_estimators=25,
        include_columns=["age", "gender", "attendance", "department"],
    )
    assert "age" in selected_bundle["input_columns"]
    assert "gender" in selected_bundle["input_columns"]
    assert set(selected_bundle["included_sensitive_columns"]) == {"age", "gender"}
