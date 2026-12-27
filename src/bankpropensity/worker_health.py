"""Small process heartbeat used by the container worker health check."""

from __future__ import annotations

import os
import time
from pathlib import Path


def heartbeat_path() -> Path:
    return Path(os.environ.get("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", "/tmp/bp-worker-heartbeat"))


def write_worker_heartbeat() -> None:
    path = heartbeat_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(f"{time.time():.6f}\n", encoding="ascii")
    os.replace(temporary, path)
