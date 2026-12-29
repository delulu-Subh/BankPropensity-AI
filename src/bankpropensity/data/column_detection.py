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
        return unique_count >= max(20, int(np.ceil(0.5 * count)))

    # Also catch unlabelled sequential integer keys, but do not discard continuous
    # numeric measurements merely because most values happen to be distinct.
    numeric = pd.to_numeric(values, errors="coerce").dropna().to_numpy(dtype=float)
    if len(numeric) != count or not np.all(np.isfinite(numeric)):
        return False
    if not np.allclose(numeric, np.round(numeric)):
        return False

    ordered = np.unique(np.round(numeric).astype(np.int64))
    if len(ordered) < 20:
        return False
    span = int(ordered[-1] - ordered[0] + 1)
    return span <= int(np.ceil(len(ordered) * 1.05))


def infer_identifier_columns(frame: pd.DataFrame) -> list[str]:
    """Return identifier-like source fields in their original order."""
    return [
        str(column)
        for column in frame.columns
        if is_identifier_like(frame[column], str(column))
    ]
