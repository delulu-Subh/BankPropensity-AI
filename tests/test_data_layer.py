from io import BytesIO

import numpy as np
import pandas as pd
import pytest

import bankpropensity.data.automl as automl_module
from bankpropensity.data.io import DatasetReadError, read_dataset
from bankpropensity.data.profiling import profile_dataset
from bankpropensity.data.validation import validate_binary_target


def test_csv_reader_trims_columns_and_drops_empty_rows():
    frame = read_dataset(BytesIO(b" age , outcome\n25,yes\n,\n30,no\n"), "customers.csv")
    assert list(frame.columns) == ["age", "outcome"]
    assert len(frame) == 2


def test_reader_rejects_unsupported_extension():
    with pytest.raises(DatasetReadError, match="Unsupported"):
        read_dataset(BytesIO(b"data"), "dataset.json")


def test_reader_rejects_duplicate_columns_after_trim():
    with pytest.raises(DatasetReadError, match="unique"):
        read_dataset(BytesIO(b"age, age \n20,21\n"), "data.csv")


def test_reader_rejects_exact_duplicate_csv_headers_before_pandas_mangles_them():
    with pytest.raises(DatasetReadError, match="unique"):
        read_dataset(BytesIO(b"age,age\n20,21\n"), "data.csv")


def test_profile_reports_missing_duplicates_sensitive_and_id_warnings():
    frame = pd.DataFrame(
        {
            "customer_id": ["a", "b", "c", "c"],
            "age": [25, 30, None, None],
            "gender": ["f", "m", "f", "f"],
            "outcome": ["yes", "no", "no", "no"],
        }
    )
    profile = profile_dataset(frame)
    assert profile["schema_version"] == 4
    assert profile["rows"] == 4
    assert profile["missing_cells"] == 2
    assert profile["duplicate_rows"] == 1
    assert len(profile["columns"]) == 4
    by_name = {col["name"]: col for col in profile["columns"]}
    assert set(by_name) == {"customer_id", "age", "gender", "outcome"}
    assert by_name["age"]["missing"] == 2
    assert by_name["age"]["summary"] is None  # sensitive field aggregates suppressed
    assert by_name["customer_id"]["identifier_like"] is True
    assert by_name["gender"]["sensitive"] is True
    assert by_name["gender"]["top_values"] == []
    combined = " ".join(profile["warnings"])
    assert "customer_id" in combined
    assert "gender" in combined


def test_binary_target_validation_requires_explicit_positive_class():
    frame = pd.DataFrame({"age": list(range(20, 40)), "subscribed": ["yes"] * 10 + ["no"] * 10})
    features, y, negative = validate_binary_target(frame, "subscribed", "yes")
    assert list(features.columns) == ["age"]
    assert y.sum() == 10
    assert negative == "no"


def test_binary_target_rejects_missing_outcomes():
    frame = pd.DataFrame({"age": list(range(20)), "target": ["yes", "no"] * 9 + [None, "no"]})
    with pytest.raises(ValueError, match="missing"):
        validate_binary_target(frame, "target", "yes")


def test_csv_reader_rejects_extra_fields_instead_of_shifting_columns():
    with pytest.raises(DatasetReadError, match="fields; expected"):
        read_dataset(BytesIO(b"a,y\n1,2,3,4\n"), "ragged.csv")


def test_csv_reader_rejects_missing_fields_instead_of_silent_nan_padding():
    with pytest.raises(DatasetReadError, match="fields; expected"):
        read_dataset(BytesIO(b"a,y\n1\n"), "ragged.csv")


def test_csv_reader_accepts_quoted_multiline_cells_with_consistent_width():
    frame = read_dataset(
        BytesIO(b'name,outcome\n"First line\nsecond line",yes\nOther,no\n'),
        "quoted.csv",
    )
    assert len(frame) == 2
    assert frame.loc[0, "name"] == "First line\nsecond line"


def test_profile_detects_dates_separately_from_identifiers():
    frame = pd.DataFrame(
        {
            "customer_id": [f"C-{index:04d}" for index in range(40)],
            "signup_date": pd.date_range("2024-01-01", periods=40, freq="D").astype(str),
            "monthly_spend": [float(index) + 0.25 for index in range(40)],
            "region": ["east", "west"] * 20,
        }
    )

    profile = profile_dataset(frame)
    by_name = {column["name"]: column for column in profile["columns"]}

    assert by_name["customer_id"]["identifier_like"] is True
    assert by_name["customer_id"]["date_like"] is False
    assert by_name["signup_date"]["date_like"] is True
    assert profile["date_columns"] == ["signup_date"]
    assert "signup_date" not in profile["categorical_columns"]
    assert "monthly_spend" in profile["numeric_columns"]


def test_csv_reader_accepts_stream_without_readable_or_seekable_methods():
    class SeekableStreamProxy:
        """Expose seek/read methods while omitting the optional seekable() method."""

        def __init__(self, payload):
            self._stream = BytesIO(payload)

        def __getattr__(self, name):
            if name in {"readable", "seekable"}:
                raise AttributeError(name)
            return getattr(self._stream, name)

    source = SeekableStreamProxy(b"age,outcome\n25,yes\n30,no\n")

    frame = read_dataset(source, "stream-without-seekable.csv")

    assert frame.to_dict(orient="records") == [
        {"age": 25, "outcome": "yes"},
        {"age": 30, "outcome": "no"},
    ]



def test_profile_emits_actionable_aggregate_observations():
    frame = pd.DataFrame(
        {
            "outcome": ["no"] * 190 + ["yes"] * 10,
            "region": [f"segment-{index % 60}" for index in range(200)],
            "constant_flag": ["same"] * 200,
            "monthly_spend": [None] * 30 + [float(index) for index in range(170)],
        }
    )

    profile = profile_dataset(frame)
    titles = {item["title"] for item in profile["observations"]}

    assert "Missingness needs attention" in titles
    assert "Constant fields add no signal" in titles
    assert "Potential binary target imbalance" in titles
    assert "High-cardinality categories may expand the feature space" in titles


def test_automl_recommends_binary_target_and_excludes_high_confidence_leakage():
    rows = 240
    target = ["yes"] * 72 + ["no"] * (rows - 72)
    frame = pd.DataFrame(
        {
            "customer_age": [25 + index % 45 for index in range(rows)],
            "account_balance": [float((index * 37) % 9000) for index in range(rows)],
            "subscribed": target,
            "target_copy": target,
            "duration": [index + 1 for index in range(rows)],
        }
    )

    profile = profile_dataset(frame)
    assessment = profile["automl"]

    assert assessment["problem_type"] == "binary_classification"
    assert assessment["training_supported"] is True
    assert assessment["recommended_target"] == "subscribed"
    assert "target_copy" in assessment["auto_excluded_columns"]
    assert "duration" in assessment["auto_excluded_columns"]
    assert any(
        item["column"] == "target_copy" and item["severity"] == "critical"
        for item in assessment["leakage_suspects"]
    )
    assert any(
        item["title"] == "Potential target leakage requires review"
        for item in profile["observations"]
    )


def test_automl_runs_full_leakage_scan_only_for_selected_recommendation(monkeypatch):
    rows = 240
    target = ["yes"] * 72 + ["no"] * (rows - 72)
    frame = pd.DataFrame(
        {
            "customer_age": [25 + index % 45 for index in range(rows)],
            "subscribed": target,
            "target_copy": target,
            "duration": [index + 1 for index in range(rows)],
        }
    )
    original = automl_module._leakage_suspects
    scanned_targets = []

    def counted_scan(data, target_column):
        scanned_targets.append(target_column)
        return original(data, target_column)

    monkeypatch.setattr(automl_module, "_leakage_suspects", counted_scan)
    profile = profile_dataset(frame)

    assert scanned_targets == ["subscribed"]
    assert "target_copy" in profile["automl"]["auto_excluded_columns"]


def test_ambiguous_binary_candidates_defer_full_scan_until_target_selection(monkeypatch):
    rng = np.random.default_rng(712)
    rows = 1200
    frame = pd.DataFrame(
        {
            "default": np.where(rng.random(rows) < 0.08, "yes", "no"),
            "y": np.where(rng.random(rows) < 0.13, "yes", "no"),
            "balance": rng.normal(1200, 450, rows),
        }
    )
    original = automl_module._leakage_suspects
    scanned_targets = []

    def counted_scan(data, target_column):
        scanned_targets.append(target_column)
        return original(data, target_column)

    monkeypatch.setattr(automl_module, "_leakage_suspects", counted_scan)
    assessment = profile_dataset(frame)["automl"]

    assert assessment["problem_type"] == "undetermined"
    assert assessment["recommended_target"] is None
    assert scanned_targets == []


def test_binary_target_copy_scan_is_bounded_for_wide_datasets(monkeypatch):
    rows = 240
    rng = np.random.default_rng(908)
    values = {
        f"flag_{index:02d}": np.where(rng.random(rows) < 0.3, "yes", "no")
        for index in range(20)
    }
    values["flag_01"] = values["flag_00"].copy()
    frame = pd.DataFrame(values)
    candidates = [
        {"name": name, "score": 75}
        for name in frame.columns
    ]
    original_eq = pd.Series.eq
    comparisons = {"count": 0}

    def counted_eq(series, other, *args, **kwargs):
        comparisons["count"] += 1
        return original_eq(series, other, *args, **kwargs)

    monkeypatch.setattr(pd.Series, "eq", counted_eq)
    copied_pairs = automl_module._binary_target_copy_relationships(frame, candidates)

    assert comparisons["count"] == automl_module.MAX_BINARY_TARGET_COPY_COMPARISONS
    assert ("flag_00", "flag_01") in copied_pairs


def test_automl_detects_supported_regression_and_multiclass_targets():
    regression_frame = pd.DataFrame(
        {
            "account_age": [index % 35 for index in range(200)],
            "revenue": [float((index % 25) * 125) for index in range(200)],
        }
    )
    regression = profile_dataset(regression_frame)["automl"]

    assert regression["problem_type"] == "regression"
    assert regression["recommended_target"] == "revenue"
    assert regression["training_supported"] is True

    multiclass_frame = pd.DataFrame(
        {
            "customer_age": [20 + index % 50 for index in range(180)],
            "risk_grade": ["low", "medium", "high"] * 60,
        }
    )
    multiclass = profile_dataset(multiclass_frame)["automl"]

    assert multiclass["problem_type"] == "multiclass_classification"
    assert multiclass["recommended_target"] == "risk_grade"
    assert multiclass["training_supported"] is True
    candidate = next(
        item
        for item in multiclass["target_candidates"]
        if item["name"] == "risk_grade"
    )
    assert candidate["classes"] == ["high", "low", "medium"]



def test_automl_keeps_competing_binary_targets_unresolved():
    rng = __import__("numpy").random.default_rng(712)
    rows = 1200
    frame = pd.DataFrame(
        {
            "default": np.where(rng.random(rows) < 0.08, "yes", "no"),
            "y": np.where(rng.random(rows) < 0.13, "yes", "no"),
            "balance": rng.normal(1200, 450, rows),
        }
    )

    assessment = profile_dataset(frame)["automl"]

    assert assessment["problem_type"] == "undetermined"
    assert assessment["training_supported"] is False
    assert assessment["recommended_target"] is None
    candidates = {
        item["name"]
        for item in assessment["target_candidates"]
        if item["task_type"] == "binary_classification"
    }
    assert {"default", "y"}.issubset(candidates)
