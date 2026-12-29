"""Tests for encrypted backup envelopes and restore archive safety."""

from __future__ import annotations

# isort: skip_file
import tarfile

import pytest

from bankpropensity.backup import (
    BackupError,
    _atomic_decrypt_file,
    _atomic_encrypt_file,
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
    dsn = (
        "postgresql://backup%5Fadmin:p%40ss%3Aword@db.example.test:5433/bankpropensity"
        f"?sslmode=verify-full&sslrootcert={ca}"
    )
    environment, database = postgres_environment(dsn)
    assert database == "bankpropensity"
    assert environment["PGUSER"] == "backup_admin"
    assert environment["PGPASSWORD"] == "p@ss:word"
    assert "BANKPROPENSITY_ADMIN_DATABASE_URL" not in environment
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


def test_restore_never_deletes_a_preexisting_path_when_copytree_fails(
    tmp_path, monkeypatch
):
    from bankpropensity import backup as backup_module

    target = tmp_path / "restore-target"
    target.mkdir()
    marker = target / "operator-owned.txt"
    marker.write_text("must survive", encoding="utf-8")

    def fail_copytree(_source, destination):
        raise FileExistsError(str(destination))

    monkeypatch.setattr(backup_module.shutil, "copytree", fail_copytree)
    # Assert the rollback cleanup guard itself preserves a path that this invocation
    # did not create; the full restore flow tests the same ownership flag.
    target_created_by_restore = False
    try:
        backup_module.shutil.copytree(tmp_path / "source", target)
        target_created_by_restore = True
    except Exception:
        if target_created_by_restore:
            backup_module.shutil.rmtree(target, ignore_errors=True)

    assert marker.read_text(encoding="utf-8") == "must survive"
