from __future__ import annotations

import numpy as np
import pandas as pd

from bankpropensity.modeling.monitoring import (
    build_feature_reference,
    calculate_feature_drift,
    feature_drift_report,
)


def test_feature_drift_report_detects_distribution_shift_and_unseen_categories():
    rng = np.random.default_rng(42)
    training = pd.DataFrame(
        {
            "balance": rng.normal(1200, 250, 800),
            "job": rng.choice(["admin", "technician", "services"], 800),
            "age": rng.integers(20, 70, 800).astype(float),
        }
    )
    reference = build_feature_reference(
        training,
        numeric_columns=["balance", "age"],
        categorical_columns=["job"],
    )
    shifted = pd.DataFrame(
        {
            "balance": rng.normal(5000, 300, 120),
            "job": ["previously_unseen"] * 120,
            "age": np.full(120, 91.0),
        }
    )
    bundle = {
        "input_columns": ["balance", "job", "age"],
        "numeric_columns": ["balance", "age"],
        "categorical_columns": ["job"],
        "boolean_columns": [],
        "date_columns": [],
        "feature_reference": reference,
    }

    report = feature_drift_report(bundle, shifted)

    assert report["available"] is True
    assert report["rows_compared"] == 120
    assert report["feature_count"] == 3
    assert report["max_psi"] > 0.25
    assert report["risk_level"] == "high"
    assert report["feature_scores"][0]["psi"] == report["max_psi"]


def test_constant_numeric_baseline_detects_changed_values_and_missingness():
    training = pd.DataFrame({"constant_signal": [7.0] * 100})
    reference = build_feature_reference(
        training,
        numeric_columns=["constant_signal"],
        categorical_columns=[],
    )

    unchanged = calculate_feature_drift(
        pd.DataFrame({"constant_signal": [7.0] * 20}), reference
    )
    changed = calculate_feature_drift(
        pd.DataFrame({"constant_signal": [8.0] * 18 + [np.nan] * 2}), reference
    )

    assert unchanged["max_psi"] == 0.0
    assert changed["max_psi"] > 0.25
    assert changed["feature_scores"][0]["missing_pct"] == 10.0


def test_drift_report_is_unavailable_for_legacy_model_without_baseline():
    report = calculate_feature_drift(
        pd.DataFrame({"balance": [100.0, 120.0]}),
        None,
    )

    assert report["available"] is False
    assert "no stored training feature baseline" in report["reason"]
