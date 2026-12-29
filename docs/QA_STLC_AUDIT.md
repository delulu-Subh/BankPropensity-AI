# BankPropensity AI — Current QA / STLC Release Audit

**Assessment date:** 2026-12-30  
**Application version:** 2.3.31 candidate  
**Reviewed main commit:** `609ec0d2a03b90ba09846413c50f5ce35bc1ff8f`  
**Current remediation branch:** `fix/enterprise-stlc-closeout-20261230`  
**Decision:** NOT APPROVED for production customer data.

## Executive status

This audit separates application-code evidence from live operational evidence. Passing automated tests does not establish that paid production infrastructure, disaster recovery, penetration testing or capacity have been completed.

| Priority | Finding | Current status |
|---|---|---|
| P0 | The public Render service is a Free demo and is not a durable production topology. | Open — external infrastructure required |
| P0 | No real encrypted off-site production backup and isolated restore drill; RPO/RTO are unmeasured. | Open — external infrastructure required |
| P1 | Real PostgreSQL, Redis/Valkey TLS, S3/KMS and least-privilege cloud IAM integration. | Code and test contracts exist; live configuration unproven |
| P1 | Independent penetration test / authenticated DAST. | Not performed |
| P1 | Authenticated application load, soak, stress and worker-chaos measurements. | Plan and k6 workflow added; not yet measured |
| P2 | Pillow CVE-2026-137940 dependency exception. | Temporary documented exception; no patched version listed by GitHub Advisory Database |
| P2 | Python 3.13 support in CI. | Added to remediation branch; CI result pending |
| P2 | Full screen-reader, manual contrast and actual 200% zoom validation. | Manual validation outstanding |
| P2 | Historical audit snapshot drift. | This document supersedes the prior stale deployment snapshot |

**P0 meaning in this report:** release-blocking operational requirements. No catastrophic application-code exploit was confirmed by the source review.

## Deployment evidence

Read-only Render inventory confirms the BankPropensity service is configured as a Free web service on the `main` branch, with a public URL and no managed PostgreSQL instance in the connected workspace. The latest inspected live deployment is `dep-dcq2u759el5s73fkt3n0`, serving application commit `09103c924f0cda6e50facc972091962ae804f3e8` and reporting `live`. Current `main` is `609ec0d2a03b90ba09846413c50f5ce35bc1ff8f`; the difference at that point is documentation-only. The Render service must not be described as a complete production SaaS deployment.

Inspected Render service: [public demo dashboard](https://dashboard.render.com/web/srv-dcockdsipgvc73f1kmug).  
Public demo: https://bankpropensity-ai-free-kcwr.onrender.com/

No paid resources were provisioned and no production/customer data should be sent to the public demo.

## Existing CI evidence

GitHub Actions run [52622560904](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52622560904) passed **7/7 jobs** for commit `09103c924f0cda6e50facc972091962ae804f3e8`: Python 3.10/3.11/3.12 test matrix, PostgreSQL integration, browser E2E, dependency audit and container build. The Python matrix reported 435 passed and 1 skipped per version; the dedicated PostgreSQL job reported 9 passed. Browser coverage includes Chromium/Firefox/WebKit upload/profile/delete, plus authenticated Chromium training, polling, single/batch scoring, exports, logout revocation and cross-tenant denial.

The remediation branch adds Python 3.13 to the CI matrix, CodeQL analysis for Python and GitHub Actions, a forecast preflight regression, and an authenticated ML k6 flow. Those additions are **pending their own CI execution** and are not counted as passed yet.

## Phase 1 — Functional and edge-case test matrix

| Flow | Positive path | Negative path | Boundary / race coverage |
|---|---|---|---|
| Authentication and sessions | Valid login/logout | Wrong password, inactive user, revoked session | CSRF absence, session fixation, old cookie replay, password change |
| RBAC and tenant isolation | Own tenant resources accessible | Viewer or foreign tenant denied | Direct POST, altered dataset/model/job/export IDs, cross-tenant API |
| CSV/XLSX upload | Valid CSV and worksheet upload | Missing, unsupported, corrupt or malformed file | 50,000/50,001 rows; 200/201 columns; duplicate headers; ragged rows; 4,096/4,097-char cell; ZIP expansion |
| Profiling and planning | Mixed numeric/categorical data and automatic plan | Ambiguous target or invalid structure | Null/constant/high-cardinality features, repeated records, duplicate submission |
| Supervised training | Binary, multiclass and regression | Invalid target, insufficient classes, invalid split | Rare classes, target leakage, infinity, chronology/group leakage, worker kill |
| Segmentation/anomaly | Valid target-free features | Insufficient usable features | All-constant, sensitive-only, high-cardinality and outlier cases |
| Forecasting | Valid date + numeric measure | Unrecognized axis, invalid target or insufficient history | Long/edge gaps, duplicate periods, 20-period boundary, timezone/DST, horizon 1/24/25 |
| Single prediction | Valid schema-aligned record | Malformed JSON, unknown field, invalid scalar | Duplicate JSON keys, nested/deep payload, NaN/Infinity, maximum body size |
| Batch scoring | Schema-compatible CSV/XLSX | Missing file or incompatible columns | Empty file, extra/missing columns, repeated submit, upload interruption |
| Background jobs | Queued → running → succeeded | Unknown job, forbidden cancellation | Duplicate idempotency key, simultaneous workers, expired lease, retry exhaustion |
| Reports and exports | PDF/XLSX/CSV generated and downloaded | Foreign export or missing artifact | Formula payload, tampered artifact, delete/export race, storage failure |
| Deletion | Dataset/model deletion succeeds | Active-job conflict | Double delete, worker crash, orphaned artifacts |
| API and readiness | Valid response and healthy dependencies | 400/401/403/404/405/413/429/503 | Malformed payload, PostgreSQL pool exhaustion, Redis outage, stale worker heartbeat |

## Phase 2 — OWASP security assessment

| Category | Source assessment | Required exploit checks / outstanding work |
|---|---|---|
| A01 Broken Access Control | Tenant-scoped resource lookups, role checks and PostgreSQL RLS exist. Cross-tenant regression tests exist. | Continue direct-IDOR tests across every resource route and real managed database role. |
| A02 Cryptographic Failures | Scrypt, AES-GCM storage, HMAC model manifests and verified TLS code exist. | Real key custody/rotation, KMS policy simulation and isolated restore remain unproven. |
| A03 Injection | Parameterized SQL, Jinja autoescaping, CSP and spreadsheet formula neutralization exist. | Run authenticated DAST and stored/reflected XSS payload corpus in staging. |
| A04 Insecure Design | Target/feature checks and leakage controls exist. | Formal ML governance, retention, fairness and human-review policy remain open. |
| A05 Security Misconfiguration | Production startup enforces secrets, CSRF, secure cookies, verified PostgreSQL/Redis TLS and runtime roles. | Verify live production configuration; do not weaken fail-closed controls. |
| A06 Vulnerable Components | CI audits the resolved dependency tree with one documented Pillow exception. | Reassess the advisory and remove the exception when an upstream patched package is available. |
| A07 Authentication | Cookie sessions, scrypt, CSRF, session rotation/revocation and login throttles exist. | MFA/SSO and recovery controls are not implemented; verify account/IP rate limits in staging. |
| A08 Software/Data Integrity | Signed manifests, transactional outbox, idempotency and lease fencing exist. | Verify real object-store publication/rollback and crash-recovery behaviour. |
| A09 Logging/Monitoring | Request IDs, structured logs, audit records, metrics and redaction exist. | SIEM, alert routing, retention and incident drills are not evidenced. |
| A10 SSRF | No user-controlled outbound URL-fetching flow was identified in reviewed routes. | Re-audit if external URL import, remote image or webhook features are added. |

### High-priority security regression commands

```powershell
python -m pytest -q tests/test_release_gate_additions.py
python -m pytest -q tests/test_security_remediation.py tests/test_adversarial_release.py
python -m pytest -q tests/test_postgres_ci.py
python -m ruff check src tests scripts
```

The PostgreSQL command requires isolated admin/web/worker test DSNs and production extras. Never point tests at the public demo or production customer data.

## Phase 3 — API, database and integration resilience

Existing tests exercise parameterized database access, transaction rollback, pool exhaustion mapping, upload idempotency, outbox consistency, job lease fencing, PostgreSQL RLS and worker/web role separation. The S3 adapter's test suite uses a fake client; it does not validate a real IAM/KMS policy or an actual cloud bucket.

| Dependency | Fault injection | Acceptance condition |
|---|---|---|
| PostgreSQL | Restart, timeout, wrong CA/hostname, pool exhaustion, disconnect during commit | Fail closed; bounded 503; rollback or reconciliation; no false success |
| Redis/Valkey | Timeout, TLS validation failure, unavailable service | Rate limits fail closed; readiness becomes unavailable |
| S3/KMS | 403, 404, 429, 5xx, timeout, corrupt or missing object | No succeeded state for missing artifact; signature/checksum verified |
| Filesystem | Read-only path, full disk, symlink, process termination | No path escape, no partial publication, recoverable state |

API v1 OpenAPI and response-envelope tests currently cover the three implemented read/status endpoints. Most mutation workflows are server-rendered forms; this is not full mutation API contract coverage.

## Phase 4 — Performance and chaos

Run only in isolated HTTPS staging with synthetic datasets and dedicated test identities. Never run against the public Free demo.

| Profile | Workload | Proposed gate (not yet measured) |
|---|---|---|
| Smoke | 1 VU / 5 min | No unexpected 5xx; readiness p95 <750 ms |
| Baseline | 10 VUs / 20 min | Error <1%; read p95 <500 ms; upload/profile p95 <5 sec |
| Spike | 10 → 50 VUs, hold 5 min | Unexpected 5xx <1%; expected 429; recover <2 min |
| Stress | 25 → 100 VUs in stages | Find saturation; pre-saturation p95 <2 sec |
| Soak | 15 VUs / 4 hours | p95 drift <20%; memory growth <10%; no stuck jobs |
| Worker contention | 10 workers / 100 jobs | One claim per job; consistent job/outbox terminal state |
| Chaos | Kill worker, stop Redis, restart DB, fill disk | No silent data loss, partial success or tenant crossover |

New staging workload: `performance/k6_authenticated_ml_flow.js` performs login, upload/profile, one supervised training job per VU, job polling, single-record prediction, metrics workbook download and logout. It defaults to one VU and requires a dedicated staging account. It creates test datasets/models that must be cleaned up after a run. It does not measure batch/PDF throughput or replace the planned soak/chaos profiles.

```powershell
$env:BASE_URL = "https://YOUR-ISOLATED-STAGING-HOST"
$env:TEST_USER_EMAIL = "qa-load-owner@example.test"
$env:TEST_USER_PASSWORD = "<secret-manager test password>"
$env:VUS = "1"
k6 run performance/k6_authenticated_ml_flow.js
```

## Phase 5 — Remediation branch changes

| Change | Purpose | Verification status |
|---|---|---|
| Shared forecast-history preflight | Validate actual rows, aggregation, missing periods and gaps before creating forecast jobs | Regression added; CI pending |
| Forecast route validation | Reject unsuitable manual forecast requests synchronously instead of enqueueing doomed jobs | Regression added; CI pending |
| Python 3.13 CI matrix | Verify the supported interpreter used in the developer environment | CI pending |
| CodeQL Python + Actions workflows | Add scheduled and PR/push static security analysis | First workflow run pending |
| Authenticated ML k6 workflow | Measure upload/profile → train → poll → predict → XLSX against staging | Script added; not yet executed |
| Current QA audit refresh | Remove outdated deployment and baseline claims | Updated on remediation branch |

## Production release gate

- [ ] Provision a separate production topology: managed PostgreSQL, dedicated worker, Redis/Valkey with verified TLS, durable encrypted S3/KMS artifacts, private networking and restricted runtime identities.
- [ ] Keep the public Free demo separate and unchanged.
- [ ] Run real S3/KMS/IAM policy and cross-instance read/write tests.
- [ ] Create a real encrypted off-site backup and restore into a separate empty database and artifact prefix.
- [ ] Verify restored data, model signatures, RLS, web/worker roles, exports and permissions; record checksums and measured RPO/RTO.
- [ ] Complete authenticated k6 baseline/spike/stress/soak tests and worker/database/Redis/storage chaos tests in staging.
- [ ] Complete independent penetration testing / authenticated DAST and remediate findings.
- [ ] Complete screen-reader/assistive-technology, keyboard, contrast and real 200% zoom validation.
- [ ] Resolve or formally accept the current Pillow advisory exception based on the upstream advisory and dependency reachability.
- [ ] Review CI results for Python 3.13 and CodeQL on the remediation branch.

**Final decision:** CI-verified application code is not the same as production-approved service. Production remains blocked until both P0 operational gates and the listed P1 evidence are complete.