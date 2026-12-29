"""Tests for encrypted backup envelopes and restore archive safety."""

from __future__ import annotations

# isort: skip_file
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from bankpropensity.backup import (
    BackupError,
    _atomic_decrypt_file,
    _atomic_encrypt_file,
    _run_pg_dump,
    _run_pg_restore,
    _extract_artifacts,
    _safe_member_path,
    derive_backup_key,
    postgres_environment,
)


SECRET = "backup-recovery-test-key-with-at-least-32-characters"


def test_backup_envelope_round_trip_and_tamper_detection(tmp_path):
    source = tmp_path / "source.tar"
    source.write_bytes(b"database-and-artifacts" * 1000)
    encrypted = tmp_path / "backup.bpbackup"
    restored = tmp_path / "restored.tar"
    key = derive_backup_key(SECRET)

    _atomic_encrypt_file(source, encrypted, key)
    _atomic_decrypt_file(encrypted, restored, key)
    assert restored.read_bytes() == source.read_bytes()

    payload = bytearray(encrypted.read_bytes())
    payload[len(payload) // 2] ^= 0x01
    encrypted.write_bytes(payload)
    tampered_output = tmp_path / "tampered.tar"
    with pytest.raises(BackupError, match="authentication failed"):
        _atomic_decrypt_file(encrypted, tampered_output, key)
    assert not tampered_output.exists()


def test_backup_key_rejects_short_secrets():
    with pytest.raises(BackupError, match="at least 32 characters"):
        derive_backup_key("too-short")


def test_postgres_backup_dsn_requires_verify_full_and_readable_ca(tmp_path, monkeypatch):
    ca = tmp_path / "ca.crt"
    ca.write_text("synthetic CA for parsing test", encoding="ascii")
    monkeypatch.delenv("BANKPROPENSITY_POSTGRES_CA_FILE", raising=False)
    monkeypatch.setenv(
        "BANKPROPENSITY_ADMIN_DATABASE_URL",
        "postgresql://backup_admin:environment-secret@db.example.test/bankpropensity",
    )
    monkeypatch.setenv(
        "BANKPROPENSITY_BACKUP_ENCRYPTION_KEY",
        "not-needed-by-pg-dump-or-pg-restore-secret",
    )
    monkeypatch.setenv(
        "BANKPROPENSITY_SECRET_KEY",
        "not-needed-by-pg-dump-or-pg-restore-session-secret",
    )
    dsn = (
        "postgresql://backup%5Fadmin:p%40ss%3Aword@db.example.test:5433/bankpropensity"
        f"?sslmode=verify-full&sslrootcert={ca}"
    )
    environment, database = postgres_environment(dsn)
    assert database == "bankpropensity"
    assert environment["PGUSER"] == "backup_admin"
    assert environment["PGPASSWORD"] == "p@ss:word"
    assert "BANKPROPENSITY_ADMIN_DATABASE_URL" not in environment
    assert "BANKPROPENSITY_BACKUP_ENCRYPTION_KEY" not in environment
    assert "BANKPROPENSITY_SECRET_KEY" not in environment
    assert environment["PGHOST"] == "db.example.test"
    assert environment["PGPORT"] == "5433"
    assert environment["PGSSLMODE"] == "verify-full"
    assert environment["PGSSLROOTCERT"] == str(ca.resolve())


def test_postgres_backup_dsn_rejects_non_verifying_tls(tmp_path):
    ca = tmp_path / "ca.crt"
    ca.write_text("synthetic CA", encoding="ascii")
    dsn = (
        "postgresql://backup_admin@db.example.test/bankpropensity"
        f"?sslmode=require&sslrootcert={ca}"
    )
    with pytest.raises(BackupError, match="verify-full"):
        postgres_environment(dsn)


def test_restore_member_path_rejects_parent_traversal_and_absolute_paths():
    with pytest.raises(BackupError, match="unsafe path"):
        _safe_member_path("../outside.txt")
    with pytest.raises(BackupError, match="unsafe path"):
        _safe_member_path("/etc/passwd")


def test_artifact_restore_rejects_symlink_members(tmp_path):
    archive_path = tmp_path / "unsafe.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        link = tarfile.TarInfo("instance/escape")
        link.type = tarfile.SYMTYPE
        link.linkname = "../../etc/passwd"
        archive.addfile(link)

    with pytest.raises(BackupError, match="link or unsupported"):
        _extract_artifacts(archive_path, tmp_path / "restore")

@pytest.mark.parametrize(
    "archive_name",
    [
        r"instance\\..\\outside.txt",
        "C:/Windows/System32/config",
        r"\\\\server\\share\\outside.txt",
    ],
)
def test_restore_member_path_rejects_windows_traversal_and_drive_paths(archive_name):
    with pytest.raises(BackupError, match="unsafe path"):
        _safe_member_path(archive_name)



def test_archive_root_must_exist_and_cannot_be_symlinked(tmp_path):
    from bankpropensity.backup import _archive_instance

    missing = tmp_path / "missing-instance"
    with pytest.raises(BackupError, match="existing regular directory"):
        _archive_instance(missing, tmp_path / "archive.tar.gz")

    real = tmp_path / "real-instance"
    real.mkdir()
    link = tmp_path / "instance-link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(BackupError, match="cannot be a symlink"):
        _archive_instance(link, tmp_path / "linked.tar.gz")


def test_restore_preserves_preexisting_target_and_does_not_restore_database(tmp_path):
    from bankpropensity import backup as backup_module

    target = tmp_path / "restore-target"
    target.mkdir()
    marker = target / "operator-owned.txt"
    marker.write_text("must survive", encoding="utf-8")
    database_restore_called = False

    def restore_database():
        nonlocal database_restore_called
        database_restore_called = True

    with pytest.raises(BackupError, match="must not already exist"):
        backup_module._restore_artifacts_and_database(
            source_instance=tmp_path / "source",
            target_instance=target,
            restore_database=restore_database,
        )

    assert not database_restore_called
    assert marker.read_text(encoding="utf-8") == "must survive"


def test_restore_removes_staged_artifacts_when_database_restore_fails(tmp_path):
    from bankpropensity import backup as backup_module

    source = tmp_path / "source-instance"
    source.mkdir()
    (source / "dataset.dat").write_bytes(b"test")
    target = tmp_path / "restore-target"

    def fail_database_restore():
        raise RuntimeError("database restore failed")

    with pytest.raises(RuntimeError, match="database restore failed"):
        backup_module._restore_artifacts_and_database(
            source_instance=source,
            target_instance=target,
            restore_database=fail_database_restore,
        )

    assert not target.exists()
    assert not list(tmp_path.glob(".restore-target.restore-*"))


def test_restore_retains_staged_artifacts_if_atomic_publish_fails_after_db_commit(
    tmp_path, monkeypatch
):
    from bankpropensity import backup as backup_module

    source = tmp_path / "source-instance"
    source.mkdir()
    (source / "dataset.dat").write_bytes(b"recoverable")
    target = tmp_path / "restore-target"
    database_restored = False

    def restore_database():
        nonlocal database_restored
        database_restored = True

    def fail_replace(_source, _target):
        raise PermissionError("simulated publication failure")

    monkeypatch.setattr(backup_module.os, "replace", fail_replace)
    with pytest.raises(BackupError, match="PostgreSQL restore committed"):
        backup_module._restore_artifacts_and_database(
            source_instance=source,
            target_instance=target,
            restore_database=restore_database,
        )

    staged = list(tmp_path.glob(".restore-target.restore-*"))
    assert database_restored
    assert not target.exists()
    assert len(staged) == 1
    assert (staged[0] / "dataset.dat").read_bytes() == b"recoverable"



def test_pg_dump_preserves_object_owners_and_acl_metadata(tmp_path, monkeypatch):
    from bankpropensity import backup as backup_module

    ca = tmp_path / "ca.crt"
    ca.write_text("synthetic CA", encoding="ascii")
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["environment"] = kwargs["env"]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(backup_module.shutil, "which", lambda _name: "/usr/bin/pg_dump")
    monkeypatch.setattr(backup_module.subprocess, "run", fake_run)
    dsn = (
        "postgresql://backup_admin:password@db.example.test/bankpropensity"
        f"?sslmode=verify-full&sslrootcert={ca}"
    )

    database = _run_pg_dump(dsn, tmp_path / "database.dump")

    assert database == "bankpropensity"
    assert "--no-owner" not in captured["command"]
    assert "--no-acl" not in captured["command"]
    assert captured["environment"]["PGSSLMODE"] == "verify-full"


def test_pg_restore_preserves_object_owners_and_acl_metadata(tmp_path, monkeypatch):
    from bankpropensity import backup as backup_module

    ca = tmp_path / "ca.crt"
    ca.write_text("synthetic CA", encoding="ascii")
    dump = tmp_path / "database.dump"
    dump.write_bytes(b"test database dump")
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["environment"] = kwargs["env"]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(backup_module.shutil, "which", lambda _name: "/usr/bin/pg_restore")
    monkeypatch.setattr(backup_module.subprocess, "run", fake_run)
    dsn = (
        "postgresql://restore_admin:password@db.example.test/bankpropensity"
        f"?sslmode=verify-full&sslrootcert={ca}"
    )

    _run_pg_restore(dsn, dump, "bankpropensity")

    assert "--no-owner" not in captured["command"]
    assert "--no-acl" not in captured["command"]
    assert "--single-transaction" in captured["command"]
    assert captured["environment"]["PGSSLMODE"] == "verify-full"


def test_restore_rejects_symlinked_parent_without_creating_directories_through_it(
    tmp_path, monkeypatch
):
    import hashlib
    import json
    import shutil

    from bankpropensity import backup as backup_module

    ca = tmp_path / "ca.crt"
    ca.write_text("synthetic CA", encoding="ascii")
    dsn = (
        "postgresql://restore_admin:password@db.example.test/bankpropensity"
        f"?sslmode=verify-full&sslrootcert={ca}"
    )

    # Build a valid outer backup container. Decryption is stubbed because this test
    # specifically exercises filesystem target validation before restore publication.
    dump = tmp_path / "database.dump"
    dump.write_bytes(b"synthetic database dump")
    artifacts = tmp_path / "artifacts.tar.gz"
    with tarfile.open(artifacts, "w:gz") as archive:
        directory = tarfile.TarInfo("instance")
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        payload = tarfile.TarInfo("instance/model.bin")
        payload.size = len(b"model")
        import io
        archive.addfile(payload, io.BytesIO(b"model"))

    manifest = {
        "format_version": 1,
        "backup_id": "test-backup",
        "database_name": "bankpropensity",
        "instance_file_count": 1,
        "database_dump_sha256": hashlib.sha256(dump.read_bytes()).hexdigest(),
        "artifacts_sha256": hashlib.sha256(artifacts.read_bytes()).hexdigest(),
    }
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
    container = tmp_path / "backup.tar"
    with tarfile.open(container, "w") as archive:
        archive.add(manifest_file, arcname="manifest.json")
        archive.add(dump, arcname="database.dump")
        archive.add(artifacts, arcname="artifacts.tar.gz")

    monkeypatch.setattr(
        backup_module,
        "_atomic_decrypt_file",
        lambda source, destination, _key: shutil.copyfile(source, destination),
    )
    database_restore_called = False

    def restore_database(*_args, **_kwargs):
        nonlocal database_restore_called
        database_restore_called = True

    monkeypatch.setattr(backup_module, "_run_pg_restore", restore_database)

    real_parent = tmp_path / "real-storage"
    real_parent.mkdir()
    symlink_parent = tmp_path / "linked-storage"
    symlink_parent.symlink_to(real_parent, target_is_directory=True)
    target = symlink_parent / "new-parent" / "restore-target"

    with pytest.raises(BackupError, match="symlinked parent"):
        backup_module.restore_encrypted_backup(
            backup_file=container,
            dsn=dsn,
            target_instance=target,
            confirmed_database="bankpropensity",
            encryption_secret=SECRET,
        )

    assert not (real_parent / "new-parent").exists()
    assert not database_restore_called



def test_restore_assigns_private_artifacts_to_runtime_uid_and_gid(tmp_path, monkeypatch):
    import stat

    from bankpropensity import backup as backup_module

    source = tmp_path / "source-instance"
    nested = source / "datasets" / "tenant"
    nested.mkdir(parents=True)
    source_artifact = nested / "dataset.enc"
    source_artifact.write_bytes(b"encrypted-data")
    target = tmp_path / "restore-target"
    chown_calls = []

    def record_chown(path, uid, gid, *, follow_symlinks=True):
        chown_calls.append((Path(path), uid, gid, follow_symlinks))

    monkeypatch.setattr(backup_module.os, "chown", record_chown)

    backup_module._restore_artifacts_and_database(
        source_instance=source,
        target_instance=target,
        runtime_uid=10001,
        runtime_gid=10001,
        restore_database=lambda: None,
    )

    assert target.is_dir()
    restored_artifact = target / "datasets" / "tenant" / "dataset.enc"
    assert restored_artifact.read_bytes() == b"encrypted-data"
    staging_root = chown_calls[0][0]
    owned_paths = {path for path, uid, gid, follow in chown_calls}
    assert staging_root.name.startswith(".restore-target.restore-")
    assert staging_root in owned_paths
    assert staging_root / "datasets" in owned_paths
    assert staging_root / "datasets" / "tenant" in owned_paths
    assert staging_root / "datasets" / "tenant" / "dataset.enc" in owned_paths
    assert all(
        uid == 10001 and gid == 10001 and not follow
        for _, uid, gid, follow in chown_calls
    )
    assert stat.S_IMODE((target / "datasets").stat().st_mode) == 0o700
    assert stat.S_IMODE((target / "datasets" / "tenant").stat().st_mode) == 0o700
    assert stat.S_IMODE((target / "datasets" / "tenant" / "dataset.enc").stat().st_mode) == 0o600


def test_restore_fails_closed_when_runtime_ownership_cannot_be_assigned(tmp_path, monkeypatch):
    from bankpropensity import backup as backup_module

    source = tmp_path / "source-instance"
    source.mkdir()
    (source / "dataset.enc").write_bytes(b"encrypted-data")
    target = tmp_path / "restore-target"
    database_restore_called = False

    def deny_chown(*_args, **_kwargs):
        raise PermissionError("ownership denied")

    def restore_database():
        nonlocal database_restore_called
        database_restore_called = True

    monkeypatch.setattr(backup_module.os, "chown", deny_chown)
    with pytest.raises(BackupError, match="runtime UID 10001 and GID 10001"):
        backup_module._restore_artifacts_and_database(
            source_instance=source,
            target_instance=target,
            runtime_uid=10001,
            runtime_gid=10001,
            restore_database=restore_database,
        )

    assert not database_restore_called
    assert not target.exists()
    assert not list(tmp_path.glob(".restore-target.restore-*"))



def test_runtime_ownership_rejects_symlinked_restore_root(tmp_path):
    import os

    from bankpropensity.backup import _apply_runtime_ownership

    if os.name != "posix":
        pytest.skip("Symlink ownership validation is exercised on POSIX CI.")

    actual = tmp_path / "actual"
    actual.mkdir()
    protected = actual / "protected.txt"
    protected.write_text("leave unchanged", encoding="utf-8")
    alias = tmp_path / "restore-root"
    alias.symlink_to(actual, target_is_directory=True)

    with pytest.raises(BackupError, match="regular directory"):
        _apply_runtime_ownership(alias, 10001, 10001)

    assert protected.read_text(encoding="utf-8") == "leave unchanged"


def test_postgres_backup_dsn_honors_effective_libpq_query_overrides(tmp_path, monkeypatch):
    ca = tmp_path / "ca.crt"
    ca.write_text("synthetic CA for libpq URI override test", encoding="ascii")
    dsn = (
        "postgresql://authority_user:authority_password@authority-host.example.test:5432/"
        "authority_db"
        "?host=effective-host.example.test&port=6432&user=effective_user"
        "&password=query%40password&dbname=effective_db&hostaddr=192.0.2.25"
        f"&sslmode=verify-full&sslrootcert={ca}"
    )

    environment, database = postgres_environment(dsn)

    assert database == "effective_db"
    assert environment["PGHOST"] == "effective-host.example.test"
    assert environment["PGPORT"] == "6432"
    assert environment["PGUSER"] == "effective_user"
    assert environment["PGPASSWORD"] == "query@password"
    assert environment["PGDATABASE"] == "effective_db"
    assert environment["PGHOSTADDR"] == "192.0.2.25"
    assert environment["PGSSLMODE"] == "verify-full"
    assert environment["PGSSLROOTCERT"] == str(ca.resolve())


@pytest.mark.parametrize(
    "query",
    [
        "user=web&user=worker",
        "host=one.example.test&host=two.example.test",
        "port=5432&port=6432",
        "dbname=one&dbname=two",
    ],
)
def test_postgres_backup_dsn_rejects_duplicate_libpq_target_parameters(
    tmp_path, query
):
    ca = tmp_path / "ca.crt"
    ca.write_text("synthetic CA", encoding="ascii")
    dsn = (
        "postgresql://backup_admin@authority-host.example.test/authority_db"
        f"?{query}&sslmode=verify-full&sslrootcert={ca}"
    )
    with pytest.raises(BackupError, match="must not repeat"):
        postgres_environment(dsn)


def test_postgres_backup_dsn_rejects_invalid_query_port(tmp_path):
    ca = tmp_path / "ca.crt"
    ca.write_text("synthetic CA", encoding="ascii")
    dsn = (
        "postgresql://backup_admin@db.example.test/bankpropensity"
        f"?port=not-a-port&sslmode=verify-full&sslrootcert={ca}"
    )
    with pytest.raises(BackupError, match="port must be an integer"):
        postgres_environment(dsn)


@pytest.mark.parametrize(
    "query",
    [
        "host=",
        "user=",
        "dbname=",
    ],
)
def test_postgres_backup_dsn_rejects_empty_explicit_target_overrides(
    tmp_path, query
):
    ca = tmp_path / "ca.crt"
    ca.write_text("synthetic CA", encoding="ascii")
    dsn = (
        "postgresql://backup_admin@authority-host.example.test/authority_db"
        f"?{query}&sslmode=verify-full&sslrootcert={ca}"
    )
    with pytest.raises(BackupError, match="effective host, login role and database name"):
        postgres_environment(dsn)

@pytest.mark.parametrize(
    "uri",
    [
        "https://bucket.example.test/key",
        "s3://",
        "s3://bucket/",
        "s3://bucket/prefix/../outside.bpbackup",
        "s3://bucket/prefix\\\\outside.bpbackup",
        "s3://bucket/prefix/key?versionId=latest",
        "s3://bucket/prefix/key#fragment",
    ],
)
def test_s3_backup_uri_rejects_unsafe_or_ambiguous_paths(uri):
    from bankpropensity.backup import _parse_s3_object_uri

    with pytest.raises(BackupError):
        _parse_s3_object_uri(uri)


def test_s3_backup_uri_parses_exact_bucket_and_object_key():
    from bankpropensity.backup import _parse_s3_object_uri

    assert _parse_s3_object_uri(
        "s3://bankpropensity-backups/production/daily/backup.bpbackup"
    ) == (
        "bankpropensity-backups",
        "production/daily/backup.bpbackup",
    )


def test_s3_backup_upload_uses_kms_and_boto3_credential_chain(
    tmp_path, monkeypatch
):
    from bankpropensity import backup as backup_module

    source = tmp_path / "backup.bpbackup"
    source.write_bytes(b"already-encrypted-backup")
    calls = []

    class FakeS3:
        def upload_file(self, filename, bucket, key, *, ExtraArgs):
            calls.append((Path(filename).read_bytes(), bucket, key, ExtraArgs))

    monkeypatch.setenv("BANKPROPENSITY_BACKUP_S3_KMS_KEY_ID", "alias/bankpropensity-backup")
    monkeypatch.setenv("BANKPROPENSITY_S3_KMS_KEY_ID", "alias/artifact-fallback")
    uploaded = backup_module.upload_encrypted_backup_to_s3(
        source,
        "s3://bankpropensity-backups/production/backup.bpbackup",
        client=FakeS3(),
    )

    assert uploaded == "s3://bankpropensity-backups/production/backup.bpbackup"
    assert calls == [
        (
            b"already-encrypted-backup",
            "bankpropensity-backups",
            "production/backup.bpbackup",
            {
                "ServerSideEncryption": "aws:kms",
                "SSEKMSKeyId": "alias/bankpropensity-backup",
            },
        )
    ]


def test_s3_backup_upload_uses_artifact_kms_key_as_fallback(tmp_path, monkeypatch):
    from bankpropensity import backup as backup_module

    source = tmp_path / "backup.bpbackup"
    source.write_bytes(b"encrypted")
    monkeypatch.delenv("BANKPROPENSITY_BACKUP_S3_KMS_KEY_ID", raising=False)
    monkeypatch.setenv(
        "BANKPROPENSITY_S3_KMS_KEY_ID",
        "arn:aws:kms:ap-southeast-1:111122223333:key/test",
    )

    class FakeS3:
        def upload_file(self, _filename, _bucket, _key, *, ExtraArgs):
            self.extra_args = ExtraArgs

    client = FakeS3()
    backup_module.upload_encrypted_backup_to_s3(
        source,
        "s3://bankpropensity-backups/backup.bpbackup",
        client=client,
    )

    assert client.extra_args == {
        "ServerSideEncryption": "aws:kms",
        "SSEKMSKeyId": "arn:aws:kms:ap-southeast-1:111122223333:key/test",
    }


def test_s3_backup_download_publishes_atomically_with_private_mode(tmp_path):
    import os
    import stat

    from bankpropensity import backup as backup_module

    target = tmp_path / "private" / "backup.bpbackup"

    class FakeS3:
        def download_file(self, bucket, key, filename):
            assert bucket == "bankpropensity-backups"
            assert key == "production/backup.bpbackup"
            Path(filename).write_bytes(b"ciphertext-backup")

    downloaded = backup_module.download_encrypted_backup_from_s3(
        "s3://bankpropensity-backups/production/backup.bpbackup",
        target,
        client=FakeS3(),
    )

    assert downloaded == target
    assert target.read_bytes() == b"ciphertext-backup"
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert not list(target.parent.glob(".backup-download-*.tmp"))


def test_s3_backup_download_rejects_existing_target_and_preserves_it(tmp_path):
    from bankpropensity.backup import download_encrypted_backup_from_s3

    target = tmp_path / "backup.bpbackup"
    target.write_bytes(b"existing")

    class FakeS3:
        def download_file(self, *_args):
            raise AssertionError("S3 must not be called for an existing target.")

    with pytest.raises(BackupError, match="must not already exist"):
        download_encrypted_backup_from_s3(
            "s3://bankpropensity-backups/backup.bpbackup",
            target,
            client=FakeS3(),
        )
    assert target.read_bytes() == b"existing"


def test_s3_backup_download_rejects_symlinked_parent_without_writing_through_it(tmp_path):
    import os

    from bankpropensity.backup import download_encrypted_backup_from_s3

    if os.name != "posix":
        pytest.skip("Symlink path checks are exercised on POSIX CI.")

    protected = tmp_path / "protected"
    protected.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(protected, target_is_directory=True)

    class FakeS3:
        def download_file(self, *_args):
            raise AssertionError("S3 must not be called through a symlink.")

    with pytest.raises(BackupError, match="symlink"):
        download_encrypted_backup_from_s3(
            "s3://bankpropensity-backups/backup.bpbackup",
            link / "nested" / "backup.bpbackup",
            client=FakeS3(),
        )
    assert not (protected / "nested").exists()
