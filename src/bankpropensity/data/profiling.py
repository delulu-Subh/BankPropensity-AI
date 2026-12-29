"""Privacy-preserving descriptive profiling for uploaded tabular datasets."""

from __future__ import annotations

import math
import re
from typing import Any

import numpy as np
import pandas as pd

from bankpropensity.data.automl import build_automl_assessment
from bankpropensity.data.column_detection import (
    infer_boolean_columns,
    infer_date_columns,
    infer_identifier_columns,
    infer_numeric_columns,
    is_sensitive_column_name,
    is_text_like,
)

SENSITIVE_PATTERN = re.compile(
    r"(?:^|[_\W])(age|gender|sex|race|ethnicity|religion|caste|disability|"
    r"nationality|marital|pregnancy|health)(?:$|[_\W])",
    re.I,
)
POST_OUTCOME_TERMS = {"duration", "call_duration", "result_after_call", "subscription_status"}


def _json_value(value: Any) -> Any:
    if value is None:
        return None
    try:
        missing = pd.isna(value)
        if isinstance(missing, (bool, np.bool_)) and bool(missing):
            return None
    except (TypeError, ValueError):
        pass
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
            candidates.append(
                {
                    "name": str(column),
                    "classes": sorted(counts.index.tolist()),
                    "minority_pct": round(100.0 * float(counts.min()) / float(counts.sum()), 2),
                }
            )
    return candidates


def _build_observations(
    columns: list[dict[str, Any]],
    binary_targets: list[dict[str, Any]],
    missing_total: int,
    duplicate_rows: int,
    row_count: int,
) -> list[dict[str, str]]:
    """Create quick, rule-based dataset observations using aggregate profile statistics."""
    observations: list[dict[str, str]] = []
    missing_columns = sorted(
        (item for item in columns if item["missing_pct"] >= 10),
        key=lambda item: item["missing_pct"],
        reverse=True,
    )
    if missing_total:
        if missing_columns:
            names = ", ".join(str(item["name"]) for item in missing_columns[:4])
            observations.append(
                {
                    "severity": "warning",
                    "title": "Missingness needs attention",
                    "detail": (
                        f"{missing_total:,} cells are missing. At least 10% of values are "
                        f"missing in: {names}. Review imputation and missingness patterns."
                    ),
                }
            )
        else:
            observations.append(
                {
                    "severity": "info",
                    "title": "Limited missingness detected",
                    "detail": (
                        f"{missing_total:,} cells are missing across the dataset; inspect "
                        "column-level rates before training."
                    ),
                }
            )
    if duplicate_rows:
        observations.append(
            {
                "severity": "warning",
                "title": "Repeated records detected",
                "detail": (
                    f"{duplicate_rows:,} exact duplicate rows were found "
                    f"({100.0 * duplicate_rows / max(1, row_count):.2f}% of records). "
                    "Check whether these are valid repeat observations."
                ),
            }
        )
    constant_columns = [str(item["name"]) for item in columns if item["unique"] <= 1]
    if constant_columns:
        observations.append(
            {
                "severity": "info",
                "title": "Constant fields add no signal",
                "detail": (
                    "These fields have no observed variation and are not useful predictors: "
                    + ", ".join(constant_columns[:5])
                    + (" and others" if len(constant_columns) > 5 else ".")
                ),
            }
        )
    high_cardinality = [
        str(item["name"])
        for item in columns
        if item.get("top_values") is not None
        and not item["identifier_like"]
        and not item["sensitive"]
        and not item["date_like"]
        and item["unique"] >= 25
        and item["unique_pct"] >= 20
    ]
    if high_cardinality:
        observations.append(
            {
                "severity": "warning",
                "title": "High-cardinality categories may expand the feature space",
                "detail": (
                    "Review these fields for free text, identifiers, or rare categories before "
                    "one-hot encoding: "
                    + ", ".join(high_cardinality[:5])
                    + (" and others" if len(high_cardinality) > 5 else ".")
                ),
            }
        )
    imbalanced = [item for item in binary_targets if item.get("minority_pct", 50) < 10]
    for item in imbalanced[:3]:
        observations.append(
            {
                "severity": "warning",
                "title": "Potential binary target imbalance",
                "detail": (
                    f"'{item['name']}' has only {item['minority_pct']:.2f}% of records "
                    "in its smaller class. Use stratified evaluation and review "
                    "precision-recall metrics."
                ),
            }
        )
    if not observations:
        observations.append(
            {
                "severity": "info",
                "title": "No major structural issue detected",
                "detail": (
                    "The quick checks found no missingness, duplicates, constant fields, or "
                    "obvious high-cardinality categories. This does not establish predictive "
                    "signal or business suitability."
                ),
            }
        )
    return observations[:7]


def profile_dataset(frame: pd.DataFrame) -> dict[str, Any]:
    """Return aggregate statistics only; never persist customer-level values."""
    if frame.empty:
        raise ValueError("Cannot profile an empty dataset.")

    row_count, column_count = frame.shape
    missing_total = int(frame.isna().sum().sum())
    columns: list[dict[str, Any]] = []
    warnings: list[str] = []
    numeric_columns = set(infer_numeric_columns(frame))
    boolean_columns = set(infer_boolean_columns(frame))
    date_columns = set(infer_date_columns(frame))
    identifier_columns = set(infer_identifier_columns(frame))
    categorical_columns = [
        str(column)
        for column in frame.columns
        if str(column) not in numeric_columns
        and str(column) not in boolean_columns
        and str(column) not in date_columns
    ]

    for column in frame.columns:
        series = frame[column]
        unique_count = int(series.nunique(dropna=True))
        missing_count = int(series.isna().sum())
        column_name = str(column)
        text_field = is_text_like(series)
        detected_type = (
            "date"
            if column_name in date_columns
            else "boolean"
            if column_name in boolean_columns
            else "numeric"
            if column_name in numeric_columns
            else "text"
            if text_field
            else "categorical"
        )
        constant_field = unique_count <= 1
        feature_role = (
            "constant"
            if constant_field
            else "identifier"
            if column_name in identifier_columns
            else "sensitive"
            if is_sensitive_column_name(column_name)
            else "feature"
        )
        training_action = (
            "excluded"
            if (
                constant_field
                or column_name in identifier_columns
                or is_sensitive_column_name(column_name)
            )
            else "included"
        )
        training_reason = (
            "No observed variation; the field cannot help distinguish records."
            if constant_field
            else "Identifier-like field; excluded by default to reduce memorization and leakage."
            if column_name in identifier_columns
            else (
                "Potentially sensitive field; excluded by default. Explicitly select it "
                "only after reviewing legal basis, necessity, and fairness."
            )
            if is_sensitive_column_name(column_name)
            else "Eligible predictor; included in the task-appropriate preprocessing pipeline."
        )
        processing = {
            "date": "Parsed to a numeric temporal feature.",
            "boolean": "Normalized to a 0/1 numeric feature.",
            "numeric": "Numeric coercion, missing-value imputation, and scaling.",
            "text": "Frequency-aware categorical encoding; full semantic NLP is not yet enabled.",
            "categorical": (
                "Missing-value imputation and one-hot encoding; rare levels are grouped."
            ),
        }[detected_type]
        item: dict[str, Any] = {
            "name": column_name,
            "dtype": "date" if column_name in date_columns else str(series.dtype),
            "detected_type": detected_type,
            "feature_role": feature_role,
            "training_action": training_action,
            "training_reason": training_reason,
            "processing": processing,
            "missing": missing_count,
            "missing_pct": round(100.0 * missing_count / row_count, 2),
            "unique": unique_count,
            "unique_pct": round(100.0 * unique_count / row_count, 2),
        }

        lowered = column_name.lower()
        sensitive_field = is_sensitive_column_name(column_name)
        identifier_field = column_name in identifier_columns
        date_field = column_name in date_columns

        if column_name in numeric_columns or column_name in boolean_columns:
            if sensitive_field or identifier_field:
                # Suppress even aggregates for sensitive/identifier-like fields.
                item["summary"] = None
            else:
                numeric_source = (
                    series.astype("string")
                    .str.strip()
                    .str.replace(r"^[£$€₹]\s*", "", regex=True)
                    .str.replace(",", "", regex=False)
                    .str.replace("%", "", regex=False)
                )
                numeric = pd.to_numeric(numeric_source, errors="coerce")
                item["summary"] = {
                    "mean": _json_value(numeric.mean()),
                    "std": _json_value(numeric.std()),
                    "min": _json_value(numeric.min()),
                    "median": _json_value(numeric.median()),
                    "max": _json_value(numeric.max()),
                }
        elif sensitive_field or identifier_field or date_field:
            item["top_values"] = []
        else:
            # Counts are retained, category labels are omitted to avoid persisting
            # names, rare labels, free text or other customer-identifying values.
            counts = series.astype("string").fillna("<missing>").value_counts().head(5)
            item["top_values"] = [{"count": int(count)} for count in counts.values]

        item["sensitive"] = sensitive_field
        item["identifier_like"] = identifier_field
        item["date_like"] = date_field
        columns.append(item)

        if sensitive_field:
            warnings.append(
                f"'{column_name}' may contain sensitive or protected information. Review legal "
                "basis, fairness implications, and whether it is appropriate "
                "to use before modelling."
            )
        if identifier_field:
            warnings.append(
                f"'{column_name}' looks like an identifier. It is excluded by default; "
                "review the feature inventory before training if it carries legitimate signal."
            )
        if date_field:
            warnings.append(
                f"'{column_name}' looks like a date. It will be parsed into a numeric temporal "
                "feature instead of being one-hot encoded as a category."
            )
        if any(term in lowered for term in POST_OUTCOME_TERMS):
            warnings.append(
                f"'{column_name}' may only be known after a campaign interaction. Check "
                "prediction-time availability carefully to avoid target leakage."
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
    binary_targets = _binary_target_candidates(frame)
    automl = build_automl_assessment(frame, binary_targets, columns)
    observations = _build_observations(
        columns, binary_targets, missing_total, duplicates, row_count
    )
    leakage_suspects = automl.get("leakage_suspects") or []
    if leakage_suspects:
        suspect_names = ", ".join(
            str(item["column"]) for item in leakage_suspects[:4]
        )
        auto_excluded = automl.get("auto_excluded_columns") or []
        observations.append(
            {
                "severity": "warning",
                "title": "Potential target leakage requires review",
                "detail": (
                    f"Review these fields for post-outcome information or copied labels: "
                    f"{suspect_names}. "
                    + (
                        f"{len(auto_excluded)} high-confidence field(s) will be excluded "
                        "from model predictors automatically."
                        if auto_excluded
                        else "No field has been automatically excluded."
                    )
                ),
            }
        )
    if duplicates:
        warnings.append(f"The dataset contains {duplicates:,} fully duplicated rows.")
    if not warnings:
        warnings.append(
            "No automatic data-quality warnings were detected. "
            "This is not a guarantee of data suitability."
        )

    return {
        "schema_version": 5,
        "rows": int(row_count),
        "columns_count": int(column_count),
        "memory_mb": round(float(frame.memory_usage(index=True, deep=True).sum()) / (1024**2), 3),
        "missing_cells": missing_total,
        "duplicate_rows": duplicates,
        "numeric_columns": sorted(numeric_columns),
        "boolean_columns": sorted(boolean_columns),
        "categorical_columns": categorical_columns,
        "date_columns": sorted(date_columns),
        "identifier_columns": sorted(identifier_columns),
        "binary_targets": binary_targets,
        "automl": automl,
        "columns": columns,
        "observations": observations,
        "warnings": list(dict.fromkeys(warnings)),
        # No raw values or row previews are persisted in metadata.
        "preview": [],
    }
