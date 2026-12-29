"""Filesystem persistence with atomic publication, opaque IDs, and signed model manifests.

Deployment note:
    Local filesystem storage is suitable for single-node development and tests, NOT
    multi-replica production deployments. Production should back object keys with
    encrypted object storage (e.g., S3/GCS/Azure Blob) paired with PostgreSQL RLS.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

import pandas as pd
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from bankpropensity.artifacts import (
    ArtifactIntegrityError,
    build_manifest,
    is_placeholder_secret,
    sign_payload,
    verify_manifest,
)

ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")
LOCAL_ORG_PLACEHOLDER = "local"
STORAGE_ENCRYPTION_MAGIC = b"BPSTOR1:"
STORAGE_ENCRYPTION_AAD = b"BankPropensity-AI storage envelope v1"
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
        encryption_key: str | None = None,
    ) -> None:
        self.root = _assert_no_symlink_ancestors(Path(root))
        self.datasets = self.root / "datasets"
        self.models = self.root / "models"
        self.exports = self.root / "exports"
        self.signing_key = signing_key
        if encryption_key is not None:
            if (
                not isinstance(encryption_key, str)
                or len(encryption_key) < 32
                or is_placeholder_secret(encryption_key)
            ):
                raise ArtifactIntegrityError(
                    "Storage encryption key must contain at least 32 characters."
                )
            self.encryption_key = hashlib.sha256(
                b"BankPropensity-AI storage key v1:" + encryption_key.encode("utf-8")
            ).digest()
        else:
            self.encryption_key = None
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

    def write_secure_file(self, path: str | Path, plaintext: bytes) -> Path:
        """Atomically persist bytes using AES-256-GCM when a key is configured."""
        target = Path(path)
        _assert_not_symlink(target)
        if not isinstance(plaintext, bytes):
            raise TypeError("Secure storage accepts bytes only.")
        payload = plaintext
        if self.encryption_key is not None:
            nonce = secrets.token_bytes(12)
            ciphertext = AESGCM(self.encryption_key).encrypt(
                nonce, plaintext, STORAGE_ENCRYPTION_AAD
            )
            payload = STORAGE_ENCRYPTION_MAGIC + nonce + ciphertext
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=".secure-", suffix=".tmp", delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            temporary = None
            return target
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def read_secure_file(
        self,
        path: str | Path,
        *,
        migrate_legacy: bool = False,
    ) -> bytes:
        """Read an encrypted envelope, or upgrade legacy plaintext when requested."""
        target = Path(path)
        _assert_not_symlink(target)
        if not target.is_file():
            raise FileNotFoundError("Stored file was not found.")
        payload = target.read_bytes()
        if not payload.startswith(STORAGE_ENCRYPTION_MAGIC):
            if migrate_legacy and self.encryption_key is not None:
                self.write_secure_file(target, payload)
            return payload
        if self.encryption_key is None:
            raise ArtifactIntegrityError(
                "This file is encrypted. Configure BANKPROPENSITY_STORAGE_ENCRYPTION_KEY."
            )
        header_size = len(STORAGE_ENCRYPTION_MAGIC)
        nonce = payload[header_size:header_size + 12]
        ciphertext = payload[header_size + 12:]
        if len(nonce) != 12 or not ciphertext:
            raise ArtifactIntegrityError("Encrypted storage file has an invalid envelope.")
        try:
            return AESGCM(self.encryption_key).decrypt(
                nonce, ciphertext, STORAGE_ENCRYPTION_AAD
            )
        except InvalidTag as exc:
            raise ArtifactIntegrityError(
                "Encrypted storage authentication failed; refusing to read modified data."
            ) from exc

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        data = json.dumps(
            payload, indent=2, ensure_ascii=False, default=_json_default
        ).encode("utf-8")
        self.write_secure_file(path, data)

    def _read_json(
        self, path: Path, *, migrate_legacy: bool = False
    ) -> dict[str, Any]:
        raw = self.read_secure_file(path, migrate_legacy=migrate_legacy)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArtifactIntegrityError("Stored metadata could not be decoded.") from exc
        if not isinstance(value, dict):
            raise ArtifactIntegrityError("Stored metadata must contain a JSON object.")
        return value

    def write_metadata_file(self, path: str | Path, payload: dict[str, Any]) -> None:
        """Persist JSON metadata using the same encryption policy as other stored files."""
        self._write_json(Path(path), payload)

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
        try:
            # Persist explicit column dtypes so string IDs like '00123' preserve leading zeros.
            dtypes_map = {str(col): str(dtype) for col, dtype in frame.dtypes.items()}
            enriched_metadata = {**metadata, "column_dtypes": dtypes_map}
            csv_data = frame.to_csv(index=False).encode("utf-8")
            data_path = directory / "data.csv"
            self.write_secure_file(data_path, csv_data)
            enriched_metadata["sha256"] = hashlib.sha256(csv_data).hexdigest()
            enriched_metadata["size_bytes"] = len(csv_data)
            self._write_json(directory / "metadata.json", enriched_metadata)
            return final_id
        except Exception:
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
        metadata: dict[str, Any] | None = None
        meta_path = directory / "metadata.json"
        if meta_path.is_file():
            try:
                metadata = self._read_json(meta_path, migrate_legacy=True)
                raw_dtypes = metadata.get("column_dtypes")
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
        csv_data = self.read_secure_file(path, migrate_legacy=True)
        if metadata is not None and self.encryption_key is not None:
            # Hash logical CSV content, not the ciphertext envelope on disk.
            digest = hashlib.sha256(csv_data).hexdigest()
            size_bytes = len(csv_data)
            if metadata.get("sha256") != digest or metadata.get("size_bytes") != size_bytes:
                metadata["sha256"] = digest
                metadata["size_bytes"] = size_bytes
                self._write_json(meta_path, metadata)
        return pd.read_csv(
            io.BytesIO(csv_data),
            dtype=dtype_overrides or None,
            low_memory=False,
        )

    def dataset_metadata(self, dataset_id: str) -> dict[str, Any]:
        directory = self.dataset_dir(dataset_id)
        _assert_not_symlink(self.datasets)
        _assert_not_symlink(directory)
        metadata_path = directory / "metadata.json"
        metadata = self._read_json(metadata_path, migrate_legacy=True)
        data_path = directory / "data.csv"
        if data_path.is_file() and self.encryption_key is not None:
            # Listing a dataset also upgrades its legacy CSV but preserves the dry-run
            # and read-only metadata contracts when encryption is not enabled.
            csv_data = self.read_secure_file(data_path, migrate_legacy=True)
            digest = hashlib.sha256(csv_data).hexdigest()
            size_bytes = len(csv_data)
            if metadata.get("sha256") != digest or metadata.get("size_bytes") != size_bytes:
                metadata["sha256"] = digest
                metadata["size_bytes"] = size_bytes
                self._write_json(metadata_path, metadata)
        return metadata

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
            artifact_buffer = io.BytesIO()
            joblib.dump(bundle, artifact_buffer, compress=3)
            artifact_path = directory / "model.joblib"
            self.write_secure_file(artifact_path, artifact_buffer.getvalue())

            metadata_path = directory / "metadata.json"
            self._write_json(metadata_path, metadata)

            manifest: dict[str, Any] | None = None
            if self.signing_key:
                manifest = build_manifest(
                    run_id=run_id,
                    organization_id=organization_id,
                    artifact_path=artifact_path,
                    metadata_path=metadata_path,
                    signing_key=self.signing_key,
                )
                # The manifest contains integrity metadata, not customer records.
                # Keep it readable so it can verify encrypted artifact/metadata files.
                self.atomic_json(directory / "manifest.json", manifest)
            return manifest
        except Exception:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            shutil.rmtree(directory, ignore_errors=True)
            raise

    def _resume_model_encryption_migration(
        self,
        *,
        run_id: str,
        organization_id: str,
        artifact_path: Path,
        metadata_path: Path,
        manifest_path: Path,
        marker_path: Path,
    ) -> None:
        """Resume an interrupted legacy-model conversion from a signed progress marker."""
        if not self.encryption_key or not self.signing_key:
            raise ArtifactIntegrityError(
                "Both storage-encryption and artifact-signing keys are required "
                "to resume model encryption."
            )
        _assert_not_symlink(marker_path)
        _assert_not_symlink(manifest_path)
        marker = self._read_json(marker_path)
        signature = marker.pop("signature", None)
        if (
            marker.get("version") != 1
            or marker.get("run_id") != run_id
            or marker.get("organization_id") != organization_id
            or not isinstance(signature, str)
            or not hmac.compare_digest(signature, sign_payload(marker, self.signing_key))
        ):
            raise ArtifactIntegrityError(
                "Model encryption migration marker is invalid or belongs to another tenant."
            )

        for target, checksum_field in (
            (artifact_path, "artifact_sha256"),
            (metadata_path, "metadata_sha256"),
        ):
            _assert_not_symlink(target)
            raw = target.read_bytes()
            plaintext = (
                self.read_secure_file(target)
                if raw.startswith(STORAGE_ENCRYPTION_MAGIC)
                else raw
            )
            if not hmac.compare_digest(
                hashlib.sha256(plaintext).hexdigest(),
                str(marker.get(checksum_field, "")),
            ):
                raise ArtifactIntegrityError(
                    "A legacy model file changed during encryption migration; "
                    "refusing to resume."
                )
            if not raw.startswith(STORAGE_ENCRYPTION_MAGIC):
                self.write_secure_file(target, plaintext)

        manifest = build_manifest(
            run_id=run_id,
            organization_id=organization_id,
            artifact_path=artifact_path,
            metadata_path=metadata_path,
            signing_key=self.signing_key,
        )
        self.atomic_json(manifest_path, manifest)
        verify_manifest(
            manifest_path=manifest_path,
            artifact_path=artifact_path,
            metadata_path=metadata_path,
            expected_run_id=run_id,
            expected_organization_id=organization_id,
            signing_key=self.signing_key,
        )
        marker_path.unlink(missing_ok=True)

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

        if require_signature and not self.signing_key:
            raise ArtifactIntegrityError(
                "Artifact signing key is not configured; refusing to deserialize model."
            )

        if self.encryption_key is not None:
            marker_path = directory / ".encryption-migration.json"
            if marker_path.is_file():
                self._resume_model_encryption_migration(
                    run_id=run_id,
                    organization_id=organization_id,
                    artifact_path=artifact_path,
                    metadata_path=metadata_path,
                    manifest_path=manifest_path,
                    marker_path=marker_path,
                )
            else:
                artifact_raw = artifact_path.read_bytes()
                metadata_raw = metadata_path.read_bytes()
                artifact_is_encrypted = artifact_raw.startswith(STORAGE_ENCRYPTION_MAGIC)
                metadata_is_encrypted = metadata_raw.startswith(STORAGE_ENCRYPTION_MAGIC)
                if not artifact_is_encrypted or not metadata_is_encrypted:
                    if not self.signing_key:
                        raise ArtifactIntegrityError(
                            "A signing key is required to migrate legacy model files to encryption."
                        )
                    # Verify the old manifest before recording migration state or touching files.
                    verify_manifest(
                        manifest_path=manifest_path,
                        artifact_path=artifact_path,
                        metadata_path=metadata_path,
                        expected_run_id=run_id,
                        expected_organization_id=organization_id,
                        signing_key=self.signing_key,
                    )
                    marker_body = {
                        "version": 1,
                        "run_id": run_id,
                        "organization_id": organization_id,
                        "artifact_sha256": hashlib.sha256(artifact_raw).hexdigest(),
                        "metadata_sha256": hashlib.sha256(metadata_raw).hexdigest(),
                    }
                    self.atomic_json(
                        marker_path,
                        {
                            **marker_body,
                            "signature": sign_payload(marker_body, self.signing_key),
                        },
                    )
                    self._resume_model_encryption_migration(
                        run_id=run_id,
                        organization_id=organization_id,
                        artifact_path=artifact_path,
                        metadata_path=metadata_path,
                        manifest_path=manifest_path,
                        marker_path=marker_path,
                    )
            if require_signature:
                verify_manifest(
                    manifest_path=manifest_path,
                    artifact_path=artifact_path,
                    metadata_path=metadata_path,
                    expected_run_id=run_id,
                    expected_organization_id=organization_id,
                    signing_key=self.signing_key,
                )
        elif require_signature:
            verify_manifest(
                manifest_path=manifest_path,
                artifact_path=artifact_path,
                metadata_path=metadata_path,
                expected_run_id=run_id,
                expected_organization_id=organization_id,
                signing_key=self.signing_key,
            )

        return joblib.load(io.BytesIO(self.read_secure_file(artifact_path)))

    def model_metadata(self, run_id: str) -> dict[str, Any]:
        _assert_not_symlink(self.models)
        directory = self.model_dir(run_id)
        _assert_not_symlink(directory)
        # Do not migrate this file independently: the model HMAC covers its on-disk bytes.
        return self._read_json(directory / "metadata.json")

    def save_export(self, export_id: str, extension: str, data: bytes) -> Path:
        _assert_not_symlink(self.exports)
        path = self.export_path(export_id, extension)
        _assert_not_symlink(path)
        self.write_secure_file(path, data)
        return path

    def load_export(self, export_id: str, extension: str) -> bytes:
        """Read a generated export, transparently migrating legacy plaintext files."""
        return self.read_secure_file(
            self.export_path(export_id, extension), migrate_legacy=True
        )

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


class S3Storage(Storage):
    """S3-compatible object storage with local atomic staging and client-side AEAD.

    The object store is authoritative. Local files are temporary per-instance cache
    entries; every read refreshes its object, and writes are uploaded before the
    caller can commit the corresponding database row.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        bucket: str,
        region: str,
        prefix: str = "bankpropensity",
        endpoint_url: str | None = None,
        kms_key_id: str | None = None,
        signing_key: str | None = None,
        encryption_key: str | None = None,
        s3_client: Any | None = None,
    ) -> None:
        if not isinstance(bucket, str) or not re.fullmatch(
            r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket
        ):
            raise ArtifactIntegrityError("S3 storage bucket name is invalid.")
        if not isinstance(region, str) or not region.strip():
            raise ArtifactIntegrityError("S3 storage region must be configured.")
        safe_prefix = prefix.strip("/")
        prefix_parts = PurePosixPath(safe_prefix).parts if safe_prefix else ()
        if (
            not safe_prefix
            or any(part in {"", ".", ".."} for part in prefix_parts)
            or safe_prefix.startswith("/")
            or "\\\\" in safe_prefix
        ):
            raise ArtifactIntegrityError("S3 storage prefix is invalid.")
        environment = os.environ.get("BANKPROPENSITY_ENV", "development").strip().lower()
        if environment == "production" and endpoint_url:
            if not endpoint_url.lower().startswith("https://"):
                raise ArtifactIntegrityError(
                    "Production S3-compatible storage endpoints must use HTTPS."
                )

        super().__init__(
            root,
            signing_key=signing_key,
            encryption_key=encryption_key,
        )
        self.bucket = bucket
        self.region = region.strip()
        self.prefix = safe_prefix
        self.kms_key_id = kms_key_id.strip() if isinstance(kms_key_id, str) else ""
        if s3_client is None:
            try:
                import boto3
            except ImportError as exc:
                raise ArtifactIntegrityError(
                    "S3 storage requires the optional production dependency boto3."
                ) from exc
            try:
                s3_client = boto3.client(
                    "s3",
                    region_name=self.region,
                    endpoint_url=endpoint_url or None,
                    verify=True,
                )
            except Exception as exc:
                raise ArtifactIntegrityError(
                    "Could not initialize the S3-compatible storage client."
                ) from exc
        self.client = s3_client
        try:
            # Probe only the application prefix. This keeps the app role compatible
            # with an IAM policy that scopes s3:ListBucket to the configured prefix.
            self.client.list_objects_v2(
                Bucket=self.bucket,
                Prefix=self.prefix + "/",
                MaxKeys=1,
            )
        except Exception as exc:
            raise ArtifactIntegrityError(
                "S3 application prefix is unavailable or the configured role lacks access."
            ) from exc

    def _relative_path(self, path: str | Path) -> PurePosixPath:
        target = Path(path)
        if not target.is_absolute():
            target = self.root / target
        absolute = _assert_no_symlink_ancestors(target)
        try:
            relative = absolute.relative_to(self.root)
        except ValueError as exc:
            raise ArtifactIntegrityError(
                "S3 storage refused a path outside the configured cache root."
            ) from exc
        if relative.is_absolute() or any(
            part in {"", ".", ".."} for part in relative.parts
        ):
            raise ArtifactIntegrityError("S3 storage path is invalid.")
        _assert_not_symlink(absolute)
        return PurePosixPath(*relative.parts)

    def _object_key(self, relative: PurePosixPath | str) -> str:
        value = PurePosixPath(str(relative))
        if value.is_absolute() or any(part in {"", ".", ".."} for part in value.parts):
            raise ArtifactIntegrityError("S3 object key is invalid.")
        return f"{self.prefix}/{value.as_posix()}"

    def _object_prefix(self, relative: PurePosixPath | str) -> str:
        value = PurePosixPath(str(relative))
        if value.is_absolute() or any(part in {"", ".", ".."} for part in value.parts):
            raise ArtifactIntegrityError("S3 object prefix is invalid.")
        return f"{self.prefix}/{value.as_posix().rstrip('/')}/"

    @staticmethod
    def _missing_object(exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        if not isinstance(response, dict):
            return isinstance(exc, KeyError)
        error = response.get("Error")
        code = str(error.get("Code", "")) if isinstance(error, dict) else ""
        return code in {"NoSuchKey", "404", "NotFound"}

    def _list_object_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        token: str | None = None
        try:
            while True:
                args: dict[str, Any] = {"Bucket": self.bucket, "Prefix": prefix}
                if token:
                    args["ContinuationToken"] = token
                response = self.client.list_objects_v2(**args)
                for item in response.get("Contents", []):
                    key = item.get("Key")
                    if isinstance(key, str) and key.startswith(prefix):
                        keys.append(key)
                if not response.get("IsTruncated"):
                    break
                token = response.get("NextContinuationToken")
                if not token:
                    raise ArtifactIntegrityError(
                        "S3 storage returned a truncated listing without a continuation token."
                    )
        except ArtifactIntegrityError:
            raise
        except Exception as exc:
            raise ArtifactIntegrityError(
                "Could not list the configured S3 storage prefix."
            ) from exc
        return keys

    def _server_side_encryption(self) -> dict[str, str]:
        if self.kms_key_id:
            return {
                "ServerSideEncryption": "aws:kms",
                "SSEKMSKeyId": self.kms_key_id,
            }
        return {"ServerSideEncryption": "AES256"}

    def _upload_local_file(self, path: Path) -> str:
        relative = self._relative_path(path)
        key = self._object_key(relative)
        try:
            self.client.upload_file(
                str(path),
                self.bucket,
                key,
                ExtraArgs=self._server_side_encryption(),
            )
        except Exception as exc:
            raise ArtifactIntegrityError(
                "Could not publish an encrypted artifact to S3 storage."
            ) from exc
        return key

    def _download_remote_file(self, path: Path) -> bool:
        relative = self._relative_path(path)
        key = self._object_key(relative)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _assert_not_symlink(path.parent)
        _assert_not_symlink(path)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent,
                prefix=".s3-download-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
            self.client.download_file(self.bucket, key, str(temporary))
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
            temporary = None
            return True
        except Exception as exc:
            if self._missing_object(exc):
                # Keep any previously published cache entry intact for requests that
                # already opened it. Callers still receive False and must fail closed.
                return False
            raise ArtifactIntegrityError(
                "Could not retrieve the requested artifact from S3 storage."
            ) from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _delete_object_keys(self, keys: list[str]) -> None:
        for offset in range(0, len(keys), 1000):
            batch = keys[offset:offset + 1000]
            if not batch:
                continue
            try:
                response = self.client.delete_objects(
                    Bucket=self.bucket,
                    Delete={
                        "Objects": [{"Key": key} for key in batch],
                        "Quiet": True,
                    },
                )
            except Exception as exc:
                raise ArtifactIntegrityError(
                    "Could not delete the requested S3 artifact objects."
                ) from exc
            errors = response.get("Errors", []) if isinstance(response, dict) else []
            if errors:
                raise ArtifactIntegrityError(
                    "S3 storage rejected one or more artifact deletions."
                )

    def _delete_prefix(self, relative_prefix: str) -> None:
        prefix = self._object_prefix(relative_prefix)
        self._delete_object_keys(self._list_object_keys(prefix))

    def _sync_local_directory(self, directory: Path) -> None:
        _assert_not_symlink(directory)
        if not directory.is_dir():
            raise FileNotFoundError("Artifact directory was not found.")
        local_files: list[Path] = []
        for parent, directories, files in os.walk(directory, topdown=True, followlinks=False):
            for name in directories:
                candidate = Path(parent) / name
                if candidate.is_symlink():
                    raise ArtifactIntegrityError(
                        "S3 storage refused a symlinked artifact directory."
                    )
            for name in files:
                candidate = Path(parent) / name
                if candidate.is_symlink() or not candidate.is_file():
                    raise ArtifactIntegrityError(
                        "S3 storage refused a symlink or unsupported artifact file."
                    )
                local_files.append(candidate)

        # The signed model manifest is uploaded last so it acts as the model
        # publication marker after its referenced files are already durable.
        local_files.sort(key=lambda path: (path.name == "manifest.json", path.as_posix()))
        desired_keys: set[str] = set()
        for path in local_files:
            desired_keys.add(self._upload_local_file(path))

        relative_prefix = directory.relative_to(self.root).as_posix()
        remote_keys = self._list_object_keys(self._object_prefix(relative_prefix))
        stale = [key for key in remote_keys if key not in desired_keys]
        if stale:
            self._delete_object_keys(stale)

    def _download_directory(self, directory: Path) -> None:
        relative_prefix = directory.relative_to(self.root).as_posix()
        keys = self._list_object_keys(self._object_prefix(relative_prefix))
        if not keys:
            raise FileNotFoundError("Stored artifact was not found.")
        _assert_not_symlink(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        prefix = self._object_prefix(relative_prefix)
        safe_root = _assert_no_symlink_ancestors(directory)
        for key in keys:
            suffix = key[len(prefix):]
            relative = PurePosixPath(suffix)
            if (
                relative.is_absolute()
                or "\\" in suffix
                or "\x00" in suffix
                or any(part in {"", ".", ".."} for part in relative.parts)
                or (relative.parts and ":" in relative.parts[0])
            ):
                raise ArtifactIntegrityError("S3 storage returned an unsafe object key.")
            target = _assert_no_symlink_ancestors(directory.joinpath(*relative.parts))
            try:
                target.relative_to(safe_root)
            except ValueError as exc:
                raise ArtifactIntegrityError(
                    "S3 object path escapes the local cache directory."
                ) from exc
            # Each file is downloaded to a sibling temporary path and atomically
            # replaced. Existing files are never removed before the new copy is ready,
            # so concurrent model readers cannot observe a missing path.
            if not self._download_remote_file(target):
                raise FileNotFoundError("Stored artifact was not found.")

    def write_secure_file(self, path: str | Path, plaintext: bytes) -> Path:
        target = Path(path)
        if not target.is_absolute():
            target = self.root / target
        self._relative_path(target)
        result = super().write_secure_file(target, plaintext)
        try:
            self._upload_local_file(result)
        except Exception:
            # Remote objects are authoritative. Remove the failed local write so a
            # later read cannot mistake an unpublished cache entry for a committed object.
            result.unlink(missing_ok=True)
            raise
        return result

    def read_secure_file(
        self,
        path: str | Path,
        *,
        migrate_legacy: bool = False,
    ) -> bytes:
        target = Path(path)
        if not target.is_absolute():
            target = self.root / target
        if not self._download_remote_file(target):
            raise FileNotFoundError("Stored artifact was not found.")
        return super().read_secure_file(target, migrate_legacy=migrate_legacy)

    def save_dataset(
        self,
        frame: pd.DataFrame,
        metadata: dict[str, Any],
        *,
        dataset_id: str | None = None,
    ) -> str:
        final_id = validate_id(dataset_id) if dataset_id is not None else new_id()
        try:
            return super().save_dataset(frame, metadata, dataset_id=final_id)
        except Exception:
            try:
                self._delete_prefix(f"datasets/{final_id}")
            except Exception:
                logger.exception(
                    "Could not clean incomplete S3 dataset upload dataset_id=%s",
                    final_id,
                )
            raise

    def save_model(
        self,
        run_id: str,
        bundle: dict[str, Any],
        metadata: dict[str, Any],
        *,
        organization_id: str = LOCAL_ORG_PLACEHOLDER,
    ) -> dict[str, Any] | None:
        try:
            manifest = super().save_model(
                run_id,
                bundle,
                metadata,
                organization_id=organization_id,
            )
            self._sync_local_directory(self.model_dir(run_id))
            return manifest
        except Exception:
            try:
                self._delete_prefix(f"models/{validate_id(run_id)}")
            except Exception:
                logger.exception("Could not clean incomplete S3 model upload run_id=%s", run_id)
            try:
                super().delete_model_files(run_id)
            except Exception:
                logger.exception("Could not clean local model staging run_id=%s", run_id)
            raise

    def load_model(
        self,
        run_id: str,
        *,
        organization_id: str = LOCAL_ORG_PLACEHOLDER,
        require_signature: bool = True,
    ) -> dict[str, Any]:
        directory = self.model_dir(run_id)
        self._download_directory(directory)
        bundle = super().load_model(
            run_id,
            organization_id=organization_id,
            require_signature=require_signature,
        )
        # Persist any legacy-encryption migration performed during model loading.
        self._sync_local_directory(directory)
        return bundle

    def load_dataset(self, dataset_id: str) -> pd.DataFrame:
        directory = self.dataset_dir(dataset_id)
        self._download_directory(directory)
        frame = super().load_dataset(dataset_id)
        # Persist any legacy-format upgrade or metadata repair performed by the base reader.
        self._sync_local_directory(directory)
        return frame

    def dataset_metadata(self, dataset_id: str) -> dict[str, Any]:
        metadata_path = self.dataset_dir(dataset_id) / "metadata.json"
        if not self._download_remote_file(metadata_path):
            raise FileNotFoundError("Dataset metadata was not found.")
        metadata = super().dataset_metadata(dataset_id)
        # Base metadata access can transparently upgrade legacy encryption envelopes.
        self._upload_local_file(metadata_path)
        return metadata

    def model_metadata(self, run_id: str) -> dict[str, Any]:
        metadata_path = self.model_dir(run_id) / "metadata.json"
        if not self._download_remote_file(metadata_path):
            raise FileNotFoundError("Model metadata was not found.")
        return super().model_metadata(run_id)

    def list_datasets(self) -> list[dict[str, Any]]:
        ids = set()
        for key in self._list_object_keys(self._object_prefix("datasets")):
            suffix = key[len(self._object_prefix("datasets")):]
            dataset_id = suffix.split("/", 1)[0]
            if ID_PATTERN.fullmatch(dataset_id):
                ids.add(dataset_id)
        items = []
        for dataset_id in ids:
            metadata_path = self.dataset_dir(dataset_id) / "metadata.json"
            if not self._download_remote_file(metadata_path):
                continue
            try:
                metadata = self._read_json(metadata_path)
                items.append({"id": dataset_id, **metadata})
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                logger.warning(
                    "Skipping unreadable S3 dataset metadata dataset_id=%s error=%s",
                    dataset_id,
                    exc.__class__.__name__,
                )
        return sorted(items, key=lambda item: item.get("created_at", ""), reverse=True)

    def list_models(self) -> list[dict[str, Any]]:
        ids = set()
        for key in self._list_object_keys(self._object_prefix("models")):
            suffix = key[len(self._object_prefix("models")):]
            run_id = suffix.split("/", 1)[0]
            if ID_PATTERN.fullmatch(run_id):
                ids.add(run_id)
        items = []
        for run_id in ids:
            metadata_path = self.model_dir(run_id) / "metadata.json"
            if not self._download_remote_file(metadata_path):
                continue
            try:
                items.append({"id": run_id, **self._read_json(metadata_path)})
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                logger.warning(
                    "Skipping unreadable S3 model metadata run_id=%s error=%s",
                    run_id,
                    exc.__class__.__name__,
                )
        return sorted(items, key=lambda item: item.get("created_at", ""), reverse=True)

    def delete_dataset_files(self, dataset_id: str) -> None:
        self._delete_prefix(f"datasets/{validate_id(dataset_id)}")
        super().delete_dataset_files(dataset_id)

    def delete_model_files(self, run_id: str) -> None:
        self._delete_prefix(f"models/{validate_id(run_id)}")
        super().delete_model_files(run_id)

    def atomic_json(self, path: Path, payload: dict[str, Any]) -> None:
        target = Path(path)
        if not target.is_absolute():
            target = self.root / target
        self._relative_path(target)
        Storage.atomic_json(target, payload)
        self._upload_local_file(target)

    def require_empty_prefix(self) -> None:
        """Reject a restore destination that already contains application objects."""
        if self._list_object_keys(self.prefix + "/"):
            raise ArtifactIntegrityError(
                "S3 restore destination prefix must be empty before import."
            )

    def materialize_backup_snapshot(self, destination: str | Path) -> int:
        """Download every authoritative object under this prefix to a safe backup tree."""
        target = _assert_no_symlink_ancestors(Path(destination))
        if target.exists():
            if not target.is_dir() or any(target.iterdir()):
                raise ArtifactIntegrityError(
                    "S3 backup snapshot destination must be a new or empty directory."
                )
        else:
            target.mkdir(mode=0o700, parents=True, exist_ok=False)

        root_prefix = self.prefix + "/"
        keys = self._list_object_keys(root_prefix)
        if not keys:
            return 0

        materialized = 0
        seen: set[str] = set()
        for key in sorted(keys):
            if not key.startswith(root_prefix):
                raise ArtifactIntegrityError("S3 listing returned an object outside its prefix.")
            suffix = key[len(root_prefix):]
            if not suffix or suffix.endswith("/"):
                continue
            relative = PurePosixPath(suffix)
            if (
                relative.is_absolute()
                or "\\" in suffix
                or "\x00" in suffix
                or any(part in {"", ".", ".."} for part in relative.parts)
                or (relative.parts and ":" in relative.parts[0])
            ):
                raise ArtifactIntegrityError("S3 backup contains an unsafe object key.")
            normalized = relative.as_posix()
            if normalized in seen:
                raise ArtifactIntegrityError(
                    "S3 backup contains duplicate normalized object paths."
                )
            seen.add(normalized)

            local_path = _assert_no_symlink_ancestors(
                target.joinpath(*relative.parts)
            )
            try:
                local_path.relative_to(target)
            except ValueError as exc:
                raise ArtifactIntegrityError(
                    "S3 backup object path escapes the snapshot destination."
                ) from exc
            local_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _assert_no_symlink_ancestors(local_path.parent)
            temporary: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=local_path.parent,
                    prefix=".s3-backup-",
                    suffix=".tmp",
                    delete=False,
                ) as handle:
                    temporary = Path(handle.name)
                self.client.download_file(self.bucket, key, str(temporary))
                os.chmod(temporary, 0o600)
                os.replace(temporary, local_path)
                temporary = None
                materialized += 1
            except Exception as exc:
                raise ArtifactIntegrityError(
                    "Could not materialize all S3 objects for the encrypted backup."
                ) from exc
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)

        if materialized == 0:
            raise FileNotFoundError("S3 application artifact prefix has no files.")
        return materialized

    def import_backup_snapshot(self, source: str | Path) -> int:
        """Import a restored artifact tree into an empty S3 application prefix."""
        source_root = _assert_no_symlink_ancestors(Path(source))
        if not source_root.is_dir():
            raise ArtifactIntegrityError("S3 restore snapshot must be a regular directory.")
        self.require_empty_prefix()

        local_files: list[Path] = []
        for parent, directories, filenames in os.walk(
            source_root,
            topdown=True,
            followlinks=False,
        ):
            for name in directories:
                candidate = Path(parent) / name
                if candidate.is_symlink():
                    raise ArtifactIntegrityError(
                        "S3 restore snapshot contains a symlinked directory."
                    )
            for name in filenames:
                candidate = Path(parent) / name
                if candidate.is_symlink() or not candidate.is_file():
                    raise ArtifactIntegrityError(
                        "S3 restore snapshot contains a symlink or unsupported file."
                    )
                _assert_no_symlink_ancestors(candidate)
                local_files.append(candidate)

        local_files.sort(
            key=lambda path: (path.name == "manifest.json", path.as_posix())
        )
        uploaded: list[str] = []
        try:
            for path in local_files:
                relative = PurePosixPath(
                    path.relative_to(source_root).as_posix()
                )
                key = self._object_key(relative)
                self.client.upload_file(
                    str(path),
                    self.bucket,
                    key,
                    ExtraArgs=self._server_side_encryption(),
                )
                uploaded.append(key)
        except Exception as exc:
            try:
                self._delete_object_keys(uploaded)
            except Exception:
                logger.exception(
                    "Could not remove partially imported S3 restore snapshot."
                )
            raise ArtifactIntegrityError(
                "Could not import the complete restore snapshot into S3."
            ) from exc
        return len(uploaded)

    def delete_export_file(self, export_id: str, extension: str) -> None:
        path = self.export_path(export_id, extension)
        key = self._object_key(self._relative_path(path))
        self._delete_object_keys([key])
        super().delete_export_file(export_id, extension)


def create_storage(
    root: str | Path,
    *,
    signing_key: str | None = None,
    encryption_key: str | None = None,
) -> Storage:
    """Build the configured local or S3-compatible storage backend."""
    backend = os.environ.get("BANKPROPENSITY_STORAGE_BACKEND", "filesystem").strip().lower()
    if backend == "filesystem":
        return Storage(
            root,
            signing_key=signing_key,
            encryption_key=encryption_key,
        )
    if backend != "s3":
        raise ArtifactIntegrityError("BANKPROPENSITY_STORAGE_BACKEND must be filesystem or s3.")

    bucket = os.environ.get("BANKPROPENSITY_S3_BUCKET", "").strip()
    region = os.environ.get("BANKPROPENSITY_S3_REGION") or os.environ.get("AWS_REGION", "")
    prefix = os.environ.get("BANKPROPENSITY_S3_PREFIX", "bankpropensity")
    endpoint_url = os.environ.get("BANKPROPENSITY_S3_ENDPOINT_URL", "").strip() or None
    kms_key_id = os.environ.get("BANKPROPENSITY_S3_KMS_KEY_ID", "").strip() or None
    if not bucket:
        raise ArtifactIntegrityError("BANKPROPENSITY_S3_BUCKET must be configured for S3 storage.")
    return S3Storage(
        root,
        bucket=bucket,
        region=region,
        prefix=prefix,
        endpoint_url=endpoint_url,
        kms_key_id=kms_key_id,
        signing_key=signing_key,
        encryption_key=encryption_key,
    )
