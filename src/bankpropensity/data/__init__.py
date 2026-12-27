"""Dataset reading, validation, and profiling with lazy optional web dependencies.

Importing lightweight validation helpers must not require Flask/Werkzeug. Dataset I/O
uses Werkzeug only for filename/header handling and is therefore loaded on demand.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = [
    "DatasetReadError",
    "read_dataset",
    "validate_and_sanitize_filename",
    "profile_dataset",
    "validate_binary_target",
]


def __getattr__(name: str) -> Any:
    if name in {"DatasetReadError", "read_dataset", "validate_and_sanitize_filename"}:
        module = import_module(".io", __name__)
        return getattr(module, name)
    if name == "profile_dataset":
        return import_module(".profiling", __name__).profile_dataset
    if name == "validate_binary_target":
        return import_module(".validation", __name__).validate_binary_target
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
