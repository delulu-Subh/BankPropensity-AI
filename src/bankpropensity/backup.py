"""Encrypted PostgreSQL + artifact-volume backup and restore primitives."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_MAGIC = b"BPBACKUP1:"
_AAD = b"BankPropensity-AI production backup envelope v1"
_NONCE_BYTES = 12
_TAG_BYTES = 16
_CHUNK_BYTES = 1024 * 1024
_OMIT_NAMES = {".worker-heartbeat"}


class BackupError(RuntimeError):
    """Raised when a production backup cannot be safely created or restored."""


def derive_backup_key(secret: str) -> bytes:
    """Derive an AES-256 key from a separately managed backup secret."""
    if not isinstance(secret, str) or len(secret) < 32:
        raise BackupError(
            "BANKPROPENSITY_BACKUP_ENCRYPTION_KEY must contain at least 32 characters."
        )
    return hashlib.sha256(b"BankPropensity-AI backup key v1:" + secret.encode("utf-8")).digest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_encrypt_file(source: Path, destination: Path, key: bytes) -> None:
    nonce = os.urandom(_NONCE_BYTES)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(_AAD)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=".backup-", suffix=".tmp", delete=False
        ) as output:
            temporary = Path(output.name)
            output.write(_MAGIC)
            output.write(nonce)
            with source.open("rb") as input_file:
                while chunk := input_file.read(_CHUNK_BYTES):
                    output.write(encryptor.update(chunk))
            output.write(encryptor.finalize())
            output.write(encryptor.tag)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _atomic_decrypt_file(source: Path, destination: Path, key: bytes) -> None:
    size = source.stat().st_size
    header_size = len(_MAGIC) + _NONCE_BYTES
    if size < header_size + _TAG_BYTES + 1:
        raise BackupError("Backup envelope is truncated.")
    with source.open("rb") as input_file:
        if input_file.read(len(_MAGIC)) != _MAGIC:
            raise BackupError("File is not a BankPropensity encrypted backup.")
        nonce = input_file.read(_NONCE_BYTES)
        input_file.seek(-_TAG_BYTES, os.SEEK_END)
        tag = input_file.read(_TAG_BYTES)
        input_file.seek(header_size)
        remaining = size - header_size - _TAG_BYTES
        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        decryptor.authenticate_additional_data(_AAD)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=destination.parent, prefix=".restore-", suffix=".tmp", delete=False
            ) as output:
                temporary = Path(output.name)
                while remaining:
                    chunk = input_file.read(min(_CHUNK_BYTES, remaining))
                    if not chunk:
                        raise BackupError("Backup envelope ended before the encrypted payload.")
                    remaining -= len(chunk)
                    output.write(decryptor.update(chunk))
                output.write(decryptor.finalize())
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, destination)
            temporary = None
        except InvalidTag as exc:
            raise BackupError(
                "Backup authentication failed; the file or key is incorrect."
            ) from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def postgres_environment(dsn: str) -> tuple[dict[str, str], str]:
    """Build effective libpq settings without putting credentials in process arguments."""
    try:
        parsed = urlsplit(dsn)
        query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
        query_values: dict[str, str] = {}
        for key, value in query_pairs:
            if key in query_values:
                raise BackupError(
                    f"PostgreSQL backup DSN must not repeat the {key} parameter."
                )
            query_values[key] = value
        uri_port = parsed.port
    except BackupError:
        raise
    except ValueError as exc:
        raise BackupError("PostgreSQL backup DSN is malformed.") from exc
    if parsed.scheme.lower() not in {"postgres", "postgresql"}:
        raise BackupError("Production backup requires a PostgreSQL URI DSN.")

    # libpq applies URI query parameters after authority/path fields. Honor the
    # effective connection target so dump/restore cannot silently hit a different DB.
    host = (
        query_values["host"]
        if "host" in query_values
        else unquote(parsed.hostname or "")
    )
    port_text = (
        query_values["port"]
        if "port" in query_values
        else (str(uri_port) if uri_port else "5432")
    )
    username = (
        query_values["user"]
        if "user" in query_values
        else unquote(parsed.username or "")
    )
    database_name = (
        query_values["dbname"]
        if "dbname" in query_values
        else unquote(parsed.path.lstrip("/"))
    )
    password = (
        query_values["password"]
        if "password" in query_values
        else unquote(parsed.password or "")
    )
    hostaddr = query_values.get("hostaddr", "")

    if not host or not username or not database_name:
        raise BackupError(
            "PostgreSQL backup DSN must include an effective host, login role and database name."
        )
    try:
        port = int(port_text)
    except (TypeError, ValueError) as exc:
        raise BackupError("PostgreSQL backup DSN port must be an integer.") from exc
    if not 1 <= port <= 65535:
        raise BackupError("PostgreSQL backup DSN port must be between 1 and 65535.")
    if "hostaddr" in query_values and not hostaddr:
        raise BackupError("PostgreSQL backup DSN hostaddr must not be empty.")

    if query_values.get("sslmode", "").lower() != "verify-full":
        raise BackupError("Production backups require PostgreSQL sslmode=verify-full.")
    ca_file = query_values.get("sslrootcert") or os.environ.get(
        "BANKPROPENSITY_POSTGRES_CA_FILE", ""
    )
    ca_path = Path(ca_file).expanduser()
    if not ca_file or not ca_path.is_file() or not os.access(ca_path, os.R_OK):
        raise BackupError("Production backups require a readable PostgreSQL trusted CA file.")

    env = os.environ.copy()
    for credentialed_value in (
        "BANKPROPENSITY_ADMIN_DATABASE_URL",
        "BANKPROPENSITY_DATABASE_URL",
        "BANKPROPENSITY_WORKER_DATABASE_URL",
        "BANKPROPENSITY_BACKUP_ENCRYPTION_KEY",
        "BANKPROPENSITY_SECRET_KEY",
        "BANKPROPENSITY_ARTIFACT_SIGNING_KEY",
        "BANKPROPENSITY_STORAGE_ENCRYPTION_KEY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
    ):
        env.pop(credentialed_value, None)
    env["PGHOST"] = host
    env["PGPORT"] = str(port)
    env["PGUSER"] = username
    env["PGDATABASE"] = database_name
    env["PGSSLMODE"] = "verify-full"
    env["PGSSLROOTCERT"] = str(ca_path.resolve())
    env["PGCONNECT_TIMEOUT"] = "10"
    if hostaddr:
        env["PGHOSTADDR"] = hostaddr
    if password:
        env["PGPASSWORD"] = password
    if "sslcert" in query_values:
        env["PGSSLCERT"] = query_values["sslcert"]
    if "sslkey" in query_values:
        env["PGSSLKEY"] = query_values["sslkey"]
    return env, database_name



def _postgres_tool_detail(result: subprocess.CompletedProcess[str]) -> str:
    """Return a bounded client diagnostic without echoing connection secrets."""
    raw = (result.stderr or result.stdout or "").strip()
    if not raw:
        return ""
    lines = raw.splitlines()[-8:]
    safe_lines: list[str] = []
    for line in lines:
        lowered = line.lower()
        if any(secret_marker in lowered for secret_marker in ("password=", "sslkey=", "passfile=")):
            continue
        safe_lines.append(line[:400])
    detail = " | ".join(safe_lines)
    return detail[:1200]


def _run_pg_dump(dsn: str, output: Path) -> str:
    binary = shutil.which("pg_dump")
    if not binary:
        raise BackupError("pg_dump is required; install the PostgreSQL client tools.")
    env, database_name = postgres_environment(dsn)
    command = [
        binary,
        "--format=custom",
        "--no-password",
        "--file",
        str(output),
        "--host",
        env["PGHOST"],
        "--port",
        env["PGPORT"],
        "--username",
        env["PGUSER"],
        "--dbname",
        database_name,
    ]
    result = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = _postgres_tool_detail(result)
        suffix = f" Client diagnostic: {detail}" if detail else ""
        raise BackupError(
            "pg_dump failed. Review PostgreSQL connectivity and backup-role privileges."
            + suffix
        )
    return database_name


def _run_pg_restore(dsn: str, dump_path: Path, confirmed_database: str) -> None:
    binary = shutil.which("pg_restore")
    if not binary:
        raise BackupError("pg_restore is required; install the PostgreSQL client tools.")
    env, database_name = postgres_environment(dsn)
    if database_name != confirmed_database:
        raise BackupError("The confirmation database name does not match the restore DSN.")
    command = [
        binary,
        "--clean",
        "--if-exists",
        "--single-transaction",
        "--exit-on-error",
        "--no-password",
        "--host",
        env["PGHOST"],
        "--port",
        env["PGPORT"],
        "--username",
        env["PGUSER"],
        "--dbname",
        database_name,
        str(dump_path),
    ]
    result = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = _postgres_tool_detail(result)
        suffix = f" Client diagnostic: {detail}" if detail else ""
        raise BackupError(
            "pg_restore failed and the database transaction was rolled back. "
            "Review extension availability and restore-role privileges."
            + suffix
        )


def _archive_instance(instance: Path, destination: Path) -> int:
    candidate = instance.expanduser()
    if candidate.is_symlink():
        raise BackupError("The configured artifact instance cannot be a symlink.")
    root = candidate.resolve()
    if not root.is_dir() or root.is_symlink():
        raise BackupError("The configured artifact instance must be an existing regular directory.")
    count = 0
    with tarfile.open(destination, mode="w:gz") as archive:
        archive.add(root, arcname="instance", recursive=False)
        for candidate in sorted(root.rglob("*")):
            if candidate.is_symlink():
                raise BackupError("Artifact storage contains a symlink; refusing an unsafe backup.")
            if candidate.name in _OMIT_NAMES or candidate.name.endswith(".tmp"):
                continue
            relative = PurePosixPath("instance") / PurePosixPath(
                candidate.relative_to(root).as_posix()
            )
            if candidate.is_dir():
                archive.add(candidate, arcname=str(relative), recursive=False)
            elif candidate.is_file():
                archive.add(candidate, arcname=str(relative), recursive=False)
                count += 1
            else:
                raise BackupError("Artifact storage contains an unsupported filesystem object.")
    return count


def _parse_s3_object_uri(uri: str) -> tuple[str, str]:
    """Parse one exact S3 object URI without accepting path traversal or query data."""
    parsed = urlsplit(uri)
    key = parsed.path.lstrip("/")
    key_parts = PurePosixPath(key).parts
    if (
        parsed.scheme.lower() != "s3"
        or not parsed.netloc
        or not key
        or parsed.query
        or parsed.fragment
        or "\\" in key
        or "\x00" in key
        or any(part in {"", ".", ".."} for part in key_parts)
    ):
        raise BackupError("S3 backup destination must be a safe s3://bucket/object URI.")
    return parsed.netloc, key


def _s3_client():
    """Create an S3 client using the normal AWS credential chain (OIDC or IAM keys)."""
    try:
        import boto3
    except ImportError as exc:
        raise BackupError("S3 backup operations require the production boto3 dependency.") from exc
    region = (
        os.environ.get("BANKPROPENSITY_BACKUP_S3_REGION", "").strip()
        or os.environ.get("AWS_REGION", "").strip()
        or os.environ.get("BANKPROPENSITY_S3_REGION", "").strip()
        or None
    )
    try:
        return boto3.client("s3", region_name=region, verify=True)
    except Exception as exc:
        raise BackupError("Could not initialize the S3 backup client.") from exc


def _backup_s3_encryption_args() -> dict[str, str]:
    """Use SSE-KMS for backup objects, with the artifact key as a documented fallback."""
    args = {"ServerSideEncryption": "aws:kms"}
    key_id = (
        os.environ.get("BANKPROPENSITY_BACKUP_S3_KMS_KEY_ID", "").strip()
        or os.environ.get("BANKPROPENSITY_S3_KMS_KEY_ID", "").strip()
    )
    if key_id:
        args["SSEKMSKeyId"] = key_id
    return args


def upload_encrypted_backup_to_s3(
    backup_file: Path,
    destination_uri: str,
    *,
    client: Any | None = None,
) -> str:
    """Upload one encrypted backup using boto3 and the configured KMS key."""
    bucket, key = _parse_s3_object_uri(destination_uri)
    s3 = client if client is not None else _s3_client()
    try:
        s3.upload_file(
            str(backup_file),
            bucket,
            key,
            ExtraArgs=_backup_s3_encryption_args(),
        )
    except Exception as exc:
        raise BackupError("Encrypted backup creation succeeded, but S3 upload failed.") from exc
    return f"s3://{bucket}/{key}"


def _prepare_private_download_parent(parent: Path) -> Path:
    """Create a private download directory after rejecting traversal and symlink ancestors."""
    expanded = Path(parent).expanduser()
    if ".." in expanded.parts:
        raise BackupError("S3 backup download path cannot contain parent traversal.")
    absolute = Path(os.path.abspath(expanded))
    current = Path(absolute.anchor)
    for component in absolute.parts[1:]:
        current = current / component
        if current.is_symlink():
            raise BackupError("S3 backup download path cannot traverse a symlink.")
    absolute.mkdir(mode=0o700, parents=True, exist_ok=True)
    if absolute.is_symlink() or not absolute.is_dir():
        raise BackupError("S3 backup download directory must be a regular directory.")
    return absolute


def download_encrypted_backup_from_s3(
    source_uri: str,
    destination: Path,
    *,
    client: Any | None = None,
) -> Path:
    """Download one encrypted backup atomically into a private local file."""
    bucket, key = _parse_s3_object_uri(source_uri)
    target = Path(destination).expanduser()
    if ".." in target.parts:
        raise BackupError("S3 backup download target cannot contain parent traversal.")
    if target.exists() or target.is_symlink():
        raise BackupError("S3 backup download target must not already exist.")
    private_parent = _prepare_private_download_parent(target.parent)
    target = private_parent / target.name
    s3 = client if client is not None else _s3_client()
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=".backup-download-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
        s3.download_file(bucket, key, str(temporary))
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
        temporary = None
        return target
    except Exception as exc:
        raise BackupError("Could not download the encrypted backup from S3.") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def create_encrypted_backup(
    *,
    dsn: str,
    instance: Path,
    output_dir: Path,
    encryption_secret: str,
    upload_uri: str | None = None,
) -> Path:
    """Create an encrypted, checksummed archive; optionally upload it to an S3 bucket."""
    key = derive_backup_key(encryption_secret)
    root = instance.expanduser()
    if root.is_symlink() or not root.is_dir():
        raise BackupError(
            "The configured artifact instance must be an existing regular directory."
        )
    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_id = uuid.uuid4().hex
    filename = f"bankpropensity-{timestamp}-{backup_id[:8]}.bpbackup"
    destination = output_dir / filename

    with tempfile.TemporaryDirectory(prefix="bankpropensity-backup-") as temp:
        workspace = Path(temp)
        dump_path = workspace / "database.dump"
        artifacts_path = workspace / "artifacts.tar.gz"
        manifest_path = workspace / "manifest.json"
        archive_path = workspace / "backup.tar"

        database_name = _run_pg_dump(dsn, dump_path)
        file_count = _archive_instance(root, artifacts_path)
        manifest = {
            "format_version": 1,
            "backup_id": backup_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "database_name": database_name,
            "instance_file_count": file_count,
            "database_dump_sha256": _sha256_file(dump_path),
            "artifacts_sha256": _sha256_file(artifacts_path),
        }
        manifest_path.write_text(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")), encoding="utf-8"
        )
        with tarfile.open(archive_path, mode="w") as archive:
            archive.add(manifest_path, arcname="manifest.json")
            archive.add(dump_path, arcname="database.dump")
            archive.add(artifacts_path, arcname="artifacts.tar.gz")
        _atomic_encrypt_file(archive_path, destination, key)

    if upload_uri:
        upload_encrypted_backup_to_s3(destination, f"{upload_uri.rstrip('/')}/{filename}")
    return destination


def _safe_member_path(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or "\\" in name
        or ":" in name
        or "\x00" in name
        or not path.parts
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise BackupError("Backup archive contains an unsafe path.")
    return path


def _copy_tar_member(archive: tarfile.TarFile, member: tarfile.TarInfo, destination: Path) -> None:
    path = _safe_member_path(member.name)
    if member.issym() or member.islnk() or not (member.isdir() or member.isfile()):
        raise BackupError("Backup archive contains a link or unsupported filesystem object.")
    target = destination.joinpath(*path.parts)
    if member.isdir():
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        return
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    source = archive.extractfile(member)
    if source is None:
        raise BackupError("Backup archive contains an unreadable file.")
    with source, target.open("xb") as output:
        shutil.copyfileobj(source, output, length=_CHUNK_BYTES)
    target.chmod(0o600)


def _extract_artifacts(archive_path: Path, destination: Path) -> None:
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    seen: set[str] = set()
    try:
        with tarfile.open(archive_path, mode="r:gz") as archive:
            for member in archive.getmembers():
                member_path = _safe_member_path(member.name)
                if member_path.parts[0] != "instance":
                    raise BackupError(
                        "Artifact archive contains a path outside the instance directory."
                    )
                if member.name in seen:
                    raise BackupError("Backup archive contains duplicate filesystem paths.")
                seen.add(member.name)
                _copy_tar_member(archive, member, destination)
    except (tarfile.TarError, OSError) as exc:
        if isinstance(exc, BackupError):
            raise
        raise BackupError("Artifact archive is corrupt or could not be extracted.") from exc
    instance = destination / "instance"
    if not instance.is_dir():
        raise BackupError("Backup archive does not contain an instance artifact directory.")



def _apply_runtime_ownership(root: Path, runtime_uid: int | None, runtime_gid: int | None) -> None:
    """Give the restored private tree to the non-root application process."""
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise BackupError("Restored artifact root must be a regular directory.")
    if os.name != "posix" or not hasattr(os, "chown"):
        raise BackupError(
            "Restore ownership requires a POSIX host. Run restore from Linux or the "
            "application container with the intended runtime UID/GID."
        )
    uid = os.getuid() if runtime_uid is None else runtime_uid
    gid = os.getgid() if runtime_gid is None else runtime_gid
    if (
        isinstance(uid, bool)
        or not isinstance(uid, int)
        or uid < 0
        or isinstance(gid, bool)
        or not isinstance(gid, int)
        or gid < 0
    ):
        raise BackupError("Runtime artifact UID and GID must be non-negative integers.")

    paths = [root]
    for parent, directories, files in os.walk(root, topdown=True, followlinks=False):
        for name in directories:
            candidate = Path(parent) / name
            if candidate.is_symlink() or not candidate.is_dir():
                raise BackupError("Restored artifacts contain a symlink or unsupported object.")
            paths.append(candidate)
        for name in files:
            candidate = Path(parent) / name
            if candidate.is_symlink() or not candidate.is_file():
                raise BackupError("Restored artifacts contain a symlink or unsupported object.")
            paths.append(candidate)

    try:
        for path in paths:
            os.chown(path, uid, gid, follow_symlinks=False)
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
    except OSError as exc:
        raise BackupError(
            "Could not assign restored artifacts to runtime UID "
            f"{uid} and GID {gid}. Run the restore with sufficient ownership privileges "
            "or specify the exact application container UID/GID."
        ) from exc


def _validate_restore_target(target_instance: Path) -> Path:
    """Validate a new restore path without creating or following parent symlinks."""
    target = target_instance.expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise BackupError("Restore target instance path must not already exist.")

    current = Path(target.anchor)
    for part in target.parts[1:-1]:
        current = current / part
        try:
            current.lstat()
        except FileNotFoundError:
            continue
        if current.is_symlink():
            raise BackupError("Restore target path cannot contain symlinked parent directories.")
        if not current.is_dir():
            raise BackupError("Restore target parent components must be directories.")
    return target


def _restore_artifacts_and_database(
    *,
    source_instance: Path,
    target_instance: Path,
    restore_database: Callable[[], None],
    runtime_uid: int | None = None,
    runtime_gid: int | None = None,
) -> None:
    """Stage artifacts beside the target and publish only after the DB commits."""
    target = _validate_restore_target(target_instance)
    # Validate again immediately before directory creation. The restore parent must
    # be operator-controlled; this second check also catches a symlink introduced
    # during archive verification.
    target = _validate_restore_target(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target = _validate_restore_target(target)

    staging = Path(
        tempfile.mkdtemp(prefix=f".{target.name}.restore-", dir=target.parent)
    )
    staging.rmdir()
    database_restored = False
    try:
        # A unique sibling makes cross-filesystem rename impossible and prevents a
        # destination race from overwriting or deleting an operator-owned directory.
        shutil.copytree(source_instance, staging)
        _apply_runtime_ownership(staging, runtime_uid, runtime_gid)
        restore_database()
        database_restored = True
        try:
            os.replace(staging, target)
        except OSError as exc:
            raise BackupError(
                "PostgreSQL restore committed, but artifact publication failed. "
                f"Artifacts were retained at {staging}; move them to {target} after review."
            ) from exc
    except Exception:
        if not database_restored:
            shutil.rmtree(staging, ignore_errors=True)
        raise

def restore_encrypted_backup(
    *,
    backup_file: Path,
    dsn: str,
    target_instance: Path,
    confirmed_database: str,
    encryption_secret: str,
    runtime_uid: int | None = None,
    runtime_gid: int | None = None,
) -> dict[str, Any]:
    """Verify/decrypt a backup and restore into a new instance directory and named DB."""
    key = derive_backup_key(encryption_secret)
    target = _validate_restore_target(target_instance)
    if not confirmed_database:
        raise BackupError("Pass the exact target database name to confirm the destructive restore.")
    _env, target_database = postgres_environment(dsn)
    if target_database != confirmed_database:
        raise BackupError("The confirmation database name does not match the restore DSN.")

    with tempfile.TemporaryDirectory(prefix="bankpropensity-restore-") as temp:
        workspace = Path(temp)
        archive_path = workspace / "backup.tar"
        _atomic_decrypt_file(backup_file.expanduser().resolve(), archive_path, key)
        with tarfile.open(archive_path, mode="r") as archive:
            expected = {"manifest.json", "database.dump", "artifacts.tar.gz"}
            members = archive.getmembers()
            if {member.name for member in members} != expected or len(members) != 3:
                raise BackupError("Backup container contents do not match the supported format.")
            if any(not member.isfile() for member in members):
                raise BackupError("Backup container contains a non-regular file.")
            extracted: dict[str, Path] = {}
            for member in members:
                path = workspace / member.name
                source = archive.extractfile(member)
                if source is None:
                    raise BackupError("Backup container contains an unreadable entry.")
                with source, path.open("xb") as output:
                    shutil.copyfileobj(source, output, length=_CHUNK_BYTES)
                extracted[member.name] = path

        try:
            manifest = json.loads(extracted["manifest.json"].read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BackupError("Backup manifest is corrupt.") from exc
        if manifest.get("format_version") != 1 or manifest.get("database_name") != target_database:
            raise BackupError("Backup format or database name does not match the restore target.")
        if _sha256_file(extracted["database.dump"]) != manifest.get("database_dump_sha256"):
            raise BackupError("PostgreSQL dump checksum mismatch.")
        if _sha256_file(extracted["artifacts.tar.gz"]) != manifest.get("artifacts_sha256"):
            raise BackupError("Artifact archive checksum mismatch.")

        staging = workspace / "extracted"
        _extract_artifacts(extracted["artifacts.tar.gz"], staging)
        # Do not create target parents here: parent validation and directory creation
        # are centralized in _restore_artifacts_and_database.
        _restore_artifacts_and_database(
            source_instance=staging / "instance",
            target_instance=target,
            runtime_uid=runtime_uid,
            runtime_gid=runtime_gid,
            restore_database=lambda: _run_pg_restore(
                dsn, extracted["database.dump"], confirmed_database
            ),
        )
    return manifest
