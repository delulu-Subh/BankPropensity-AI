"""Strict validation helpers for customer-level JSON prediction requests."""

from __future__ import annotations

import json
import math
from typing import Any

from bankpropensity.data.dates import date_value_to_epoch_days

MAX_PREDICTION_JSON_BYTES = 64 * 1024
MAX_PREDICTION_JSON_DEPTH = 24
MAX_PREDICTION_JSON_NODES = 5_000
MAX_PREDICTION_STRING_CHARS = 4_096


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON number is not permitted: {value}")


def _validate_depth_and_nodes(value: Any, *, max_depth: int, max_nodes: int) -> None:
    stack: list[tuple[Any, int]] = [(value, 1)]
    nodes = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > max_nodes:
            raise ValueError("The JSON record contains too many values.")
        if depth > max_depth:
            raise ValueError(f"The JSON record exceeds the maximum nesting depth ({max_depth}).")
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValueError("The JSON record contains invalid Unicode text.") from exc
        elif isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    raise ValueError("JSON object keys must be strings.")
                try:
                    key.encode("utf-8")
                except UnicodeEncodeError as exc:
                    raise ValueError("The JSON record contains an invalid Unicode key.") from exc
                stack.append((child, depth + 1))
        elif isinstance(item, list):
            for child in item:
                stack.append((child, depth + 1))


def parse_prediction_record(record_json: str, bundle: dict[str, Any]) -> dict[str, Any]:
    """Parse a bounded JSON object and enforce the trained model's feature types."""
    if not isinstance(record_json, str):
        raise ValueError("Provide one customer record as a JSON object.")
    try:
        encoded_size = len(record_json.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError("The JSON record contains invalid Unicode text.") from exc
    if encoded_size > MAX_PREDICTION_JSON_BYTES:
        raise ValueError("The JSON record exceeds the 64 KiB request limit.")
    try:
        record = json.loads(
            record_json,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except RecursionError as exc:
        raise ValueError("The JSON record is nested too deeply.") from exc
    except json.JSONDecodeError as exc:
        raise ValueError("The JSON record is not valid JSON.") from exc

    if not isinstance(record, dict):
        raise ValueError("Provide one customer record as a JSON object.")
    _validate_depth_and_nodes(
        record, max_depth=MAX_PREDICTION_JSON_DEPTH, max_nodes=MAX_PREDICTION_JSON_NODES
    )

    allowed = set(bundle.get("input_columns") or [])
    if any(len(str(key)) > 256 for key in record):
        raise ValueError("Feature names must not exceed 256 characters.")
    unknown = sorted(set(record) - allowed)
    if unknown:
        raise ValueError("Unknown input fields: " + ", ".join(unknown))

    numeric = set(bundle.get("numeric_columns") or [])
    boolean = set(bundle.get("boolean_columns") or [])
    date_columns = set(bundle.get("date_columns") or [])
    for field, value in record.items():
        if isinstance(value, (dict, list)):
            raise ValueError(
                f"Field '{field}' must contain a scalar value, "
                "not an object or array."
            )
        if isinstance(value, str) and len(value) > MAX_PREDICTION_STRING_CHARS:
            raise ValueError(
                f"Field '{field}' exceeds the {MAX_PREDICTION_STRING_CHARS:,}-character limit."
            )
        if value is None:
            continue
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"Field '{field}' must be a finite number.")
        if field in date_columns:
            if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                raise ValueError(
                    f"Field '{field}' must be a date string, Excel serial, or Unix timestamp."
                )
            if not math.isfinite(date_value_to_epoch_days(value)):
                raise ValueError(
                    f"Field '{field}' is not a supported date. Use an ISO date such as "
                    "YYYY-MM-DD, YYYYMMDD, an Excel date serial, or a Unix timestamp."
                )
        elif field in boolean:
            if not isinstance(value, (bool, int)) or (
                isinstance(value, int) and not isinstance(value, bool) and value not in (0, 1)
            ):
                raise ValueError(f"Field '{field}' must be true, false, 0, or 1.")
        elif field in numeric:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"Field '{field}' must be a JSON number.")
            try:
                numeric_value = float(value)
            except OverflowError as exc:
                raise ValueError(
                    f"Field '{field}' is outside the supported numeric range."
                ) from exc
            if not math.isfinite(numeric_value):
                raise ValueError(f"Field '{field}' must be a finite number.")
        elif not isinstance(value, (str, bool, int, float)):
            raise ValueError(f"Field '{field}' must contain a scalar value.")

    return record
