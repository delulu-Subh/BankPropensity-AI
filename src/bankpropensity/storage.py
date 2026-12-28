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
from pathlib import Path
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
        object_storage_required: bool | None = None,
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

        self.object_bucket = os.environ.get("BANKPROPENSITY_OBJECT_STORAGE_BUCKET", "").strip()
        raw_prefix = os.environ.get(
            "BANKPROPENSITY_OBJECT_STORAGE_PREFIX", "bankpropensity"
        ).strip().strip("/")
        if raw_prefix and any(part in {"", ".", ".."} for part in raw_prefix.split("/")):
            raise ArtifactIntegrityError("Object-storage prefix contains an unsafe path component.")
        self.object_prefix = raw_prefix
        environment = os.environ.get("BANKPROPENSITY_ENV", "development").strip().lower()
        self.object_storage_required = (
            object_storage_required
            if object_storage_required is not None
            else (
                environment == "production"
                or os.environ.get("BANKPROPENSITY_REQUIRE_OBJECT_STORAGE", "0") == "1"
            )
        )
        self.object_client: Any | None = None
        if self.object_storage_required and not self.object_bucket:
            raise ArtifactIntegrityError(
                "Production requires BANKPROPENSITY_OBJECT_STORAGE_BUCKET; "
                "local container filesystems are not durable production storage."
            )
        if self.object_bucket:
            endpoint_url = os.environ.get("BANKPROPENSITY_OBJECT_STORAGE_ENDPOINT_URL") or None
            if (
                environment == "production"
                and endpoint_url
                and endpoint_url.lower().startswith("http://")
                and not any(host in endpoint_url.lower() for host in ("localhost", "127.0.0.1"))
            ):
                raise ArtifactIntegrityError(
                    "Production object-storage endpoints must use HTTPS."
                )
            try:
                import boto3
                from botocore.config import Config
            except ImportError as exc:
                raise ArtifactIntegrityError(
                    "Object storage is configured but boto3 is unavailable. "
                    "Install the production extra."
                ) from exc
            client_args: dict[str, Any] = {
                "service_name": "s3",
                "region_name": os.environ.get(
                    "BANKPROPENSITY_OBJECT_STORAGE_REGION",
                    os.environ.get("AWS_REGION", "ap-southeast-1"),
                ),
                "endpoint_url": endpoint_url,
                "config": Config(
                    connect_timeout=5,
                    read_timeout=30,
                    retries={"max_attempts": 4, "mode": "standard"},
                    signature_version="s3v4",
                ),
            }
            access_key = os.environ.get("BANKPROPENSITY_OBJECT_STORAGE_ACCESS_KEY_ID")
            secret_key = os.environ.get("BANKPROPENSITY_OBJECT_STORAGE_SECRET_ACCESS_KEY")
            session_token = os.environ.get("BANKPROPENSITY_OBJECT_STORAGE_SESSION_TOKEN")
            if bool(access_key) != bool(secret_key):
                raise ArtifactIntegrityError(
                    "Object-storage access key ID and secret must be configured together."
                )
            if access_key:
                client_args["aws_access_key_id"] = access_key
                client_args["aws_secret_access_key"] = secret_key
            if session_token:
                client_args["aws_session_token"] = session_token
            self.object_client = boto3.client(**client_args)
            self.object_sse = os.environ.get(
                "BANKPROPENSITY_OBJECT_STORAGE_SSE", "AES256"
            ).strip()
            if self.object_sse.lower() not in {"", "none", "off"} and self.object_sse not in {
                "AES256",
                "aws:kms",
            }:
                raise ArtifactIntegrityError(
                    "Object-storage SSE must be AES256, aws:kms, or none."
                )
            if self.object_sse == "aws:kms" and not os.environ.get(
                "BANKPROPENSITY_OBJECT_STORAGE_KMS_KEY_ID"
            ):
                raise ArtifactIntegrityError(
                    "BANKPROPENSITY_OBJECT_STORAGE_KMS_KEY_ID is required for aws:kms SSE."
                )
        else:
            self.object_sse = ""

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

    def _object_key(self, path: str | Path) -> str:
        """Map a trusted local cache path to an opaque key below the configured prefix."""
        if not self.object_bucket:
            raise RuntimeError("Object storage is not configured.")
        target = _assert_no_symlink_ancestors(Path(path))
        absolute = Path(os.path.abspath(target))
        try:
            relative = absolute.relative_to(self.root)
        except ValueError as exc:
            raise ArtifactIntegrityError(
                "Refusing to map a path outside the configured storage root."
            ) from exc
        if ".." in relative.parts:
            raise ArtifactIntegrityError("Refusing an object-storage path traversal.")
        _assert_not_symlink(absolute)
        key_path = relative.as_posix().lstrip("/")
        return f"{self.object_prefix}/{key_path}" if self.object_prefix else key_path

    def _s3_put(self, key: str, payload: bytes) -> None:
        if self.object_client is None:
            return
        args: dict[str, Any] = {
            "Bucket": self.object_bucket,
            "Key": key,
            "Body": payload,
            "ContentType": "application/octet-stream",
        }
        if self.object_sse == "AES256":
            args["ServerSideEncryption"] = "AES256"
        elif self.object_sse == "aws:kms":
            args["ServerSideEncryption"] = "aws:kms"
            args["SSEKMSKeyId"] = os.environ["BANKPROPENSITY_OBJECT_STORAGE_KMS_KEY_ID"]
        self.object_client.put_object(**args)

    def _upload_existing_file(self, path: str | Path) -> None:
        if self.object_client is None:
            return
        target = _assert_no_symlink_ancestors(Path(path))
        _assert_not_symlink(target)
        if not target.is_file():
            raise FileNotFoundError("Cannot upload a missing object-storage cache file.")
        self._s3_put(self._object_key(target), target.read_bytes())

    def _write_cache_bytes(self, path: Path, payload: bytes) -> None:
        """Atomically write a downloaded encrypted object into the local working cache."""
        _assert_not_symlink(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=".object-", suffix=".tmp", delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _download_object_to_path(self, key: str, path: Path) -> None:
        if self.object_client is None:
            return
        _assert_not_symlink(path)
        try:
            response = self.object_client.get_object(Bucket=self.object_bucket, Key=key)
            payload = response["Body"].read()
        except Exception as exc:
            response_data = getattr(exc, "response", {}) or {}
            error = response_data.get("Error", {}) if isinstance(response_data, dict) else {}
            metadata = (
                response_data.get("ResponseMetadata", {})
                if isinstance(response_data, dict)
                else {}
            )
            code = str(error.get("Code", ""))
            status = metadata.get("HTTPStatusCode")
            if code in {"NoSuchKey", "NotFound", "404"} or status == 404:
                raise FileNotFoundError("Stored file was not found.") from exc
            raise
        if not isinstance(payload, bytes):
            raise ArtifactIntegrityError("Object storage returned an invalid response body.")
        self._write_cache_bytes(path, payload)

    def _hydrate_directory(self, directory: str | Path) -> None:
        """Download a resource's encrypted objects into a disposable local working cache."""
        if self.object_client is None:
            return
        target = _assert_no_symlink_ancestors(Path(directory))
        key_prefix = self._object_key(target).rstrip("/") + "/"
        paginator = self.object_client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.object_bucket, Prefix=key_prefix):
            for item in page.get("Contents", []):
                key = str(item.get("Key", ""))
                if not key.startswith(key_prefix):
                    continue
                relative = key[len(key_prefix):]
                if not relative or any(part in {"", ".", ".."} for part in Path(relative).parts):
                    raise ArtifactIntegrityError(
                        "Object storage returned a key outside the expected resource path."
                    )
                local_path = target / Path(relative)
                try:
                    local_path.resolve().relative_to(target.resolve())
                except ValueError as exc:
                    raise ArtifactIntegrityError(
                        "Object-storage key resolves outside the resource cache."
                    ) from exc
                self._download_object_to_path(key, local_path)

    def _delete_remote_key(self, key: str) -> None:
        if self.object_client is not None:
            self.object_client.delete_object(Bucket=self.object_bucket, Key=key)

    def _delete_remote_prefix(self, directory: str | Path) -> None:
        if self.object_client is None:
            return
        prefix = self._object_key(directory).rstrip("/") + "/"
        paginator = self.object_client.get_paginator("list_objects_v2")
        keys: list[dict[str, str]] = []
        for page in paginator.paginate(Bucket=self.object_bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                key = str(item.get("Key", ""))
                if key.startswith(prefix):
                    keys.append({"Key": key})
                    if len(keys) == 1000:
                        response = self.object_client.delete_objects(
                            Bucket=self.object_bucket, Delete={"Objects": keys, "Quiet": True}
                        )
                        errors = response.get("Errors", [])
                        if errors:
                            raise ArtifactIntegrityError(
                                "Object storage reported one or more failed deletions; "
                                "resource cleanup must be retried."
                            )
                        keys = []
        if keys:
            response = self.object_client.delete_objects(
                Bucket=self.object_bucket, Delete={"Objects": keys, "Quiet": True}
            )
            errors = response.get("Errors", [])
            if errors:
                raise ArtifactIntegrityError(
                    "Object storage reported one or more failed deletions; "
                    "resource cleanup must be retried."
                )

    def delete_secure_file(self, path: str | Path) -> None:
        """Delete one staged secure file from remote storage and the local working cache."""
        target = Path(path)
        _assert_not_symlink(target)
        if self.object_client is not None:
            self._delete_remote_key(self._object_key(target))
        target.unlink(missing_ok=True)

    def check_object_storage(self) -> bool:
        """Probe the configured object bucket for readiness monitoring."""
        if self.object_client is None:
            return not self.object_storage_required
        self.object_client.head_bucket(Bucket=self.object_bucket)
        return True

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
            if self.object_client is not None:
                try:
                    self._s3_put(self._object_key(target), payload)
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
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
        if self.object_client is not None:
            self._download_object_to_path(self._object_key(target), target)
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
            self._delete_remote_prefix(directory)
            shutil.rmtree(directory, ignore_errors=True)
            raise

    def load_dataset(self, dataset_id: str) -> pd.DataFrame:
        directory = self.dataset_dir(dataset_id)
        self._hydrate_directory(directory)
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
        self._hydrate_directory(directory)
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
                manifest_path = directory / "manifest.json"
                self.atomic_json(manifest_path, manifest)
                self._upload_existing_file(manifest_path)
            return manifest
        except Exception:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            self._delete_remote_prefix(directory)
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
        self._upload_existing_file(manifest_path)
        verify_manifest(
            manifest_path=manifest_path,
            artifact_path=artifact_path,
            metadata_path=metadata_path,
            expected_run_id=run_id,
            expected_organization_id=organization_id,
            signing_key=self.signing_key,
        )
        self.delete_secure_file(marker_path)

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
        self._hydrate_directory(directory)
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
                    self._upload_existing_file(marker_path)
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
        self._hydrate_directory(directory)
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
        self._delete_remote_prefix(directory)
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory)

    def delete_model_files(self, run_id: str) -> None:
        _assert_not_symlink(self.models)
        directory = self.model_dir(run_id)
        self._delete_remote_prefix(directory)
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory)

    def delete_export_file(self, export_id: str, extension: str) -> None:
        _assert_not_symlink(self.exports)
        path = self.export_path(export_id, extension)
        _assert_not_symlink(path)
        if self.object_client is not None:
            self._delete_remote_key(self._object_key(path))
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
        self._hydrate_directory(self.datasets)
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
        self._hydrate_directory(self.models)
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
