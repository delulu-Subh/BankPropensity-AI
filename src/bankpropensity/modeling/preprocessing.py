"""Leakage-safe preprocessing pipeline construction."""

from __future__ import annotations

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
    """Convert mixed date text and common numeric date encodings to UTC epoch days."""
    numeric = pd.to_numeric(series, errors="coerce")
    non_missing_count = int(series.notna().sum())
    numeric_count = int(numeric.notna().sum())
    parsed = None

    # Numeric date columns are ambiguous without a declared unit. Support common
    # CSV/Excel conventions: YYYYMMDD, Excel serial days, and Unix s/ms/us/ns.
    if non_missing_count and numeric_count == non_missing_count:
        values = numeric.dropna()
        magnitude = float(values.abs().median()) if not values.empty else 0.0
        if 1e7 <= magnitude < 1e8 and bool(np.allclose(values, np.round(values))):
            date_text = numeric.round().astype("Int64").astype("string")
            parsed = pd.to_datetime(
                date_text, format="%Y%m%d", errors="coerce", utc=True
            )
        else:
            unit = None
            origin = "unix"
            if magnitude >= 1e17:
                unit = "ns"
            elif magnitude >= 1e14:
                unit = "us"
            elif magnitude >= 1e11:
                unit = "ms"
            elif magnitude >= 1e8:
                unit = "s"
            elif 0 <= magnitude <= 2_958_465:
                unit = "D"
                origin = "1899-12-30"
            if unit is not None:
                parsed = pd.to_datetime(
                    numeric, unit=unit, origin=origin, errors="coerce", utc=True
                )

    if parsed is None:
        # Pandas' mixed parser avoids inferring one format from the first row,
        # which can otherwise turn later valid formats into NaT.
        parsed = pd.to_datetime(
            series, format="mixed", errors="coerce", utc=True
        )

    nanoseconds = parsed.astype("int64").to_numpy(dtype=np.float64)
    missing = parsed.isna().to_numpy()
    nanoseconds[missing] = np.nan
    return pd.Series(
        nanoseconds / 86_400_000_000_000.0,
        index=series.index,
        dtype=float,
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
                value = pd.to_datetime(float(value), unit="D", origin="unix", utc=True).strftime(
                    "%Y-%m-%d"
                )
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
