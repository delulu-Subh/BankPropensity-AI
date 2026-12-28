"""Regression tests for robust mixed-format date feature normalization."""

from __future__ import annotations

import numpy as np
import pandas as pd

from bankpropensity.data.column_detection import infer_date_columns, is_date_like
from bankpropensity.modeling.preprocessing import (
    _date_to_days,
    normalize_input_features,
    reference_values,
)


def test_date_to_days_handles_short_year_and_out_of_range_dates():
    # Pandas releases can interpret this short form differently. Regardless of
    # interpretation, it must not crash when the inferred year is outside ns range.
    values = _date_to_days(
        pd.Series(["1-08-01", "2024-08-01", "not-a-date"], name="opened_at")
    )

    assert values.dtype == float
    assert len(values) == 3
    assert np.isfinite(values.iloc[1])
    assert pd.isna(values.iloc[2])


def test_date_normalization_and_reference_values_support_ancient_dates():
    values = _date_to_days(pd.Series(["0001-08-01"], name="opened_at"))
    normalized = normalize_input_features(
        pd.DataFrame({"opened_at": ["0001-08-01"]}),
        numeric=["opened_at"],
        categorical=[],
        date_columns=["opened_at"],
    )

    assert list(normalized.columns) == ["opened_at"]
    assert normalized["opened_at"].dtype == float
    # Older Pandas versions coerce out-of-ns-range text dates to NaT; newer
    # versions may preserve them at microsecond resolution. Both are supported.
    if pd.notna(values.iloc[0]):
        assert np.isfinite(normalized["opened_at"].iloc[0])
        references = reference_values(
            pd.DataFrame({"opened_at": values}),
            date_columns=["opened_at"],
        )
        assert references["opened_at"] == "0001-08-01"


def test_reference_values_formats_normal_dates_after_epoch_day_conversion():
    values = _date_to_days(pd.Series(["2024-08-01"], name="opened_at"))
    references = reference_values(
        pd.DataFrame({"opened_at": values}),
        date_columns=["opened_at"],
    )
    assert references["opened_at"] == "2024-08-01"

def test_date_to_days_preserves_epoch_and_excel_serial_units():
    epoch_days = _date_to_days(
        pd.Series([1_700_000_000, 1_700_000_000_000, 1_700_000_000_000_000])
    )
    assert np.allclose(epoch_days.to_numpy(), np.repeat(epoch_days.iloc[0], 3))

    excel_days = _date_to_days(pd.Series([45_292]))
    assert excel_days.iloc[0] == 19_723.0



def test_month_names_are_categorical_not_ancient_dates():
    months = pd.Series(
        [
            "jan", "feb", "mar", "apr", "may", "jun",
            "jul", "aug", "sep", "oct", "nov", "dec",
        ],
        name="month",
    )
    frame = pd.DataFrame({"month": months})

    assert not is_date_like(months, "month")
    assert infer_date_columns(frame) == []


def test_month_number_labels_remain_categorical_for_month_column():
    months = pd.Series([f"{month:02d}" for month in range(1, 13)], name="month")
    assert not is_date_like(months, "month")


def test_calendar_dates_are_still_detected_as_dates():
    dates = pd.Series(
        ["2024-01-01", "2024-02-01", "2024-03-01"],
        name="opened_at",
    )
    assert is_date_like(dates, "opened_at")
