"""Shared, conservative column-type detection for profiling and modelling."""

from __future__ import annotations

import calendar
import re

import numpy as np
import pandas as pd

_MONTH_CATEGORY_LABELS = frozenset(
    label.casefold()
    for label in (*calendar.month_name, *calendar.month_abbr, "sept")
    if label
)

_IDENTIFIER_NAME_PATTERN = re.compile(
    r"(?:^id$|(?:^|[_\W])(?:id|uuid|guid|identifier|key)(?:$|[_\W])|"
    r"(?:customer|client|account|record|row|serial|transaction|reference)"
    r"(?:id|[_\W]*(?:number|no))$)",
    re.IGNORECASE,
)


def is_date_like(series: pd.Series, column_name: str) -> bool:
    """Identify date columns without treating arbitrary numeric measures as dates."""
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return True

    name_suggests_date = bool(
        re.search(
            r"(?:^|[_\W])(?:date|datetime|timestamp|created_at|updated_at|"
            r"signup_date|registration_date|joined_date|birth_date)(?:$|[_\W])",
            str(column_name),
            re.IGNORECASE,
        )
    )
    if pd.api.types.is_numeric_dtype(series.dtype):
        return name_suggests_date

    values = series.dropna()
    if values.empty or values.nunique(dropna=True) < 3:
        return name_suggests_date

    sample = values.astype(str).str.strip().head(256)
    normalized_sample = sample.astype("string").str.rstrip(".").str.casefold()
    month_label_ratio = float(normalized_sample.isin(_MONTH_CATEGORY_LABELS).mean())
    # Bare month names are calendar categories, not timestamps. Pandas versions
    # that parse them as year 1 can otherwise overflow the datetime64[ns] path.
    if month_label_ratio >= 0.90:
        return name_suggests_date

    parsed = pd.to_datetime(sample, format="mixed", errors="coerce", utc=True)
    parse_ratio = float(parsed.notna().mean()) if len(parsed) else 0.0
    return name_suggests_date or parse_ratio >= 0.90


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
