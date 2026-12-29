"""Structured JSON logging with recursive sensitive-data redaction."""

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
    "access_token",
    "refresh_token",
    "auth_token",
    "csrf_token",
    "cookie",
    "set_cookie",
    "authorization",
    "signature",
    "signing_key",
    "private_key",
    "api_key",
    "access_key",
    "client_secret",
    "database_url",
    "connection_string",
    "dsn",
    "credential",
    "credentials",
    "record_json",
    "rows",
    "raw_data",
    "file_content",
}
_SECRET_VALUE_RE = re.compile(
    r"(?i)(password|passwd|secret|token|api[_-]?key|access[_-]?key|"
    r"client[_-]?secret|authorization)(\s*[=:]\s*)([^\s&;,]+)"
)
_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]+")
_URI_CREDENTIAL_RE = re.compile(
    r"(?i)(\b(?:postgres(?:ql)?|rediss?|mysql)://[^:/\s@]+:)([^@\s/]+)(@)"
)


def redact_text(value: str) -> str:
    """Redact assignments, bearer tokens, and database/cache URI passwords."""
    redacted = _BEARER_RE.sub(r"\1[REDACTED]", value)
    redacted = _SECRET_VALUE_RE.sub(r"\1\2[REDACTED]", redacted)
    return _URI_CREDENTIAL_RE.sub(r"\1[REDACTED]\3", redacted)


def redact_value(key: str, value: Any) -> Any:
    """Recursively redact sensitive mapping keys, including keys nested in lists/tuples."""
    normalized_key = str(key).strip().lower().replace("-", "_")
    if (
        normalized_key in SENSITIVE_KEYS
        or normalized_key.endswith(("_password", "_token", "_secret", "_api_key", "_access_key"))
    ):
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value("", item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value("", item) for item in value)
    if isinstance(value, str):
        return redact_text(value)
    return value


class JsonLogFormatter(logging.Formatter):
    """Emit one structured JSON object per log record without leaking secrets."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        for attr in (
            "request_id",
            "org_id",
            "user_id",
            "job_id",
            "method",
            "path",
            "status_code",
        ):
            value = getattr(record, attr, None)
            if value is not None:
                payload[attr] = value
        duration_ms = getattr(record, "duration_ms", None)
        if duration_ms is not None:
            payload["duration_ms"] = round(float(duration_ms), 2)
        extra_data = getattr(record, "data", None)
        if isinstance(extra_data, dict):
            payload["data"] = redact_value("data", extra_data)
        if record.exc_info:
            payload["exc_type"] = (
                record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
            )
            payload["exception"] = redact_text(self.formatException(record.exc_info))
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
