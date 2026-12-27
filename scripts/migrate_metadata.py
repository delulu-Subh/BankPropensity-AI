"""Safe migration utility to scrub raw sample values from legacy dataset metadata.

Defaults to --dry-run. Never prints customer values. Creates a timestamped backup
copy before modifying any file when --apply is passed.
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bankpropensity.storage import ID_PATTERN, Storage


def scrub_legacy_metadata(payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Remove obsolete raw sample_values and category labels while keeping aggregates."""
    changed_fields: list[str] = []
    updated = json.loads(json.dumps(payload))
    profile = updated.get("profile")
    if isinstance(profile, dict):
        if profile.get("preview"):
            profile["preview"] = []
            changed_fields.append("profile.preview")
        columns = profile.get("columns")
        if isinstance(columns, list):
            for col in columns:
                if not isinstance(col, dict):
                    continue
                if "sample_values" in col:
                    col.pop("sample_values", None)
                    changed_fields.append("column.sample_values")
                top_values = col.get("top_values")
                if isinstance(top_values, list):
                    cleaned_top = []
                    scrubbed_here = False
                    for entry in top_values:
                        if isinstance(entry, dict) and "value" in entry:
                            scrubbed_here = True
                            cleaned_top.append({"count": entry.get("count", 0)})
                        else:
                            cleaned_top.append(entry)
                    if scrubbed_here:
                        col["top_values"] = cleaned_top
                        changed_fields.append("column.top_values.value")
        if profile.get("schema_version") != 2:
            profile["schema_version"] = 2
            changed_fields.append("profile.schema_version")
    if updated.get("schema_version") != 2:
        updated["schema_version"] = 2
        changed_fields.append("schema_version")
    return updated, sorted(set(changed_fields))


def migrate_instance_metadata(instance_root: Path, *, apply: bool = False) -> dict[str, Any]:
    datasets_dir = instance_root / "datasets"
    if not datasets_dir.is_dir():
        return {"scanned": 0, "affected": 0, "modified": 0, "backup_dir": None, "details": []}

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir: Path | None = None
    summary: list[dict[str, Any]] = []
    affected = 0
    modified = 0

    for entry in sorted(datasets_dir.iterdir()):
        if not entry.is_dir() or not ID_PATTERN.fullmatch(entry.name):
            continue
        meta_path = entry / "metadata.json"
        if not meta_path.is_file() or meta_path.is_symlink():
            continue
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        updated, changed = scrub_legacy_metadata(raw)
        if not changed:
            continue
        affected += 1
        item = {"dataset_id": entry.name, "fields_to_migrate": changed}
        if apply:
            if backup_dir is None:
                backup_dir = instance_root / f"metadata_backup_{timestamp}"
                backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copy2(meta_path, backup_dir / f"{entry.name}_metadata.json")
            Storage.atomic_json(meta_path, updated)
            modified += 1
            item["status"] = "migrated"
        else:
            item["status"] = "dry_run"
        summary.append(item)

    return {
        "scanned": sum(
            1 for e in datasets_dir.iterdir() if e.is_dir() and ID_PATTERN.fullmatch(e.name)
        ),
        "affected": affected,
        "modified": modified,
        "backup_dir": str(backup_dir) if backup_dir else None,
        "details": summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scrub legacy raw sample values from metadata.json"
    )
    parser.add_argument("--instance", default="instance", help="Path to instance storage root")
    parser.add_argument("--apply", action="store_true", help="Write backups and apply migration")
    args = parser.parse_args(argv)
    report = migrate_instance_metadata(Path(args.instance).resolve(), apply=args.apply)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
