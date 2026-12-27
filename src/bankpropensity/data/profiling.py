"""Privacy-preserving descriptive profiling for uploaded tabular datasets."""

from __future__ import annotations

import math
import re
from typing import Any

import numpy as np
import pandas as pd

SENSITIVE_PATTERN = re.compile(
    r"(?:^|[_\W])(age|gender|sex|race|ethnicity|religion|caste|disability|"
    r"nationality|marital|pregnancy|health)(?:$|[_\W])",
    re.I,
)
POST_OUTCOME_TERMS = {"duration", "call_duration", "result_after_call", "subscription_status"}
ID_PATTERN = re.compile(r"(^id$|_id$|^id_|customer.?number|account.?number|record.?number)", re.I)


def _json_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (float, np.floating)) and not math.isfinite(float(value)):
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, (pd.Timestamp,)):
        return value.isoformat()
    return str(value) if not isinstance(value, (str, int, float, bool)) else value


def _binary_target_candidates(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Precompute valid binary target candidates so dataset GETs never reload the CSV."""
    candidates: list[dict[str, Any]] = []
    for column in frame.columns:
        series = frame[column]
        if series.isna().any():
            continue
        counts = series.astype(str).value_counts()
        if len(counts) == 2 and int(counts.min()) >= 10:
            candidates.append({"name": str(column), "classes": sorted(counts.index.tolist())})
    return candidates


def profile_dataset(frame: pd.DataFrame) -> dict[str, Any]:
    """Return aggregate statistics only; never persist customer-level values."""
    if frame.empty:
        raise ValueError("Cannot profile an empty dataset.")

    row_count, column_count = frame.shape
    missing_total = int(frame.isna().sum().sum())
    columns: list[dict[str, Any]] = []
    warnings: list[str] = []
    numeric_columns = frame.select_dtypes(include=[np.number]).columns.tolist()
    categorical_columns = [column for column in frame.columns if column not in numeric_columns]

    for column in frame.columns:
        series = frame[column]
        unique_count = int(series.nunique(dropna=True))
        missing_count = int(series.isna().sum())
        item: dict[str, Any] = {
            "name": str(column),
            "dtype": str(series.dtype),
            "missing": missing_count,
            "missing_pct": round(100.0 * missing_count / row_count, 2),
            "unique": unique_count,
            "unique_pct": round(100.0 * unique_count / row_count, 2),
        }

        lowered = str(column).lower()
        sensitive_field = bool(SENSITIVE_PATTERN.search(str(column)))
        identifier_field = (
            bool(ID_PATTERN.search(str(column))) or unique_count / max(row_count, 1) > 0.98
        )

        if column in numeric_columns:
            if sensitive_field or identifier_field:
                # Suppress even aggregates for sensitive/identifier-like fields.
                item["summary"] = None
            else:
                numeric = pd.to_numeric(series, errors="coerce")
                item["summary"] = {
                    "mean": _json_value(numeric.mean()),
                    "std": _json_value(numeric.std()),
                    "min": _json_value(numeric.min()),
                    "median": _json_value(numeric.median()),
                    "max": _json_value(numeric.max()),
                }
        elif sensitive_field or identifier_field:
            item["top_values"] = []
        else:
            # Counts are retained, category labels are omitted to avoid persisting
            # names, rare labels, free text or other customer-identifying values.
            counts = series.astype("string").fillna("<missing>").value_counts().head(5)
            item["top_values"] = [{"count": int(count)} for count in counts.values]

        item["sensitive"] = sensitive_field
        item["identifier_like"] = identifier_field
        columns.append(item)

        if sensitive_field:
            warnings.append(
                f"'{column}' may contain sensitive or protected information. Review legal basis, "
                "fairness implications, and whether it is appropriate to use before modelling."
            )
        if identifier_field:
            warnings.append(
                f"'{column}' looks identifier-like or nearly unique. Exclude it unless there is "
                "a documented modelling reason; identifiers can cause leakage and overfitting."
            )
        if any(term in lowered for term in POST_OUTCOME_TERMS):
            warnings.append(
                f"'{column}' may only be known after a campaign interaction. Check prediction-time "
                "availability carefully to avoid target leakage."
            )

    if missing_total:
        warnings.append(
            f"{missing_total:,} cells ({100.0 * missing_total / (row_count * column_count):.2f}%) "
            "are missing. Review missingness patterns before training."
        )
    infinite_cells = (
        int(
            np.isinf(
                frame.select_dtypes(include=[np.number]).to_numpy(
                    dtype=float,
                    na_value=np.nan,
                )
            ).sum()
        )
        if numeric_columns
        else 0
    )
    if infinite_cells:
        warnings.append(
            f"{infinite_cells:,} numeric cells contain positive or negative infinity; "
            "they will be treated as missing during modelling."
        )
    duplicates = int(frame.duplicated().sum())
    if duplicates:
        warnings.append(f"The dataset contains {duplicates:,} fully duplicated rows.")
    if not warnings:
        warnings.append(
            "No automatic data-quality warnings were detected. "
            "This is not a guarantee of data suitability."
        )

    return {
        "schema_version": 2,
        "rows": int(row_count),
        "columns_count": int(column_count),
        "memory_mb": round(float(frame.memory_usage(index=True, deep=True).sum()) / (1024**2), 3),
        "missing_cells": missing_total,
        "duplicate_rows": duplicates,
        "numeric_columns": [str(column) for column in numeric_columns],
        "categorical_columns": [str(column) for column in categorical_columns],
        "binary_targets": _binary_target_candidates(frame),
        "columns": columns,
        "warnings": list(dict.fromkeys(warnings)),
        # No raw values or row previews are persisted in metadata.
        "preview": [],
    }
