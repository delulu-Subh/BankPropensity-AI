"""Robust date parsing that avoids pandas nanosecond timestamp limits."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from dateutil.parser import ParserError
from dateutil.parser import parse as parse_datetime

UTC = timezone.utc
UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
EXCEL_EPOCH = datetime(1899, 12, 30, tzinfo=UTC)

_YYYYMMDD = re.compile(r"^\d{8}$")
_NUMERIC_TEXT = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_NUMERIC_DATE_PARTS = re.compile(
    r"^(?P<first>\d{1,4})(?P<separator>[-/.])"
    r"(?P<second>\d{1,2})(?P=separator)(?P<third>\d{1,4})"
    r"(?:[ T](?P<time>.*))?$"
)
_FOUR_DIGIT_YEAR = re.compile(r"\b\d{4}\b")
_MONTH_NAME = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)\b",
    re.IGNORECASE,
)


def _parse_unambiguous_numeric_date(text: str) -> datetime | None:
    """Parse separated numeric dates only when their year/order is unambiguous."""
    match = _NUMERIC_DATE_PARTS.fullmatch(text)
    if not match:
        return None

    first, separator, second, third, time_text = (
        match.group("first"),
        match.group("separator"),
        match.group("second"),
        match.group("third"),
        match.group("time"),
    )
    if len(first) == 4:
        date_format = f"%Y{separator}%m{separator}%d"
    elif len(third) == 4:
        first_value = int(first)
        second_value = int(second)
        if first_value > 12 and second_value <= 12:
            date_format = f"%d{separator}%m{separator}%Y"
        elif second_value > 12 and first_value <= 12:
            date_format = f"%m{separator}%d{separator}%Y"
        else:
            # Ambiguous month/day values use a deterministic month-first fallback,
            # but are reported separately so users can verify the source locale.
            date_format = f"%m{separator}%d{separator}%Y"
    else:
        return None

    date_text = separator.join((first, second, third))
    try:
        parsed = datetime.strptime(date_text, date_format)
    except ValueError:
        return None

    if time_text is None:
        return parsed
    iso_text = (
        f"{parsed.year:04d}-{parsed.month:02d}-{parsed.day:02d}T{time_text}"
    )
    try:
        return datetime.fromisoformat(iso_text)
    except ValueError:
        return None


def is_ambiguous_date_value(value: Any) -> bool:
    """Return True for numeric dates whose month/day order cannot be inferred."""
    if not isinstance(value, str):
        return False
    match = _NUMERIC_DATE_PARTS.fullmatch(value.strip())
    if not match:
        return False
    first = match.group("first")
    second = match.group("second")
    third = match.group("third")
    if len(first) == 4 or len(third) != 4:
        return False
    first_value = int(first)
    second_value = int(second)
    return (
        first_value <= 12
        and second_value <= 12
        and first_value != second_value
    )


def parse_datetime_value(value: Any) -> datetime | None:
    """Parse a textual or Python date value without forcing datetime64[ns]."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)

    text = str(value).strip()
    if not text:
        return None

    if _YYYYMMDD.fullmatch(text):
        try:
            return datetime.strptime(text, "%Y%m%d")
        except ValueError:
            return None

    if _NUMERIC_TEXT.fullmatch(text):
        # Short numeric strings are ambiguous identifiers, labels, or measures.
        return None

    iso_text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        return datetime.fromisoformat(iso_text)
    except ValueError:
        pass

    numeric_date = _parse_unambiguous_numeric_date(text)
    if numeric_date is not None:
        return numeric_date
    if _NUMERIC_DATE_PARTS.fullmatch(text):
        # Do not let dateutil reinterpret ambiguous values such as 1-08-01
        # as a different century/order.
        return None
    if not (_FOUR_DIGIT_YEAR.search(text) and _MONTH_NAME.search(text)):
        # A bare month label (Jan/Feb/Mar) is a categorical value, not a date.
        return None

    try:
        return parse_datetime(
            text,
            default=datetime(2000, 1, 1),
            dayfirst=False,
            yearfirst=False,
            fuzzy=False,
        )
    except (ParserError, OverflowError, TypeError, ValueError):
        return None


def datetime_to_epoch_days(value: datetime | None) -> float:
    """Convert a Python datetime to fractional UTC days since 1970-01-01."""
    if value is None:
        return math.nan
    try:
        normalized = (
            value.replace(tzinfo=UTC)
            if value.tzinfo is None
            else value.astimezone(UTC)
        )
        delta = normalized - UNIX_EPOCH
    except (OverflowError, ValueError):
        return math.nan
    return (
        float(delta.days)
        + float(delta.seconds) / 86_400.0
        + float(delta.microseconds) / 86_400_000_000.0
    )


def epoch_days_to_iso(value: float) -> str | None:
    """Format epoch days as an ISO date without pandas timestamp bounds."""
    try:
        numeric = float(value)
        if not math.isfinite(numeric):
            return None
        parsed = UNIX_EPOCH + timedelta(days=numeric)
    except (OverflowError, TypeError, ValueError):
        return None
    return f"{parsed.year:04d}-{parsed.month:02d}-{parsed.day:02d}"


def _numeric_date_to_datetime(value: float) -> datetime | None:
    """Interpret common Excel and Unix timestamp representations."""
    if not math.isfinite(value):
        return None

    if value.is_integer():
        integer = int(value)
        if len(str(abs(integer))) == 8:
            try:
                return datetime.strptime(str(integer), "%Y%m%d").replace(tzinfo=UTC)
            except ValueError:
                pass

    magnitude = abs(value)
    units: tuple[tuple[float, float, float], ...] = (
        (1e17, math.inf, 1_000_000_000.0),
        (1e14, 1e17, 1_000_000.0),
        (1e11, 1e14, 1_000.0),
        (1e8, 1e11, 1.0),
    )
    for lower, upper, divisor in units:
        if lower <= magnitude < upper:
            try:
                return UNIX_EPOCH + timedelta(seconds=value / divisor)
            except (OverflowError, ValueError):
                return None

    if 20_000 <= value <= 80_000:
        try:
            return EXCEL_EPOCH + timedelta(days=value)
        except (OverflowError, ValueError):
            return None
    return None


def date_value_to_epoch_days(value: Any) -> float:
    """Convert one date, Excel serial, or Unix timestamp to fractional epoch days."""
    if value is None or isinstance(value, bool):
        return math.nan

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return math.nan
        if _YYYYMMDD.fullmatch(text):
            return datetime_to_epoch_days(parse_datetime_value(text))
        if _NUMERIC_TEXT.fullmatch(text):
            try:
                return datetime_to_epoch_days(_numeric_date_to_datetime(float(text)))
            except ValueError:
                return math.nan
        return datetime_to_epoch_days(parse_datetime_value(text))

    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return datetime_to_epoch_days(parse_datetime_value(value))
    return datetime_to_epoch_days(_numeric_date_to_datetime(numeric))
