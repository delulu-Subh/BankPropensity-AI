import numpy as np
import pandas as pd
import pytest


def _days(value: str) -> float:
    import datetime as dt

    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    delta = parsed.astimezone(dt.timezone.utc) - dt.datetime(
        1970, 1, 1, tzinfo=dt.timezone.utc
    )
    return delta.total_seconds() / 86_400.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2024-01-31", "2024-01-31T00:00:00+00:00"),
        ("Sept 2024", "2024-09-01T00:00:00+00:00"),
        ("0001-08-01", "0001-08-01T00:00:00+00:00"),
        ("20240131", "2024-01-31T00:00:00+00:00"),
        ("31/01/2024", "2024-01-31T00:00:00+00:00"),
        ("2024-01-31T12:30:00+05:30", "2024-01-31T07:00:00+00:00"),
    ],
)
def test_date_parser_supports_common_and_ancient_dates(value, expected):
    from bankpropensity.data import dates

    assert dates.date_value_to_epoch_days(value) == pytest.approx(_days(expected))


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (1_700_000_000, 1_700_000_000),
        (1_700_000_000_000, 1_700_000_000),
        (1_700_000_000_000_000, 1_700_000_000),
        (1_700_000_000_000_000_000, 1_700_000_000),
    ],
)
def test_date_parser_detects_unix_timestamp_units(value, seconds):
    from bankpropensity.data import dates

    assert dates.date_value_to_epoch_days(value) == pytest.approx(
        _days("2023-11-14T22:13:20+00:00")
    )


def test_date_parser_supports_excel_serials_and_ambiguous_small_numbers():
    from bankpropensity.data import dates

    assert dates.date_value_to_epoch_days(45200) == pytest.approx(
        _days("2023-10-01T00:00:00+00:00")
    )
    assert np.isnan(dates.date_value_to_epoch_days(42))


def test_ambiguous_numeric_dates_are_not_silently_reinterpreted():
    from bankpropensity.data import dates

    for value in ("1-08-01 00:00:00", "01/08/24"):
        assert np.isnan(dates.date_value_to_epoch_days(value))

    assert dates.is_ambiguous_date_value("01/08/2024")
    assert dates.date_value_to_epoch_days("01/08/2024") == pytest.approx(
        _days("2024-01-08T00:00:00+00:00")
    )
    assert dates.date_value_to_epoch_days("31/01/2024") == pytest.approx(
        _days("2024-01-31T00:00:00+00:00")
    )
    assert dates.date_value_to_epoch_days("01/31/2024") == pytest.approx(
        _days("2024-01-31T00:00:00+00:00")
    )
    assert dates.date_value_to_epoch_days("2024/01/31") == pytest.approx(
        _days("2024-01-31T00:00:00+00:00")
    )


def test_month_labels_remain_categories_but_month_year_is_a_date():
    from bankpropensity.data import column_detection, dates

    month_labels = pd.Series(["Jan", "Feb", "Mar", "Apr"], dtype="object")
    assert not column_detection.is_date_like(month_labels, "month")
    assert np.isnan(dates.date_value_to_epoch_days("Jan"))
    assert np.isfinite(dates.date_value_to_epoch_days("Jan 2024"))


def test_numeric_looking_text_columns_are_not_inferred_as_dates():
    from bankpropensity.data import column_detection

    values = pd.Series(["101", "202", "303", "404"], dtype="object")
    assert not column_detection.is_date_like(values, "segment_code")


def test_date_parser_returns_nan_for_invalid_and_out_of_range_values():
    from bankpropensity.data import dates

    for value in ("not a date", "", "2024-02-30", 1e30):
        assert np.isnan(dates.date_value_to_epoch_days(value))


def test_date_to_days_handles_mixed_values_without_datetime64_assignment():
    from bankpropensity.modeling import preprocessing

    index = [7, 7, 9, 10, 11]
    values = pd.Series(
        ["2024-01-31", "0001-08-01", "not a date", None, "1700000000"],
        index=index,
        dtype="object",
    )

    result = preprocessing._date_to_days(values)

    assert result.index.tolist() == index
    assert result.dtype == float
    assert result.iloc[0] == pytest.approx(_days("2024-01-31T00:00:00+00:00"))
    assert result.iloc[1] == pytest.approx(_days("0001-08-01T00:00:00+00:00"))
    assert np.isnan(result.iloc[2])
    assert np.isnan(result.iloc[3])
    assert result.iloc[4] == pytest.approx(_days("2023-11-14T22:13:20+00:00"))


def test_date_to_days_accepts_numeric_yyyymmdd_and_mixed_epoch_units():
    from bankpropensity.modeling import preprocessing

    values = pd.Series([20240131, 45200, 1_700_000_000, 42], dtype="int64")
    result = preprocessing._date_to_days(values)

    assert result.iloc[0] == pytest.approx(_days("2024-01-31T00:00:00+00:00"))
    assert result.iloc[1] == pytest.approx(_days("2023-10-01T00:00:00+00:00"))
    assert result.iloc[2] == pytest.approx(_days("2023-11-14T22:13:20+00:00"))
    assert np.isnan(result.iloc[3])


def test_date_detection_uses_python_datetime_not_pandas_nanosecond_parser():
    from bankpropensity.data import column_detection

    frame = pd.DataFrame(
        {
            "event_time": ["0001-08-01", "2024-01-31", "2024-02-01", "2024-02-02"],
            "customer_note": ["first", "second", "third", "fourth"],
        }
    )

    assert column_detection.is_date_like(frame["event_time"], "event_time")
    assert column_detection.infer_date_columns(frame) == ["event_time"]


def test_reference_date_formatting_supports_years_outside_pandas_ns_range():
    from bankpropensity.data import dates
    from bankpropensity.modeling import preprocessing

    epoch_days = dates.date_value_to_epoch_days("0001-08-01")

    assert dates.epoch_days_to_iso(epoch_days) == "0001-08-01"
    assert preprocessing.reference_values(
        pd.DataFrame({"event_date": [epoch_days, epoch_days]}),
        date_columns=["event_date"],
    ) == {"event_date": "0001-08-01"}


def test_normalization_exposes_invalid_date_counts_without_exposing_values():
    from bankpropensity.modeling import preprocessing

    frame = pd.DataFrame(
        {"event_date": ["2024-01-31", "not a date", None, "2024-02-01"]}
    )

    normalized = preprocessing.normalize_input_features(
        frame,
        numeric=["event_date"],
        categorical=[],
        date_columns=["event_date"],
    )

    assert normalized.attrs["date_parse_diagnostics"] == [
        {
            "column": "event_date",
            "non_missing_values": 3,
            "parsed_values": 2,
            "invalid_values": 1,
            "ambiguous_values": 0,
            "invalid_pct": 33.33,
        }
    ]
    assert normalized["event_date"].isna().sum() == 2


def test_dataset_profile_reports_invalid_date_values_without_sample_values():
    from bankpropensity.data import profiling

    profile = profiling.profile_dataset(
        pd.DataFrame(
            {
                "event_date": [
                    "2024-01-31",
                    "not a date",
                    "01/02/2024",
                    "2024-02-01",
                    "2024-02-02",
                ],
                "segment": ["a", "b", "a", "b", "a"],
            }
        )
    )

    item = next(column for column in profile["columns"] if column["name"] == "event_date")
    assert item["date_parse"] == {"valid": 4, "invalid": 1, "ambiguous": 1}
    assert any("could not be parsed as dates" in warning for warning in profile["warnings"])
    assert any("ambiguous numeric dates" in warning for warning in profile["warnings"])
    assert any(
        observation["title"] == "Date parsing needs review"
        for observation in profile["observations"]
    )


def test_datetime_parser_rejects_timezone_conversion_overflow():
    import datetime as dt

    from bankpropensity.data import dates

    extreme_offset = dt.timezone(dt.timedelta(hours=14))
    value = dt.datetime(1, 1, 1, tzinfo=extreme_offset)

    assert np.isnan(dates.datetime_to_epoch_days(value))



def test_numeric_date_ambiguity_is_visible_in_model_preprocessing_diagnostics():
    from bankpropensity.modeling import preprocessing

    frame = pd.DataFrame({"event_date": ["01/02/2024", "2024-01-03"]})
    normalized = preprocessing.normalize_input_features(
        frame,
        numeric=["event_date"],
        categorical=[],
        date_columns=["event_date"],
    )
    diagnostics = normalized.attrs["date_parse_diagnostics"][0]
    assert diagnostics["parsed_values"] == 2
    assert diagnostics["ambiguous_values"] == 1
    assert diagnostics["invalid_values"] == 0
