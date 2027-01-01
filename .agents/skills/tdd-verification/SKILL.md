---
name: tdd-verification
description: Use for every BankPropensity AI feature, bug fix, refactor, agent tool, data workflow or model pipeline change. Enforce vertical-slice TDD and an honest verification report.
---

# TDD and verification

## Before implementation

- Read the relevant contract and any existing ADR or migration.
- Identify the public seam under test: Flask route, application service, repository contract, job interface, CLI command or exported result.
- Define observable behavior and negative cases. Do not make tests depend on private helper structure.
- Use independent expected values and realistic dependency behavior; avoid tautological assertions and mocks that cannot occur in production.

## Red-green-refactor

1. Add one focused failing test for one behavior.
2. Run that test and record the failure.
3. Implement the smallest change that passes it.
4. Run the focused test, then adjacent regression tests.
5. Refactor only after behavior is green.
6. Repeat for the next vertical slice.

## BankPropensity regression concerns

- Cross-tenant reads and writes must remain impossible.
- Worker-only operations must not become available to web identities.
- Job submission/recovery and outbox writes must remain atomic and idempotent.
- Artifact verification must happen before deserialization.
- A model creator, reviewer and release manager must remain distinct where the policy requires it.
- Existing CSV/XLSX/data-reader and resource limits must remain effective.

## Verification report

Run applicable checks from the current project configuration, normally `python -m pytest` and `ruff check` (use the installed project environment). Include exact command, pass/fail counts, skipped tests and any unavailable service-backed checks. Review the complete diff and document what was not verified. Do not impose a generic coverage percentage without measuring the current baseline and agreeing a meaningful threshold.
