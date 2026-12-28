"""Leakage-safe preprocessing pipeline construction."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler


def build_preprocessor(frame: pd.DataFrame) -> tuple[ColumnTransformer, list[str], list[str]]:
    numeric = frame.select_dtypes(include=[np.number, "bool"]).columns.astype(str).tolist()
    categorical = [str(column) for column in frame.columns if str(column) not in numeric]
    transformers: list[tuple[str, Any, list[str]]] = []

    if numeric:
        numeric_pipeline = Pipeline(
            steps=[
                ("imputer", SimpleImputer(strategy="median", keep_empty_features=True)),
                ("scaler", StandardScaler()),
            ]
        )
        transformers.append(("num", numeric_pipeline, numeric))
    if categorical:
        categorical_pipeline = Pipeline(
            steps=[
                ("imputer", SimpleImputer(strategy="most_frequent", keep_empty_features=True)),
                (
                    "onehot",
                    OneHotEncoder(
                        handle_unknown="infrequent_if_exist",
                        min_frequency=5,
                        max_categories=25,
                        sparse_output=False,
                    ),
                ),
            ]
        )
        transformers.append(("cat", categorical_pipeline, categorical))

    if not transformers:
        raise ValueError("No usable predictor columns were found.")
    preprocessor = ColumnTransformer(
        transformers=transformers,
        remainder="drop",
        verbose_feature_names_out=True,
    )
    return preprocessor, numeric, categorical


def _coerce_bool_to_float(value: Any) -> float:
    if pd.isna(value):
        return np.nan
    if isinstance(value, (bool, np.bool_)):
        return 1.0 if bool(value) else 0.0
    if isinstance(value, (int, np.integer)):
        if value in (0, 1):
            return float(value)
        return np.nan
    if isinstance(value, (float, np.floating)):
        if value in (0.0, 1.0):
            return float(value)
        return np.nan
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "y", "t"}:
        return 1.0
    if text in {"false", "0", "no", "n", "f"}:
        return 0.0
    return np.nan


def _date_to_days(series: pd.Series) -> pd.Series:
    """Convert textual dates, Excel serials, and mixed-unit Unix timestamps to UTC epoch days.

    Timestamp units are detected per value so a column containing seconds and
    milliseconds does not silently interpret one unit as the other. Ambiguous small
    numbers outside the Excel serial range are treated as missing.
    """
    values = series.copy()
    parsed = pd.Series(pd.NaT, index=series.index, dtype="datetime64[us, UTC]")

    def _from_epoch(raw: pd.Series) -> pd.Series | None:
        numeric = pd.to_numeric(raw, errors="coerce")
        magnitude = numeric.abs()
        parsed_numeric = pd.Series(
            pd.NaT, index=raw.index, dtype="datetime64[us, UTC]"
        )
        masks = [
            (magnitude >= 1e17, "ns"),
            ((magnitude >= 1e14) & (magnitude < 1e17), "us"),
            ((magnitude >= 1e11) & (magnitude < 1e14), "ms"),
            ((magnitude >= 1e8) & (magnitude < 1e11), "s"),
        ]
        recognized = False
        for mask, unit in masks:
            if bool(mask.any()):
                parsed_numeric.loc[mask] = pd.to_datetime(
                    numeric.loc[mask], unit=unit, errors="coerce", utc=True
                )
                recognized = True
        excel_mask = (numeric >= 20_000) & (numeric <= 80_000)
        if bool(excel_mask.any()):
            parsed_numeric.loc[excel_mask] = pd.to_datetime(
                numeric.loc[excel_mask],
                unit="D",
                origin="1899-12-30",
                errors="coerce",
                utc=True,
            )
            recognized = True
        return parsed_numeric if recognized else None

    if pd.api.types.is_numeric_dtype(values.dtype):
        numeric = pd.to_numeric(values, errors="coerce")
        if pd.api.types.is_integer_dtype(values.dtype) or (
            numeric.dropna().map(lambda value: float(value).is_integer()).all()
            and not numeric.dropna().empty
        ):
            as_text = numeric.round().astype("Int64").astype("string")
            ymd_mask = as_text.str.fullmatch(r"\d{8}", na=False)
            if bool(ymd_mask.any()):
                parsed.loc[ymd_mask] = pd.to_datetime(
                    as_text.loc[ymd_mask], format="%Y%m%d", errors="coerce", utc=True
                )
            remaining = ~ymd_mask
            if bool(remaining.any()):
                epoch = _from_epoch(numeric.loc[remaining])
                if epoch is not None:
                    parsed.loc[remaining] = epoch
        else:
            epoch = _from_epoch(numeric)
            if epoch is not None:
                parsed = epoch
    else:
        text = values.astype("string").str.strip()
        text = text.mask(text == "", pd.NA)
        ymd_mask = text.str.fullmatch(r"\d{8}", na=False)
        if bool(ymd_mask.any()):
            parsed.loc[ymd_mask] = pd.to_datetime(
                text.loc[ymd_mask], format="%Y%m%d", errors="coerce", utc=True
            )

        remaining = text.notna() & ~ymd_mask
        if bool(remaining.any()):
            remaining_values = text.loc[remaining]
            numeric_values = pd.to_numeric(remaining_values, errors="coerce")
            epoch = _from_epoch(numeric_values)
            if epoch is not None:
                parsed.loc[remaining] = epoch
                textual_mask = numeric_values.isna()
                if bool(textual_mask.any()):
                    parsed.loc[textual_mask.index[textual_mask]] = pd.to_datetime(
                        remaining_values.loc[textual_mask],
                        format="mixed",
                        errors="coerce",
                        utc=True,
                    )
            else:
                parsed.loc[remaining] = pd.to_datetime(
                    remaining_values, format="mixed", errors="coerce", utc=True
                )

    microseconds = parsed.astype("int64").to_numpy(dtype=np.float64)
    missing = parsed.isna().to_numpy()
    microseconds[missing] = np.nan
    return pd.Series(
        microseconds / 86_400_000_000.0, index=series.index, dtype=float
    )


def _canonicalize_category(value: Any) -> Any:
    if pd.isna(value):
        return np.nan
    if isinstance(value, (bool, np.bool_)):
        return "true" if bool(value) else "false"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    if isinstance(value, (float, np.floating)):
        if np.isfinite(value) and float(value).is_integer():
            return str(int(value))
        return str(value)
    text = str(value).strip()
    return text if text != "" else np.nan


def normalize_input_features(
    frame: pd.DataFrame,
    numeric: list[str],
    categorical: list[str],
    boolean_columns: list[str] | None = None,
    date_columns: list[str] | None = None,
) -> pd.DataFrame:
    """Align scoring input types with the feature schema learned at training time."""
    bool_set = set(boolean_columns or [])
    date_set = set(date_columns or [])
    normalized = frame.copy()
    for column in numeric:
        if column in date_set:
            normalized[column] = _date_to_days(normalized[column])
        elif column in bool_set:
            normalized[column] = normalized[column].map(_coerce_bool_to_float).astype(float)
        else:
            normalized[column] = pd.to_numeric(normalized[column], errors="coerce")
            normalized[column] = normalized[column].replace([np.inf, -np.inf], np.nan)
    for column in categorical:
        normalized[column] = normalized[column].map(_canonicalize_category).astype(object)
    return normalized


def reference_values(
    frame: pd.DataFrame,
    date_columns: list[str] | None = None,
) -> dict[str, Any]:
    """Training-only typical values used for transparent local sensitivity checks."""
    date_set = set(date_columns or [])
    values: dict[str, Any] = {}
    for column in frame.columns:
        series = frame[column]
        if pd.api.types.is_numeric_dtype(series):
            value = series.median()
            if str(column) in date_set and pd.notna(value):
                try:
                    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
                    converted = epoch + timedelta(days=float(value))
                    value = f"{converted.year:04d}-{converted.month:02d}-{converted.day:02d}"
                except (OverflowError, ValueError):
                    value = None
        else:
            modes = series.mode(dropna=True)
            value = modes.iloc[0] if not modes.empty else None
        if pd.isna(value):
            values[str(column)] = None
        elif hasattr(value, "item"):
            values[str(column)] = value.item()
        else:
            values[str(column)] = value
    return values
