# Enterprise Performance & Chaos Test Plan

Target: BankPropensity AI 2.3.30, isolated staging only. Use synthetic records and dedicated test tenants. Do not run load tests against the public Render Free demo.

## Suggested profiles

| Profile | VUs and duration | Workload | Acceptance gate |
|---|---|---|---|
| Smoke | 1 VU / 5 min | Login, dashboard, readiness and job list | No unexpected 5xx; p95 <750 ms |
| Baseline | 10 VUs / 20 min | Authenticated reads, 2 MiB CSV uploads, 5 concurrent small analyses | Error <1%; read p95 <500 ms; small upload/profile p95 <5 s |
| Spike | 10→50 VUs over 30 sec; hold 5 min | Dashboard, job polling and upload paths | <1% unexpected 5xx; expected rate limits return 429; recovery within 2 min |
| Stress | 25→50→75→100 VUs in 5-min stages | Read/upload/status mix, then worker contention | Find saturation; pre-saturation p95 <2 s; no tenant leakage or duplicate jobs |
| Soak | 15 VUs / 4 hours | Repeated upload/profile/status/export | p95 drift <20%; memory growth <10% after warm-up; no stuck jobs |
| Worker contention | 10 workers / 100 jobs | Concurrent claim, same-key replay and conflicting payload | One claim per job; terminal jobs/outbox consistent |
| Chaos | Kill worker, stop Redis, restart PostgreSQL, fill disk | Fault injection during jobs, transactions and artifact publication | Fail closed; recover without silent data loss, partial success or tenant crossover |

These are proposed acceptance targets. They have not yet been measured against production-sized infrastructure.

## Dataset tiers

- Small: 1,000 rows × 20 columns, mixed numeric/categorical/date/binary target.
- Medium: 10,000 rows × 50 columns, 5% missingness, mixed category cardinality.
- Upper supported boundary: 50,000 rows × 200 columns, near 20 MiB request-size cap.
- Invalid boundary corpus: 50,001 rows, 201 columns, duplicate headers, ragged records, 4,097-character cell, malformed UTF-8, corrupt XLSX and ZIP expansion ratio over 100.

## Failure injection

1. Kill a worker during supervised fitting and export creation; verify lease recovery and no downloadable partial output.
2. Run two workers against one queued job and concurrent identical idempotency keys; prove one committed claim.
3. Stop Redis for 60 sec during rate-limited traffic; requests must fail closed with 503.
4. Restart PostgreSQL during enqueue/commit; verify rollback or reconcile commit state before artifact cleanup.
5. Mount artifact storage read-only or fill disk; no succeeded state when artifact is missing/partial.
6. Rotate encryption/signing keys in a staging restore drill; old artifacts must migrate through a controlled process or fail closed.

## Browser and network profiles

Run Chromium, Firefox and WebKit. Include 400 ms RTT/slow 3G, offline upload, reconnect during polling, expired session, duplicate click, 200% zoom, keyboard-only navigation, 320/768/1024/1440 px viewports and a 2-hour route-navigation/chart-render soak.

## Current tooling gap

performance/k6_readiness_gate.js checks only /health/ready. It is useful for infrastructure smoke testing, but it does not measure login, upload, profile computation, AutoML, scoring or export throughput.


## Executable authenticated k6 baseline

The companion script `k6_authenticated_baseline.js` uses a dedicated test account to obtain one CSRF-protected session per VU, then loads the dashboard, datasets/models/jobs pages and v1 list APIs. It does not upload data or start ML jobs, so it avoids leaving test artifacts behind. Each VU authenticates once per test run to stay below the login rate limiter.

Example from PowerShell:

```powershell
$env:BASE_URL = "https://YOUR-STAGING-HOST"
$env:TEST_USER_EMAIL = "qa-load-owner@example.test"
$env:TEST_USER_PASSWORD = "<secret-manager test password>"
k6 run performance/k6_authenticated_baseline.js
```

Use a dedicated staging account with read permissions and no production/customer data. The default 10 VUs are deliberately at the account login limit; do not increase them without provisioning separate test identities or changing the test profile. The script's read-only workload does not validate AutoML throughput.

## Authenticated upload-to-model performance profile

The companion `k6_authenticated_ml_flow.js` measures an actual authenticated workflow using a deterministic synthetic binary-classification dataset. Each VU logs in once, uploads and profiles a dataset, submits one training job with an idempotency key, polls the real job-status API until terminal, performs one single-record prediction, downloads the metrics workbook, and logs out.

Run this only against isolated HTTPS staging with a dedicated test account and synthetic data. The test creates one dataset and one model per VU; delete those test records after the run. It is deliberately not wired to the public Free Render demo.

PowerShell example:

```powershell
$env:BASE_URL = "https://YOUR-ISOLATED-STAGING-HOST"
$env:TEST_USER_EMAIL = "qa-load-owner@example.test"
$env:TEST_USER_PASSWORD = "<secret-manager test password>"
$env:VUS = "3"
$env:JOB_TIMEOUT_SECONDS = "300"
k6 run performance/k6_authenticated_ml_flow.js
```

Start with one VU. Increase to 3–5 only after confirming worker capacity and ensuring the test account's login and per-user limits will not be exceeded. Each VU submits one training job; this is a workload benchmark, not a read-only smoke test. The script has explicit p95 gates for upload/profile, job submission, prediction and metrics export, plus a training-job duration gate. Treat those values as proposed staging acceptance targets until measured. It does not exercise batch-scoring or PDF throughput; the Playwright authenticated ML E2E continues to cover those features functionally.
