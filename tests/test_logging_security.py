"""Regression tests for recursive log redaction and exception sanitization."""

from __future__ import annotations

import json
import logging
import sys

from bankpropensity.logging_utils import JsonLogFormatter, redact_value


def test_structured_redaction_covers_nested_dicts_lists_tuples_and_connection_uris():
    payload = {
        "outer": [
            {
                "auth-token": "token-in-key",
                "headers": [{"Authorization": "Bearer nested-bearer-value"}],
                "note": "token=inline-token-value",
                "database_url": "postgresql://bp_user:database-password@db.example:5432/app",
            }
        ],
        "tuple": ({"private_key": "private-material"},),
    }
    redacted = redact_value("data", payload)
    serialized = json.dumps(redacted)
    for secret in (
        "token-in-key",
        "nested-bearer-value",
        "inline-token-value",
        "database-password",
        "private-material",
    ):
        assert secret not in serialized
    assert "[REDACTED]" in serialized


def test_exception_traceback_redacts_bearer_and_database_credentials():
    logger_name = "bankpropensity.test.redaction"
    logger = logging.getLogger(logger_name)
    try:
        raise RuntimeError(
            "connection failed for postgresql://app_user:exception-db-password@db.example/app "
            "and Authorization: Bearer exception-bearer-token"
        )
    except RuntimeError:
        record = logger.makeRecord(
            logger_name,
            logging.ERROR,
            __file__,
            1,
            "Worker failed",
            (),
            sys.exc_info(),
            extra={
                "data": {
                    "nested": [
                        {"api_key": "structured-api-key"},
                        {"message": "secret=structured-inline-secret"},
                    ]
                }
            },
        )
    rendered = JsonLogFormatter().format(record)
    parsed = json.loads(rendered)
    assert parsed["exc_type"] == "RuntimeError"
    assert "exception-db-password" not in rendered
    assert "exception-bearer-token" not in rendered
    assert "structured-api-key" not in rendered
    assert "structured-inline-secret" not in rendered
    assert "[REDACTED]" in rendered
