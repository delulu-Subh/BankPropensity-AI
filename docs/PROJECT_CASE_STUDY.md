# BankPropensity AI — portfolio case study

## One-line summary

An end-to-end, domain-agnostic tabular ML application that turns structured business data into automated profiling, task assessment, model training, evaluation, scoring and decision-support reports.

## Problem

Tabular ML work is often fragmented across notebooks, scripts and manual handoffs. A user still needs to understand whether a dataset is fit for a prediction task, avoid obvious leakage, train an appropriate model, inspect its evaluation, score new records and communicate the result.

BankPropensity AI packages that workflow into a single web application. Its first use case is bank-product subscription propensity, but it supports broader structured datasets when their schema and labels make the requested analysis defensible.

## What I built

- **Data ingestion and profiling:** bounded CSV, TSV, XLSX, flat JSON, JSONL/NDJSON and optional Parquet readers; schema inference; missingness, duplicates, identifiers, feature roles, sensitive-attribute signals and leakage checks.
- **Task-aware ML workflows:** binary and multiclass classification, regression, clustering, anomaly detection and short-horizon forecasting. The application checks technical eligibility and avoids forcing every dataset into one model type.
- **Model evaluation:** task-appropriate validation and metrics, held-out evaluation, documented feature inclusion/exclusion and explicit limitations. The project distinguishes predictive association from causal uplift.
- **Asynchronous execution:** long-running model fits, batch scoring and report generation are handled by persisted background jobs rather than blocking the upload/profile request.
- **Scoring and communication:** individual and batch predictions, PDF/XLSX exports, model cards and dataset/model reports.
- **Model lifecycle controls:** run and dataset fingerprints, artifact manifests, lineage, drift comparison, tenant-scoped registry and maker/checker controls.
- **Security and quality engineering:** authentication, organization-scoped authorization, PostgreSQL Row-Level Security/runtime roles, verified TLS checks, signed artifact integrity, CI security probes, cross-browser tests and static analysis.

## Architecture

```text
CSV / XLSX / JSON / JSONL / Parquet
                |
                v
     Bounded validation + profiling
                |
                v
   Task eligibility and feature review
                |
                v
      Persisted background job
                |
                v
       Task-aware ML pipeline
  preprocessing -> split -> fit -> evaluate
                |
                v
   Versioned model + signed manifest
                |
         +------+------+
         |             |
         v             v
   Single/batch     Model and data
    scoring          diagnostics
         |             |
         +------+------+
                |
                v
        PDF / XLSX / model card
```

## Technical decisions worth discussing

| Engineering decision | Why it matters |
|---|---|
| Profile before fitting | Users see data-quality and task suitability evidence before expensive model work. |
| Task-aware workflow selection | Classification, regression, clustering, anomaly detection and forecasting have different data requirements and evaluation semantics. |
| Train-only preprocessing/resampling | Prevents validation/test information from leaking into fitted transformations or resampling. |
| Separate worker and persisted jobs | Long-running work does not hold the upload request open; job state and attempts can be inspected. |
| Held-out evaluation and model lineage | Helps distinguish model metrics from training configuration and source dataset identity. |
| Organization scoping and PostgreSQL RLS | Adds defence in depth to application-level resource authorization. |
| Honest drift and fairness limitations | Unlabelled data cannot establish performance drift; descriptive subgroup diagnostics are not fairness certification. |

## Quality evidence

The merged application has automated coverage across Python 3.10–3.13, PostgreSQL TLS/RLS/runtime-role integration, container builds, dependency auditing, Chromium/Firefox/WebKit end-to-end flows, authenticated security probes and fixed-seed ML benchmarks. CodeQL checks Python and GitHub Actions workflows.

- [Deployed application commit CI](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52702884934): **9/9 jobs passed** on merge commit `9ef0866`.
- [Deployed application commit CodeQL](https://github.com/delulu-Subh/BankPropensity-AI/actions/runs/52702884917): **2/2 analyses passed**.
- [Original 2.3.36 release PR](https://github.com/delulu-Subh/BankPropensity-AI/pull/30) includes the recruiter showcase, generated benchmark CSV and case-study materials.
- [Live Render deployment](https://dashboard.render.com/web/srv-dcockdsipgvc73f1kmug): deployment `dep-dcqb5snule7c73es34d0` is live; the public homepage and readiness endpoint returned HTTP 200.

CI results are software verification evidence; they are not represented as a production SLA, independent penetration test or real-world model validation.

## Suggested resume entry

**BankPropensity AI — End-to-End AutoML & Predictive Analytics Platform**  
*Python, Flask, Pandas, NumPy, scikit-learn, SciPy, SQLite/PostgreSQL, Redis/Valkey, Docker, Pytest, Playwright*

- Built a domain-agnostic tabular ML web platform that automates data validation, profiling, task assessment, model training, evaluation, individual/batch scoring and PDF/XLSX reporting.
- Implemented task-aware workflows for classification, regression, clustering, anomaly detection and forecasting, with leakage checks, train-only preprocessing, held-out evaluation and reproducibility metadata.
- Designed persisted background-job execution and a model lifecycle with signed artifact manifests, dataset/run fingerprints, lineage, drift diagnostics and maker/checker governance.
- Added organization-scoped authorization and PostgreSQL RLS/runtime-role controls; validated critical flows through a nine-job CI pipeline, cross-browser E2E, PostgreSQL integration and CodeQL.

Adjust the technology list to match the exact implementation in the branch being discussed. Do not list AWS production deployment, production-scale performance or independent certification as completed accomplishments.

## Suggested 30-second interview pitch

> I built BankPropensity AI because I wanted to solve more than model training. The platform starts by checking and profiling a raw tabular dataset, assesses which ML tasks are defensible, then runs task-specific pipelines asynchronously. It evaluates models, exposes the feature handling and validation evidence, supports individual and batch scoring, and produces reports. I also focused on engineering concerns around leakage, reproducibility, job state, artifact integrity, tenant isolation and automated testing. The live deployment is a portfolio demo, and I am explicit about which production controls still require cloud infrastructure and independent assurance.

## Demonstration

Use the [recruiter demo guide](RECRUITER_DEMO_GUIDE.md) and the [synthetic upload dataset](../examples/recruiter_demo_synthetic.csv). All demo records are generated and must not be presented as real customer data.
