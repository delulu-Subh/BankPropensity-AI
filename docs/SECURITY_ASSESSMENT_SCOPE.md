# Independent Security Assessment Scope — BankPropensity AI 2.3.36

**Status:** Prepared for an independent assessor; testing not commissioned or performed.  
**Target environment:** A dedicated, isolated staging deployment only.  
**Production decision:** This document is not a penetration-test report or security certification.

## 1. Authorization and safety boundary

The public Render Free demo at `https://bankpropensity-ai-free-kcwr.onrender.com/` is explicitly **out of scope**. Do not scan it, enumerate it, upload payloads to it, conduct load tests against it, or test other users' workspaces.

Testing may start only after the service owner provides written authorization, the staging hostname, test window, source IPs, contacts, and confirmed tenant test identities. The staging environment must contain synthetic records only and must be isolated from production databases, buckets, queues, email and payment systems.

No denial-of-service, destructive database operations, persistence, social engineering, password spraying, credential stuffing, production data access or uncontrolled mass assignment tests are authorized by this scope. Use rate-limited, non-destructive probes. Stop immediately on cross-environment routing, real customer data, unexpected service degradation or evidence of a production connection.

## 2. In-scope attack surface

1. **Web and session security:** authentication, logout/session revocation, CSRF, secure cookie attributes, session fixation, redirects, authorization and role enforcement.
2. **Tenant isolation / IDOR:** dataset, model, training job, export, model card, registry, drift report and audit-event identifiers across two or more synthetic tenants.
3. **Structured file ingestion:** CSV, XLSX, TSV, JSON, JSONL/NDJSON and Parquet validation; parser resource bounds; malformed inputs; formula injection; filenames and path handling.
4. **Model lifecycle and scoring:** registry state changes, model promotion/rollback, single and batch scoring, request validation, model artifact integrity and authorization.
5. **Background processing:** job submission, idempotency, cancellation permissions, worker/web role separation, lease recovery, artifact publication and cross-tenant queue access.
6. **Reports and exports:** PDF/XLSX/CSV content, spreadsheet formula neutralization, stored/reflected XSS, download authorization and cache controls.
7. **Database and storage boundaries:** PostgreSQL RLS, runtime role grants, storage object access, encryption/signature verification and safe restore paths.
8. **Deployment configuration:** TLS validation, security headers, secret handling, network ingress, debug mode, error pages, logs and health/metrics exposure.

## 3. Required test identities

Use unique credentials stored in the staging secret manager. Never place passwords, tokens or connection strings in this repository or report.

| Identity | Expected access |
|---|---|
| Tenant A owner | Own tenant administration and model lifecycle |
| Tenant A analyst | Read/train/score as permitted; no owner-only registry approval |
| Tenant A viewer | Read-only; mutations denied |
| Tenant B owner | Own tenant only; Tenant A resources must be indistinguishable from missing |
| Web runtime DB role | Only web identity/session/tenant-scoped permissions |
| Worker runtime DB role | Queue/worker permissions only; no user password or login lookup access |
| Backup operator | Explicit backup/restore privileges; separate from app runtime |

The assessor must independently verify that no role or token is reused across tenants or environments.

## 4. Minimum assessment activities

- Map routes, APIs, form actions, roles and trust boundaries from a running staging build.
- Execute direct-IDOR and horizontal/vertical authorization tests for every resource family.
- Test CSRF absence, wrong token, stale session, logout replay, session fixation and open redirect behavior.
- Test stored/reflected XSS and output encoding using harmless markers; verify CSP and browser execution behavior.
- Probe SQL/command/template injection with non-destructive canaries and verify errors do not disclose secrets or stack traces.
- Test upload parser limits, duplicate keys/headers, nested/deep structures, archive expansion, MIME/extension mismatch and resource exhaustion using bounded samples.
- Exercise rate limits, method confusion, content-type confusion, pagination, oversized payloads and malformed JSON.
- Verify PostgreSQL RLS and exact web/worker privilege boundaries using the real staging roles.
- Verify model artifact signatures, encryption, storage ownership boundaries and that a foreign tenant cannot load or export artifacts.
- Review dependency, container, CI workflow and secret-handling posture.
- Retest every confirmed finding after remediation.

## 5. Evidence and deliverables

The independent report must include:

- Assessment dates, exact application commit, deployment image digest, environment and test source IPs.
- Tested routes/resources, identities/roles, exclusions and any test limitations.
- Finding identifier, title, severity, CVSS vector, affected asset, preconditions, impact, reproducible steps and sanitized evidence.
- False-positive rationale and compensating controls where relevant.
- Remediation owner/date, retest status and unresolved residual risk.
- Executive summary, attack-chain assessment and a signed statement from the assessor.

Do not upload raw customer data, passwords, session cookies, API keys or unredacted sensitive database rows into evidence artifacts.

## 6. Release acceptance

Production approval requires an independent assessor's signed report, no open Critical/High findings, documented treatment of Medium findings, successful retests, and sign-off by the application/security owner. CodeQL, unit tests, automated browser probes and this scope document do not satisfy the independent assessment gate.

## 7. Commissioning record

| Field | Value |
|---|---|
| Assessment provider | Not selected |
| Written authorization | Pending |
| Staging hostname / commit / image digest | Pending |
| Approved testing window | Pending |
| Test identities created and validated | Pending |
| Assessor report reference | Pending |
| Retest / sign-off | Pending |


## Temporary dependency exception

The only temporary automated dependency-audit exception is documented in docs/DEPENDENCY_SECURITY_EXCEPTIONS.md. It is limited to CVE-2026-137940 in Pillow 13.0.0, has a 2027-01-02 review date, and must be removed when a fixed release is verified. This is not a penetration-test result or a production security approval.
