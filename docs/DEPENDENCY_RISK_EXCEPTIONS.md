# Dependency Risk Record — Pillow CVE-2026-137940

**Status:** Open dependency-level security finding; release gate remains active.  
**Assessment date:** 2026-12-30.  
**Affected installed dependency:** Pillow 13.0.0.  
**Upstream patched target:** Pillow 13.1.0.  
**Required review date:** 2027-01-02 (upstream scheduled release date).

## Advisory and package availability

- [GitHub Security Advisory GHSA-rr9w-vmjp-9cg9](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9) lists Pillow versions through 13.0.0 as affected and 13.1.0 as patched.
- [PyPI Pillow project](https://pypi.org/project/pillow/) currently lists 13.0.0 as the latest published release (2026-10-16).
- [Pillow issue #10276](https://github.com/python-pillow/Pillow/issues/10276) schedules the 13.1.0 release for 2027-01-02.

Do not install an unpublished version, source-build an unverified patch, or claim the installed dependency is fixed.

## Affected behavior and application exposure

The advisory describes an integer overflow in the Pillow ImageMath integer divide/modulo implementation for a mode-I image containing INT32_MIN and a -1 divisor. The upstream advisory explains that a crafted TIFF can produce the triggering input and the vulnerable operator can crash the process.

BankPropensity AI accepts structured tabular uploads only (CSV, XLSX, TSV, flat JSON, JSONL/NDJSON and Parquet). It does not expose image/TIFF upload or an ImageMath processing workflow. The CI source guard `scripts/check_dependency_exceptions.py` fails if direct or dynamic Pillow imports or ImageMath references are introduced in application source and also verifies the supported upload-format allowlist.

This is an exposure-reduction control, not a patch. The vulnerable package remains installed in the resolved production dependency tree and must remain visible to dependency scanning.

## CI policy

The dependency-audit workflow runs `pip-audit --skip-editable` without `--ignore-vuln` or any other suppression for this advisory. The dependency-audit job is expected to fail while the installed Pillow version remains affected. The structured-input source guard runs as a separate earlier step and must pass; it does not turn a vulnerable package into a fixed package.

Do not merge or approve a production release on the basis of the source guard alone. A fix requires one of:

1. Upgrade to the published patched release (expected 13.1.0) and rerun all tests and the unsuppressed production dependency audit.
2. Remove Pillow from the installed production dependency tree without breaking supported PDF/report behavior, then verify the production wheel/container contains no Pillow package or imports, with a full functional regression and unsuppressed audit.

## Revalidation checklist — 2027-01-02

- [ ] Check the official Pillow 13.1.0 release and PyPI package files/provenance.
- [ ] Update dependency constraints only after the patched release is published and installable from the CI index.
- [ ] Confirm the installed production dependency resolves to the patched version.
- [ ] Run `pip-audit --skip-editable` with no vulnerability ignore.
- [ ] Run the full Python 3.10–3.13 suite, PostgreSQL integration, browser E2E and production container build.
- [ ] Remove this risk record only after the clean audit is demonstrated on the candidate commit.

**Risk owner:** application/security owner.  
**Residual risk acceptance:** not recorded.  
**Production status:** not approved while this finding is open.
