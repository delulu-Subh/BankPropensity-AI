---
name: model-risk-governance-review
description: Use before registering, reviewing, approving, promoting, rolling back or materially changing a BankPropensity AI model, and when designing an ML governance copilot.
---

# Model risk governance review

Treat the repository's model-risk governance policy and lifecycle service as authoritative.

Check:
- intended use, prohibited use, target definition and population;
- data provenance, version/fingerprint, feature lineage and point-in-time availability;
- leakage review, split design, validation and untouched evaluation evidence;
- discrimination, calibration, uncertainty, class prevalence, threshold rationale and relevant subgroup diagnostics;
- drift expectations, delayed outcome availability, monitoring and revalidation triggers;
- limitations, human oversight, fallback and customer-impact analysis;
- model card, experiment fingerprint, runtime/dependency versions and signature verification.

A language model can assemble evidence, identify missing evidence and draft reviewer questions. It cannot attest to evidence it has not read, impersonate an independent reviewer, approve a candidate, promote a version, override creator/reviewer/release-manager separation or initiate rollback.

A governance report must distinguish:
- verified evidence;
- missing evidence;
- policy exceptions;
- unresolved risk;
- human decision required.

Never equate a passing automated checklist with institutional model-risk approval.
