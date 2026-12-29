# BankPropensity AI — QA / STLC Release Audit

Reviewed PR branch head: `4ae5754451d5925502a5de28fe2a33a2c95fb6bc` (version 2.3.30), based on `main` at `13df9b9721a0f08641a9baeb92cc1d1831ceb94d`.
Pull request: #27, enterprise STLC and release hardening.
Latest verified CI: [run 52621593349](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52621593349) passed 7/7 jobs on the reviewed head. Python 3.10/3.11/3.12 each reported 435 passed and 1 skipped; 9 dedicated PostgreSQL TLS/RLS/role tests passed. The browser job passed Chromium/Firefox/WebKit upload/profile/delete and responsive checks, plus authenticated ML training, job polling, single/batch scoring, XLSX/PDF exports, offline polling recovery, logout session revocation, anonymous denial and cross-tenant isolation.
Decision: the public Free Render deployment remains a demo and is not approved for production use.

## Current deployment evidence — 2026-12-30

A read-only Render workspace inventory found no PostgreSQL instances or projects, no paid production web/worker/Key Value resources, and one Free BankPropensity Key Value test instance that is suspended with persistence disabled. The public BankPropensity service remains Free. It is configured for the `main` branch with `checksPass` auto-deploy, but its latest live deployment serves `20117f3` while GitHub `main` is at `13df9b9`; no later Render deployment event is recorded. No redeploy, billing change, service creation or allowlist change was made. This discrepancy requires investigation separately from PR #27.


## Reviewed architecture

Flask/Jinja and browser JavaScript; SQLite and PostgreSQL database adapter; tenant/RLS migrations; authentication, RBAC and CSRF; CSV/XLSX parser; training, forecasting, clustering, anomaly detection and scoring; signed/encrypted local artifacts; database-backed job queue and worker; export routes; health/readiness endpoints; GitHub Actions CI.

User-visible flows covered: login/logout; dataset upload/profile; automatic analysis; supervised training; target-free analysis; forecasting; single and batch scoring; reports/exports; job status/cancellation; dataset/model deletion; audit and operational health.

## Ranked findings

| Priority | Finding | Status |
|---|---|---|
| P1 | Render Free deployment is not durable production infrastructure: SQLite, guest access, memory rate limiting and ephemeral files | Open by design; keep demo-only |
| P1 | Dataset/model/export persistence and off-site backup/restore are not evidenced | Open |
| P1 | Production readiness did not verify background worker liveness | Addressed on this branch with shared-volume heartbeat and 90-second freshness gate |
| P2 | Log redaction missed nested lists and exception tracebacks | Addressed on this branch |
| P2 | Concurrent idempotency and worker-claim races need live PostgreSQL testing | Addressed in isolated PostgreSQL CI: same-token upload races, conflicting-payload races, held-row worker claim contention and commit-boundary failure tests pass |
| P2 | Measured authenticated application capacity is not established | k6 readiness profile is infrastructure-only; authenticated ML browser E2E now covers the workflow, but sustained throughput/load measurements remain open |
| P2 | Browser coverage was limited to Chromium upload smoke | Addressed in CI with Chromium/Firefox/WebKit upload/profile/delete, plus authenticated Chromium ML, session-revocation, cross-tenant, offline-poll and responsive/accessibility-markup checks; full assistive-technology validation remains open |

## Functional / edge-case matrix

| Flow | Positive path | Negative path | Boundary / race |
|---|---|---|---|
| Authentication | Valid login/logout | Wrong password, inactive user, revoked session | Brute force, session fixation, cookie replay |
| Upload/profile | Valid CSV/XLSX | Missing file, unsupported type, invalid workbook | Empty file, duplicate headers, ragged rows, row/column/cell limits, ZIP expansion |
| Analysis/training | Valid binary, multiclass, regression, clustering, anomaly and forecast tasks | Missing/ambiguous target, invalid split, unsupported task | Null labels, constant columns, imbalance, timezone/DST, worker kill |
| Prediction | Valid schema-aligned input | Malformed JSON, unknown fields, wrong types | Duplicate JSON keys, NaN/Infinity, nested objects, 64 KiB cap, Unicode |
| Batch scoring | Valid file with trained schema | Missing file, forbidden role | Empty/oversized file, missing columns, duplicate idempotency key |
| Jobs | Queue → running → terminal | Unknown job, unauthorized cancel | Concurrent duplicate enqueue, worker claim race, stale heartbeat, retry ceiling |
| Exports/deletion | Tenant-owned export and deletion | Cross-tenant ID, missing artifact | Repeated delete, storage failure after metadata state changes |
| Audit/operations | Owner/admin access | Viewer/anonymous access | Nested secrets, DSN credentials, traceback leakage |

## Security exploit scenarios

- IDOR: create resources in tenant A, then replay dataset/model/job/export IDs from tenant B. Expect 404/403 and no changes to tenant A.
- RBAC: a viewer must not upload, train, score, cancel another user's job, delete or access audit even when direct POSTs are sent.
- CSRF/session: mutation without a token fails; successful login rotates the token; logout revokes old session versions.
- Injection/XSS: place SQL metacharacters and stored HTML/SVG payloads in IDs, filenames and dataset values; SQL uses parameter binding and Jinja must escape output. Spreadsheet formulas must be neutralized on export.
- Artifact integrity: alter joblib, metadata, manifest, organization ID or signing key; reject before deserialization.
- Operational secrets: inject fake password/token/DSN values into nested audit details and exceptions; rendered logs must not disclose any secret or customer rows.
- PostgreSQL RLS: verify all tenant-owned tables with the exact web/worker roles; both remain NOBYPASSRLS; web cannot claim jobs and worker cannot read identity/password data.
- Scope: current app uses cookie sessions rather than JWT; no NoSQL store or user-controlled remote URL fetch path was identified in the reviewed route surface.

## API/database resilience

Exercise malformed requests and documented 400/401/403/404/405/413/429/503 contracts; inject transaction failure between metadata/outbox/idempotency/audit writes; simulate PostgreSQL timeout, wrong CA/hostname, pool exhaustion and disconnects around COMMIT; take Redis offline to confirm rate limits fail closed; terminate workers during model/export writes and verify stale-job recovery without duplicate outputs or orphaned rows.

## Performance/chaos acceptance

Run only against isolated staging with synthetic data, never the public free Render demo.

| Profile | Load | Gate |
|---|---|---|
| Smoke | 1 VU, 5 minutes | 0 unexpected 5xx; readiness p95 <750 ms |
| Baseline | 5 concurrent users, 15 minutes, 2 MiB uploads plus reads/jobs | Error rate <1%; read p95 <500 ms; profiling p95 <5 s |
| Spike | 5→50 VUs in 10 seconds, hold 2 minutes | Graceful 429/503; no duplicate jobs or corruption; recover in 2 minutes |
| Stress | 10→25→50→100 VUs in 5-minute stages | Find saturation; before saturation p95 <2 s and 5xx <1% |
| Soak | 10 VUs for 2 hours | p95 degradation <25%; memory growth <10% after warm-up; no stuck jobs |
| Worker chaos | 50 small jobs, 10 claimers, kill one worker | One claim per job; requeued jobs recover within 90+60 seconds of worker restoration |

The k6 script in performance/k6_readiness_gate.js is readiness-only, not an authenticated ML workload benchmark.

## Changes in hardening branch

- Production `/health/ready` requires a live worker heartbeat no older than 90 seconds.
- Web and worker default to the same instance-volume path: `.worker-heartbeat`. `BANKPROPENSITY_WORKER_HEARTBEAT_FILE` overrides it when the same file is mounted in both processes.
- Logging recursively redacts sensitive dictionary/list/tuple values, bearer tokens, credentialed PostgreSQL/Redis/MySQL URLs and formatted exception tracebacks.
- Worker leases are fenced by worker ID and claim generation; SQLite and PostgreSQL retries clear prior-attempt errors and reset progress.
- Nonlinear explanations normalize browser string-form values safely under pandas 3.1; a Random Forest regression covers the mixed numeric/categorical input case.
- CI includes authenticated owner login, upload, training, worker polling, prediction, batch scoring, XLSX/PDF exports, logout revocation, anonymous denial and cross-tenant IDOR checks.
- Browser polling is tested through an offline/reconnect interval; accessible names and narrow viewport overflow are checked for training, prediction and batch forms.
- Patch version is 2.3.30.

## Remaining release gates

- [x] GitHub Actions pass across Python 3.10/3.11/3.12, PostgreSQL/RLS, Chromium/Firefox/WebKit and authenticated ML browser E2E, dependency audit and Docker (run 52620886833; 435 passed and 1 skipped per Python version; 9 dedicated PostgreSQL integration tests).
- [ ] Configure and verify the production Redis heartbeat backend in both web/worker services (or a shared heartbeat volume for a single-host deployment).
- [ ] Configure durable storage and encrypted off-site backups, then execute a real restore drill.
- [x] Extend PostgreSQL RLS, concurrent idempotency/worker-claim races and transaction-boundary recovery across tenant-owned tables (dedicated PostgreSQL CI).
- [ ] Run authenticated upload → analysis → train → score → export load tests.
- [x] Add Firefox/WebKit upload/profile/delete tests, authenticated ML/session/tenant browser tests, offline job-poll recovery, accessible-name checks and responsive overflow checks.
- [ ] Complete screen-reader/assistive-technology testing, contrast review and actual 200% browser zoom across all forms.

This is a source-based audit and release-hardening report, not evidence of a completed penetration test, DAST scan, full chaos exercise or live restore test.
