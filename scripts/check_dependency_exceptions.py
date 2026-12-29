"""Guard the temporary Pillow advisory exception against new application exposure."""

from __future__ import annotations

# isort: skip_file

import ast
import pathlib
import sys


ROOT = pathlib.Path(__file__).resolve().parents[1]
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


def _source_uses_pillow_imagemath(source: str, filename: str = "<source>") -> bool:
    """Fail closed on direct or dynamic Pillow imports and ImageMath references."""
    tree = ast.parse(source, filename=filename)
    importlib_modules = {"importlib"}
    import_module_functions = set()
    builtin_import_functions = {"__import__"}
    builtins_modules = {"builtins"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "PIL" or alias.name.startswith("PIL."):
                    return True
                if alias.name == "importlib" or alias.name.startswith("importlib."):
                    importlib_modules.add(alias.asname or alias.name.split(".")[0])
                if alias.name == "builtins":
                    builtins_modules.add(alias.asname or "builtins")
        elif isinstance(node, ast.ImportFrom):
            if node.module == "PIL" or (
                node.module is not None and node.module.startswith("PIL.")
            ):
                return True
            if node.module == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        import_module_functions.add(alias.asname or alias.name)
                    elif alias.name == "*":
                        return True
            if node.module == "builtins":
                for alias in node.names:
                    if alias.name == "__import__":
                        builtin_import_functions.add(alias.asname or alias.name)
        elif isinstance(node, ast.Name) and node.id == "ImageMath":
            return True
        elif isinstance(node, ast.Attribute) and node.attr == "ImageMath":
            return True
        elif isinstance(node, ast.Call):
            function_name = node.func.id if isinstance(node.func, ast.Name) else ""
            is_dynamic_import = function_name in (
                import_module_functions | builtin_import_functions
            )
            if isinstance(node.func, ast.Attribute):
                owner = node.func.value
                if (
                    node.func.attr == "import_module"
                    and isinstance(owner, ast.Name)
                    and owner.id in importlib_modules
                ):
                    is_dynamic_import = True
                elif (
                    node.func.attr == "__import__"
                    and isinstance(owner, ast.Name)
                    and owner.id in builtins_modules
                ):
                    is_dynamic_import = True

            if is_dynamic_import:
                if not node.args:
                    return True
                module_argument = _constant_string(node.args[0])
                if module_argument is None:
                    return True
                if module_argument == "PIL" or module_argument.startswith("PIL."):
                    return True

            if (
                function_name == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == "ImageMath"
            ):
                return True
    return False


def _constant_string(node: ast.AST) -> str | None:
    """Evaluate safe literal string concatenations used as dynamic import names."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _constant_string(node.left)
        right = _constant_string(node.right)
        if left is not None and right is not None:
            return left + right
    return None

def _uses_pillow_imagemath(path: pathlib.Path) -> bool:
    """Detect direct or dynamic Pillow imports/references in application source."""
    return _source_uses_pillow_imagemath(
        path.read_text(encoding="utf-8"), filename=str(path)
    )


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
