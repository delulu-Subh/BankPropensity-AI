"""Guard the temporary Pillow advisory exception against new application exposure."""

from __future__ import annotations

import ast
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = ROOT / "src" / "bankpropensity"
INGESTION_MODULE = SOURCE_ROOT / "data" / "io.py"
EXPECTED_UPLOAD_EXTENSIONS = {".csv", ".xlsx"}


def _allowed_upload_extensions(source: str) -> set[str]:
    """Read ALLOWED_EXTENSIONS from the ingestion module without importing app code."""
    tree = ast.parse(source, filename=str(INGESTION_MODULE))
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            if any(
                isinstance(target, ast.Name) and target.id == "ALLOWED_EXTENSIONS"
                for target in statement.targets
            ):
                value = ast.literal_eval(statement.value)
                if not isinstance(value, (set, frozenset)):
                    raise ValueError("ALLOWED_EXTENSIONS must be a literal set.")
                return set(value)
        if isinstance(statement, ast.AnnAssign):
            if (
                isinstance(statement.target, ast.Name)
                and statement.target.id == "ALLOWED_EXTENSIONS"
                and statement.value is not None
            ):
                value = ast.literal_eval(statement.value)
                if not isinstance(value, (set, frozenset)):
                    raise ValueError("ALLOWED_EXTENSIONS must be a literal set.")
                return set(value)
    raise ValueError("Could not verify the literal ALLOWED_EXTENSIONS declaration.")


def _uses_pillow_imagemath(path: Path) -> bool:
    """Detect direct imports or references to Pillow's vulnerable ImageMath API."""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "PIL" and any(
                alias.name == "ImageMath" for alias in node.names
            ):
                return True
            if node.module == "PIL.ImageMath":
                return True
        elif isinstance(node, ast.Import):
            if any(alias.name == "PIL.ImageMath" for alias in node.names):
                return True
        elif isinstance(node, ast.Name) and node.id == "ImageMath":
            return True
        elif isinstance(node, ast.Attribute) and node.attr == "ImageMath":
            return True
    return False


def main() -> int:
    try:
        extensions = _allowed_upload_extensions(
            INGESTION_MODULE.read_text(encoding="utf-8")
        )
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"Dependency exception guard failed: {exc}", file=sys.stderr)
        return 1

    if extensions != EXPECTED_UPLOAD_EXTENSIONS:
        print(
            "Dependency exception guard failed: supported upload extensions changed "
            f"from {sorted(EXPECTED_UPLOAD_EXTENSIONS)} to {sorted(extensions)}. "
            "Reassess the Pillow exception before adding image formats.",
            file=sys.stderr,
        )
        return 1

    exposed = []
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        try:
            if _uses_pillow_imagemath(path):
                exposed.append(path.relative_to(ROOT).as_posix())
        except (OSError, SyntaxError) as exc:
            print(f"Could not inspect {path}: {exc}", file=sys.stderr)
            return 1

    if exposed:
        print(
            "Dependency exception guard failed: Pillow ImageMath references detected: "
            + ", ".join(exposed),
            file=sys.stderr,
        )
        return 1

    print(
        "Pillow advisory exception remains constrained: CSV/XLSX-only ingestion; "
        "no Pillow ImageMath reference in application source."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
