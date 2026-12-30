# Dependency risk exception register

Last reviewed: 2026-12-30
Next mandatory review: 2027-01-02
Release gate: This is a narrow, time-limited exception, not a clean bill of health.

## EXC-DEP-001 — Pillow CVE-2026-137940

| Field | Decision |
|---|---|
| Package | Pillow 13.0.0 (transitive dependency in the CI/runtime dependency set) |
| Advisory | CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9 |
| Severity | Moderate |
| Exception | pip-audit --ignore-vuln CVE-2026-137940 only |
| Scope | This one advisory; no package-wide or severity-wide suppression |
| Review deadline | 2027-01-02, the maintainer's currently scheduled Pillow 13.1.0 release date |
| Exit condition | Upgrade to a verified fixed release and remove the ignore flag |

### Technical basis

The advisory describes a process crash from signed 32-bit integer overflow in Pillow's ImageMath integer division/modulo operations when operating on an untrusted mode-I image. The repository includes scripts/check_dependency_exceptions.py, which parses application source and fails closed if a direct/dynamic Pillow import or ImageMath reference appears, or if supported uploads change from structured tabular formats. It currently verifies the intended boundary.

As of 2026-12-30, the GitHub Advisory Database lists affected Pillow versions through 13.0.0 and does not list a patched package release. The Pillow maintainers' issue tracker lists the 13.1.0 release date as 2027-01-02. Pinning Pillow >=13.1.0 before the package is published would make a fresh install non-reproducible or fail. The CI exception allows CI to detect every other advisory while retaining the Pillow reachability guard.

### Required follow-up

1. On or after 2027-01-02, query PyPI and the upstream GitHub advisory again.
2. Upgrade only after a published release containing the fix is verifiable.
3. Run the complete four-version test matrix, dependency audit, container build and CodeQL.
4. Remove --ignore-vuln CVE-2026-137940 immediately after the fixed version is installed and audited.
5. If a fixed release is not published, keep this exception open and re-assess reachability and the risk decision; do not silently extend the deadline.

Approver: Security owner sign-off pending. This engineering exception does not replace independent security review.