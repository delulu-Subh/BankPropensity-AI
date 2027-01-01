---
name: architecture-review
description: Use before adding a feature, changing a service boundary, adding an agent or provider, changing persistence, or refactoring BankPropensity AI. Map the actual architecture and compare designs before implementation.
---

# Architecture review

1. Read `AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/PROJECT_ROADMAP.md`, and the most relevant domain contract.
2. Trace the existing request path, application service, persistence boundary, worker/job path and response/export path. Name the real files and interfaces.
3. Identify the invariants that must survive: tenant isolation, authorization, RLS, worker identity, artifact signature checks, durable jobs/outbox, idempotency, audit events, bounded computation and model lifecycle separation.
4. Prefer extending an existing service or validated workflow over creating another abstraction, queue, database or microservice.
5. For any proposed LLM/agent component, define:
   - typed input/output contract;
   - explicit allow-listed tools;
   - tenant identity derived from the authenticated server context;
   - read-only default and explicit confirmation for job submission;
   - timeout, retry, token and cost budgets;
   - provider-offline deterministic fallback;
   - prompt-injection, privacy and audit controls.
6. Compare at least two plausible designs when the boundary is genuinely uncertain. State the trade-offs and choose the least complex design that preserves the product contract.
7. Do not silently add dependencies or change supported product scope.
8. Produce: current-state map, proposed sequence, affected interfaces/files, failure modes, test seams, migration implications and rollback plan.

Do not edit code until the design is sufficiently specific to test.
