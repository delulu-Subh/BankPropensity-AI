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

    iso_text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        return datetime.fromisoformat(iso_text)
    except ValueError:
        pass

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
