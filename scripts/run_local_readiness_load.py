"""Measure a short concurrent readiness-endpoint baseline against a local CI container."""

from __future__ import annotations

import argparse
import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def percentile(values: list[float], percentage: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    rank = max(0, math.ceil((percentage / 100.0) * len(ordered)) - 1)
    return ordered[min(rank, len(ordered) - 1)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--duration-seconds", type=int, default=45)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/ci_local_load_baseline.json"),
    )
    args = parser.parse_args()
    if not 10 <= args.duration_seconds <= 300:
        parser.error("--duration-seconds must be between 10 and 300.")
    if not 1 <= args.workers <= 20:
        parser.error("--workers must be between 1 and 20.")
    if not args.base_url.startswith(("http://127.0.0.1", "http://localhost")):
        parser.error("This CI baseline only accepts a local loopback application URL.")

    deadline = time.monotonic() + args.duration_seconds
    barrier = threading.Barrier(args.workers)
    result_lock = threading.Lock()
    samples: list[float] = []
    failures: list[str] = []

    def worker() -> None:
        barrier.wait()
        while time.monotonic() < deadline:
            started = time.perf_counter()
            failure: str | None = None
            try:
                request = Request(
                    args.base_url.rstrip("/") + "/health/ready",
                    headers={"Accept": "application/json"},
                )
                with urlopen(request, timeout=5) as response:
                    body = response.read(16_384)
                    if response.status != 200:
                        failure = f"HTTP {response.status}"
                    else:
                        try:
                            ready = json.loads(body).get("status") == "ready"
                        except (json.JSONDecodeError, AttributeError):
                            ready = False
                        if not ready:
                            failure = "readiness payload did not report ready"
            except HTTPError as exc:
                failure = f"HTTP {exc.code}"
            except (URLError, TimeoutError, OSError) as exc:
                failure = type(exc).__name__
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            with result_lock:
                samples.append(elapsed_ms)
                if failure:
                    failures.append(failure)

    started_at = datetime.now(timezone.utc)
    wall_started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = [executor.submit(worker) for _ in range(args.workers)]
        for future in futures:
            future.result()
    elapsed_seconds = time.perf_counter() - wall_started

    count = len(samples)
    error_rate = len(failures) / count if count else 1.0
    report = {
        "benchmark": "local_ci_container_readiness_endpoint",
        "created_at": started_at.isoformat(),
        "base_url": args.base_url,
        "workers": args.workers,
        "requested_duration_seconds": args.duration_seconds,
        "observed_duration_seconds": round(elapsed_seconds, 4),
        "request_count": count,
        "failed_requests": len(failures),
        "error_rate": round(error_rate, 6),
        "requests_per_second": round(count / elapsed_seconds, 4) if elapsed_seconds else 0.0,
        "latency_ms": {
            "p50": round(percentile(samples, 50), 3),
            "p95": round(percentile(samples, 95), 3),
            "p99": round(percentile(samples, 99), 3),
            "max": round(max(samples), 3) if samples else 0.0,
        },
        "failure_examples": failures[:10],
        "production_equivalent": False,
        "scope_note": (
            "Read-only readiness endpoint against one ephemeral Docker demo container. "
            "This is not authenticated application load, ML workload throughput, a soak "
            "test, a production SLA, or capacity evidence for Render/AWS."
        ),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    if count < 10:
        raise RuntimeError("Fewer than 10 readiness requests completed.")
    if error_rate >= 0.01:
        raise RuntimeError("Local CI readiness baseline exceeded the 1% error threshold.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
