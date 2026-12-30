"""Guard Pillow version constraints and keep uploaded media within structured tabular formats."""

from __future__ import annotations

# isort: skip_file

import ast
import pathlib
import sys


ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE_ROOT = ROOT / "src" / "bankpropensity"
INGESTION_MODULE = SOURCE_ROOT / "data" / "io.py"
EXPECTED_UPLOAD_EXTENSIONS = {
    ".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson", ".parquet"
}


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


def _target_names(target: ast.expr) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        names = set()
        for element in target.elts:
            names.update(_target_names(element))
        return names
    return set()


def _constant_string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _constant_string(node.left)
        right = _constant_string(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _is_builtin_import_call(
    node: ast.AST,
    *,
    dynamic_import_aliases: set[str],
    builtin_module_aliases: set[str],
) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Name):
        return node.func.id in dynamic_import_aliases
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "__import__"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in builtin_module_aliases
    )


def _is_importlib_module_expression(
    node: ast.AST,
    *,
    importlib_aliases: set[str],
    dynamic_import_aliases: set[str],
    builtin_module_aliases: set[str],
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in importlib_aliases
    if _is_builtin_import_call(
        node,
        dynamic_import_aliases=dynamic_import_aliases,
        builtin_module_aliases=builtin_module_aliases,
    ):
        return bool(node.args) and _constant_string(node.args[0]) == "importlib"
    return False


def _is_dynamic_import_function_expression(
    node: ast.AST,
    *,
    importlib_aliases: set[str],
    dynamic_import_aliases: set[str],
    builtin_module_aliases: set[str],
) -> bool:
    """Recognize importlib.import_module / builtins.__import__, including getattr aliases."""
    if isinstance(node, ast.Name):
        return node.id in dynamic_import_aliases

    if isinstance(node, ast.Attribute):
        if (
            node.attr == "import_module"
            and _is_importlib_module_expression(
                node.value,
                importlib_aliases=importlib_aliases,
                dynamic_import_aliases=dynamic_import_aliases,
                builtin_module_aliases=builtin_module_aliases,
            )
        ):
            return True
        if (
            node.attr == "__import__"
            and isinstance(node.value, ast.Name)
            and node.value.id in builtin_module_aliases
        ):
            return True

    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id == "getattr" and len(node.args) >= 2:
            owner = node.args[0]
            attribute = _constant_string(node.args[1])
            if _is_importlib_module_expression(
                owner,
                importlib_aliases=importlib_aliases,
                dynamic_import_aliases=dynamic_import_aliases,
                builtin_module_aliases=builtin_module_aliases,
            ):
                return attribute is None or attribute == "import_module"
            if isinstance(owner, ast.Name) and owner.id in builtin_module_aliases:
                return attribute is None or attribute == "__import__"

    return False


def _source_uses_pillow_imagemath(source: str, filename: str = "<source>") -> bool:
    """Fail closed on direct or dynamic Pillow imports and ImageMath references."""
    tree = ast.parse(source, filename=filename)
    importlib_aliases: set[str] = {"importlib"}
    dynamic_import_aliases = {"__import__"}
    builtin_module_aliases: set[str] = set()
    nodes = list(ast.walk(tree))

    # Resolve import statements before following assignment aliases.
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "PIL" or alias.name.startswith("PIL."):
                    return True
                if alias.name == "importlib" or alias.name.startswith("importlib."):
                    importlib_aliases.add(alias.asname or alias.name.split(".")[0])
                if alias.name == "builtins":
                    builtin_module_aliases.add(alias.asname or "builtins")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "PIL" or module.startswith("PIL."):
                return True
            if module == "importlib":
                dynamic_import_aliases.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name == "import_module"
                )
            elif module == "builtins":
                dynamic_import_aliases.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name == "__import__"
                )

    # Follow module and function aliases until no new names are discovered.
    changed = True
    while changed:
        changed = False
        for node in nodes:
            if isinstance(node, ast.Assign):
                targets = set().union(*(_target_names(target) for target in node.targets))
                value = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = _target_names(node.target)
                value = node.value
            else:
                continue

            if isinstance(value, ast.Name):
                if value.id in importlib_aliases:
                    before = len(importlib_aliases)
                    importlib_aliases.update(targets)
                    changed = changed or len(importlib_aliases) != before
                if value.id in builtin_module_aliases:
                    before = len(builtin_module_aliases)
                    builtin_module_aliases.update(targets)
                    changed = changed or len(builtin_module_aliases) != before

            if _is_builtin_import_call(
                value,
                dynamic_import_aliases=dynamic_import_aliases,
                builtin_module_aliases=builtin_module_aliases,
            ):
                if not value.args:
                    return True
                imported_module = _constant_string(value.args[0])
                if imported_module is None:
                    return True
                if imported_module == "PIL" or imported_module.startswith("PIL."):
                    return True
                if imported_module == "importlib":
                    before = len(importlib_aliases)
                    importlib_aliases.update(targets)
                    changed = changed or len(importlib_aliases) != before
                elif imported_module == "builtins":
                    before = len(builtin_module_aliases)
                    builtin_module_aliases.update(targets)
                    changed = changed or len(builtin_module_aliases) != before

            if _is_dynamic_import_function_expression(
                value,
                importlib_aliases=importlib_aliases,
                dynamic_import_aliases=dynamic_import_aliases,
                builtin_module_aliases=builtin_module_aliases,
            ):
                before = len(dynamic_import_aliases)
                dynamic_import_aliases.update(targets)
                changed = changed or len(dynamic_import_aliases) != before

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "ImageMath":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "ImageMath":
            return True
        if not isinstance(node, ast.Call):
            continue

        is_dynamic_import = _is_dynamic_import_function_expression(
            node.func,
            importlib_aliases=importlib_aliases,
            dynamic_import_aliases=dynamic_import_aliases,
            builtin_module_aliases=builtin_module_aliases,
        )
        if is_dynamic_import:
            if not node.args:
                return True
            module_argument = _constant_string(node.args[0])
            if module_argument is None:
                return True
            if module_argument == "PIL" or module_argument.startswith("PIL."):
                return True

        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "ImageMath"
        ):
            return True

    return False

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
            "Dependency exception guard failed: supported structured tabular formats changed "
            f"from {sorted(EXPECTED_UPLOAD_EXTENSIONS)} to {sorted(extensions)}. "
            "Reassess this allowlist before adding image or other binary media formats.",
            file=sys.stderr,
        )
        return 1

    manifest = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    patched_constraint = "Pillow>=13.1.0,<14"
    if patched_constraint not in manifest or patched_constraint not in requirements:
        print(
            "Dependency guard failed: Pillow must be constrained to the patched "
            "13.1.0-or-newer minor line in both runtime manifests.",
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
        "Pillow minimum is patched at 13.1.0; structured tabular uploads remain enforced; "
        "no ImageMath reference in application source."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
