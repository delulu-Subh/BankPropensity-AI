from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from bankpropensity.data.column_detection import infer_date_columns, is_date_like
from bankpropensity.data.dates import date_value_to_epoch_days, epoch_days_to_iso
from bankpropensity.modeling.preprocessing import (
    _date_to_days,
    normalize_input_features,
    reference_values,
)


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _days(value: datetime) -> float:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    delta = value.astimezone(timezone.utc) - EPOCH
    return delta.total_seconds() / 86_400.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2024-01-31", datetime(2024, 1, 31, tzinfo=timezone.utc)),
        ("0001-08-01", datetime(1, 8, 1, tzinfo=timezone.utc)),
        ("20240131", datetime(2024, 1, 31, tzinfo=timezone.utc)),
        ("31/01/2024", datetime(2024, 1, 31, tzinfo=timezone.utc)),
        ("2024-01-31T12:30:00+05:30", datetime(2024, 1, 31, 7, 0, tzinfo=timezone.utc)),
    ],
)
def test_date_parser_supports_common_and_ancient_dates(value, expected):
    assert date_value_to_epoch_days(value) == pytest.approx(_days(expected))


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
    expected = EPOCH + timedelta(seconds=seconds)
    assert date_value_to_epoch_days(value) == pytest.approx(_days(expected))


def test_date_parser_supports_excel_serials_and_ambiguous_small_numbers():
    expected = datetime(2023, 10, 1, tzinfo=timezone.utc)
    assert date_value_to_epoch_days(45200) == pytest.approx(_days(expected))
    assert np.isnan(date_value_to_epoch_days(42))


def test_date_parser_returns_nan_for_invalid_and_out_of_range_values():
    for value in ("not a date", "", "2024-02-30", 1e30):
        assert np.isnan(date_value_to_epoch_days(value))


def test_date_to_days_handles_mixed_values_without_datetime64_assignment():
    index = [7, 7, 9, 10, 11]
    values = pd.Series(
        ["2024-01-31", "0001-08-01", "not a date", None, "1700000000"],
        index=index,
        dtype="object",
    )

    result = _date_to_days(values)

    assert result.index.tolist() == index
    assert result.dtype == float
    assert result.iloc[0] == pytest.approx(_days(datetime(2024, 1, 31, tzinfo=timezone.utc)))
    assert result.iloc[1] == pytest.approx(_days(datetime(1, 8, 1, tzinfo=timezone.utc)))
    assert np.isnan(result.iloc[2])
    assert np.isnan(result.iloc[3])
    assert result.iloc[4] == pytest.approx(_days(EPOCH + timedelta(seconds=1_700_000_000)))


def test_date_to_days_accepts_numeric_yyyymmdd_and_mixed_epoch_units():
    values = pd.Series([20240131, 45200, 1_700_000_000, 42], dtype="int64")
    result = _date_to_days(values)

    assert result.iloc[0] == pytest.approx(_days(datetime(2024, 1, 31, tzinfo=timezone.utc)))
    assert result.iloc[1] == pytest.approx(_days(datetime(2023, 10, 1, tzinfo=timezone.utc)))
    assert result.iloc[2] == pytest.approx(_days(EPOCH + timedelta(seconds=1_700_000_000)))
    assert np.isnan(result.iloc[3])


def test_date_detection_uses_python_datetime_not_pandas_nanosecond_parser():
    frame = pd.DataFrame(
        {
            "event_time": ["0001-08-01", "2024-01-31", "2024-02-01", "2024-02-02"],
            "customer_note": ["first", "second", "third", "fourth"],
        }
    )

    assert is_date_like(frame["event_time"], "event_time")
    assert infer_date_columns(frame) == ["event_time"]


def test_reference_date_formatting_supports_years_outside_pandas_ns_range():
    epoch_days = date_value_to_epoch_days("0001-08-01")

    assert epoch_days_to_iso(epoch_days) == "0001-08-01"
    assert reference_values(
        pd.DataFrame({"event_date": [epoch_days, epoch_days]}),
        date_columns=["event_date"],
    ) == {"event_date": "0001-08-01"}


def test_normalization_exposes_invalid_date_counts_without_exposing_values():
    frame = pd.DataFrame(
        {"event_date": ["2024-01-31", "not a date", None, "2024-02-01"]}
    )

    normalized = normalize_input_features(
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
            "invalid_pct": 33.33,
        }
    ]
    assert normalized["event_date"].isna().sum() == 2


def test_dataset_profile_reports_invalid_date_values_without_sample_values():
    from bankpropensity.data.profiling import profile_dataset

    profile = profile_dataset(
        pd.DataFrame(
            {
                "event_date": [
                    "2024-01-31",
                    "not a date",
                    "2024-02-01",
                    "2024-02-02",
                ],
                "segment": ["a", "b", "a", "b"],
            }
        )
    )

    item = next(column for column in profile["columns"] if column["name"] == "event_date")
    assert item["date_parse"] == {"valid": 3, "invalid": 1}
    assert any("could not be parsed as dates" in warning for warning in profile["warnings"])
    assert any(
        observation["title"] == "Some date values could not be interpreted"
        for observation in profile["observations"]
    )



def test_datetime_parser_rejects_timezone_conversion_overflow():
    from datetime import timedelta

    from bankpropensity.data.dates import datetime_to_epoch_days

    extreme_offset = timezone(timedelta(hours=14))
    value = datetime(1, 1, 1, tzinfo=extreme_offset)

    assert np.isnan(datetime_to_epoch_days(value))
