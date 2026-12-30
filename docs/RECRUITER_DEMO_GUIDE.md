# Recruiter demo guide

This guide is for a 5–7 minute walkthrough of BankPropensity AI. The goal is to demonstrate engineering decisions and a complete ML workflow, not to claim enterprise production certification.

## Links

- Live demo: https://bankpropensity-ai-free-kcwr.onrender.com/
- Source code: https://github.com/delulu-Subh/BankPropensity-AI
- Synthetic demo dataset: [`examples/recruiter_demo_synthetic.csv`](../examples/recruiter_demo_synthetic.csv)
- QA / STLC audit: [`docs/QA_STLC_AUDIT.md`](QA_STLC_AUDIT.md)
- Security assessment scope: [`docs/SECURITY_ASSESSMENT_SCOPE.md`](SECURITY_ASSESSMENT_SCOPE.md)
- Model governance policy: [`docs/MODEL_RISK_GOVERNANCE_POLICY.md`](MODEL_RISK_GOVERNANCE_POLICY.md)

## Before the interview

1. Open the live demo once before the interview so the Free service has time to wake up. The Render Free service can spin down after inactivity; the first request after idle may take longer while it wakes up.
2. Download the synthetic CSV above. It contains 1,500 generated rows, a binary `subscribed` target, mixed numeric/categorical fields and no real customer information.
3. Use only this synthetic file or another non-confidential dataset. Do not upload customer records, credentials or confidential employer data.
4. Keep this guide and repository open in separate tabs.

## Five-to-seven-minute walkthrough

### 1. Introduce the product (30 seconds)

> BankPropensity AI is a domain-agnostic tabular-data analysis and AutoML workspace. I built an end-to-end application that takes a structured dataset through validation, profiling, task assessment, model training, evaluation, prediction and reporting. Banking subscription propensity is the original use case, but the analysis pipeline is not tied to a banking-only schema.

### 2. Upload and inspect data (1–2 minutes)

1. Open the live demo and start an anonymous guest workspace.
2. Upload `recruiter_demo_synthetic.csv`.
3. Inspect the generated profile: dimensions, data types, missingness, duplicates, likely identifiers, candidate targets, sensitive-feature warnings and feature roles.
4. Point out that the app distinguishes technical eligibility from model quality. Passing upload checks does not mean that a dataset is statistically representative.

### 3. Run supervised learning (1–2 minutes)

1. Choose `subscribed` as the binary target if the task selector asks for it.
2. Start the available classification workflow and wait for the background job to finish.
3. Explain the displayed validation design, held-out metrics, class balance, feature inclusions/exclusions and any leakage or imbalance warnings.
4. Do not quote a fixed accuracy number from the synthetic dataset as real-world model performance. The labels were generated from a deliberately learnable synthetic relationship so that the end-to-end workflow can be demonstrated.

### 4. Inspect the model and score (1 minute)

1. Open the completed model/experiment details.
2. Review its task, validation evidence, features, run details and limitations.
3. Use the single-record prediction page with an example record or use the batch-scoring workflow if it is available in the guest workspace.
4. Explain that a prediction is a model score, not a causal claim that an intervention will change customer behaviour.

### 5. Show the engineering depth (1–2 minutes)

Use the source tree and tests to explain the architecture:

- **Data layer:** bounded structured-file readers, schema/profile analysis, feature-role assessment and leakage checks.
- **ML layer:** task-aware classification/regression, clustering, anomaly detection and forecasting; train/validation/test separation; task-specific metrics and reproducibility metadata.
- **Execution layer:** database-backed jobs with a separate worker, status/progress tracking, retry/lease controls and idempotency.
- **Model lifecycle:** artifact manifests, fingerprints, lineage, model registry governance and drift comparisons.
- **Product layer:** authenticated organization-scoped workflows, individual and batch scoring, PDF/XLSX exports and audit events.
- **Quality engineering:** Python 3.10–3.13 CI, PostgreSQL TLS/RLS integration, cross-browser Playwright E2E, dependency auditing, container build, ML benchmark jobs and CodeQL.

The implementation details and their exact status are documented in the README and QA audit. Clearly distinguish code/test evidence from live production infrastructure evidence.

## What to say about the synthetic dataset

This CSV is generated data for a reproducible demo. It includes 1,500 records, 11 input columns and the `subscribed` binary label. The label is generated from an artificial probability function using a few feature relationships. It is not an empirical banking sample, is not intended for statistical research, and cannot support a claim about real customer conversion rates or model generalization.

The generated target should give a visible learning signal, but actual model metrics can vary with split, random seed and model configuration. Discuss the evaluation design rather than trying to maximize a score.

## Interview questions to be ready for

**How do you prevent target leakage?**  
Explain target-copy/post-outcome checks, explicit feature inclusion/exclusion records and partitioning before preprocessing/resampling. Call out that automated checks are heuristics and require domain review.

**How do you prevent overfitting?**  
Explain held-out testing, task-aware validation, cross-validation in the benchmark harness, train-only preprocessing and the distinction between a CI benchmark and a model's external generalization.

**Why a background worker?**  
Profiling should remain responsive. Training, batch scoring and report generation can be longer-running and are executed asynchronously with persisted job state.

**How is tenant isolation handled?**  
Explain organization-scoped authorization and PostgreSQL Row-Level Security/runtime-role checks. Be explicit that the public Free demo uses temporary anonymous guest workspaces and is not the production deployment.

**How do you make model artifacts trustworthy?**  
Explain run/dataset fingerprints, signed manifests and lineage, and the need to protect signing keys. A valid signature establishes integrity relative to a trusted key; it does not prove that a model is statistically valid.

**What would you improve next?**  
Mention collecting representative real-world data under proper governance, calibrated probability evaluation, temporal/group validation, subgroup analysis with adequate sample sizes, decision-curve or cost-sensitivity evaluation, controlled experiments for causal uplift, and live production observability.

## Honest deployment statement

The public application is a portfolio/demo deployment on Render's Free tier. The 2.3.36 package is deployed and live; Render's configured readiness endpoint is returning HTTP 200. The service can cold-start after idle time, and its local filesystem is ephemeral. The public demo is suitable for trying the workflow with synthetic or non-confidential data; it is not a durable production banking service. Managed production PostgreSQL, persistent Redis/Valkey, S3/KMS, off-site recovery, measured production RPO/RTO, external penetration testing, manual assistive-technology sign-off and independent model-risk approval are not complete.

That distinction is important: a strong portfolio project should show technical depth and engineering judgment without overstating its operational readiness.
