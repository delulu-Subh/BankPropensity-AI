from __future__ import annotations

from pathlib import Path

import io
import subprocess
import sys
import tarfile


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "safe_extract_tar.py"


def _archive(path: Path, member: tarfile.TarInfo, payload: bytes = b"safe") -> None:
    with tarfile.open(path, "w") as bundle:
        bundle.addfile(member, io.BytesIO(payload) if member.isreg() else None)


def test_safe_tar_extractor_rejects_parent_traversal(tmp_path):
    archive = tmp_path / "malicious.tar"
    member = tarfile.TarInfo("../escaped.txt")
    member.size = len(b"bad")
    _archive(archive, member, b"bad")
    destination = tmp_path / "restore"

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(archive), str(destination)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert not (tmp_path / "escaped.txt").exists()
    assert not (destination / "escaped.txt").exists()


def test_safe_tar_extractor_rejects_symlinks(tmp_path):
    archive = tmp_path / "symlink.tar"
    member = tarfile.TarInfo("redirect")
    member.type = tarfile.SYMTYPE
    member.linkname = "../../outside"
    _archive(archive, member)
    destination = tmp_path / "restore"

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(archive), str(destination)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert not (tmp_path / "outside").exists()


def test_safe_tar_extractor_restores_regular_files_with_private_permissions(tmp_path):
    archive = tmp_path / "valid.tar"
    member = tarfile.TarInfo("datasets/sample/data.csv")
    member.size = len(b"a,b\\n1,2\\n")
    _archive(archive, member, b"a,b\\n1,2\\n")
    destination = tmp_path / "restore"

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(archive), str(destination)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    restored = destination / "datasets" / "sample" / "data.csv"
    assert restored.read_bytes() == b"a,b\\n1,2\\n"
    assert restored.stat().st_mode & 0o777 == 0o600
