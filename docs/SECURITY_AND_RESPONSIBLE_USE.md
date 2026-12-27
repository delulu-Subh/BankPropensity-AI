# Security and Responsible Use

## Current security posture

This is a local, single-user prototype. It includes CSRF tokens on form submissions, a 20 MB request limit, CSV/XLSX extension allowlisting, random 128-bit resource identifiers, strict ID validation before path construction, JSON metadata writes via atomic replacement, same-origin-only form actions, no-store response headers on application pages, and a basic CSP/security-header set.

It does not currently implement user authentication, per-user authorisation, tenant isolation, encryption at rest, secret rotation, malware scanning, general rate limiting, comprehensive audit logs, asynchronous job workers, retention automation, managed backups, or production monitoring. Joblib/pickle model bundles are trusted local application artifacts; never accept model files from users.

## Deployment rule

Bind to `127.0.0.1` for local use. Do not set `BANKPROPENSITY_HOST=0.0.0.0` or expose the WSGI app publicly until authentication, authorisation, storage isolation, TLS, secrets handling, upload controls, backups, rate limiting, logging, monitoring, and a security review are in place. HTTPS cookie configuration must only be enabled when requests are served over HTTPS through a correctly configured trusted proxy.

## Customer data

Use synthetic or de-identified data while developing. Before handling real data, establish a lawful processing basis, data minimisation, retention/deletion policy, access controls, encryption, vendor and hosting review, incident response, and auditability. Avoid storing direct identifiers. Do not log raw customer rows or secrets.

## Model governance

The initial model is propensity classification, not creditworthiness, default, fraud, or a lending decision system. Review features for sensitive attributes and proxies; the profiler warns on common sensitive-field names but cannot identify all proxies. Confirm temporal availability to prevent leakage. Evaluate subgroup error and calibration with adequate sample sizes, review drift and campaign feedback, document intended use, and maintain meaningful human oversight. Predictions and explanations are estimates/associations, not guarantees or causal evidence.
