"""Small process heartbeat used by the container worker health check."""

from __future__ import annotations

import os
import time
from pathlib import Path


def heartbeat_path() -> Path:
    return Path(os.environ.get("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", "/tmp/bp-worker-heartbeat"))


def worker_heartbeat_age_seconds(now: float | None = None) -> float | None:
    """Return the age of the worker heartbeat, or None when no valid heartbeat exists."""
    try:
        modified = heartbeat_path().stat().st_mtime
    except OSError:
        return None
    age = (time.time() if now is None else float(now)) - modified
    return age if age >= 0 else None


def worker_heartbeat_is_fresh(*, max_age_seconds: int = 90) -> bool:
    age = worker_heartbeat_age_seconds()
    return age is not None and age <= max(1, int(max_age_seconds))


def write_worker_heartbeat() -> None:
    path = heartbeat_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(f"{time.time():.6f}\n", encoding="ascii")
    os.replace(temporary, path)
