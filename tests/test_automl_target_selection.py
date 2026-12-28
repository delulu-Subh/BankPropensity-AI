import pandas as pd


def _columns(*names):
    return [
        {
            "name": name,
            "sensitive": False,
            "identifier_like": False,
            "date_like": False,
            "missing_pct": 0.0,
        }
        for name in names
    ]


def _binary_target(name):
    return {
        "name": name,
        "classes": ["no", "yes"],
        "minority_pct": 50.0,
    }


def test_multiple_high_confidence_binary_targets_require_user_confirmation():
    from bankpropensity.data.automl import build_automl_assessment

    frame = pd.DataFrame(
        {
            "churn": ["yes", "no"] * 10,
            "subscribed": ["no", "yes"] * 10,
        }
    )

    assessment = build_automl_assessment(
        frame,
        [_binary_target("churn"), _binary_target("subscribed")],
        _columns("churn", "subscribed"),
    )

    assert assessment["problem_type"] == "undetermined"
    assert assessment["problem_label"] == "Multiple plausible prediction targets"
    assert assessment["training_supported"] is False
    assert assessment["recommended_target"] is None
    assert {item["name"] for item in assessment["target_candidates"]} >= {
        "churn",
        "subscribed",
    }


def test_single_high_confidence_binary_target_remains_recommended():
    from bankpropensity.data.automl import build_automl_assessment

    frame = pd.DataFrame({"churn": ["yes", "no"] * 10})

    assessment = build_automl_assessment(
        frame,
        [_binary_target("churn")],
        _columns("churn"),
    )

    assert assessment["problem_type"] == "binary_classification"
    assert assessment["training_supported"] is True
    assert assessment["recommended_target"] == "churn"



def test_sensitive_binary_field_is_not_auto_recommended():
    from bankpropensity.data.profiling import profile_dataset

    frame = pd.DataFrame(
        {
            "gender": ["female", "male"] * 20,
            "balance": list(range(100, 140)),
        }
    )

    profile = profile_dataset(frame)
    candidate = next(
        item for item in profile["automl"]["target_candidates"]
        if item["name"] == "gender"
    )

    assert candidate["manual_only"] is True
    assert "sensitive or protected attribute" in candidate["manual_only_reasons"]
    assert profile["automl"]["recommended_target"] is None
    assert profile["automl"]["training_supported"] is False


def test_identifier_binary_field_is_not_auto_recommended():
    from bankpropensity.data.profiling import profile_dataset

    frame = pd.DataFrame(
        {
            "customer_id": ["A", "B"] * 20,
            "balance": list(range(100, 140)),
        }
    )

    profile = profile_dataset(frame)
    candidate = next(
        item for item in profile["automl"]["target_candidates"]
        if item["name"] == "customer_id"
    )

    assert candidate["manual_only"] is True
    assert "identifier-like field" in candidate["manual_only_reasons"]
    assert profile["automl"]["recommended_target"] is None



def test_ambiguous_automl_target_does_not_use_legacy_name_fallback():
    from bankpropensity.web import _training_recommended_target

    options = [
        {"name": "subscribed", "classes": ["no", "yes"]},
        {"name": "churn", "classes": ["no", "yes"]},
    ]
    assessment = {
        "problem_type": "undetermined",
        "training_supported": False,
        "recommended_target": None,
    }

    assert _training_recommended_target(assessment, options) is None


def test_legacy_profile_without_automl_keeps_backward_compatible_target_hint():
    from bankpropensity.web import _training_recommended_target

    options = [
        {"name": "churn", "classes": ["no", "yes"]},
        {"name": "subscribed", "classes": ["no", "yes"]},
    ]

    assert _training_recommended_target({}, options) == "subscribed"
