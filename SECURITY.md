# Security notes

## Temporary dependency-audit exception: Pillow ImageMath overflow

The production dependency tree currently resolves Pillow 13.0.0 through ReportLab. The upstream Pillow advisory GHSA-rr9w-vmjp-9cg9 lists versions through 13.0.0 as affected and currently lists no patched release. At the time of this change, the configured package index offered Pillow only through 13.0.0; attempting to require 13.1.0 therefore made clean installs fail.

The vulnerable path is specifically ImageMath integer division/modulo on signed 32-bit mode-I image pixels, including the INT32_MIN / -1 case. This application accepts CSV and XLSX datasets, not image uploads, and its analysis/report code does not call Pillow ImageMath. The affected operation is therefore not part of the application's current input or execution path.

CI temporarily ignores only CVE-2026-137940 so all other known dependency findings remain blocking. This is a documented reachability exception, **not a claim that Pillow 13.0.0 is patched**. Remove the exception and require the first release explicitly marked patched by the upstream GitHub advisory as soon as a fixed wheel is available from the configured package index. Reassess immediately if image uploads, ImageMath, or other untrusted image-processing paths are introduced.

CI also runs `scripts/check_dependency_exceptions.py`: it fails if the supported upload allowlist changes from CSV/XLSX or application source imports Pillow directly, through an alias/wildcard, through `importlib`/`__import__`, or references `ImageMath` dynamically. Dedicated regression tests cover these patterns. This AST guard is a regression tripwire, not a sandbox: keep image-processing and image-upload features out of scope until the dependency is patched and reassessed.

The report does not claim that all transitive dependencies are vulnerability-free. The dependency-audit job is run on the resolved production environment for every pull request.