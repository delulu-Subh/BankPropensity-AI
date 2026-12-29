"""Chronological, target-aware time-series forecasting with rolling-origin evaluation."""

from __future__ import annotations

import re
from collections.abc import Callable
from io import BytesIO
from math import isfinite
from typing import Any

import numpy as np
import pandas as pd
from openpyxl import Workbook
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from bankpropensity.data.dates import date_value_to_epoch_days

MIN_HISTORY_PERIODS = 20
MAX_FORECAST_HORIZON = 24
MAX_BACKTEST_FOLDS = 3


def _notify(callback: Callable[[int], None] | None, value: int) -> None:
    if callback is not None:
        callback(max(0, min(100, int(value))))


def _frequency_spec(value: str) -> tuple[str, int]:
    mapping = {
        "D": ("D", 7),
        "W": ("W-SUN", 52),
        "M": ("MS", 12),
    }
    try:
        return mapping[str(value).upper()]
    except KeyError as exc:
        raise ValueError("Choose daily, weekly or monthly forecasting frequency.") from exc


def _aggregate_history(
    frame: pd.DataFrame,
    *,
    date_column: str,
    target_column: str,
    frequency: str,
    aggregation: str,
) -> tuple[pd.Series, dict[str, int]]:
    if date_column not in frame.columns:
        raise ValueError(f"Date column '{date_column}' was not found in the dataset.")
    if target_column not in frame.columns:
        raise ValueError(f"Target column '{target_column}' was not found in the dataset.")
    if date_column == target_column:
        raise ValueError("Date and numeric target columns must be different.")
    if aggregation not in {"sum", "mean", "last"}:
        raise ValueError("Choose sum, mean or last for period aggregation.")

    epoch_days = frame[date_column].map(date_value_to_epoch_days)
    numeric_source = (
        frame[target_column].astype("string")
        .str.strip()
        .str.replace(r"^[£$€₹]\s*", "", regex=True)
        .str.replace(",", "", regex=False)
        .str.replace("%", "", regex=False)
    )
    numeric_target = pd.to_numeric(numeric_source, errors="coerce").replace(
        [np.inf, -np.inf],
        np.nan,
    )
    valid_dates = np.isfinite(epoch_days.to_numpy(dtype=float))
    valid_target = numeric_target.notna().to_numpy()
    valid = valid_dates & valid_target
    invalid_dates = int((~valid_dates).sum())
    invalid_targets = int((valid_dates & ~valid_target).sum())
    if int(valid.sum()) < MIN_HISTORY_PERIODS:
        raise ValueError(
            f"Forecasting needs at least {MIN_HISTORY_PERIODS} rows with valid dates "
            "and numeric target values."
        )

    try:
        timestamps = pd.to_datetime(
            epoch_days.loc[valid],
            unit="D",
            origin="unix",
            utc=True,
            errors="raise",
        ).dt.tz_convert(None)
    except (OverflowError, TypeError, ValueError, pd.errors.OutOfBoundsDatetime) as exc:
        raise ValueError(
            "Forecast dates must fall within Pandas' supported time-series range "
            "(approximately 1677–2262)."
        ) from exc

    observations = pd.DataFrame(
        {
            "timestamp": timestamps.to_numpy(),
            "value": numeric_target.loc[valid].to_numpy(dtype=float),
            "source_order": np.flatnonzero(valid),
        }
    ).sort_values(["timestamp", "source_order"], kind="mergesort")
    series = observations.set_index("timestamp")["value"]
    pandas_frequency, _ = _frequency_spec(frequency)
    resampler = series.resample(pandas_frequency)
    if aggregation == "sum":
        aggregated = resampler.sum(min_count=1)
    elif aggregation == "mean":
        aggregated = resampler.mean()
    else:
        aggregated = resampler.last()

    if aggregated.empty:
        raise ValueError("No time periods remain after date aggregation.")
    missing_mask = aggregated.isna().to_numpy()
    missing_positions = np.flatnonzero(missing_mask).astype(int).tolist()
    missing_periods = int(len(missing_positions))
    if missing_periods:
        # Only short interior gaps are interpolated. Long gaps are not silently
        # fabricated, and the final/initial observations are never extrapolated.
        filled = aggregated.interpolate(
            method="time",
            limit=2,
            limit_area="inside",
        )
        if filled.isna().any():
            raise ValueError(
                "The aggregated series contains long or edge gaps. Fill or remove "
                "those periods before forecasting; only gaps of up to two periods "
                "between observed values are interpolated automatically."
            )
        aggregated = filled.astype(float)

    if not np.isfinite(aggregated.to_numpy(dtype=float)).all():
        raise ValueError("The aggregated target contains non-finite values.")
    if len(aggregated) < MIN_HISTORY_PERIODS:
        raise ValueError(
            f"Forecasting needs at least {MIN_HISTORY_PERIODS} periods after aggregation."
        )

    diagnostics = {
        "valid_rows": int(valid.sum()),
        "invalid_date_rows": invalid_dates,
        "invalid_target_rows": invalid_targets,
        "periods": int(len(aggregated)),
        "imputed_periods": missing_periods,
        "imputed_period_positions": missing_positions,
    }
    return aggregated.astype(float), diagnostics


def validate_time_series_history(
    frame: pd.DataFrame,
    *,
    date_column: str,
    target_column: str,
    frequency: str,
    aggregation: str,
) -> dict[str, int]:
    """Validate forecast history without fitting models or generating an export.

    This is safe to call synchronously during upload planning and forecast submission.
    It enforces the same row, aggregation, gap, and period rules used by the worker,
    preventing jobs that are guaranteed to fail during the expensive modelling stage.
    """
    if frame.empty:
        raise ValueError("The dataset contains no records.")
    if frame.columns.duplicated().any():
        raise ValueError("Dataset columns must be unique before forecasting.")
    history, diagnostics = _aggregate_history(
        frame,
        date_column=date_column,
        target_column=target_column,
        frequency=frequency,
        aggregation=aggregation,
    )
    if len(history) < MIN_HISTORY_PERIODS:
        raise ValueError(
            f"Forecasting requires at least {MIN_HISTORY_PERIODS} aggregated periods."
        )
    # At 20 periods the three expanding-window folds have at least one test period
    # each and enough observations for the non-seasonal autoregression baseline.
    return diagnostics


def _season_length(frequency: str) -> int:
    return _frequency_spec(frequency)[1]


def _metrics(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float]:
    errors = np.asarray(predicted, dtype=float) - np.asarray(actual, dtype=float)
    mae = float(np.mean(np.abs(errors)))
    rmse = float(np.sqrt(np.mean(np.square(errors))))
    denominator = np.abs(actual) + np.abs(predicted)
    smape_values = np.divide(
        2.0 * np.abs(errors),
        denominator,
        out=np.zeros_like(errors, dtype=float),
        where=denominator > 1e-12,
    )
    return {
        "mae": mae,
        "rmse": rmse,
        "smape_pct": float(np.mean(smape_values) * 100.0),
    }


def _lag_set(history_length: int, season_length: int) -> list[int]:
    candidates = [1, 2, 3]
    if season_length >= 2 and season_length <= max(6, history_length // 3):
        candidates.append(season_length)
    return sorted(set(lag for lag in candidates if lag < history_length))


def _regression_features(
    values: list[float],
    index: int,
    lags: list[int],
    season_length: int,
) -> list[float]:
    features = [float(values[index - lag]) for lag in lags]
    angle = 2.0 * np.pi * (index % season_length) / season_length
    features.extend(
        [
            float(index),
            float(np.sin(angle)),
            float(np.cos(angle)),
        ]
    )
    return features


def _ridge_forecast(
    history: np.ndarray,
    horizon: int,
    season_length: int,
) -> np.ndarray:
    values = [float(value) for value in history]
    lags = _lag_set(len(values), season_length)
    max_lag = max(lags)
    features = [
        _regression_features(values, index, lags, season_length)
        for index in range(max_lag, len(values))
    ]
    targets = values[max_lag:]
    if len(targets) < 8:
        raise ValueError("Not enough historical observations to fit autoregression.")

    estimator = make_pipeline(
        StandardScaler(),
        Ridge(alpha=2.0),
    )
    estimator.fit(np.asarray(features, dtype=float), np.asarray(targets, dtype=float))

    predictions: list[float] = []
    for _ in range(horizon):
        index = len(values)
        feature_row = np.asarray(
            [_regression_features(values, index, lags, season_length)],
            dtype=float,
        )
        prediction = float(estimator.predict(feature_row)[0])
        if not isfinite(prediction):
            raise ValueError("Autoregressive forecasting produced a non-finite value.")
        predictions.append(prediction)
        values.append(prediction)
    return np.asarray(predictions, dtype=float)


def _seasonal_naive_forecast(
    history: np.ndarray,
    horizon: int,
    season_length: int,
) -> np.ndarray:
    if len(history) < 2 * season_length:
        raise ValueError("Not enough observations for a seasonal-naive baseline.")
    pattern = np.asarray(history[-season_length:], dtype=float)
    return np.resize(pattern, horizon)


def _forecast_candidate(
    name: str,
    history: np.ndarray,
    horizon: int,
    season_length: int,
) -> np.ndarray:
    if name == "Last value baseline":
        return np.full(horizon, float(history[-1]), dtype=float)
    if name == "Seasonal naive baseline":
        return _seasonal_naive_forecast(history, horizon, season_length)
    if name == "Ridge autoregression":
        return _ridge_forecast(history, horizon, season_length)
    raise ValueError(f"Unsupported forecasting candidate: {name}")


def _backtest(
    values: np.ndarray,
    *,
    horizon: int,
    season_length: int,
    progress_callback: Callable[[int], None] | None,
) -> tuple[str, pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    min_training = max(12, int(np.ceil(len(values) * 0.5)))
    fold_horizon = min(
        horizon,
        max(1, (len(values) - min_training) // MAX_BACKTEST_FOLDS),
    )
    if fold_horizon < 1:
        raise ValueError(
            "Not enough history for three expanding-window backtests. "
            "Add more periods or reduce the forecast horizon."
        )

    first_origin = len(values) - MAX_BACKTEST_FOLDS * fold_horizon
    origins = [
        first_origin + fold * fold_horizon
        for fold in range(MAX_BACKTEST_FOLDS)
    ]
    candidate_names = ["Last value baseline", "Ridge autoregression"]
    if all(origin >= 2 * season_length for origin in origins):
        candidate_names.append("Seasonal naive baseline")

    metrics_by_candidate: dict[str, list[dict[str, float]]] = {
        name: [] for name in candidate_names
    }
    rows: list[dict[str, Any]] = []
    residuals_by_candidate: dict[str, list[float]] = {
        name: [] for name in candidate_names
    }

    for fold_index, origin in enumerate(origins):
        training = values[:origin]
        actual = values[origin : origin + fold_horizon]
        for candidate in candidate_names:
            predicted = _forecast_candidate(
                candidate,
                training,
                len(actual),
                season_length,
            )
            metrics_by_candidate[candidate].append(_metrics(actual, predicted))
            residuals_by_candidate[candidate].extend(
                (actual - predicted).astype(float).tolist()
            )
            for step, (actual_value, prediction) in enumerate(zip(actual, predicted, strict=True)):
                rows.append(
                    {
                        "fold": fold_index + 1,
                        "method": candidate,
                        "step": step + 1,
                        "actual": float(actual_value),
                        "prediction": float(prediction),
                        "residual": float(actual_value - prediction),
                    }
                )
        _notify(
            progress_callback,
            25 + int(45 * (fold_index + 1) / MAX_BACKTEST_FOLDS),
        )

    comparison_rows = []
    for candidate, fold_metrics in metrics_by_candidate.items():
        comparison_rows.append(
            {
                "method": candidate,
                "mae": float(np.mean([item["mae"] for item in fold_metrics])),
                "rmse": float(np.mean([item["rmse"] for item in fold_metrics])),
                "smape_pct": float(
                    np.mean([item["smape_pct"] for item in fold_metrics])
                ),
                "backtest_folds": len(fold_metrics),
            }
        )
    comparison = pd.DataFrame(comparison_rows).sort_values(
        ["mae", "rmse", "method"],
        kind="mergesort",
    )
    champion = str(comparison.iloc[0]["method"])
    champion_rows = pd.DataFrame(
        [row for row in rows if row["method"] == champion]
    )
    residuals = np.asarray(residuals_by_candidate[champion], dtype=float)
    metrics = {
        "mae": float(comparison.iloc[0]["mae"]),
        "rmse": float(comparison.iloc[0]["rmse"]),
        "smape_pct": float(comparison.iloc[0]["smape_pct"]),
        "backtest_folds": MAX_BACKTEST_FOLDS,
        "backtest_points": int(len(champion_rows)),
        "fold_horizon": int(fold_horizon),
        "baseline_mae": float(
            comparison.loc[
                comparison["method"] == "Last value baseline",
                "mae",
            ].iloc[0]
        ),
    }
    return champion, champion_rows, comparison, {
        **metrics,
        "residuals": residuals,
    }


def _future_index(
    history_index: pd.DatetimeIndex,
    frequency: str,
    horizon: int,
) -> pd.DatetimeIndex:
    last = history_index[-1]
    if frequency == "D":
        start = last + pd.Timedelta(days=1)
    elif frequency == "W":
        start = last + pd.offsets.Week(weekday=6)
    else:
        start = last + pd.offsets.MonthBegin(1)
    pandas_frequency, _ = _frequency_spec(frequency)
    return pd.date_range(start=start, periods=horizon, freq=pandas_frequency)


def _safe_excel_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if pd.isna(value):
        return None
    if isinstance(value, (float, np.floating)) and not isfinite(float(value)):
        return None
    if isinstance(value, str):
        value = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", value)
        if value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
            return "'" + value
    if hasattr(value, "to_pydatetime"):
        return value.to_pydatetime()
    return value


def _append_frame(sheet: Any, frame: pd.DataFrame) -> None:
    sheet.append([_safe_excel_value(value) for value in frame.columns])
    for row in frame.itertuples(index=False, name=None):
        sheet.append([_safe_excel_value(value) for value in row])


def _workbook_bytes(
    summary: dict[str, Any],
    history: pd.DataFrame,
    backtest: pd.DataFrame,
    comparison: pd.DataFrame,
    forecast: pd.DataFrame,
) -> bytes:
    workbook = Workbook(write_only=True)
    overview = workbook.create_sheet("Overview")
    for row in [
        ("BankPropensity AI", "Time-series forecast"),
        ("Selected method", summary["selected_method"]),
        ("Date field", summary["date_column"]),
        ("Target field", summary["target_column"]),
        ("Frequency", summary["frequency_label"]),
        ("Aggregation", summary["aggregation"]),
        ("Forecast horizon", summary["horizon"]),
        ("Observed periods", summary["observed_periods"]),
        ("Interpolated periods", summary["imputed_periods"]),
        ("Invalid date rows", summary["invalid_date_rows"]),
        ("Invalid target rows", summary["invalid_target_rows"]),
        ("Rolling-origin folds", summary["backtest_folds"]),
        ("Backtest MAE", summary["mae"]),
        ("Backtest RMSE", summary["rmse"]),
        ("Backtest sMAPE (%)", summary["smape_pct"]),
        ("Last-value baseline MAE", summary["baseline_mae"]),
        (
            "Interval method",
            "Empirical absolute backtest residual quantiles widened by square-root horizon; "
            "illustrative ranges, not guaranteed coverage.",
        ),
    ]:
        overview.append([_safe_excel_value(value) for value in row])

    _append_frame(workbook.create_sheet("Historical Series"), history)
    _append_frame(workbook.create_sheet("Backtest"), backtest)
    _append_frame(workbook.create_sheet("Model Comparison"), comparison)
    _append_frame(workbook.create_sheet("Forecast"), forecast)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def run_time_series_forecast(
    frame: pd.DataFrame,
    *,
    date_column: str,
    target_column: str,
    frequency: str,
    aggregation: str,
    horizon: int,
    progress_callback: Callable[[int], None] | None = None,
) -> tuple[dict[str, Any], bytes]:
    """Aggregate a univariate series, compare chronological candidates, and forecast periods."""
    if frame.empty:
        raise ValueError("The dataset contains no records.")
    if frame.columns.duplicated().any():
        raise ValueError("Dataset columns must be unique before forecasting.")
    if not 1 <= int(horizon) <= MAX_FORECAST_HORIZON:
        raise ValueError(
            f"Forecast horizon must be between 1 and {MAX_FORECAST_HORIZON} periods."
        )
    frequency = str(frequency).upper()
    aggregation = str(aggregation).lower()
    _, season_length = _frequency_spec(frequency)

    _notify(progress_callback, 5)
    history, diagnostics = _aggregate_history(
        frame,
        date_column=date_column,
        target_column=target_column,
        frequency=frequency,
        aggregation=aggregation,
    )
    values = history.to_numpy(dtype=float)
    if len(values) < MIN_HISTORY_PERIODS:
        raise ValueError(
            f"Forecasting requires at least {MIN_HISTORY_PERIODS} aggregated periods."
        )
    _notify(progress_callback, 20)

    champion, backtest, comparison, backtest_metrics = _backtest(
        values,
        horizon=int(horizon),
        season_length=season_length,
        progress_callback=progress_callback,
    )
    residuals = np.abs(backtest_metrics.pop("residuals"))
    forecast_values = _forecast_candidate(
        champion,
        values,
        int(horizon),
        season_length,
    )
    _notify(progress_callback, 82)

    lower_80 = float(np.quantile(residuals, 0.80))
    lower_95 = float(np.quantile(residuals, 0.95))
    future_dates = _future_index(history.index, frequency, int(horizon))
    steps = np.sqrt(np.arange(1, int(horizon) + 1, dtype=float))
    forecast = pd.DataFrame(
        {
            "timestamp": future_dates,
            "forecast": forecast_values,
            "lower_80": forecast_values - lower_80 * steps,
            "upper_80": forecast_values + lower_80 * steps,
            "lower_95": forecast_values - lower_95 * steps,
            "upper_95": forecast_values + lower_95 * steps,
        }
    )
    imputed_positions = set(diagnostics["imputed_period_positions"])
    history_frame = pd.DataFrame(
        {
            "timestamp": history.index,
            "observed_or_imputed": values,
            "was_interpolated": [
                index in imputed_positions for index in range(len(history))
            ],
        }
    )

    summary = {
        "selected_method": champion,
        "date_column": str(date_column),
        "target_column": str(target_column),
        "frequency": str(frequency),
        "frequency_label": {"D": "Daily", "W": "Weekly", "M": "Monthly"}[frequency],
        "aggregation": str(aggregation),
        "horizon": int(horizon),
        "observed_periods": int(diagnostics["periods"] - diagnostics["imputed_periods"]),
        "periods_after_aggregation": int(diagnostics["periods"]),
        "imputed_periods": int(diagnostics["imputed_periods"]),
        "invalid_date_rows": int(diagnostics["invalid_date_rows"]),
        "invalid_target_rows": int(diagnostics["invalid_target_rows"]),
        "valid_source_rows": int(diagnostics["valid_rows"]),
        "backtest_folds": int(backtest_metrics["backtest_folds"]),
        "backtest_points": int(backtest_metrics["backtest_points"]),
        "fold_horizon": int(backtest_metrics["fold_horizon"]),
        "mae": round(float(backtest_metrics["mae"]), 6),
        "rmse": round(float(backtest_metrics["rmse"]), 6),
        "smape_pct": round(float(backtest_metrics["smape_pct"]), 4),
        "baseline_mae": round(float(backtest_metrics["baseline_mae"]), 6),
        "interval_method": (
            "Empirical absolute backtest residual quantiles widened by square-root horizon; "
            "not a guaranteed coverage interval."
        ),
    }
    workbook = _workbook_bytes(
        summary,
        history_frame,
        backtest,
        comparison,
        forecast,
    )
    _notify(progress_callback, 100)
    return summary, workbook
