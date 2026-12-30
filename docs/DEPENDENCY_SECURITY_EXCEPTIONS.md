# Dependency Security Exceptions

This file records narrow, temporary exceptions used by the CI dependency audit. An exception is not a claim that the dependency is vulnerability-free.

## CVE-2026-137940 — Pillow

- **Affected package:** `Pillow` versions through 13.0.0.
- **Current installed version in CI:** Determined by ReportLab's runtime dependency resolution.
- **Advisory status checked:** 2026-12-30. GitHub's reviewed advisory still lists no patched PyPI versions. The Pillow maintainers currently schedule 13.1.0 for 2027-01-02, which is a future target date, not an available fixed release. Do not invent a patched version or install an unreviewed source build.
- **Vulnerability:** Integer overflow in Pillow `ImageMath` integer divide/modulo operations can raise a hardware exception for a crafted mode-`I` TIFF input.
- **Application exposure review:** BankPropensity's dataset intake accepts CSV, XLSX, TSV, flat JSON, JSONL/NDJSON and optional Parquet; it does not accept TIFF/image uploads and application code does not call Pillow's `ImageMath` API. Pillow is installed transitively with the PDF-reporting dependency.
- **CI treatment:** The audit ignores only `CVE-2026-137940`. Any other advisory remains a CI failure. `scripts/check_dependency_exceptions.py` parses application source and fails CI if application code directly/dynamically imports Pillow or references `ImageMath`, or if the supported upload extension set changes from the current structured tabular formats. Do not replace this with a blanket Pillow or package ignore.
- **Required follow-up:** Re-check PyPI and the GitHub advisory on or after 2027-01-02. Upgrade only after a patched PyPI release is published and verified, then remove the ignore and this exception record. If no patched release exists, keep this exception open and reassess reachability; do not silently extend the date.

This is a bounded temporary exception based on the current application input paths and the upstream advisory's lack of a patched PyPI release. The CI guard is a regression tripwire, not a replacement for dependency remediation. Reassess it on every dependency refresh and whenever image-processing functionality is added. The 2027-01-02 date is a mandatory review point, not a guarantee that the fix will be released that day. Security-owner approval of this exception remains pending.

References:
- [GitHub-reviewed advisory GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
- [CVE-2026-137940](https://nvd.nist.gov/vuln/detail/CVE-2026-137940)
