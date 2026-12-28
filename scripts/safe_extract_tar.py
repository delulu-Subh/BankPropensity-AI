"""Safely extract trusted backup tar files without permitting path escapes or links."""

from __future__ import annotations

import argparse
import os
import tarfile
from pathlib import Path, PurePosixPath


def safe_extract_tar(archive: str | Path, destination: str | Path) -> None:
    """Extract regular files/directories only after validating every archive member."""
    root = Path(destination)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    resolved_root = root.resolve(strict=True)

    with tarfile.open(archive, mode="r:*") as bundle:
        members = bundle.getmembers()
        validated: list[tarfile.TarInfo] = []
        for member in members:
            name = member.name
            relative = PurePosixPath(name)
            if (
                not name
                or relative.is_absolute()
                or any(part in {"", ".", ".."} for part in relative.parts)
                or "\\" in name
            ):
                raise ValueError("Backup archive contains an unsafe member path.")
            if not (member.isdir() or member.isreg()):
                raise ValueError("Backup archive contains a link or special file.")
            target = (resolved_root / Path(*relative.parts)).resolve()
            try:
                target.relative_to(resolved_root)
            except ValueError as exc:
                raise ValueError("Backup archive member escapes the restore directory.") from exc
            validated.append(member)

        # No links or special files are allowed, so validated paths cannot redirect writes.
        bundle.extractall(path=resolved_root, members=validated)

    for current_root, directories, files in os.walk(resolved_root):
        os.chmod(current_root, 0o700)
        for directory in directories:
            os.chmod(Path(current_root) / directory, 0o700)
        for filename in files:
            os.chmod(Path(current_root) / filename, 0o600)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    safe_extract_tar(args.archive, args.destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
