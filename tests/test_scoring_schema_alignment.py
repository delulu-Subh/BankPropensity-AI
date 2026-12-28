import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression, Ridge


def _training_features():
    rows = 60
    return pd.DataFrame(
        {
            "age": np.linspace(20, 79, rows),
            "balance": np.linspace(100.0, 5_000.0, rows),
        }
    )


def _binary_bundle():
    from bankpropensity.modeling.preprocessing import build_preprocessor

    features = _training_features()
    labels = (features["age"] > 49).astype(int).to_numpy()
    preprocessor, numeric, categorical = build_preprocessor(features)
    transformed = preprocessor.fit_transform(features)
    estimator = LogisticRegression(random_state=42).fit(transformed, labels)
    return {
        "task_type": "binary_classification",
        "input_columns": ["age", "balance"],
        "numeric_columns": numeric,
        "categorical_columns": categorical,
        "boolean_columns": [],
        "date_columns": [],
        "preprocessor": preprocessor,
        "estimators": {"Logistic Regression": estimator},
        "champion_name": "Logistic Regression",
        "thresholds": {"Logistic Regression": 0.5},
        "positive_label": "yes",
        "negative_label": "no",
    }


def _regression_bundle():
    from bankpropensity.modeling.preprocessing import build_preprocessor

    features = _training_features()
    target = (features["age"] * 0.2 + features["balance"] * 0.01).to_numpy()
    preprocessor, numeric, categorical = build_preprocessor(features)
    transformed = preprocessor.fit_transform(features)
    estimator = Ridge(alpha=1.0).fit(transformed, target)
    return {
        "task_type": "regression",
        "input_columns": ["age", "balance"],
        "numeric_columns": numeric,
        "categorical_columns": categorical,
        "boolean_columns": [],
        "date_columns": [],
        "preprocessor": preprocessor,
        "estimators": {"Ridge": estimator},
        "champion_name": "Ridge",
    }


def test_binary_batch_scoring_imputes_absent_trained_feature_and_discloses_it():
    from bankpropensity.modeling.trainer import score_frame

    bundle = _binary_bundle()
    progress = []
    scored = score_frame(
        bundle,
        pd.DataFrame({"balance": [500.0, 2_500.0, 4_500.0], "external_note": ["a", "b", "c"]}),
        chunk_rows=2,
        progress_callback=progress.append,
    )

    assert len(scored) == 3
    assert "age" in scored.columns
    assert scored["age"].isna().all()
    assert scored["propensity_probability"].between(0, 1).all()
    assert scored.attrs["missing_input_columns"] == ["age"]
    assert scored["external_note"].tolist() == ["a", "b", "c"]
    assert progress == [66, 100]


def test_regression_batch_scoring_imputes_absent_trained_feature():
    from bankpropensity.modeling.trainer import score_frame

    bundle = _regression_bundle()
    progress = []
    scored = score_frame(
        bundle,
        pd.DataFrame({"balance": [500.0, 2_500.0]}),
        chunk_rows=1,
        progress_callback=progress.append,
    )

    assert len(scored) == 2
    assert scored["age"].isna().all()
    assert np.isfinite(scored["predicted_value"]).all()
    assert scored.attrs["missing_input_columns"] == ["age"]
    assert progress == [50, 100]


def test_scoring_rejects_files_with_no_trained_predictor_columns():
    from bankpropensity.modeling.trainer import score_frame

    with pytest.raises(ValueError, match="does not contain any of the trained predictor columns"):
        score_frame(_binary_bundle(), pd.DataFrame({"other_field": [1, 2, 3]}))


def test_scoring_rejects_empty_input_frames():
    from bankpropensity.modeling.trainer import score_frame

    with pytest.raises(ValueError, match="contains no records"):
        score_frame(_binary_bundle(), pd.DataFrame(columns=["age", "balance"]))



def test_scoring_rejects_invalid_chunk_sizes():
    from bankpropensity.modeling.preprocessing import resolve_scoring_chunk_rows

    with pytest.raises(ValueError, match="between 1 and 20,000"):
        resolve_scoring_chunk_rows(0)
    with pytest.raises(ValueError, match="between 1 and 20,000"):
        resolve_scoring_chunk_rows(20_001)
