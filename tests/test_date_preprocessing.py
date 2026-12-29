"""Regression tests for month categories and range-safe date preprocessing."""

from __future__ import annotations

import numpy as np
import pandas as pd

from bankpropensity.data.column_detection import infer_date_columns, is_date_like
from bankpropensity.data.dates import date_value_to_epoch_days, epoch_days_to_iso
from bankpropensity.modeling.preprocessing import (
    _date_to_days,
    normalize_input_features,
    reference_values,
)


def test_month_names_with_unknown_values_remain_categorical_even_in_date_named_columns():
    values = pd.Series(
        [
            "jan", "feb", "mar", "apr", "may", "jun",
            "jul", "aug", "sep", "oct", "nov", "dec", "unknown",
        ]
    )
    assert not is_date_like(values, "campaign_date")


def test_month_names_and_numeric_month_codes_remain_categories():
    names = pd.Series(
        ["Jan", "FEB", "mar.", "Apr", "May", "Jun", "Jul", "Aug",
         "Sep", "Sept", "Oct", "Nov", "Dec"],
        name="month",
    )
    numeric = pd.Series([f"{month:02d}" for month in range(1, 13)], name="month")

    assert not is_date_like(names, "month")
    assert not is_date_like(numeric, "month")
    assert infer_date_columns(pd.DataFrame({"month": names})) == []
    assert np.isnan(_date_to_days(names).to_numpy()).all()
    assert np.isnan(_date_to_days(numeric).to_numpy()).all()


def test_month_year_and_real_calendar_dates_are_still_parseable():
    assert np.isfinite(date_value_to_epoch_days("Aug 2024"))
    assert np.isfinite(date_value_to_epoch_days("Sept 2024"))
    dates = pd.Series(["2024-01-01", "2024-01-02", "2024-01-03"], name="opened_at")
    assert is_date_like(dates, "opened_at")
    assert infer_date_columns(pd.DataFrame({"opened_at": dates})) == ["opened_at"]


def test_date_conversion_handles_ancient_dates_and_rejects_ambiguous_short_years():
    values = pd.Series(
        [
            "2024-08-01", "0001-08-01", "20240103", "1704326400",
            "1704412800000", "1-08-01", "not-a-date", None,
        ],
        name="opened_at",
    )
    converted = _date_to_days(values)

    assert converted.dtype == float
    assert np.isfinite(converted.iloc[:5]).all()
    assert converted.iloc[1] < -700_000
    assert np.isnan(converted.iloc[5])
    assert np.isnan(converted.iloc[6])
    assert np.isnan(converted.iloc[7])
    assert np.isnan(date_value_to_epoch_days("1-08-01"))


def test_epoch_day_reference_formatting_supports_year_one_dates():
    epoch_days = date_value_to_epoch_days("0001-08-01")
    assert epoch_days_to_iso(epoch_days) == "0001-08-01"
    values = pd.Series([epoch_days, epoch_days], name="opened_at")
    assert reference_values(
        pd.DataFrame({"opened_at": values}), date_columns=["opened_at"]
    ) == {"opened_at": "0001-08-01"}


def test_normalization_keeps_malformed_dates_as_missing_without_crashing():
    frame = pd.DataFrame({"opened_at": ["2024-01-01", "1-08-01", "2024-01-03", None]})
    normalized = normalize_input_features(
        frame, numeric=["opened_at"], categorical=[], date_columns=["opened_at"]
    )

    assert normalized["opened_at"].notna().sum() == 2
    assert normalized["opened_at"].isna().sum() == 2
