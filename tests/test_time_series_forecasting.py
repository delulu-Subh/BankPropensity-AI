from datetime import date, timedelta
from io import BytesIO

import numpy as np
import pandas as pd
import pytest
from openpyxl import load_workbook


def _daily_series(rows: int = 100) -> pd.DataFrame:
    index = np.arange(rows, dtype=float)
    values = (
        120.0
        + 0.85 * index
        + 14.0 * np.sin(2.0 * np.pi * index / 7.0)
        + 2.0 * np.cos(2.0 * np.pi * index / 30.0)
    )
    start = date(2025, 1, 1)
    return pd.DataFrame(
        {
            "event_date": [(start + timedelta(days=int(i))).isoformat() for i in index],
            "sales": values,
            "region": np.where(index % 2 == 0, "north", "south"),
        }
    )


def test_forecast_uses_rolling_origin_backtests_and_exports_future_intervals():
    from bankpropensity.modeling.forecasting import run_time_series_forecast

    frame = _daily_series()
    progress: list[int] = []
    summary, payload = run_time_series_forecast(
        frame,
        date_column="event_date",
        target_column="sales",
        frequency="D",
        aggregation="sum",
        horizon=14,
        progress_callback=progress.append,
    )

    assert summary["selected_method"] in {
        "Last value baseline",
        "Ridge autoregression",
        "Seasonal naive baseline",
    }
    assert summary["date_column"] == "event_date"
    assert summary["target_column"] == "sales"
    assert summary["frequency"] == "D"
    assert summary["horizon"] == 14
    assert summary["backtest_folds"] == 3
    assert summary["backtest_points"] >= 3
    assert np.isfinite(summary["mae"])
    assert np.isfinite(summary["rmse"])
    assert np.isfinite(summary["smape_pct"])
    assert summary["baseline_mae"] >= 0
    assert progress == sorted(progress)
    assert progress[-1] == 100

    workbook = load_workbook(BytesIO(payload), read_only=True, data_only=True)
    assert workbook.sheetnames == [
        "Overview",
        "Historical Series",
        "Backtest",
        "Model Comparison",
        "Forecast",
    ]
    forecast_rows = list(workbook["Forecast"].iter_rows(values_only=True))
    assert len(forecast_rows) == 15
    header = forecast_rows[0]
    assert header == (
        "timestamp",
        "forecast",
        "lower_80",
        "upper_80",
        "lower_95",
        "upper_95",
    )
    first_forecast = forecast_rows[1]
    assert first_forecast[0] > pd.Timestamp(frame["event_date"].max()).to_pydatetime()
    assert first_forecast[4] <= first_forecast[2] <= first_forecast[1]
    assert first_forecast[1] <= first_forecast[3] <= first_forecast[5]


def test_forecast_interpolates_only_short_interior_gaps_and_reports_them():
    from bankpropensity.modeling.forecasting import run_time_series_forecast

    frame = _daily_series(60).drop(index=[20, 21]).reset_index(drop=True)
    summary, payload = run_time_series_forecast(
        frame,
        date_column="event_date",
        target_column="sales",
        frequency="D",
        aggregation="mean",
        horizon=7,
    )

    assert summary["imputed_periods"] == 2
    assert summary["observed_periods"] == 58
    workbook = load_workbook(BytesIO(payload), read_only=True, data_only=True)
    history = list(workbook["Historical Series"].iter_rows(values_only=True))
    assert len(history) == 61
    header = history[0]
    assert "was_interpolated" in header
    flag_index = header.index("was_interpolated")
    assert sum(bool(row[flag_index]) for row in history[1:]) == 2


def test_forecast_aggregates_duplicate_dates_using_the_selected_operation():
    from bankpropensity.modeling.forecasting import _aggregate_history

    frame = _daily_series(45)
    duplicate = frame.iloc[[0]].copy()
    duplicate["sales"] = 100.0
    doubled = pd.concat([frame, duplicate], ignore_index=True)

    mean_history, _ = _aggregate_history(
        doubled,
        date_column="event_date",
        target_column="sales",
        frequency="D",
        aggregation="mean",
    )
    sum_history, _ = _aggregate_history(
        doubled,
        date_column="event_date",
        target_column="sales",
        frequency="D",
        aggregation="sum",
    )

    original_first_value = float(frame.iloc[0]["sales"])
    assert mean_history.iloc[0] == pytest.approx((original_first_value + 100.0) / 2.0)
    assert sum_history.iloc[0] == pytest.approx(original_first_value + 100.0)


def test_forecast_rejects_long_internal_gaps_instead_of_fabricating_history():
    from bankpropensity.modeling.forecasting import run_time_series_forecast

    frame = _daily_series(60).drop(index=[20, 21, 22, 23]).reset_index(drop=True)
    with pytest.raises(ValueError, match="long or edge gaps"):
        run_time_series_forecast(
            frame,
            date_column="event_date",
            target_column="sales",
            frequency="D",
            aggregation="mean",
            horizon=5,
        )


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"frequency": "Q"}, "daily, weekly or monthly"),
        ({"horizon": 0}, "between 1 and 24"),
        ({"horizon": 25}, "between 1 and 24"),
        ({"aggregation": "median"}, "sum, mean or last"),
    ],
)
def test_forecast_rejects_invalid_frequency_horizon_and_aggregation(options, message):
    from bankpropensity.modeling.forecasting import run_time_series_forecast

    parameters = {
        "date_column": "event_date",
        "target_column": "sales",
        "frequency": "D",
        "aggregation": "mean",
        "horizon": 5,
    }
    parameters.update(options)
    with pytest.raises(ValueError, match=message):
        run_time_series_forecast(_daily_series(), **parameters)


def test_forecast_rejects_insufficient_history_and_non_numeric_target():
    from bankpropensity.modeling.forecasting import run_time_series_forecast

    with pytest.raises(ValueError, match="at least 20 rows"):
        run_time_series_forecast(
            _daily_series(15),
            date_column="event_date",
            target_column="sales",
            frequency="D",
            aggregation="sum",
            horizon=3,
        )

    frame = _daily_series()
    frame["label"] = "high"
    with pytest.raises(ValueError, match="valid dates and numeric target"):
        run_time_series_forecast(
            frame,
            date_column="event_date",
            target_column="label",
            frequency="D",
            aggregation="sum",
            horizon=3,
        )


def test_monthly_forecast_uses_next_month_start_and_monthly_backtest():
    from bankpropensity.modeling.forecasting import run_time_series_forecast

    dates = pd.date_range("2022-01-01", periods=36, freq="MS")
    frame = pd.DataFrame(
        {
            "month": dates.strftime("%Y-%m-%d"),
            "revenue": 1000.0 + np.arange(36) * 15.0,
        }
    )
    summary, payload = run_time_series_forecast(
        frame,
        date_column="month",
        target_column="revenue",
        frequency="M",
        aggregation="sum",
        horizon=4,
    )

    assert summary["frequency_label"] == "Monthly"
    workbook = load_workbook(BytesIO(payload), read_only=True, data_only=True)
    forecast_rows = list(workbook["Forecast"].iter_rows(values_only=True))
    assert forecast_rows[1][0].date() == date(2025, 1, 1)
    assert len(forecast_rows) == 5
