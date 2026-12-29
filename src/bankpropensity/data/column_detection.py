"""Shared, conservative column-type detection for profiling and modelling."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

from bankpropensity.data.dates import parse_datetime_value

_MONTH_NAME_LABELS = frozenset(
    {
        "jan", "january", "feb", "february", "mar", "march", "apr", "april",
        "may", "jun", "june", "jul", "july", "aug", "august", "sep", "sept",
        "september", "oct", "october", "nov", "november", "dec", "december",
    }
)

_IDENTIFIER_NAME_PATTERN = re.compile(
    r"(?:^id$|(?:^|[_\W])(?:id|uuid|guid|identifier|key)(?:$|[_\W])|"
    r"(?:customer|client|account|record|row|serial|transaction|reference)"
    r"(?:id|[_\W]*(?:number|no))$)",
    re.IGNORECASE,
)


def _is_month_label_column(values: pd.Series, column_name: str) -> bool:
    """Keep month names and month numbers categorical instead of parsing them as dates."""
    if pd.api.types.is_numeric_dtype(values.dtype):
        return False

    labels = values.astype("string").str.strip().str.casefold().str.rstrip(".").dropna()
    if labels.empty or labels.nunique() > 13:
        return False
    month_name_ratio = float(labels.isin(_MONTH_NAME_LABELS).mean())
    if month_name_ratio >= 0.90:
        return True

    name_is_month = bool(
        re.search(r"(?:^|[^A-Za-z0-9])month(?:$|[^A-Za-z0-9])", str(column_name), re.IGNORECASE)
    )
    return name_is_month and bool(labels.str.fullmatch(r"(?:0?[1-9]|1[0-2])").all())



_SENSITIVE_NAME_PATTERN = re.compile(
    r"(?:^|[\W_])(age|gender|sex|race|ethnicity|religion|caste|disability|"
    r"nationality|marital|pregnancy|health|dob|birth|date_of_birth)(?:$|[\W_])",
    re.IGNORECASE,
)
_BOOLEAN_TRUE_LABELS = frozenset({"true", "yes", "y", "t", "1", "1.0"})
_BOOLEAN_FALSE_LABELS = frozenset({"false", "no", "n", "f", "0", "0.0"})
_BOOLEAN_LABELS = _BOOLEAN_TRUE_LABELS | _BOOLEAN_FALSE_LABELS


def is_sensitive_column_name(column_name: str) -> bool:
    """Flag likely sensitive fields without deciding their legal classification."""
    return bool(_SENSITIVE_NAME_PATTERN.search(str(column_name)))


def normalize_boolean_series(series: pd.Series) -> pd.Series:
    """Normalize supported native, numeric, and string Boolean labels to nullable bools."""
    labels = series.astype("string").str.strip().str.casefold()
    normalized = labels.map(
        {
            **{label: True for label in _BOOLEAN_TRUE_LABELS},
            **{label: False for label in _BOOLEAN_FALSE_LABELS},
        }
    )
    return normalized.astype("boolean")


def infer_boolean_columns(frame: pd.DataFrame) -> list[str]:
    """Detect native and consistent string/numeric Boolean columns."""
    detected: list[str] = []
    for column in frame.columns:
        series = frame[column].dropna()
        if series.empty:
            continue
        if pd.api.types.is_bool_dtype(frame[column].dtype):
            detected.append(str(column))
            continue
        if pd.api.types.is_numeric_dtype(series.dtype):
            values = set(pd.to_numeric(series, errors="coerce").dropna().unique().tolist())
            if values and values <= {0, 1, 0.0, 1.0}:
                detected.append(str(column))
            continue
        labels = series.astype("string").str.strip().str.casefold()
        if labels.isin(_BOOLEAN_LABELS).all() and labels.nunique() <= 2:
            detected.append(str(column))
    return detected


def infer_numeric_columns(frame: pd.DataFrame) -> list[str]:
    """Detect numeric measurements, including values stored as formatted text."""
    dates = set(infer_date_columns(frame))
    booleans = set(infer_boolean_columns(frame))
    detected: list[str] = []
    for column in frame.columns:
        name = str(column)
        series = frame[column]
        if name in dates or name in booleans:
            continue
        if pd.api.types.is_numeric_dtype(series.dtype):
            detected.append(name)
            continue
        values = series.dropna()
        if values.empty or values.nunique(dropna=True) < 3:
            continue
        cleaned = (
            values.astype("string")
            .str.strip()
            .str.replace(r"^[£$€₹]\s*", "", regex=True)
            .str.replace(",", "", regex=False)
            .str.replace("%", "", regex=False)
        )
        parsed = pd.to_numeric(cleaned, errors="coerce")
        if float(parsed.notna().mean()) >= 0.95:
            detected.append(name)
    return detected


def is_text_like(series: pd.Series) -> bool:
    """Identify longer free-text columns separately from ordinary categories."""
    if not (
        pd.api.types.is_object_dtype(series.dtype)
        or pd.api.types.is_string_dtype(series.dtype)
        or isinstance(series.dtype, pd.CategoricalDtype)
    ):
        return False
    values = series.dropna().astype(str).head(2_000).str.strip()
    if values.empty:
        return False
    lengths = values.str.len()
    long_ratio = float((lengths >= 40).mean())
    multiword_ratio = float((values.str.split().str.len() >= 4).mean())
    return long_ratio >= 0.30 or (float(lengths.median()) >= 24 and multiword_ratio >= 0.20)

def is_date_like(series: pd.Series, column_name: str) -> bool:
    """Identify real date columns without Pandas nanosecond timestamp parsing."""
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return True

    name_suggests_date = bool(
        re.search(
            r"(?:^|[^A-Za-z0-9])(?:date|datetime|timestamp|created_at|updated_at|"
            r"signup_date|registration_date|joined_date|birth_date)(?:$|[^A-Za-z0-9])",
            str(column_name),
            re.IGNORECASE,
        )
    )
    values = series.dropna()
    if values.empty:
        return name_suggests_date
    if _is_month_label_column(values, column_name):
        return False
    if name_suggests_date:
        return True
    if pd.api.types.is_numeric_dtype(series.dtype) or values.nunique(dropna=True) < 3:
        return False

    sample = values.astype(str).str.strip().head(256)
    parse_ratio = (
        float(sample.map(lambda value: parse_datetime_value(value) is not None).mean())
        if len(sample)
        else 0.0
    )
    return parse_ratio >= 0.90


def infer_date_columns(frame: pd.DataFrame) -> list[str]:
    """Return date-like source fields in their original order."""
    return [
        str(column)
        for column in frame.columns
        if is_date_like(frame[column], str(column))
    ]


def is_identifier_like(series: pd.Series, column_name: str) -> bool:
    """Detect named IDs and high-cardinality opaque/sequential identifier fields."""
    if is_date_like(series, column_name):
        return False
    if _IDENTIFIER_NAME_PATTERN.search(str(column_name)):
        return True

    values = series.dropna()
    count = len(values)
    if count < 20:
        return False

    unique_count = int(values.nunique(dropna=True))
    unique_ratio = unique_count / count
    if unique_ratio < 0.98:
        return False

    # High-cardinality text fields are usually IDs, tokens, or free-text records,
    # not useful nominal categories. Date-like strings were screened above.
    if (
        pd.api.types.is_object_dtype(series.dtype)
        or pd.api.types.is_string_dtype(series.dtype)
        or isinstance(series.dtype, pd.CategoricalDtype)
    ):
        sample = values.astype(str).head(2_000).str.strip()
        if sample.empty:
            return False
        natural_text = (sample.str.len() >= 32) | (sample.str.split().str.len() >= 3)
        if float(natural_text.mean()) >= 0.25:
            return False
        opaque = sample.str.fullmatch(
            r"(?:[0-9]{6,}|[A-Fa-f0-9]{12,}|[A-Za-z0-9_-]{20,})"
        )
        return unique_count >= max(20, int(np.ceil(0.5 * count))) and float(
            opaque.mean()
        ) >= 0.80

    # Numeric high-cardinality fields are ambiguous (duration, score, amount, etc.).
    # Never auto-exclude them solely because values are unique or sequential.
    return False


def infer_identifier_columns(frame: pd.DataFrame) -> list[str]:
    """Return identifier-like source fields in their original order."""
    return [
        str(column)
        for column in frame.columns
        if is_identifier_like(frame[column], str(column))
    ]
