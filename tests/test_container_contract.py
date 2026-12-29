"""Static checks for production container operator tooling."""

from pathlib import Path


def test_production_image_contains_version_matched_postgres_backup_tools():
    repository_root = Path(__file__).resolve().parents[1]
    dockerfile = (repository_root / "Dockerfile").read_text(encoding="utf-8")

    assert "postgresql-client-18" in dockerfile
    assert "command -v pg_dump" in dockerfile
    assert "command -v pg_restore" in dockerfile
    assert "pg_dump --version" in dockerfile
    assert "pg_restore --version" in dockerfile


def test_production_restore_script_accepts_encrypted_s3_backup_uri():
    repository_root = Path(__file__).resolve().parents[1]
    restore_script = (
        repository_root / "scripts" / "restore_production.py"
    ).read_text(encoding="utf-8")

    assert '"--backup-s3-uri"' in restore_script
    assert "download_encrypted_backup_from_s3" in restore_script
    assert "backup_source = parser.add_mutually_exclusive_group(required=True)" in restore_script
