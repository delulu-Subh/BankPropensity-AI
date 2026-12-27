"""Regression tests for mixed date parsing and numeric date encodings."""

import numpy as np
import pandas as pd

from bankpropensity.modeling.preprocessing import normalize_input_features


def _normalize(values):
    frame = pd.DataFrame({'event_date': values})
    return normalize_input_features(
        frame, numeric=['event_date'], categorical=[], date_columns=['event_date']
    )['event_date']


def test_mixed_valid_date_formats_are_parsed_consistently():
    result = _normalize(['2024-01-01', '01/15/2024', '2024-02-01T12:00:00Z'])
    assert result.notna().all()
    assert result.iloc[0] < result.iloc[1] < result.iloc[2]


def test_excel_serial_and_compact_yyyymmdd_dates_are_supported():
    excel_serial = _normalize([45292])
    compact_date = _normalize([20240115])
    assert np.isfinite(excel_serial.iloc[0])
    assert np.isfinite(compact_date.iloc[0])
    assert compact_date.iloc[0] > excel_serial.iloc[0]


def test_unix_timestamp_seconds_milliseconds_microseconds_and_nanoseconds():
    timestamps = [
        1_704_067_200,
        1_704_067_200_000,
        1_704_067_200_000_000,
        1_704_067_200_000_000_000,
    ]
    results = [_normalize([value]).iloc[0] for value in timestamps]
    assert all(np.isfinite(value) for value in results)
    assert max(results) - min(results) < 0.001


def test_invalid_date_values_remain_missing():
    result = _normalize(['2024-01-01', 'not-a-date', None])
    assert np.isfinite(result.iloc[0])
    assert np.isnan(result.iloc[1])
    assert np.isnan(result.iloc[2])
