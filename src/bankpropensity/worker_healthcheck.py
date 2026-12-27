"""Exit successfully only when the worker loop has made recent progress."""

from __future__ import annotations

import time

from bankpropensity.worker_health import heartbeat_path


def main() -> int:
    path = heartbeat_path()
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return 1
    return 0 if 0 <= age <= 90 else 1


if __name__ == "__main__":
    raise SystemExit(main())
