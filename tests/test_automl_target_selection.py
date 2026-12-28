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
