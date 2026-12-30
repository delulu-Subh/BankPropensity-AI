from io import BytesIO

import pandas as pd
import pytest

from bankpropensity.data.io import DatasetReadError, read_dataset
from bankpropensity.data.profiling import profile_dataset
from bankpropensity.data.validation import validate_binary_target


def test_csv_reader_trims_columns_and_drops_empty_rows():
    frame = read_dataset(BytesIO(b" age , outcome\n25,yes\n,\n30,no\n"), "customers.csv")
    assert list(frame.columns) == ["age", "outcome"]
    assert len(frame) == 2


def test_reader_rejects_unsupported_extension():
    with pytest.raises(DatasetReadError, match="Unsupported"):
        read_dataset(BytesIO(b"data"), "dataset.txt")


def test_dataset_reader_rejects_filesystem_paths(tmp_path):
    path = tmp_path / "customers.csv"
    path.write_text("age,outcome\n25,yes\n", encoding="utf-8")

    with pytest.raises(DatasetReadError, match="filesystem paths are not accepted"):
        read_dataset(path, "customers.csv")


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
    assert profile["schema_version"] == 7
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
    assert "duration" not in assessment["auto_excluded_columns"]  # no contact/campaign evidence
    assert any(
        item["column"] == "target_copy" and item["severity"] == "critical"
        for item in assessment["leakage_suspects"]
    )
    assert any(
        item["title"] == "Potential target leakage requires review"
        for item in profile["observations"]
    )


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



def test_tsv_reader_uses_tab_delimiter_and_shared_structural_limits():
    frame = read_dataset(BytesIO(b"age\toutcome\n25\tyes\n30\tno\n"), "students.tsv")
    assert frame.to_dict(orient="records") == [
        {"age": 25, "outcome": "yes"}, {"age": 30, "outcome": "no"}
    ]


def test_json_array_reader_preserves_missing_fields_as_null():
    frame = read_dataset(
        BytesIO(b'[{"age":25,"region":"east"},{"age":30,"outcome":"yes"}]'),
        "customers.json",
    )
    assert list(frame.columns) == ["age", "region", "outcome"]
    assert pd.isna(frame.loc[1, "region"])
    assert frame.loc[1, "outcome"] == "yes"


def test_ndjson_reader_accepts_one_object_per_line():
    frame = read_dataset(
        BytesIO(b'{"age":25,"outcome":"yes"}\n{"age":30,"outcome":"no"}\n'),
        "customers.ndjson",
    )
    assert frame["outcome"].tolist() == ["yes", "no"]


@pytest.mark.parametrize(
    "payload,filename,match",
    [
        (b'[{"age":1,"age":2}]', "bad.json", "duplicate key"),
        (b'[{"age":{"nested":1}}]', "nested.json", "Nested JSON"),
        (b'{"age":25}', "object.json", "array of row objects"),
        (b'[{"age":NaN}]', "nan.json", "not finite"),
    ],
)
def test_json_reader_rejects_ambiguous_or_nested_records(payload, filename, match):
    with pytest.raises(DatasetReadError, match=match):
        read_dataset(BytesIO(payload), filename)


def test_parquet_reader_requires_optional_engine_with_actionable_error(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "pyarrow", None)
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", None)
    with pytest.raises(DatasetReadError, match="parquet extra"):
        read_dataset(BytesIO(b"not parquet"), "data.parquet")



def test_parquet_reader_round_trips_when_optional_engine_is_installed():
    pytest.importorskip("pyarrow")
    import pyarrow as pa
    import pyarrow.parquet as pq

    source = BytesIO()
    original = pd.DataFrame({"age": [21, 34, 45], "outcome": ["yes", "no", "yes"]})
    pq.write_table(pa.Table.from_pandas(original, preserve_index=False), source)
    source.seek(0)
    loaded = read_dataset(source, "customers.parquet")
    pd.testing.assert_frame_equal(loaded, original)


def test_supported_filename_extensions_cover_structured_tabular_inputs():
    from bankpropensity.data.io import validate_and_sanitize_filename

    for filename, expected in (
        ("records.csv", ".csv"),
        ("records.tsv", ".tsv"),
        ("records.xlsx", ".xlsx"),
        ("records.json", ".json"),
        ("records.jsonl", ".jsonl"),
        ("records.ndjson", ".ndjson"),
        ("records.parquet", ".parquet"),
    ):
        _display_name, extension = validate_and_sanitize_filename(filename)
        assert extension == expected

