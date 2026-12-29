"""Exit successfully only when the worker loop has made recent progress."""

from __future__ import annotations

from bankpropensity.worker_health import worker_heartbeat_status


def main() -> int:
    return 0 if worker_heartbeat_status() == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
