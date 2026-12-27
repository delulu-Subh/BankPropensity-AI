"""Signed, versioned model-artifact manifests with integrity verification.

Trust boundary note:
    HMAC-SHA256 verification protects against accidental corruption and offline
    tampering of model files when the signing key is isolated from storage.
    It does NOT protect against an attacker who compromises the signing key or
    the runtime process itself. Never accept uploaded files as model artifacts.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MANIFEST_VERSION = 1
SIGNATURE_ALGORITHM = "HMAC-SHA256"
HASH_CHUNK_BYTES = 1024 * 1024


class ArtifactIntegrityError(RuntimeError):
    """Raised when a model artifact or its signed manifest fails verification."""


def is_placeholder_secret(value: str | None) -> bool:
    """Return True for obvious sample values that must never be used as secrets."""
    if not isinstance(value, str) or not value.strip():
        return True
    normalized = value.strip().lower().replace("_", "-")
    return normalized.startswith((
        "replace-with-",
        "change-me",
        "changeme",
        "your-secret",
        "your-key",
        "<your-",
        "<replace-",
    ))


def sha256_file(path: Path) -> tuple[str, int]:
    """Stream-hash a file without loading it completely into memory."""
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK_BYTES):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize a dict deterministically for HMAC signing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )


def sign_payload(payload: dict[str, Any], signing_key: str) -> str:
    if not signing_key or len(signing_key) < 32:
        raise ArtifactIntegrityError(
            "Artifact signing key must be configured with at least 32 characters."
        )
    return hmac.new(
        signing_key.encode("utf-8"),
        canonical_json_bytes(payload),
        hashlib.sha256,
    ).hexdigest()


def resolve_signing_key(
    configured_key: str | None,
    *,
    environment: str,
    key_path: Path | None = None,
) -> str:
    """Resolve the artifact HMAC key.

    Production requires an externally managed secret. Local development stores one
    stable key in the instance directory so the web process, worker process, and
    subsequent restarts all use the same signing key.
    """
    key = configured_key or os.environ.get("BANKPROPENSITY_ARTIFACT_SIGNING_KEY")
    if key:
        if is_placeholder_secret(key):
            raise ArtifactIntegrityError(
                "BANKPROPENSITY_ARTIFACT_SIGNING_KEY contains a sample placeholder; "
                "configure a unique secret."
            )
        if len(key) < 32:
            raise ArtifactIntegrityError(
                "BANKPROPENSITY_ARTIFACT_SIGNING_KEY must be at least 32 characters."
            )
        return key
    if environment == "production":
        raise ArtifactIntegrityError(
            "Production requires BANKPROPENSITY_ARTIFACT_SIGNING_KEY with at least 32 characters."
        )
    if key_path is None:
        raise ArtifactIntegrityError(
            "Local development requires a stable key path or an explicit signing key."
        )

    key_path = Path(key_path).expanduser()
    key_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if key_path.is_symlink():
        raise ArtifactIntegrityError("Refusing to use a symlink as the local artifact signing key.")

    # O_EXCL prevents two first-starting processes from replacing one another's key.
    # A competing process may briefly see the file before the first writer finishes;
    # retry that narrow window, but fail closed if the file remains invalid.
    for attempt in range(50):
        if key_path.exists():
            if key_path.is_symlink() or not key_path.is_file():
                raise ArtifactIntegrityError("Local artifact signing key must be a regular file.")
            try:
                stored = key_path.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise ArtifactIntegrityError("Could not read local artifact signing key.") from exc
            if len(stored) >= 32:
                return stored
            if attempt < 49:
                time.sleep(0.02)
                continue
            raise ArtifactIntegrityError("Local artifact signing key file is empty or invalid.")

        generated = secrets.token_urlsafe(48)
        try:
            descriptor = os.open(
                key_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            continue
        except OSError as exc:
            raise ArtifactIntegrityError("Could not create local artifact signing key.") from exc
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(generated + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            try:
                key_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise ArtifactIntegrityError("Could not persist local artifact signing key.") from exc
        return generated

    raise ArtifactIntegrityError("Could not safely initialize local artifact signing key.")


def build_manifest(
    *,
    run_id: str,
    organization_id: str,
    artifact_path: Path,
    metadata_path: Path,
    signing_key: str,
    artifact_format: str = "joblib",
) -> dict[str, Any]:
    """Build and HMAC-sign a versioned manifest for a persisted model artifact."""
    import numpy
    import sklearn

    artifact_hash, artifact_size = sha256_file(artifact_path)
    metadata_hash, _ = sha256_file(metadata_path)
    body: dict[str, Any] = {
        "manifest_version": MANIFEST_VERSION,
        "run_id": run_id,
        "organization_id": organization_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "format": artifact_format,
        "filename": artifact_path.name,
        "sha256": artifact_hash,
        "size_bytes": artifact_size,
        "metadata_sha256": metadata_hash,
        "sklearn_version": sklearn.__version__,
        "numpy_version": numpy.__version__,
        "signature_alg": SIGNATURE_ALGORITHM,
    }
    signature = sign_payload(body, signing_key)
    return {**body, "signature": signature}


def verify_manifest(
    *,
    manifest_path: Path,
    artifact_path: Path,
    metadata_path: Path,
    expected_run_id: str,
    expected_organization_id: str,
    signing_key: str,
) -> dict[str, Any]:
    """Verify manifest signature, ownership bindings, metadata hash, and artifact hash."""
    if not signing_key or len(signing_key) < 32:
        raise ArtifactIntegrityError("Artifact signing key is missing or too short.")
    for target, label in (
        (manifest_path, "manifest"),
        (artifact_path, "artifact"),
        (metadata_path, "metadata"),
    ):
        if target.is_symlink():
            raise ArtifactIntegrityError(f"Refusing to read symlinked model {label}.")
        if not target.is_file():
            raise ArtifactIntegrityError(f"Model {label} file is missing.")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ArtifactIntegrityError("Model manifest is unreadable or invalid JSON.") from exc

    if not isinstance(manifest, dict):
        raise ArtifactIntegrityError("Model manifest must be a JSON object.")
    if manifest.get("manifest_version") != MANIFEST_VERSION:
        raise ArtifactIntegrityError("Unsupported model manifest version.")
    if manifest.get("signature_alg") != SIGNATURE_ALGORITHM:
        raise ArtifactIntegrityError("Unsupported manifest signature algorithm.")

    supplied_signature = manifest.get("signature")
    if not isinstance(supplied_signature, str) or len(supplied_signature) != 64:
        raise ArtifactIntegrityError("Model manifest signature is missing or malformed.")

    body = {key: value for key, value in manifest.items() if key != "signature"}
    expected_signature = sign_payload(body, signing_key)
    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise ArtifactIntegrityError("Model manifest HMAC signature verification failed.")

    if manifest.get("run_id") != expected_run_id:
        raise ArtifactIntegrityError("Model manifest run_id mismatch.")
    if manifest.get("organization_id") != expected_organization_id:
        raise ArtifactIntegrityError("Model manifest organization_id mismatch.")
    if manifest.get("filename") != artifact_path.name:
        raise ArtifactIntegrityError("Model manifest filename mismatch.")

    actual_hash, actual_size = sha256_file(artifact_path)
    if actual_size != manifest.get("size_bytes"):
        raise ArtifactIntegrityError("Model artifact size does not match signed manifest.")
    if not hmac.compare_digest(actual_hash, str(manifest.get("sha256", ""))):
        raise ArtifactIntegrityError("Model artifact SHA-256 does not match signed manifest.")

    actual_metadata_hash, _ = sha256_file(metadata_path)
    if not hmac.compare_digest(actual_metadata_hash, str(manifest.get("metadata_sha256", ""))):
        raise ArtifactIntegrityError("Model metadata SHA-256 does not match signed manifest.")

    return manifest
