"""Worker heartbeat shared by readiness checks across web and worker services."""

from __future__ import annotations

import os
import pathlib
import threading
import time
from typing import Any

DEFAULT_MAX_AGE_SECONDS = 90
REDIS_HEARTBEAT_KEY = "bankpropensity:worker:heartbeat"
_REDIS_CLIENT: Any | None = None
_REDIS_CLIENT_URL: str | None = None
_REDIS_CLIENT_LOCK = threading.Lock()


def heartbeat_backend() -> str:
    """Return the configured heartbeat transport."""
    value = os.environ.get("BANKPROPENSITY_WORKER_HEARTBEAT_BACKEND", "file")
    backend = value.strip().lower()
    if backend not in {"file", "redis"}:
        raise RuntimeError(
            "BANKPROPENSITY_WORKER_HEARTBEAT_BACKEND must be file or redis."
        )
    return backend


def heartbeat_path() -> pathlib.Path:
    """Return the path used by the single-host shared-file heartbeat backend."""
    configured = os.environ.get("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", "").strip()
    if configured:
        return pathlib.Path(configured).expanduser()
    instance = pathlib.Path(
        os.environ.get("BANKPROPENSITY_INSTANCE", pathlib.Path.cwd() / "instance")
    ).expanduser()
    return instance / ".worker-heartbeat"


def _redis_client():
    """Return a process-local Redis client using the validated TLS connection URL."""
    global _REDIS_CLIENT, _REDIS_CLIENT_URL
    url = os.environ.get("BANKPROPENSITY_RATE_LIMIT_STORAGE_URI", "").strip()
    if not url:
        raise RuntimeError(
            "Redis heartbeat requires BANKPROPENSITY_RATE_LIMIT_STORAGE_URI."
        )
    from bankpropensity.connection_security import secure_redis_url

    secure_url = secure_redis_url(
        url,
        os.environ.get("BANKPROPENSITY_REDIS_CA_FILE"),
    )
    with _REDIS_CLIENT_LOCK:
        if _REDIS_CLIENT is not None and _REDIS_CLIENT_URL == secure_url:
            return _REDIS_CLIENT
        previous = _REDIS_CLIENT
        _REDIS_CLIENT = None
        _REDIS_CLIENT_URL = None
        if previous is not None:
            try:
                previous.close()
            except Exception:
                pass
        from redis import Redis

        _REDIS_CLIENT = Redis.from_url(
            secure_url,
            socket_connect_timeout=2,
            socket_timeout=2,
            health_check_interval=30,
            decode_responses=True,
        )
        _REDIS_CLIENT_URL = secure_url
        return _REDIS_CLIENT


def _redis_worker_status(
    *,
    max_age_seconds: int,
    now: float | None,
) -> str:
    try:
        raw_value = _redis_client().get(REDIS_HEARTBEAT_KEY)
    except Exception:
        return "unavailable"
    if raw_value is None:
        return "missing"
    try:
        modified = float(raw_value)
    except (TypeError, ValueError):
        return "invalid"
    age = (time.time() if now is None else float(now)) - modified
    if age < 0:
        return "invalid"
    if age > int(max_age_seconds):
        return "stale"
    return "ok"


def worker_heartbeat_status(
    path: str | pathlib.Path | None = None,
    *,
    max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    now: float | None = None,
) -> str:
    """Return only a small health state; never disclose filesystem paths to callers."""
    if not 1 <= int(max_age_seconds) <= 3600:
        raise ValueError("Worker heartbeat age must be between 1 and 3600 seconds.")
    if heartbeat_backend() == "redis":
        return _redis_worker_status(max_age_seconds=max_age_seconds, now=now)

    target = pathlib.Path(path) if path is not None else heartbeat_path()
    try:
        modified = target.stat().st_mtime
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unavailable"
    age = (time.time() if now is None else float(now)) - modified
    if age < 0:
        return "invalid"
    if age > int(max_age_seconds):
        return "stale"
    return "ok"


def write_worker_heartbeat() -> None:
    """Refresh the worker heartbeat using the configured shared transport."""
    if heartbeat_backend() == "redis":
        max_age = DEFAULT_MAX_AGE_SECONDS
        result = _redis_client().set(
            REDIS_HEARTBEAT_KEY,
            f"{time.time():.6f}",
            ex=max_age * 2,
        )
        if not result:
            raise RuntimeError("Redis worker heartbeat could not be written.")
        return

    path = heartbeat_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with temporary.open("w", encoding="ascii") as handle:
            handle.write(f"{time.time():.6f}\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
