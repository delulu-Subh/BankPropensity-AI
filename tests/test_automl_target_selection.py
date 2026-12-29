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


def test_binary_target_candidate_keeps_usable_rows_when_some_labels_are_missing():
    from bankpropensity.data.profiling import profile_dataset

    frame = pd.DataFrame(
        {"churn": ["yes"] * 24 + ["no"] * 24 + [None, "", "   ", None]}
    )

    profile = profile_dataset(frame)
    candidate = next(
        item for item in profile["binary_targets"] if item["name"] == "churn"
    )
    assessment_candidate = next(
        item
        for item in profile["automl"]["target_candidates"]
        if item["name"] == "churn"
    )

    assert candidate["rows_with_target"] == 48
    assert candidate["rows_without_target"] == 4
    assert candidate["classes"] == ["no", "yes"]
    assert assessment_candidate["rows_with_target"] == 48
    assert assessment_candidate["rows_without_target"] == 4
    assert "4 rows with missing/blank targets will be omitted" in assessment_candidate["reason"]


def test_multiclass_target_candidate_allows_missing_labels_and_reports_coverage():
    from bankpropensity.data.profiling import profile_dataset

    frame = pd.DataFrame(
        {"risk_grade": ["low"] * 20 + ["medium"] * 20 + ["high"] * 20 + [None] * 6}
    )
    profile = profile_dataset(frame)
    candidate = next(
        item
        for item in profile["automl"]["target_candidates"]
        if item["name"] == "risk_grade"
    )

    assert candidate["task_type"] == "multiclass_classification"
    assert candidate["rows_with_target"] == 60
    assert candidate["rows_without_target"] == 6
    assert candidate["target_coverage_pct"] == round(60 / 66 * 100, 2)


def test_regression_candidate_supports_numeric_text_and_invalid_target_rows():
    from bankpropensity.data.profiling import profile_dataset

    frame = pd.DataFrame(
        {
            "account_age": list(range(100)),
            "revenue": [str(125.5 + index * 3.75) for index in range(100)],
        }
    )
    frame.loc[0, "revenue"] = None
    frame.loc[1, "revenue"] = "not-reported"
    profile = profile_dataset(frame)
    candidate = next(
        item
        for item in profile["automl"]["target_candidates"]
        if item["name"] == "revenue"
    )

    assert candidate["task_type"] == "regression"
    assert candidate["rows_with_target"] == 98
    assert candidate["rows_without_target"] == 2
    assert candidate["numeric_parse_pct"] == 98.99


def test_target_copy_after_more_than_twelve_post_event_fields_is_not_truncated():
    import numpy as np

    from bankpropensity.data.automl import detect_target_leakage

    rows = 60
    target = np.where(np.arange(rows) % 3 == 0, "yes", "no")
    frame = pd.DataFrame({"subscribed": target})
    for index in range(13):
        frame[f"result_after_call_{index}"] = np.where(
            np.arange(rows) % 2 == 0,
            "completed",
            "pending",
        )
    frame["secondary_target"] = target.copy()

    findings = detect_target_leakage(frame, "subscribed")
    target_copy = next(
        item for item in findings if item["column"] == "secondary_target"
    )

    assert len(findings) == 14
    assert target_copy["category"] == "target_copy"
    assert target_copy["severity"] == "critical"
    assert target_copy["auto_exclude"] is True
