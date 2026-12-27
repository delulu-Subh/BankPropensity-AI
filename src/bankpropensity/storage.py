"""Filesystem persistence with atomic publication, opaque IDs, and signed model manifests.

Deployment note:
    Local filesystem storage is suitable for single-node development and tests, NOT
    multi-replica production deployments. Production should back object keys with
    encrypted object storage (e.g., S3/GCS/Azure Blob) paired with PostgreSQL RLS.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pandas as pd

from bankpropensity.artifacts import (
    ArtifactIntegrityError,
    build_manifest,
    sha256_file,
    verify_manifest,
)

ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")
LOCAL_ORG_PLACEHOLDER = "local"
logger = logging.getLogger("bankpropensity.storage")


def new_id() -> str:
    import uuid

    return uuid.uuid4().hex


def validate_id(value: str) -> str:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise ValueError("Invalid resource identifier.")
    return value


def _json_default(value: Any) -> Any:
    if hasattr(value, "item"):
        return value.item()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"Cannot JSON-serialise {type(value).__name__}")


def _assert_no_symlink_ancestors(path: Path) -> Path:
    """Normalize an absolute path without following links and reject every symlink component.

    Parent traversal is rejected before normalization so an attacker cannot use a
    symlink/``..`` sequence to escape a trusted storage root.
    """
    expanded = Path(path).expanduser()
    if ".." in expanded.parts:
        raise ArtifactIntegrityError("Refusing a storage path containing parent traversal.")
    absolute = Path(os.path.abspath(expanded))
    current = Path(absolute.anchor)
    for component in absolute.parts[1:]:
        current = current / component
        if current.is_symlink():
            raise ArtifactIntegrityError(
                f"Refusing to access symlinked path component: {current.name or current.anchor}"
            )
    return absolute


def _assert_not_symlink(path: Path) -> None:
    if path.is_symlink():
        raise ArtifactIntegrityError(f"Refusing to access symlinked path: {path.name}")


class Storage:
    def __init__(
        self,
        root: str | Path,
        *,
        signing_key: str | None = None,
    ) -> None:
        self.root = _assert_no_symlink_ancestors(Path(root))
        self.datasets = self.root / "datasets"
        self.models = self.root / "models"
        self.exports = self.root / "exports"
        self.signing_key = signing_key
        for path in (self.root, self.datasets, self.models, self.exports):
            _assert_not_symlink(path)
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            _assert_not_symlink(path)

    def dataset_dir(self, dataset_id: str) -> Path:
        return self.datasets / validate_id(dataset_id)

    def model_dir(self, run_id: str) -> Path:
        return self.models / validate_id(run_id)

    def export_path(self, export_id: str, extension: str) -> Path:
        safe_ext = extension.lower()
        if safe_ext not in {".csv", ".pdf", ".xlsx"}:
            raise ValueError("Unsupported export extension.")
        return self.exports / f"{validate_id(export_id)}{safe_ext}"

    def save_dataset(
        self,
        frame: pd.DataFrame,
        metadata: dict[str, Any],
        *,
        dataset_id: str | None = None,
    ) -> str:
        final_id = validate_id(dataset_id) if dataset_id is not None else new_id()
        _assert_not_symlink(self.datasets)
        directory = self.dataset_dir(final_id)
        _assert_not_symlink(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        temporary: Path | None = None
        try:
            # Persist explicit column dtypes so string IDs like '00123' preserve leading zeros.
            dtypes_map = {str(col): str(dtype) for col, dtype in frame.dtypes.items()}
            enriched_metadata = {**metadata, "column_dtypes": dtypes_map}
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                dir=directory,
                prefix=".data-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                frame.to_csv(handle, index=False)
                handle.flush()
                os.fsync(handle.fileno())

            data_path = directory / "data.csv"
            os.replace(temporary, data_path)
            temporary = None
            digest, size_bytes = sha256_file(data_path)
            enriched_metadata["sha256"] = digest
            enriched_metadata["size_bytes"] = size_bytes
            self.atomic_json(directory / "metadata.json", enriched_metadata)
            return final_id
        except Exception:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            shutil.rmtree(directory, ignore_errors=True)
            raise

    def load_dataset(self, dataset_id: str) -> pd.DataFrame:
        directory = self.dataset_dir(dataset_id)
        _assert_not_symlink(self.datasets)
        _assert_not_symlink(directory)
        path = directory / "data.csv"
        _assert_not_symlink(path)
        if not path.is_file():
            raise FileNotFoundError("Dataset was not found.")
        dtype_overrides: dict[str, Any] | None = None
        meta_path = directory / "metadata.json"
        if meta_path.is_file():
            try:
                meta = self.read_json(meta_path)
                raw_dtypes = meta.get("column_dtypes")
                if isinstance(raw_dtypes, dict):
                    dtype_overrides = {
                        str(col): str
                        for col, dtype in raw_dtypes.items()
                        if str(dtype).lower() in {"object", "str", "string"}
                    }
            except (OSError, ValueError, json.JSONDecodeError):
                logger.warning(
                    "Could not read dataset dtype metadata for dataset_id=%s", dataset_id
                )
        return pd.read_csv(path, dtype=dtype_overrides or None, low_memory=False)

    def dataset_metadata(self, dataset_id: str) -> dict[str, Any]:
        directory = self.dataset_dir(dataset_id)
        _assert_not_symlink(self.datasets)
        _assert_not_symlink(directory)
        return self.read_json(directory / "metadata.json")

    def save_model(
        self,
        run_id: str,
        bundle: dict[str, Any],
        metadata: dict[str, Any],
        *,
        organization_id: str = LOCAL_ORG_PLACEHOLDER,
    ) -> dict[str, Any] | None:
        import joblib

        _assert_not_symlink(self.models)
        directory = self.model_dir(run_id)
        _assert_not_symlink(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=directory, prefix=".model-", suffix=".joblib.tmp", delete=False
            ) as handle:
                temporary = Path(handle.name)

            joblib.dump(bundle, temporary, compress=3)
            with temporary.open("rb+") as handle:
                os.fsync(handle.fileno())
            artifact_path = directory / "model.joblib"
            os.replace(temporary, artifact_path)
            temporary = None

            metadata_path = directory / "metadata.json"
            self.atomic_json(metadata_path, metadata)

            manifest: dict[str, Any] | None = None
            if self.signing_key:
                manifest = build_manifest(
                    run_id=run_id,
                    organization_id=organization_id,
                    artifact_path=artifact_path,
                    metadata_path=metadata_path,
                    signing_key=self.signing_key,
                )
                self.atomic_json(directory / "manifest.json", manifest)
            return manifest
        except Exception:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            shutil.rmtree(directory, ignore_errors=True)
            raise

    def load_model(
        self,
        run_id: str,
        *,
        organization_id: str = LOCAL_ORG_PLACEHOLDER,
        require_signature: bool = True,
    ) -> dict[str, Any]:
        import joblib

        _assert_not_symlink(self.models)
        directory = self.model_dir(run_id)
        _assert_not_symlink(directory)
        artifact_path = directory / "model.joblib"
        metadata_path = directory / "metadata.json"
        manifest_path = directory / "manifest.json"
        _assert_not_symlink(artifact_path)
        if not artifact_path.is_file():
            raise FileNotFoundError("Model run was not found.")

        if require_signature:
            if not self.signing_key:
                raise ArtifactIntegrityError(
                    "Artifact signing key is not configured; refusing to deserialize model."
                )
            verify_manifest(
                manifest_path=manifest_path,
                artifact_path=artifact_path,
                metadata_path=metadata_path,
                expected_run_id=run_id,
                expected_organization_id=organization_id,
                signing_key=self.signing_key,
            )
        return joblib.load(artifact_path)

    def model_metadata(self, run_id: str) -> dict[str, Any]:
        _assert_not_symlink(self.models)
        directory = self.model_dir(run_id)
        _assert_not_symlink(directory)
        return self.read_json(directory / "metadata.json")

    def save_export(self, export_id: str, extension: str, data: bytes) -> Path:
        _assert_not_symlink(self.exports)
        path = self.export_path(export_id, extension)
        _assert_not_symlink(path)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.exports, prefix=".export-", suffix=".tmp", delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            temporary = None
            return path
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def delete_dataset_files(self, dataset_id: str) -> None:
        _assert_not_symlink(self.datasets)
        directory = self.dataset_dir(dataset_id)
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory)

    def delete_model_files(self, run_id: str) -> None:
        _assert_not_symlink(self.models)
        directory = self.model_dir(run_id)
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory)

    def delete_export_file(self, export_id: str, extension: str) -> None:
        _assert_not_symlink(self.exports)
        path = self.export_path(export_id, extension)
        _assert_not_symlink(path)
        if path.is_file():
            path.unlink()

    @staticmethod
    def atomic_json(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=path.parent,
                prefix=".json-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                json.dump(payload, handle, indent=2, ensure_ascii=False, default=_json_default)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def read_json(path: Path) -> dict[str, Any]:
        _assert_not_symlink(path)
        if not path.is_file():
            raise FileNotFoundError("Metadata was not found.")
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def list_datasets(self) -> list[dict[str, Any]]:
        _assert_not_symlink(self.datasets)
        items = []
        for directory in self.datasets.iterdir():
            if directory.is_symlink():
                logger.warning("Skipping symlinked dataset directory dataset_id=%s", directory.name)
                continue
            if directory.is_dir() and ID_PATTERN.fullmatch(directory.name):
                try:
                    items.append({"id": directory.name, **self.dataset_metadata(directory.name)})
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    logger.warning(
                        "Skipping unreadable dataset metadata dataset_id=%s error=%s",
                        directory.name,
                        exc.__class__.__name__,
                    )
                    continue
        return sorted(items, key=lambda item: item.get("created_at", ""), reverse=True)

    def list_models(self) -> list[dict[str, Any]]:
        _assert_not_symlink(self.models)
        items = []
        for directory in self.models.iterdir():
            if directory.is_symlink():
                logger.warning("Skipping symlinked model directory run_id=%s", directory.name)
                continue
            if directory.is_dir() and ID_PATTERN.fullmatch(directory.name):
                try:
                    items.append({"id": directory.name, **self.model_metadata(directory.name)})
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    logger.warning(
                        "Skipping unreadable model metadata run_id=%s error=%s",
                        directory.name,
                        exc.__class__.__name__,
                    )
                    continue
        return sorted(items, key=lambda item: item.get("created_at", ""), reverse=True)
