"""Shared worker heartbeat used by application readiness and container health checks."""

# isort: skip_file
from __future__ import annotations

import os
import pathlib
import time


DEFAULT_MAX_AGE_SECONDS = 90


def heartbeat_path() -> pathlib.Path:
    """Return the heartbeat file path shared by web and worker processes.

    Production web and worker processes must mount the same private instance volume.
    BANKPROPENSITY_WORKER_HEARTBEAT_FILE can override the path when necessary.
    """
    configured = os.environ.get("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", "").strip()
    if configured:
        return pathlib.Path(configured).expanduser()
    instance = pathlib.Path(
        os.environ.get("BANKPROPENSITY_INSTANCE", pathlib.Path.cwd() / "instance")
    ).expanduser()
    return instance / ".worker-heartbeat"


def worker_heartbeat_status(
    path: str | pathlib.Path | None = None,
    *,
    max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    now: float | None = None,
) -> str:
    """Return only a small health state; never disclose filesystem paths to callers."""
    target = pathlib.Path(path) if path is not None else heartbeat_path()
    if not 1 <= int(max_age_seconds) <= 3600:
        raise ValueError("Worker heartbeat age must be between 1 and 3600 seconds.")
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
    """Atomically refresh the worker heartbeat on the shared private instance volume."""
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
