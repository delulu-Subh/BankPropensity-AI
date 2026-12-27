"""Repeatable concurrent HTTP smoke load test against a running BankPropensity AI instance."""

from __future__ import annotations

import argparse
import statistics
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed


def _hit(url: str, timeout: float) -> tuple[int, float]:
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            resp.read()
            return resp.status, (time.perf_counter() - start) * 1000.0
    except urllib.error.HTTPError as exc:
        return exc.code, (time.perf_counter() - start) * 1000.0
    except Exception:
        return 0, (time.perf_counter() - start) * 1000.0


def run_smoke(
    base_url: str, *, requests_count: int = 40, concurrency: int = 8
) -> dict[str, object]:
    target = base_url.rstrip("/") + "/health"
    results: list[tuple[int, float]] = []
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(_hit, target, 5.0) for _ in range(requests_count)]
        for fut in as_completed(futures):
            results.append(fut.result())
    elapsed = time.perf_counter() - t0
    latencies = sorted(lat for _, lat in results)
    errors = sum(1 for status, _ in results if status != 200)
    p50 = statistics.median(latencies) if latencies else 0.0
    p95_idx = min(len(latencies) - 1, int(0.95 * len(latencies))) if latencies else 0
    return {
        "target": target,
        "requests": requests_count,
        "concurrency": concurrency,
        "elapsed_s": round(elapsed, 3),
        "rps": round(requests_count / max(elapsed, 0.001), 1),
        "p50_ms": round(p50, 2),
        "p95_ms": round(latencies[p95_idx] if latencies else 0.0, 2),
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Concurrent health-endpoint smoke load test")
    parser.add_argument("--url", default="http://127.0.0.1:5000")
    parser.add_argument("--requests", type=int, default=40)
    parser.add_argument("--concurrency", type=int, default=8)
    args = parser.parse_args()
    print(run_smoke(args.url, requests_count=args.requests, concurrency=args.concurrency))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
