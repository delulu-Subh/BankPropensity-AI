# BankPropensity AI — Production Model Risk Governance Policy

**Status:** Engineering control baseline; organization-level adoption and independent model-risk sign-off are pending.  
**Applies to:** Production model versions, model registry lifecycle events, scoring services and rollback decisions.

## 1. Separation of duties

The following identities must be distinct for every production version:

| Role | Permitted action | Prohibited action |
|---|---|---|
| Model creator / training operator | Train, evaluate, register and document a candidate | Approve, promote or roll back the version they created |
| Independent model reviewer | Review evidence and approve/reject a registered candidate | Promote or roll back the same version they approved |
| Release manager | Promote an independently approved version, supersede a version, or perform an audited rollback | Approve their own release decision or bypass registry state checks |
| Model-risk owner | Define validation policy, review material limitations, fairness/privacy and intended-use conditions; sign release evidence | Treat automated metrics as independent approval |
| Production operator | Deploy configured release artifacts and monitor operational health | Alter approval history or promote an unapproved model |

The application enforces creator-versus-reviewer and reviewer-versus-release-manager separation by distinct user IDs. These controls do not create an independent review organization or certify a user's employment/authority; the operator must provision and authorize accounts under its own access policy.

## 2. Required approval evidence

Before approval, the independent reviewer must record a reason and verify:

1. Dataset provenance, version/fingerprint, target definition, feature lineage and point-in-time availability.
2. Leakage controls, temporal/group constraints where applicable, split methodology, repeated/nested cross-validation and untouched evaluation evidence.
3. Discrimination and calibration metrics, uncertainty intervals, class prevalence, threshold rationale and subgroup/fairness checks appropriate to the use case.
4. Stability, drift expectations, monitoring thresholds, delayed-outcome availability and retraining triggers.
5. Known limitations, unsupported populations, intended-use boundaries, human oversight, customer-impact and fallback procedures.
6. Model card, experiment fingerprint, dependency/runtime versions and artifact-signature verification.

Approval is not equivalent to promotion. The release manager must separately record the deployment reason and verify the approved version ID and evidence snapshot.

## 3. Promotion and rollback

- Promote only a version in the `approved` state.
- The model creator and approving reviewer are forbidden from promoting that version.
- Rollback is a new audited lifecycle transition, not a history rewrite. The release manager must cite the incident/change record and select an eligible previously approved version.
- A rollback must be followed by verification of artifact signatures, model-to-dataset lineage, scoring schema compatibility, service health and monitoring status.
- Previous production versions remain recorded as superseded/approved; immutable event history is retained.
- Emergency rollback authority must be pre-designated. Do not grant a blanket bypass of model-registry lifecycle rules.

## 4. Monitoring and revalidation

Monitor feature distributions and labelled outcomes separately. Feature drift is a warning signal, not proof of degraded predictive performance. Record whether labels are available, monitor delayed outcomes, and require a new review when data fingerprints, target semantics, feature availability, population, model code or material thresholds change.

At minimum, the model-risk owner must set periodic revalidation intervals based on model criticality and document the review date, reviewer and resulting decision.

## 5. Audit and access review

Registry events and application audit events must retain actor IDs, state transitions, reasons, timestamps and request correlation. Review role memberships at onboarding, role change and offboarding. Production promotion/rollback privileges should be limited to named release managers and reviewed quarterly.

## 6. Outstanding adoption evidence

- [ ] Appoint the model-risk owner and independent reviewer(s).
- [ ] Approve intended-use and risk classification for each production model family.
- [ ] Set subgroup/fairness, calibration and performance acceptance thresholds.
- [ ] Define review frequency, retention, incident and emergency rollback authority.
- [ ] Record an independent sign-off for the first production model version.

This document is an implementation baseline, not legal, regulatory or independent model validation approval.
