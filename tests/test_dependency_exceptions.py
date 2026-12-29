"""Regression tests for the temporary Pillow dependency exception guard."""

from __future__ import annotations

# isort: skip_file

import pathlib
import runpy

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]
GUARD = runpy.run_path(str(ROOT / "scripts" / "check_dependency_exceptions.py"))
source_uses_pillow = GUARD["_source_uses_pillow_imagemath"]
allowed_upload_extensions = GUARD["_allowed_upload_extensions"]


@pytest.mark.parametrize(
    "source",
    [
        "from PIL import ImageMath",
        "from PIL import ImageMath as math_ops",
        "from PIL.ImageMath import eval",
        "import PIL",
        "import PIL.ImageMath",
        "import PIL.ImageMath as math_ops",
        "from PIL import *",
        "import importlib; importlib.import_module('PIL.ImageMath')",
        "from importlib import import_module as dynamic_import; "
        "dynamic_import('PIL.ImageMath')",
        "import importlib as loader; loader.import_module('PIL.ImageMath')",
        "from builtins import __import__ as dynamic_import; "
        "dynamic_import('PIL.ImageMath')",
        "importlib.import_module('PIL' + '.' + 'ImageMath')",
        "loader = __import__('importlib'); loader.import_module('PIL.' + 'ImageMath')",
        "import importlib; loader = importlib.import_module; loader('PIL.ImageMath')",
        "import importlib; loader = importlib.import_module; alias = loader; "
        "alias('PIL.ImageMath')",
        "import importlib as importer; module = importer; "
        "module.import_module('PIL.ImageMath')",
        "import importlib as importer; module = importer; alias = module; "
        "alias.import_module('PIL' + '.' + 'ImageMath')",
        "import importlib; loader = getattr(importlib, 'import_module'); "
        "loader('PIL.ImageMath')",
        "import importlib; loader = getattr(importlib, 'import_module'); "
        "alias = loader; alias('PIL.ImageMath')",
        "import builtins; loader = getattr(builtins, '__import__'); "
        "loader('PIL.ImageMath')",
        "import importlib; loader = importlib.import_module; loader('PIL.ImageMath')",
        "import importlib; loader = importlib.import_module; alias = loader; "
        "alias('PIL.ImageMath')",
        "import importlib; loader = getattr(importlib, 'import_module'); "
        "loader('PIL.ImageMath')",
        "import importlib; loader = getattr(importlib, 'import_module'); "
        "alias = loader; alias('PIL.ImageMath')",
        "import builtins; loader = getattr(builtins, '__import__'); "
        "loader('PIL.ImageMath')",
        "import builtins as runtime; loader = runtime.__import__('importlib'); "
        "loader.import_module('PIL.ImageMath')",
        "__import__(module_name)",
        "__import__('PIL.Image')",
        "module = importlib.import_module('PIL'); getattr(module, 'ImageMath')",
        "from PIL import Image; ImageMath = getattr(Image, 'ImageMath')",
    ],
)
def test_pillow_import_or_dynamic_imagemath_reference_is_rejected(source):
    assert source_uses_pillow(source) is True


@pytest.mark.parametrize(
    "source",
    [
        "import csv",
        "from openpyxl import load_workbook",
        "from reportlab.pdfgen import canvas",
        "import pandas as pd",
        "loader = __import__('importlib'); loader.import_module('.io', __name__)",
        "from importlib import import_module; import_module('.io', __name__)",
        "import importlib as loader; loader.import_module('.profiling', __name__)",
        "import importlib; loader = importlib.import_module; loader('.io', __name__)",
        "import importlib as importer; module = importer; "
        "module.import_module('.io', __name__)",
        "import importlib; loader = getattr(importlib, 'import_module'); "
        "loader('.profiling', __package__)",
        "import importlib; loader = importlib.import_module; loader('.io', __name__)",
        "import importlib; loader = getattr(importlib, 'import_module'); "
        "loader('.profiling', __package__)",
    ],
)
def test_non_image_dependencies_remain_allowed(source):
    assert source_uses_pillow(source) is False


def test_supported_upload_formats_are_read_from_literal_allowlist():
    assert allowed_upload_extensions(
        'ALLOWED_EXTENSIONS = {".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson", ".parquet"}'
    ) == {".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson", ".parquet"}


def test_non_literal_upload_allowlist_fails_closed():
    with pytest.raises((ValueError, TypeError, SyntaxError)):
        allowed_upload_extensions("ALLOWED_EXTENSIONS = get_upload_extensions()")


def test_non_pillow_lazy_importlib_usage_remains_allowed():
    assert source_uses_pillow(
        "from importlib import import_module\n"
        "module = import_module('.io', __name__)\n"
    ) is False
    assert source_uses_pillow(
        "import importlib as loader\n"
        "module = loader.import_module('.profiling', __package__)\n"
    ) is False


@pytest.mark.parametrize(
    "source",
    [
        "import importlib as loader; loader.import_module('PIL.ImageMath')",
        "from importlib import import_module as load; load('PIL.ImageMath')",
        "import builtins as runtime; runtime.__import__('PIL.ImageMath')",
        "from builtins import __import__ as load; load('PIL.ImageMath')",
        "importlib.import_module('PIL' + '.' + 'ImageMath')",
    ],
)
def test_aliased_dynamic_pillow_imports_are_rejected(source):
    assert source_uses_pillow(source) is True
