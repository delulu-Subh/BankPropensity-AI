# BankPropensity AI — Current QA / STLC Release Audit

**Assessment date:** 2026-12-30  
**Application version:** 2.3.36 candidate  
**Reviewed main commit:** `609ec0d2a03b90ba09846413c50f5ce35bc1ff8f`  
**Current remediation branch:** `fix/enterprise-stlc-closeout-20261230`  
**Decision:** NOT APPROVED for production customer data.

## Executive status

This audit separates application-code evidence from live operational evidence. Passing automated tests does not establish that paid production infrastructure, disaster recovery, penetration testing or capacity have been completed.

| Priority | Finding | Current status |
|---|---|---|
| P0 | The public Render service is a Free demo and is not a durable production topology. | Open — external infrastructure required |
| P0 | No encrypted off-site production backup and production-equivalent restore; production RPO/RTO are unmeasured. | CI-only encrypted PostgreSQL 16 + artifact backup/restore passed; off-site and production drill remain open |
| P1 | Real PostgreSQL, Redis/Valkey TLS, S3/KMS and least-privilege cloud IAM integration. | Code, separate monitor DB role and read-only monitor IAM policy template exist; live configuration unproven |
| P1 | Independent penetration test / authenticated DAST. | Independent assessment not performed. An authenticated dynamic security probe is added to CI; formal DAST and independent pentest remain open. Assessment scope and safe rules are documented. |
| P1 | Authenticated application load, soak, stress and worker-chaos measurements. | Local CI readiness baseline measured; authenticated production-equivalent load/soak/chaos remains open |
| P2 | Pillow CVE-2026-137940. | Open with a narrowly scoped, temporary one-CVE CI exception. As of 2026-12-30, GitHub's reviewed advisory lists no patched PyPI release; maintainers currently schedule Pillow 13.1.0 for 2027-01-02, which is still in the future. The source guard blocks new Pillow/ImageMath references and upload-format expansion. Recheck on or after 2027-01-02; other dependency findings remain blocking. |
| P2 | Python 3.13 support in CI. | Passed on Python 3.13 in latest nine-job PR workflow |
| P2 | Full screen-reader, manual contrast and actual 200%/400% zoom validation. | Manual execution outstanding; detailed AT test plan prepared. axe-core scans are expanded to authenticated workspace/list pages and remain non-certifying. |
| P2 | Historical audit snapshot drift. | This status update supersedes the earlier 2.3.31/2.3.30 snapshot rows below |

**P0 meaning in this report:** release-blocking operational requirements. No catastrophic application-code exploit was confirmed by the source review.

## Deployment evidence

Read-only Render inventory refreshed on 2026-12-30 confirms the BankPropensity service remains a Free web service on the `main` branch with one instance, public ingress, and the `render_free_demo.sh` command. No Render Postgres instance exists in the connected workspace. The only listed Key Value resource is a Free test instance and is suspended; it is not a production Redis/Valkey dependency. The service remains a demo, not a durable production topology. The latest inspected service metadata reports auto-deploy from `main` when checks pass; this PR was not merged or deployed.

Inspected Render service: [public demo dashboard](https://dashboard.render.com/web/srv-dcockdsipgvc73f1kmug).  
Public demo: https://bankpropensity-ai-free-kcwr.onrender.com/

No paid resources were provisioned and no production/customer data should be sent to the public demo.

## Existing CI evidence

Historical full-green evidence: GitHub Actions run [52647819588](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52647819588) passed **9/9 jobs** on candidate `2.3.36` / commit `6d297a6028baefb4a59f13a191024337727f9a32`: Python 3.10/3.11/3.12/3.13, PostgreSQL integration including encrypted backup/restore, authenticated browser E2E, fixed-seed + repeated nested-CV benchmarks, dependency audit and container build + local readiness baseline. Each Python suite reported **461 passed, 1 skipped**. CodeQL run [52647819652](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52647819652) passed both Python and GitHub Actions analyses. This is historical evidence for that commit, not proof that later remediation commits are green. The later Pillow 13.1.0 pin attempt was reverted because the package was not published.

## Phase 1 — Functional and edge-case test matrix

| Flow | Positive path | Negative path | Boundary / race coverage |
|---|---|---|---|
| Authentication and sessions | Valid login/logout | Wrong password, inactive user, revoked session | CSRF absence, session fixation, old cookie replay, password change |
| RBAC and tenant isolation | Own tenant resources accessible | Viewer or foreign tenant denied | Direct POST, altered dataset/model/job/export IDs, cross-tenant API |
| Structured upload | CSV/XLSX, bounded TSV, flat JSON, JSONL/NDJSON and optional PyArrow Parquet | Missing, unsupported, corrupt or malformed input | 50,000/50,001 rows; 200/201 columns; duplicate headers/JSON keys; nested values; ragged rows; non-finite values; ZIP expansion |
| Profiling and planning | Mixed numeric/categorical data and automatic plan | Ambiguous target or invalid structure | Null/constant/high-cardinality features, repeated records, duplicate submission |
| Supervised training | Binary, multiclass and regression | Invalid target, insufficient classes, invalid split | Rare classes, target leakage, infinity, chronology/group leakage, worker kill |
| Segmentation/anomaly | Valid target-free features with bounded clustering and anomaly comparisons | Insufficient usable features or unsuitable method | K-Means seeded ARI stability; Isolation Forest vs MAD, LOF and Elliptic Envelope; all-constant, sensitive-only, high-cardinality and outlier cases |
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
| A03 Injection | Parameterized SQL, Jinja autoescaping, CSP and spreadsheet formula neutralization exist. | Authenticated CI dynamic probes cover reflected XSS, SQL-like identifiers and redirects; independent DAST and broader stored-XSS/parser payload corpus remain outstanding. |
| A04 Insecure Design | Target/feature checks and leakage controls exist. | Formal ML governance, retention, fairness and human-review policy remain open. |
| A05 Security Misconfiguration | Production startup enforces secrets, CSRF, secure cookies, verified PostgreSQL/Redis TLS and runtime roles. | Verify live production configuration; do not weaken fail-closed controls. |
| A06 Vulnerable Components | CI audits the resolved dependency tree with one documented Pillow exception. | Reassess the advisory and remove the exception when an upstream patched package is available. |
| A07 Authentication | Cookie sessions, scrypt, CSRF, session rotation/revocation and login throttles exist. | MFA/SSO and recovery controls are not implemented; verify account/IP rate limits in staging. |
| A08 Software/Data Integrity | Signed manifests, transactional outbox, idempotency and lease fencing exist. | Verify real object-store publication/rollback and crash-recovery behaviour. |
| A09 Logging/Monitoring | Request IDs, structured logs, audit records, metrics, redaction and tenant-scoped scheduled drift audit events exist. | SIEM/external alert routing, retention, production scheduler provisioning and incident drills are not evidenced. |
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

**Measured CI smoke baseline (2026-12-30):** four concurrent workers ran for 45 seconds against the loopback-only readiness endpoint: 20,620 requests, 458.15 requests/second, 0% errors, p50 8.534 ms, p95 11.822 ms and p99 13.738 ms. This is an ephemeral Docker readiness-only check, not authenticated traffic, ML throughput, soak capacity or a Render/AWS SLA.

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
| Shared forecast-history preflight | Validate actual rows, aggregation, missing periods and gaps before creating forecast jobs | Passed in full CI matrix |
| Forecast route validation | Reject unsuitable manual forecast requests synchronously instead of enqueueing doomed jobs | Passed in full CI matrix |
| Python 3.13 CI matrix | Verify the supported interpreter used in the developer environment | Passed in full CI matrix |
| CodeQL Python + Actions workflows | Add scheduled and PR/push static security analysis | Both analyses passed on candidate head |
| Authenticated ML k6 workflow | Measure upload/profile → train → poll → predict → XLSX against staging | Script exists; isolated staging workload has not been run |
| Authenticated dynamic security probes | Session rotation, configured cookie-name/flags, CSRF rejection, redirect/XSS handling, security headers and tenant IDOR against local CI server | Passed in latest browser-e2e CI run 52690894533; independent DAST and external retest remain open |
| Independent pentest scope | Scope, asset boundaries, test identities, prohibited actions, evidence and retest criteria | Prepared in `docs/SECURITY_ASSESSMENT_SCOPE.md`; independent assessment not commissioned |
| Manual assistive-technology plan | NVDA, Narrator, VoiceOver, keyboard, zoom, contrast and dynamic announcements | Prepared in `docs/ACCESSIBILITY_MANUAL_TEST_PLAN.md`; human execution and sign-off pending |
| Model registry | Tenant-scoped register/approve/promote/rollback/retire and append-only history | Added; browser E2E and unit tests passed |
| Model registry | Tenant-scoped register/approve/promote/rollback/retire and append-only history | Maker/checker controls implemented: creators cannot approve/promote their own models, and approvers cannot promote/rollback the same version. Tests added; independent model-risk sign-off remains pending. |
| Scheduled drift and delayed outcomes | Per-tenant scans, persistent reports, dedicated monitor DB role and durable HMAC webhook outbox | Code, PostgreSQL/SQLite migrations, least-privilege monitor role, per-tenant Cron definition and retry tests added. Live Cron, webhook receiver and secrets remain unconfigured. |
| Nested CV | Five outer folds × two repeats and three inner folds; inner-only model selection | Passed on current head in CI run 52690894533; report artifact uploaded. |
| Additional anomaly method | Bounded Elliptic Envelope comparison | Passed on current head in CI run 52690894533 as part of the benchmark gate. |
| CI backup/restore drill | Separate PostgreSQL 16 target with verified TLS, encrypted backup, restored DB + artifact marker | Passed in CI; 102,438-byte backup; observed backup 0.1956 s / restore 0.2532 s; production RPO/RTO unmeasured. |
| Local readiness baseline | Four workers × 45 seconds | Passed in CI; 20,620 requests; 0% errors; p95 11.822 ms; not production capacity evidence. |
| Render production candidate | Separate non-auto-sync Blueprint with managed PostgreSQL, KV, web, worker and per-tenant Cron; explicitly declares separate manual AWS key pairs for web, worker and monitor | Creation/first-planning attempt blocked with `need_payment_info`; no successful planned sync or production Blueprint is present in the latest workspace inventory. YAML contract test now requires scoped IAM credentials; no paid resources created and public demo unchanged. |
| Current QA audit refresh | Align audit record to 2.3.36 and current CI/Render inventory | Updated on remediation branch; this report is not a production approval. |
| AWS IAM policy contract tests | Ensure monitor policy permits only prefix-scoped list/get/decrypt and application policy cannot access backup bucket | Added to `tests/test_render_blueprint_contract.py`; verified on head `be20fd42` in CI run 52692842971. |

## Production release gate

- [ ] Provision a separate production topology: managed PostgreSQL, dedicated worker, Redis/Valkey with verified TLS, durable encrypted S3/KMS artifacts, private networking and restricted runtime identities.
- [ ] Keep the public Free demo separate and unchanged.
- [ ] Run real S3/KMS/IAM policy and cross-instance read/write tests.
- [x] Run an isolated CI-only encrypted PostgreSQL 16 + artifact backup/restore drill into a separate database and artifact directory; verify marker data and artifact contents.
- [ ] Create a real encrypted off-site backup in the production object store and restore into a separate empty production-equivalent database and artifact prefix.
- [ ] Verify production-restored data, model signatures, RLS, web/worker roles, exports and permissions; record end-to-end checksums and measured production RPO/RTO.
- [ ] Complete authenticated k6 baseline/spike/stress/soak tests and worker/database/Redis/storage chaos tests in staging.
- [ ] Commission an independent penetration test and authenticated DAST using `docs/SECURITY_ASSESSMENT_SCOPE.md`; remediate and retest all Critical/High findings. The new CI dynamic probes are supplementary only.
- [ ] Execute `docs/ACCESSIBILITY_MANUAL_TEST_PLAN.md` across NVDA/Firefox, NVDA/Chrome or Edge, Narrator/Edge and (where available) VoiceOver/Safari; complete keyboard, actual 200%/400% zoom, contrast and forced-colors review.
- [ ] Obtain security-owner acceptance for the temporary one-CVE Pillow exception, then recheck PyPI/GHSA on or after 2027-01-02 and remove the ignore as soon as a verified fixed release is available.
- [x] Review CI results for Python 3.10–3.13 and CodeQL on the remediation branch.
- [x] Add a tenant-scoped model registry with maker/checker approval and separate release-manager promotion/rollback controls; independent model-risk approval remains open.
- [x] Add scheduled drift diagnostics and delayed-outcome rechecks with audit events, a dedicated monitor PostgreSQL role, tenant-scoped durable alert outbox and per-tenant Cron definition; Render provisioning and webhook destination/secret remain open.
- [x] Add repeated nested cross-validation and a bounded Elliptic Envelope anomaly comparison.

**Final decision:** CI-verified application code is not the same as production-approved service. Production remains blocked until both P0 operational gates and the listed P1 evidence are complete.
 
## Current deployment planning status — 2026-12-30

The production Blueprint creation/first-planning attempt for `render-production.yaml` was blocked because the connected Render workspace requires payment information (`need_payment_info`). No successful planned sync was confirmed; the latest workspace inventory lists only the existing public Free Demo Blueprint. No managed PostgreSQL, production Key Value, web, worker or Cron resource was provisioned. The existing public Free demo was not modified.

The candidate requires a production database, TLS-verified Redis/Valkey, S3 artifact bucket, KMS key, service-specific least-privilege AWS identity, exact outbound IP allowlists, separate monitor login per tenant, and a configured signed-HTTPS incident receiver. The current Free workspace cannot use Render's Pro-only workload OIDC. These infrastructure dependencies remain open.

## Current remediation branch changes

- PostgreSQL monitor role migration and runtime validation reject superuser, RLS bypass, shared web/worker/runtime/definer membership, tenant-table ownership, and unrelated table/function privileges.
- Durable drift alerts are written in the same tenant transaction as report/audit records. The outbox provides RLS, leases, bounded exponential retry, idempotency keys, HMAC-SHA256 signatures and dead-letter state. No notification is marked delivered until an HTTPS receiver returns success.
- Model maker/checker separation is enforced in the registry. A model creator cannot approve/promote their own version; the approver cannot promote or roll back that version. External model-risk review remains a human approval gate.
- The Pillow exception is recorded in `docs/DEPENDENCY_SECURITY_EXCEPTIONS.md`; CI ignores only CVE-2026-137940 and retains a source/format guard. It is not a clean dependency audit.


## Latest verified CI status — 2026-12-30

Current branch head: `535e8e905c83e4ed0f2f1243a0cbde3826df37f5` (PR #30, still open and unmerged).

- GitHub Actions run [52690894533](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52690894533): **9/9 jobs passed** — Python 3.10/3.11/3.12/3.13, PostgreSQL integration (TLS/RLS/role checks and isolated recovery test), dependency audit, container build, browser E2E, and fixed-seed plus repeated nested-CV benchmark.
- Browser E2E passed upload/profile/delete in Chromium, Firefox and WebKit; authenticated model training/scoring/report export; and the authenticated dynamic security probes. The probe checks the application's actual `bp_session` / `__Host-bp_session` cookie names, successful login session rotation, HttpOnly and SameSite flags, CSRF, redirect/XSS handling, response headers and tenant isolation. Its evidence artifact uploaded successfully.
- CodeQL run [52690894505](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52690894505): Python and GitHub Actions analyses both passed.
- Dependency audit is not completely advisory-free: it ignores only the documented temporary Pillow `CVE-2026-137940` exception. The source/format guard passes and other advisories remain fatal. Security-owner acceptance and revalidation after 2027-01-02 remain pending.

These checks establish the current code candidate's CI status only. They do not close production infrastructure, off-site disaster recovery, production RPO/RTO, authenticated production-equivalent load/soak/chaos, independent pentest/DAST, manual assistive-technology review, live incident routing or independent model-risk approval.

## Latest verified candidate — 2026-12-30

Current code/configuration head: `be20fd42a05dadd76a7ccd3e8805e569ed8516f6` (PR #30; unmerged).

- GitHub Actions [run 52692842971](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52692842971): **9/9 jobs passed** — Python 3.10, 3.11, 3.12 and 3.13; PostgreSQL integration; dependency audit; production container build; browser E2E; and fixed-seed + repeated nested-CV benchmark.
- PostgreSQL integration passed verified TLS, migrations, tenant RLS and runtime-role privileges, plus the isolated CI encrypted backup/restore test.
- Browser E2E passed Chromium/Firefox/WebKit upload/profile/delete, authenticated training/scoring/report exports and authenticated dynamic security probes; the evidence artifact uploaded.
- Render Blueprint contract tests passed, including separate manual AWS key pairs for web/worker/monitor and checks that the monitor IAM policy is limited to prefix-scoped list/get/decrypt and the application IAM policy cannot access the backup bucket.
- CodeQL [run 52692843023](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52692843023): Python and GitHub Actions analyses both passed.
- Dependency audit ignores only the documented temporary Pillow `CVE-2026-137940` exception; this is not an advisory-free dependency audit and security-owner acceptance remains pending.

This evidence remains limited to disposable CI infrastructure. It does not close paid production infrastructure, real off-site restore/RPO/RTO, production-equivalent authenticated load/soak/chaos, independent pentest/DAST, manual assistive-technology testing, real incident routing or independent model-risk sign-off.
