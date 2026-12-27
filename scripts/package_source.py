"""Build a clean source archive without virtualenvs or runtime data."""

from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_PARTS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "instance",
    "node_modules",
    "htmlcov",
    "dist",
    "build",
    "bankpropensity_ai.egg-info",
    "backups",
    "secrets",
    "uploads",
    "artifacts",
}
EXCLUDED_NAMES = {".env", ".coverage"}
SENSITIVE_NAME_RE = re.compile(
    r"(?i)(^\.env(?:\.|$)|secret|credential|private[._-]?key|(^|[._-])id_rsa($|[._-]))"
)
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".p7b", ".p7c", ".jks", ".keystore"}
INCLUDED_ROOTS = {
    ".github",
    "docs",
    "scripts",
    "src",
    "tests",
    "migrations",
}
PUBLIC_SAMPLE_FILES = {"data/sample_bank_campaign.csv"}

INCLUDED_FILES = {
    ".env.example",
    ".gitignore",
    "LICENSE",
    "NOTICE",
    "README.md",
    "pyproject.toml",
    "requirements.txt",
    "run.py",
    "wsgi.py",
    "CHANGELOG.md",
    "NOTICE.txt",
    "APPLYING.md",
    ".dockerignore",
    "Dockerfile",
    "docker-compose.yml",
    "Caddyfile",
    "DEPLOYMENT.md",
    "requirements-dev.txt",
}


def should_include(path: Path, output: Path) -> bool:
    if path == output or output in path.parents or path.is_symlink():
        return False
    if SENSITIVE_NAME_RE.search(path.name) and path.name != ".env.example":
        return False
    if path.suffix.lower() in SENSITIVE_SUFFIXES:
        return False
    relative = path.relative_to(ROOT)
    if relative.as_posix() in PUBLIC_SAMPLE_FILES:
        return path.is_file() and path != output and output not in path.parents
    if any(part in EXCLUDED_PARTS for part in relative.parts):
        return False
    if path.name in EXCLUDED_NAMES or path.suffix.lower() in {
        ".pyc",
        ".pyo",
        ".joblib",
        ".tmp",
        ".zip",
        ".csv",
        ".xlsx",
        ".pdf",
        ".parquet",
        ".log",
        ".bak",
        ".db",
        ".sqlite",
        ".sqlite3",
    }:
        return False
    if not relative.parts:
        return False
    if relative.parts[0] in INCLUDED_ROOTS:
        return path.is_file()
    return len(relative.parts) == 1 and path.name in INCLUDED_FILES and path.is_file()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "output",
        nargs="?",
        default="dist/BankPropensity-AI-source.zip",
        help="Output archive path, relative to the repository root by default.",
    )
    args = parser.parse_args()
    output = (ROOT / args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    files = sorted(
        path for path in ROOT.rglob("*") if path.is_file() and should_include(path, output)
    )
    if not files:
        raise SystemExit("No source files were selected; refusing to create an empty archive.")

    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            archive.write(path, path.relative_to(ROOT).as_posix())

    print(f"Created {output} with {len(files)} source files.")


if __name__ == "__main__":
    main()
