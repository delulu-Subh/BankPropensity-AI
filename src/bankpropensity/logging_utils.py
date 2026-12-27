"""Structured JSON logging with sensitive-field redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any

REDACTED = "[REDACTED]"
SENSITIVE_KEYS = {
    "password",
    "password_hash",
    "passwd",
    "secret",
    "secret_key",
    "token",
    "csrf_token",
    "cookie",
    "set-cookie",
    "authorization",
    "signature",
    "signing_key",
    "record_json",
    "rows",
    "raw_data",
    "file_content",
}
_SECRET_VALUE_RE = re.compile(r"(password|secret|token|authorization)=([^&\s]+)", re.I)


def redact_value(key: str, value: Any) -> Any:
    if key.lower() in SENSITIVE_KEYS:
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, str):
        return _SECRET_VALUE_RE.sub(r"\1=[REDACTED]", value)
    return value


class JsonLogFormatter(logging.Formatter):
    """Emit one structured JSON object per log record without leaking secrets."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": _SECRET_VALUE_RE.sub(r"\1=[REDACTED]", record.getMessage()),
        }
        for attr in ("request_id", "org_id", "user_id", "job_id", "method", "path", "status_code"):
            value = getattr(record, attr, None)
            if value is not None:
                payload[attr] = value
        duration_ms = getattr(record, "duration_ms", None)
        if duration_ms is not None:
            payload["duration_ms"] = round(float(duration_ms), 2)
        extra_data = getattr(record, "data", None)
        if isinstance(extra_data, dict):
            payload["data"] = {str(k): redact_value(str(k), v) for k, v in extra_data.items()}
        if record.exc_info:
            payload["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(*, level: str = "INFO", json_format: bool = True) -> None:
    """Configure application logging cleanly without duplicating handlers."""
    root = logging.getLogger("bankpropensity")
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            JsonLogFormatter()
            if json_format
            else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
        root.addHandler(handler)
    root.propagate = False
