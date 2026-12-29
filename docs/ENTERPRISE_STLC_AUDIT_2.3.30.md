# Enterprise STLC & Application Security Audit — BankPropensity AI 2.3.30

Reviewed baseline: public main commit 13df9b9721a0f08641a9baeb92cc1d1831ceb94d (v2.3.29).
Review branch: qa/enterprise-stlc-2.3.30.

Latest verified CI: run [52621593349](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52621593349), PR head `4ae5754451d5925502a5de28fe2a33a2c95fb6bc` — **7/7 jobs passed**. Python 3.10, 3.11 and 3.12 each report 435 passed and 1 skipped; the matrix skip is the PostgreSQL-only test module because `psycopg` is intentionally absent from the base Python matrix, and the dedicated PostgreSQL integration job separately passed all 9 tests. Ruff checks passed. The PostgreSQL job verified TLS, RLS isolation and worker-only queue privileges. Chromium, Firefox and WebKit upload/profile/delete, responsive and accessibility smoke tests passed. Authenticated ML browser E2E passed login, upload/profile, background training and polling, single/batch scoring, XLSX/PDF report exports, offline polling recovery, logout session revocation, anonymous denial and cross-tenant isolation. Dependency audit and production Docker build plus encrypted-storage boot passed.

Stack: Python 3.10–3.12, Flask/Jinja, HTML/CSS/JavaScript, Pandas, NumPy, SciPy, scikit-learn, Joblib, SQLite/PostgreSQL, Redis/Valkey, ReportLab, openpyxl, Gunicorn, Docker/Compose, GitHub Actions, pytest, Ruff and Playwright (Chromium/Firefox/WebKit).

**Audit decision: NOT APPROVED for production release.** The latest review-branch CI is green (7/7 jobs on `4ae575`; 435 passed and 1 skipped on each Python version, plus 9 dedicated PostgreSQL integration tests), but paid production infrastructure, live S3/KMS configuration and a real isolated off-site restore drill remain open P1 blockers.

This is a source-code, CI-configuration and deployment-specification audit. It is not a third-party penetration test, live DAST scan, production backup restore or measured capacity test. Findings distinguish observed defects from limitations and unexecuted scenarios.

## Current-state revalidation — 2026-12-30

**This addendum supersedes time-sensitive deployment, CI and infrastructure statements in the original point-in-time review below.** The original audit remains as historical evidence for the 2.3.30 hardening work.

- Current GitHub `main`: `609ec0d2a03b90ba09846413c50f5ce35bc1ff8f`. PR #27 is merged; the dataset-compatibility README update in PR #28 is also merged.
- Latest verified application CI: [run 52622560904](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52622560904), 7/7 jobs succeeded on `09103c924f0cda6e50facc972091962ae804f3e8`. Python 3.10/3.11/3.12 each report 435 passed and 1 skipped; dedicated PostgreSQL integration reports 9 passed; cross-browser and authenticated ML E2E, dependency audit and container build succeeded.
- Render reports the public BankPropensity Free web service as live at deployment `dep-dcq2u759el5s73fkt3n0`, serving application commit `09103c924f0cda6e50facc972091962ae804f3e8`. Current `main` is one documentation-only README commit ahead; no application-code difference is implied by that doc commit.
- The connected Render workspace inventory contains no managed PostgreSQL instance. The public service remains a Free web service. A separate production worker, durable production database, live S3/KMS bucket/role configuration, and verified off-site restore have not been evidenced. Do not use the public demo for confidential or customer data.
- No paid infrastructure has been provisioned. Production hosting and disaster recovery remain P0 operational release blockers. The public demo must remain separate.
- The current remediation branch `fix/enterprise-stlc-closeout-20261230` adds synchronous forecast-history preflight validation, a regression for long time-series gaps, a Python 3.13 CI matrix entry, CodeQL analysis for Python and GitHub Actions, an authenticated ML k6 workload, and refreshed QA documentation. These changes are pending CI and must not be described as passed until their workflow runs finish.
- The current GitHub-reviewed Pillow advisory for [CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) still lists affected versions through 13.0.0 and no patched version. Keep the existing narrow reachability exception; do not claim it is fixed.

**Current release decision: NOT APPROVED for production.** This remains a source/CI/deployment-specification audit, not a completed third-party penetration test, live authenticated DAST, measured load/soak/chaos exercise, production backup, or restore certification.

## Executive release status

| Severity | Count | Decision |
|---|---:|---|
| P0 — Catastrophic confirmed exploit | 0 | No P0 was proven by this source review. |
| P1 — Critical release blocker | 5 | Three software/deployment defects are closed by code and CI; two operational blockers (durable hosting and proven off-site recovery) remain open. |
| P2 — Major | 7 | Two software contract defects (dataset upload idempotency and API v1 schema coverage) are implemented and tested; five governance, dependency and staging-evidence areas remain open. |

### P1 findings

| ID | Finding | Evidence | Status |
|---|---|---|---|
| DEP-001 | Production Compose omitted the mandatory storage-encryption key from both web and worker environments. Both processes require it in production; startup would fail rather than run without encrypted storage. | docker-compose.yml; web.create_app; worker.build_worker_dependencies | Fixed on this branch; resolved-config contract test added. |
| DEP-002 | Compose worker used /tmp/bp-worker-heartbeat while web readiness checks the web-configured heartbeat under BANKPROPENSITY_INSTANCE. The worker's own healthcheck could pass while web readiness returned 503. | docker-compose.yml; worker_health.heartbeat_path; web.readiness | Fixed on this branch; both services now use the same path and named volume. |
| OPS-001 | The public Render Free demo still uses demo-grade persistence and is not appropriate for customer data. A separate production Blueprint candidate now declares managed PostgreSQL, web, worker, persistent private Redis, S3/KMS artifact storage and Redis-backed cross-service heartbeat. | render.yaml; render-production.yaml; worker_health.py; storage.py; Render workspace plan/service/deploy history; GitHub main CI | Open: the 2026-12-30 read-only Render inventory found no Postgres instances or projects; only the public BankPropensity Free web service, an unrelated DataForge Free web service, and one BankPropensity Key Value test resource (Free, suspended, persistence off) exist in the workspace. No paid production web/worker/Key Value services or live S3 bucket/IAM/KMS credentials exist. The BankPropensity service remains configured for `main` + `checksPass` auto-deploy, but its latest live deploy (`dep-dcpo84uc6qcc73bvh1rg`) serves commit `20117f3`; GitHub `main` remains one commit ahead at `13df9b9721a0f08641a9baeb92cc1d1831ceb94d` (`13df9b9`), and no later Render deployment event is recorded. The latest push CI for that main commit passed. No redeploy was triggered; investigate the missing auto-deploy event separately. Keep the public demo separate and unchanged. |
| OPS-002 | No encrypted off-site backup has been executed against a real production backup bucket, and no isolated restore drill or measured RPO/RTO exists. | storage.py; backup.py; scripts/backup_production.py; scripts/restore_production.py; scripts/publish_s3_restore_snapshot.py | Code is implemented and CI-tested: S3 backup snapshots the complete authoritative object prefix; restore checks an empty target prefix before the database restore, then imports objects; failed object publication preserves the local snapshot and has a retry command. Real S3/KMS/versioning/retention/IAM and an isolated restore remain open. |
| REC-001 | A restore under an operator UID could publish private 0700/0600 artifacts unreadable by the Docker runtime UID 10001. | backup.py; Dockerfile; scripts/restore_production.py | Fixed on this branch: restore chowns the staged tree to configurable runtime UID/GID (default 10001:10001), preserves private modes and aborts before DB restore if ownership cannot be assigned. |

### P2 findings fixed on the review branch

The API v1 contract work is also complete for the currently implemented read endpoints: `docs/openapi-v1.json` defines OpenAPI 3.1 schemas and the regression suite checks the relevant 401/403/404/405/429/500/503 envelopes. This does not imply a public API compatibility guarantee beyond those three current endpoints.

| ID | Finding | Evidence | Status |
|---|---|---|---|
| DATA-001 | Dataset upload accepted repeated submissions as new datasets because every POST generated a fresh ID. A double-click/retry could create duplicate dataset records, audit entries and automatic analysis work. | web.py upload route; datasets migration; upload form; regression tests | Fixed: upload form carries a 128-bit request token; a SHA-256 fingerprint binds it to filename, sheet selection and exact bytes; a partial unique index scopes the token to organization/user; identical replay resolves to the original dataset, conflicting payloads return 409, and concurrent losing attempts remove only their own artifacts. |

## Phase 1 — Functional flows and edge-case matrix

### User journeys and state transitions

Primary lifecycle: anonymous → login or local guest → authenticated organization context → upload → profile → automatic workflow planning → queued job/outbox → worker claim → running/heartbeat → succeeded/failed/cancelled → score/report/export → deleting → deleted.

The application also supports target-free clustering/anomaly analysis and forecasting. Training, analysis, export and deletion cross the database/filesystem boundary and must be tested as cross-resource transactions, not merely HTTP responses.

| ID | Flow / state transition | Positive path | Negative path | Boundary, race and edge cases |
|---|---|---|---|---|
| F-01 | Login/session | Valid account, active membership, correct password | Invalid password, unknown email, disabled user, revoked session | 12-character minimum, long password, Unicode, repeated attempts, concurrent logout, old cookie replay |
| F-02 | Logout/revocation | Logout clears cookie and increments session version | DB failure must not claim logout succeeded | Two concurrent logout requests; replay prior cookie; audit write failure after revocation |
| F-03 | Authorization/RBAC | Owner/admin/analyst/viewer use allowed actions | Direct POST/API attempt by insufficient role | Every route by role, not just hidden UI controls; role change during active session |
| F-04 | Tenant isolation | User reads resources inside active organization | Replay another tenant's dataset/model/job/export ID | Route, query, form and JSON IDs; encoded traversal and SQL metacharacters |
| F-05 | CSV upload | Valid UTF-8 CSV with valid header and rows; same request-token replay resolves to the original dataset | Missing file, unsupported extension, invalid UTF-8, ragged rows; reuse token with different payload returns 409 | 0-byte, header-only, 50,000/50,001 rows, 200/201 columns, 4,096/4,097 chars, duplicate trimmed headers; double-click/concurrent retry yields one dataset and one upload audit event |
| F-06 | XLSX upload | Valid workbook and selected sheet | Corrupt ZIP, invalid workbook, absent sheet | ZIP bomb ratio, 10,000/10,001 entries, expanded bytes around 128 MiB, macros/external links, formulas, hidden sheets |
| F-07 | Dataset profiling | Numeric, categorical, boolean, date and text fields | Unsupported or malformed structure | All-null, one-row, constant columns, high cardinality, duplicate rows, leading-zero identifiers, locale-specific numbers |
| F-08 | Automatic analysis planner | Supported classification/regression/forecast/unsupervised jobs queued | Ambiguous target/date/measure requires review | No target, multiple targets, one-class outcome, rare class, missing values, double-submit, partial job enqueue |
| F-09 | Supervised training | Binary, multiclass or regression completes and persists metrics | Invalid target, unsupported task, forbidden role, resource failure | Small sample, one-class fold, extreme imbalance, target leakage, infinity, timezone/DST split, worker kill |
| F-10 | Target-free analysis | Valid clustering/anomaly analysis | Too few rows/features, sensitive-only feature set | High-cardinality categories, duplicate vectors, all-constant features, extreme outliers, repeatability |
| F-11 | Forecasting | Valid date/time series and measure | Ambiguous axis/aggregation or insufficient history | Duplicate periods, irregular gaps, DST forward/backward, multiple time zones, 24-period horizon cap |
| F-12 | Single prediction | Schema-compatible scalar JSON | Unknown field, wrong type, malformed JSON | 64 KiB cap, depth 24, 5,000 nodes, 4,096-char string, duplicate JSON key, NaN/Infinity, invalid Unicode |
| F-13 | Batch scoring | Valid CSV/XLSX matching training schema | Missing/invalid file or forbidden role | Empty file, missing/extra columns, row cap, duplicated request, interruption during staging |
| F-14 | Job lifecycle | queued → running → terminal with progress | Unknown job, unauthorized cancel, exhausted retries | Two workers claim simultaneously, stale lease, heartbeat lost, retry after crash, cancel/complete race |
| F-15 | Dataset/model deletion | deleting → storage cleanup → deleted | Active jobs reject deletion; storage failure leaves hidden deleting state | Double-click, simultaneous score/delete, crash after DB state change, missing file, orphaned exports |
| F-16 | Reports/exports | Tenant-owned PDF/XLSX/CSV download | Cross-tenant or unknown export ID | Tampered extension/name, symlink artifact, deleted model, storage key rotation, interrupted response |
| F-17 | Audit/metrics | Owner/admin audit; token/admin metrics | Anonymous/viewer access rejected | Long query, large audit volume, malicious metadata, secrets in nested values, forged bearer token |
| F-18 | Health/readiness | Liveness and dependency checks healthy | DB/Redis/storage/worker failure returns unavailable | Cold start, worker idle, long fit, missing/stale heartbeat, shared-volume permission failure |
| F-19 | Guest workspace | Guest uses bounded demo workspace | PostgreSQL guest mode denied; creation budget exceeded | Cookie clearing, same IP, concurrent expiry/activity refresh, queued jobs during expiry |
| F-20 | Deployment/startup | Web and worker use distinct restricted roles and shared files | Missing TLS CA, weak role, missing secret or wrong backend stops startup | Wrong hostname cert, expired CA, pool exhaustion, deployment restart, key mismatch |

### High-risk executable regression tests

These are real pytest tests, not pseudocode:

| Risk | Test function | File |
|---|---|---|
| Cross-tenant IDOR for dataset read/report/delete/train | test_cross_tenant_dataset_idor_is_not_found_for_read_mutate_and_report | tests/test_release_gate_additions.py |
| Viewer bypass by direct POST | test_viewer_cannot_upload_train_or_delete_even_with_known_dataset_id | Same |
| CSRF enforcement and token rotation | test_csrf_is_required_for_login_and_mutations_and_rotates_after_login | Same |
| Hostile CSV ingestion | test_csv_parser_rejects_ragged_duplicate_empty_and_oversized_cells | Same |
| Idempotency replay/conflict and malicious prediction JSON | test_idempotency_and_prediction_contract_reject_replay_conflict_and_malicious_json | Same |
| Dataset-upload replay with changed-content rejection | test_dataset_upload_replay_is_idempotent_and_payload_conflict_is_rejected | Same |
| Concurrent dataset-upload double-submit | test_concurrent_dataset_upload_retries_create_one_dataset | Same |

Run from repository root:

    python -m pip install -e ".[dev]"
    python -m pytest -q tests/test_release_gate_additions.py tests/test_security_remediation.py tests/test_runtime_hardening.py
    python -m pytest -q tests/test_deployment_contracts.py tests/test_backup_recovery.py tests/test_adversarial_release.py
    python -m ruff check src tests scripts

The deployment-contract suite rejects missing/mismatched secrets, heartbeat path drift, identical PostgreSQL DSNs, the same PostgreSQL login under different DSNs, missing role identities and non-shared artifact volumes. Adversarial tests also verify Tenant B cannot access Tenant A model, job, API or export IDs; race identical/conflicting job idempotency submissions and concurrent worker claims; and roll back job/outbox/idempotency rows when audit persistence fails. Upload tests verify same-token replay, conflicting bytes, concurrent double-submit and single dataset/audit creation.

## Phase 2 — OWASP Top 10 security audit

| Category | Source assessment | Exploit-oriented verification | Severity / disposition |
|---|---|---|---|
| A01 Broken Access Control | Resource lookups are organization-scoped; server-side role permissions and PostgreSQL forced RLS are implemented. | Tenant A dataset/model/job/export IDs are replayed from Tenant B across detail, predict, delete, job status/cancel, export and API routes. Assert 404 and unchanged Tenant A rows. | SQLite IDOR regression coverage exists. PostgreSQL CI checks visibility for all nine RLS-protected tables through actual web and worker logins, verifies ENABLE/FORCE RLS, rejects cross-tenant inserts into six tenant-owned tables, and tests cross-tenant UPDATE/DELETE across all nine tables as zero-row RLS results or privilege denials. A live PostgreSQL privilege matrix verifies the four SECURITY DEFINER functions: web-only login lookup, worker-only claim/reclaim, operator-only expiry purge, no PUBLIC execution, pinned search_path, NOLOGIN/NOBYPASSRLS definer ownership, and no web/worker membership in the definer role. Actual wire-level disconnect and process-crash tests remain open. |
| A02 Cryptographic Failures | Passwords use scrypt; artifacts use AES-GCM; model manifests are signed; production PostgreSQL uses verify-full TLS; Redis connections use verified rediss. S3 uploads add SSE-S3 or SSE-KMS. | Wrong encryption key, wrong CA, hostname mismatch, modified ciphertext, altered manifest, key loss and restore. | S3/KMS code paths and fake-client tests pass. Production KMS key policy, real bucket controls and key recovery drill remain open. |
| A03 Injection | SQL values are parameterized; CSV/XLSX readers bound structure and size; Jinja autoescaping and restrictive CSP are configured. | SQLi strings in IDs/sort/pagination/upload values; stored/reflected XSS in filenames/labels; CSV formula payloads; workbook formula payloads; unsafe shell invocation. | No confirmed injection vulnerability in inspected paths; automated payload coverage incomplete. |
| A04 Insecure Design | Ambiguous targets/forecast aggregation require review; guest creation and uploads have budgets; job queue uses idempotency/outbox. | Conflicting targets, ambiguous measure aggregation, unsupported modalities, target leakage and mass assignment of organization/user IDs. | P2: define formal ML governance, data retention and human review policy. |
| A05 Security Misconfiguration | Security headers, secure cookies, HSTS, trusted-proxy hop configuration and production fail-closed startup exist. | Resolve Compose config; remove required keys; substitute heartbeat path; set wrong proxy count; boot with weak roles. | P1 DEP-001/002 fixed in branch; CI contract added. |
| A06 Vulnerable Components | CI audits the resolved production dependency tree and ignores only CVE-2026-137940 while the configured index has no patched compatible Pillow wheel. A tested AST guard fails closed if upload formats or application Pillow usage changes. | Keep the temporary exception narrow; inspect every dependency refresh; verify the guard catches direct/aliased/wildcard/dynamic imports; remove the ignore when upstream ships a patched release. | P2 remains open: Pillow 13.0.0 is not patched. The guard is a reachability tripwire, not remediation or a security sandbox. |
| A07 Identification & Authentication | Password minimum 12; login limits 10/min and 40/hour; production cookie is secure; login rotates session/CSRF token; session version checked per request. | Brute force by account/IP; unknown-user timing; fixation; old session replay after password change/logout; cookie flags; malformed next URL. | No JWT used; JWT-specific flaws do not apply. P2: enterprise SSO/MFA and recovery flows are not in scope. |
| A08 Software & Data Integrity | Model files are integrity-checked before joblib deserialization; job/outbox share a transaction; migrations use checksums; dataset upload requests are fingerprinted and protected by a per-tenant/user unique key. | Tamper model bytes/manifest/tenant ID; replay upload/job; submit same upload token with a different payload; alter applied migration; fail between artifact publish and DB commit. | Upload replay/conflict/concurrent-submit regression tests pass. SQLite and live PostgreSQL regression tests both commit the dataset + audit row, then simulate loss of the post-COMMIT acknowledgement and verify reconciliation returns the original dataset without duplication. This is not a TCP disconnect during COMMIT or a process-kill test; those remain open. |
| A09 Logging & Monitoring | Request IDs, structured logs, audit events, metrics and recursive secret redaction exist. | Inject fake secrets in nested values and tracebacks; verify no password, token, DSN or customer row is logged. Test alert delivery and audit retention. | P2: SIEM retention, alert routing and incident drills not evidenced. |
| A10 SSRF | No user-supplied URL-fetching workflow or outbound webhook/API integration was found in reviewed routes. | Add tests for import URL fields, report image fetches and future webhooks; enforce egress policy if introduced. | No current SSRF entry point identified; re-audit if outbound fetch is added. |

### Specific authorization and input probes

| Probe | Expected safe result |
|---|---|
| GET dataset belonging to Tenant A as Tenant B | 404; no metadata |
| POST dataset delete as Tenant B | 404; row and file unchanged |
| POST train as viewer | 403 |
| Mutating route without CSRF | 400 |
| Replay pre-login CSRF token after login | Rejected; token rotated |
| Replay old cookie after revocation | Session invalid |
| Prediction JSON with duplicate keys, NaN, unknown feature or nesting | Validation response; never 500 |
| Resource ID with SQL metacharacters or path traversal | 404; query scope unchanged |
| Credentialed DSN in worker exception | Password absent from structured logs |
| Tampered joblib/manifest | Integrity check fails before deserialization |

### Authentication/session specifics

- There is no JWT implementation in the reviewed application; JWT algorithm/claims checks do not apply.
- Current auth is a signed Flask session with database revalidation. Test expiry, signing-key rotation, password-change invalidation and session-version revocation.
- Login is rate-limited, but production abuse tests must use Redis; process-local memory limits do not coordinate across replicas.
- Password reset, MFA, OIDC/SAML SSO and self-service provisioning are not present in the reviewed route set. Treat these as enterprise identity requirements, not implemented controls.

## Phase 3 — API, database and integration resilience

Routes/API surfaces include login/logout; dataset upload/detail/delete/report; train/forecast/unsupervised; model predict/batch-score/report/delete; job detail/cancel; exports; audit; health/readiness/metrics; and API v1 jobs/datasets/models.

| Scenario | Required contract |
|---|---|
| Missing/invalid JSON or form field | 400 with client-safe error; no traceback |
| Unauthenticated JSON API | 401 JSON error envelope with `error`, `code` and `request_id`; never login HTML |
| Authenticated but forbidden role | 403; denial audit where applicable |
| Cross-tenant/unknown ID | 404 to avoid confirming resource existence |
| Unsupported method | 405 |
| Oversized upload | 413 |
| Rate limit reached | 429 and retry guidance |
| PostgreSQL/Redis unavailable | 503, not false success |
| Unexpected exception | Generic 500 body; detailed server log redacted |
| Pagination boundary | first/last/zero/negative/non-integer values safely bounded |
| Schema drift | OpenAPI 3.1 contract now documents the three existing v1 read endpoints; expand compatibility tests as mutation endpoints are exposed |

### Database integrity and concurrency

The database layer opens transactions, sets transaction-local PostgreSQL tenant/user context, uses RLS, rolls back on exceptions and bounds the PostgreSQL pool to 64 connections. PostgreSQL pool timeouts/closed-pool and psycopg operational/interface failures are converted to a sanitized `DatabaseUnavailableError`, which the web layer maps to HTTP 503 with `Retry-After: 30`; SQL/programming exceptions are not broadly swallowed. Jobs use a transactional outbox, idempotency fingerprint and worker lease/heartbeat.

SQLite concurrency regressions prove that 10 parallel identical idempotency submissions create one job/outbox, conflicting reuse permits only one payload to win, and 12 concurrent workers claim 12 distinct jobs. SQLite rollback tests cover user + membership + audit atomicity; the dedicated PostgreSQL integration test now forces a failure after dataset metadata and audit writes and proves both rows roll back. Pool timeout-to-503 mapping and pool-size bounds are also tested. These do not replace PostgreSQL concurrency/load testing.

Remaining adversarial tests:

1. Extend atomic rollback coverage to every job kind and the outbox dispatcher transaction; dataset metadata + audit rollback is now verified against PostgreSQL.
2. Simulate disconnect after COMMIT is sent; query DB before deleting filesystem artifact.
3. Launch 10 workers against 100 queued jobs; prove each job is claimed once, outbox is consistent and no job is stranded.
4. Replay one idempotency key with same payload, changed target, changed dataset and concurrent requests.
5. Exercise real PostgreSQL pool exhaustion and lock contention under load; verify bounded wait, 503/timeout and no connection leak. The exception-mapping behavior is unit-tested.
6. Kill worker during model save/export; verify stale job recovery, signature checks and cleanup.
7. Add database commit-disconnect reconciliation and worker-function privilege tests. Completed: SQLite and PostgreSQL post-COMMIT acknowledgement-loss simulations plus the exact four-function role/PUBLIC grant matrix. Still open: wire-level connection loss during COMMIT and process crash/restart between commit and HTTP response.
8. Execute a real encrypted backup and restore into an isolated PostgreSQL cluster; verify runtime UID/GID 10001 access, role/ACL preservation, tenant counts, file checksums and model loading.

### Third-party dependency failure handling

No external business API was found in the workflow. The two operational dependencies are PostgreSQL and Redis/Valkey.

| Dependency fault | Injected failure | Expected behavior |
|---|---|---|
| PostgreSQL | DNS failure, connect timeout, TLS CA mismatch, wrong hostname, pool exhaustion, disconnect during commit | Fail closed; readiness 503; no false success; uncertain commit reconciled |
| Redis/Valkey | Connection refused, TLS failure, timeout, malformed reply | Rate-limited routes fail closed with 503 and Retry-After; no silent fallback |
| Filesystem | Read-only volume, full disk, missing directory, permission denied | No partial succeeded job; artifact/state reconciled |
| Artifact key | Wrong/lost encryption or signing key | Fail closed; no plaintext fallback; documented recovery |
| Browser/static assets | Slow/failed JS/CSS | Actionable errors; no silent duplicate submit |

There is no real external API 429 scenario to test until such an API is added.

## Phase 4 — Performance, resilience and chaos plan

Run against isolated staging with synthetic data and dedicated test accounts. Never load-test the public free Render demo or upload customer data. Thresholds below are proposed release gates, not claimed measurements.

| Profile | Workload | Suggested acceptance |
|---|---|---|
| Smoke | 1 VU, 5 min; login, workspace, lists and readiness | 0 unexpected 5xx; read p95 <750 ms |
| Baseline | 10 VUs, 20 min; authenticated reads, 2 MiB CSV uploads, 5 small analysis jobs | Error <1%; list/read p95 <500 ms; small upload/profile p95 <5 s |
| Spike | 10→50 VUs in 30 sec; hold 5 min | <1% unexpected 5xx; controlled 429/503; recover within 2 min |
| Stress | 25→50→75→100 VUs in 5-min stages | Find saturation; pre-saturation p95 <2 s; no tenant leakage or duplicate job execution |
| Soak | 15 VUs, 4 hours; repeated upload/profile/status/export | p95 drift <20%; memory growth <10% after warm-up; no stuck jobs |
| Worker contention | 10 workers, 100 jobs | One claim per job; all jobs terminal; outbox consistent |
| Worker chaos | Kill worker during model fit/export | Lease recovers; partial output not downloadable; no invalid artifact loaded |
| Redis chaos | Stop Redis 60 sec | Fail closed 503; no silent rate-limit bypass |
| DB chaos | Restart Postgres during enqueue/commit | No false success; rollback or commit reconciliation |
| Disk pressure | Fill volume to 95% or mount read-only | Controlled failure, no corrupt manifest and no false success |

### Dataset tiers

- Small: 1,000 rows × 20 columns, mixed types.
- Medium: 10,000 rows × 50 columns, 5% missingness.
- Upper supported boundary: 50,000 rows × 200 columns, near 20 MiB request cap.
- Invalid boundary corpus: 50,001 rows, 201 columns, duplicate headers, ragged CSV, 4,097-character cell, malformed UTF-8, corrupt XLSX and ZIP expansion ratio over 100.

### Frontend/browser resiliency

CI exercises Chromium, Firefox and WebKit through the home page, upload form, dataset profile and delete flow. In each browser, the first upload is committed using the browser context's shared-cookie request client while its acknowledgement is discarded; the unchanged upload form then retries the same token and must resolve to the exact same dataset URL. Each browser also checks horizontal overflow at 320/640/768/1024/1440 px, verifies the skip link is the first keyboard focus target, and checks file/worksheet labels and help/error descriptions. The upload keyboard sequence is checked from file picker → worksheet → Cancel → submit, and an unsupported extension must clear the selection while populating an assertive error region. A 640 CSS-pixel viewport is a zoom-equivalent layout check, not actual browser zoom.

- Verified in CI across Chromium, Firefox and WebKit: home page, upload, post-commit lost-acknowledgement replay, offline form submission failure followed by online retry with the unchanged token, delayed-response rapid double-submit prevention (exactly one POST), dataset profile and delete.
- A separate authenticated Chromium workflow seeds two tenants and covers login, dataset upload, supervised training, real worker execution, job polling, single-record prediction, batch scoring, CSV/XLSX/PDF export, logout revocation using a copied pre-logout cookie, anonymous API denial and cross-tenant 404 responses for dataset/model/job/export resources.
- The authenticated workflow also disconnects browser networking during active job polling, verifies automatic retry after reconnection, and checks that a successful poll clears the stale transient warning. Training, prediction and batch forms are checked for programmatic accessible names; prediction and batch pages are checked for horizontal overflow at 320/640px.
- Training/prediction and export are not exercised in all three browser engines; the authenticated ML workflow currently runs in Chromium. Session expiry due to elapsed timeout, password-change revocation, production-domain cookie behavior and cross-browser authenticated workflows remain open.
- Offline/online: upload-page offline form failure and reconnect/retry are covered in all three engines. Job-status polling recovery is covered in Chromium. Offline during training submission, batch upload, and artifact download/recovery remains open.
- Slow 3G: 400 ms RTT/constrained bandwidth, measured upload/error behavior and CSRF expiry remain open.
- Accessibility still open: screen-reader/assistive-technology validation, actual browser 200% zoom, contrast review and complete keyboard/focus management across every form. Current checks cover form accessible-name markup, upload keyboard traversal and alert associations, not WCAG certification.
- Responsive: upload/profile and original smoke pages check 320/640/768/1024/1440px in Chromium/Firefox/WebKit; ML prediction and batch pages check 320/640px in Chromium. The 640px viewport is a zoom-equivalent proxy, not actual browser zoom.
- Memory: repeat navigation and chart rendering for 2 hours; inspect detached DOM nodes, listeners and retained arrays.

### Performance tooling caveat

performance/k6_readiness_gate.js measures only readiness. performance/k6_authenticated_baseline.js adds authenticated dashboard/list/API read traffic with login rate-limit-safe per-VU sessions; it still does not measure upload, AutoML, scoring or export throughput. Do not derive full application capacity from either script.

## Phase 5 — Executable tests and release gate

Commands from repository root:

    python -m pip install -e ".[dev]"
    python -m ruff check src tests scripts
    python -m pytest -q tests/test_release_gate_additions.py
    python -m pytest -q tests/test_deployment_contracts.py
    python -m pytest -q

For live PostgreSQL tenant/RLS tests, install prod extras and set isolated admin/web/worker DSNs before running tests/test_postgres_ci.py.

To validate resolved Compose configuration, provide required Compose environment variables, then run:

    docker compose config --format json > compose.resolved.json
    python scripts/check_compose_contract.py compose.resolved.json

The Compose checker verifies same signing/encryption secrets, distinct web/worker PostgreSQL DSNs, shared named artifact volume and shared heartbeat path.

## Release decision and remaining work

### Must close before production approval

- [x] Run resolved Compose contract in CI and verify both services start with the storage-encryption key and shared volume.
- [ ] Provision durable production database and artifact storage; do not use Render Free SQLite/ephemeral filesystem.
- [ ] After production web/worker services exist, add their exact regional outbound CIDRs to the Postgres and Key Value allowlists in the Blueprint; verify external Postgres `sslmode=verify-full` and external Key Value `rediss://` certificate/hostname validation from both services. Keep auto-deploy off until allowlists are configured; never use `0.0.0.0/0`.
- [ ] Apply the separate artifact/backup bucket HTTPS and SSE-KMS policies, least-privilege application and backup-operator IAM roles, and exact per-service Render OIDC trust (Pro+) or Dashboard-managed restricted credentials.
- [ ] Configure the S3 bucket, KMS, versioning, retention/Object Lock and IAM policy; execute scripts/backup_production.py with services quiesced.
- [ ] Restore with scripts/restore_production.py into a separate empty PostgreSQL cluster/instance; verify application UID/GID 10001 can read artifacts, models/files/keys and role/ACLs, then record RPO/RTO and checksums.
- [ ] Run authenticated load and worker-chaos tests in staging.
- [x] Extend PostgreSQL web-role RLS checks: CI now verifies visibility and FORCE RLS across all nine tenant tables, six cross-tenant insert denials, and cross-tenant UPDATE/DELETE zero-row or privilege-denied outcomes across all nine tables.
- [x] Add worker-role tenant-scoped read checks across six worker-readable tables and cross-tenant job UPDATE/idempotency DELETE probes; worker identity-table/global-maintenance privileges are also denied.
- [x] Extend PostgreSQL worker-role cross-tenant UPDATE/DELETE probes to all nine tenant tables; each operation must be a zero-row RLS result or an explicit privilege denial.
- [x] Simulate a post-COMMIT acknowledgement loss in SQLite and live PostgreSQL; verify upload reconciliation returns the single committed dataset and audit row. These are post-commit exception simulations, not a wire-level TCP disconnect.
- [x] Assert the exact execute-grant matrix for lookup, claim, reclaim and expiry-purge SECURITY DEFINER functions; verify no PUBLIC grants, pinned search_path, NOLOGIN/NOBYPASSRLS definer ownership and no runtime membership in the definer role.
- [x] Add Chromium/Firefox/WebKit E2E that commits an upload, discards the successful HTTP response, retries the original form token and asserts both requests resolve to the same dataset URL.
- [x] Inject an actual PostgreSQL connection loss while COMMIT is in flight; the live integration test terminates the active backend during COMMIT and verifies the transaction/artifacts fail closed.
- [x] Crash a separate web process immediately after a committed upload but before the HTTP acknowledgement; replay the same token from another request and verify a single dataset and audit event.
- [ ] Extend sustained process-kill/chaos coverage to production-like staging with measured restart/recovery objectives.
- [x] Add responsive viewport overflow checks at 320/640/768/1024/1440 px, skip-link keyboard focus, file/worksheet labels, help/error associations, invalid-file alert behavior, upload-form keyboard traversal and 640px zoom-equivalent layout checks in Chromium/Firefox/WebKit.
- [x] Add browser-level offline upload failure and reconnect/retry with the original idempotency token in Chromium/Firefox/WebKit.
- [x] Check programmatic accessible names on training, prediction and batch-scoring controls; check upload help/error associations and keyboard traversal; check responsive overflow at the documented viewport widths.
- [ ] Complete screen-reader/assistive-technology validation, actual 200% browser zoom, contrast and focus-management checks across every form; test slow 3G, CSRF expiry and offline training/export recovery.

### Major improvements

- [ ] Replace Pillow 13.0.0 and remove the CVE-2026-137940 ignore when a patched compatible release is available. Until then, the CSV/XLSX-only + no-Pillow-import AST guard remains a temporary risk control, not a fix.
- [ ] Add enterprise SSO/MFA, password reset/recovery and account lifecycle integration if required.
- [ ] Add SIEM/alert integration, retention, secret rotation drill and incident response exercise.
- [x] Add OpenAPI 3.1 schemas and contract regression for all three currently implemented API v1 read endpoints, including 401/403/404/405/429/500/503 responses.
- [ ] Extend the authenticated k6 read baseline to upload → profile → job status → scoring/export after a safe cleanup strategy is defined.
- [ ] Establish ML model registry/lineage/drift governance before regulated decisioning use.

**Additional code-level hardening on this branch:** managed PostgreSQL migration 0013 now computes the legacy source-IP digest from `host(inet)` so it matches application-side bare-IP hashing, performs the one-time privacy scrub as the migration/table owner inside the migration transaction, and restores `FORCE ROW LEVEL SECURITY` before commit; neither the web nor worker runtime gains audit-event UPDATE rights. Regression tests verify the hash, raw-IP removal, tenant-scoped visibility and runtime privilege boundaries. Encrypted off-site backup upload and restore use boto3's standard credential chain (Render OIDC, restricted IAM role/key or operator profile), enforce an exact `s3://bucket/object` URI, upload with SSE-KMS, and download atomically to a private path without following symlink ancestors; the restore CLI accepts `--backup-s3-uri`. The production Docker image installs PostgreSQL 18 client tools and verifies `pg_dump`/`pg_restore` availability. Least-privilege AWS application and backup-operator IAM policies, separate HTTPS/KMS bucket policies, and exact per-service Render OIDC trust templates are committed with regression contracts; they are templates and have not been applied in AWS. Dataset upload retries are idempotent via fingerprinted request tokens and a per-tenant/user unique index; interrupted automatic analysis resumes with deterministic job keys; upload rollback and token-preservation paths are tested; the S3 backend uses AES-GCM client encryption and SSE-S3/SSE-KMS, hydrates separate web/worker caches, publishes signed manifests last, and supports complete S3 backup snapshot export/restore import; restore rejects non-empty S3 target prefixes, applies runtime UID/GID ownership and keeps restrictive modes; a retry tool republishes preserved S3 restore snapshots; backup DSN parsing honors libpq query overrides; PostgreSQL runtime roles are provisioned with a checked operator script; Render split-service heartbeat uses verified Redis while Compose retains file mode; PostgreSQL tests cover all nine tenant tables for web/worker read and cross-tenant DML isolation; browser E2E now covers upload/profile/delete across Chromium/Firefox/WebKit and authenticated ML/login/training/job-poll/single-score/batch-score/CSV/XLSX/PDF export in Chromium, with offline polling recovery, logout revocation and cross-tenant IDOR assertions. CI also checks responsive page overflow, programmatic accessible names and the upload keyboard/error sequence. These controls are source/CI tested with fake S3, not a live cloud-object-store or disaster-recovery certification.

**Final assessment:** code-side work for durable S3 artifact storage, Redis cross-service health, PostgreSQL runtime roles, encrypted boto3 backup upload/download, restore-from-S3 support, PostgreSQL 18 backup tooling and least-privilege AWS policy templates is implemented and CI-tested. Production hosting and off-site recovery are still not operationally proven because Render billing is not enabled, no production Postgres/Key Value resources or S3/KMS buckets/roles are provisioned, the exact Render service egress CIDRs have not been entered, and no real encrypted backup/isolated restore or RPO/RTO measurement has occurred. The AWS policy files are unpopulated templates. Measured AutoML/load/chaos and full accessibility work remain outstanding. This report does not certify the application as penetration-tested or enterprise-compliant.
