"""Retry file cleanup for datasets/models left in the deleting state.

Run with the administrative database DSN in production. The script is safe to rerun.
"""
from __future__ import annotations

import os
from pathlib import Path

from bankpropensity.cli import _build_db
from bankpropensity.db import json_loads
from bankpropensity.storage import Storage


def main() -> int:
    db = _build_db()
    root = Path(os.environ.get("BANKPROPENSITY_INSTANCE", Path.cwd() / "instance"))
    store = Storage(root)
    repaired = 0

    # This administrative maintenance command needs visibility over all tenants on PG.
    with db.transaction() as session:
        organizations = session.fetchall("SELECT id FROM organizations")
    if db.backend == "postgres" and not organizations:
        raise RuntimeError(
            "No organizations were visible. Run this maintenance command "
            "with the database owner/admin DSN."
        )

    for org in organizations:
        org_id = str(org["id"])
        with db.transaction(org_id=org_id) as session:
            datasets = session.fetchall(
                "SELECT id FROM datasets WHERE organization_id = ? AND status = 'deleting'",
                (org_id,),
            )
            models = session.fetchall(
                "SELECT id FROM model_runs WHERE organization_id = ? AND status = 'deleting'",
                (org_id,),
            )
        for row in datasets:
            dataset_id = str(row["id"])
            with db.transaction(org_id=org_id) as session:
                model_ids = [str(item["id"]) for item in session.fetchall(
                    "SELECT id FROM model_runs WHERE organization_id = ? AND dataset_id = ?",
                    (org_id, dataset_id),
                )]
                params = [org_id, dataset_id]
                query = (
                    "SELECT result FROM jobs WHERE organization_id = ? "
                    "AND status = 'succeeded' AND dataset_id = ?"
                )
                if model_ids:
                    marks = ",".join("?" for _ in model_ids)
                    query += (
                        f" OR (organization_id = ? AND status = 'succeeded' "
                        f"AND model_run_id IN ({marks}))"
                    )
                    params.extend([org_id, *model_ids])
                jobs = session.fetchall(query, tuple(params))
            export_refs = set()
            for job in jobs:
                result = json_loads(job.get("result"), {})
                if isinstance(result, dict) and result.get("export_id") and result.get("extension"):
                    export_refs.add((str(result["export_id"]), str(result["extension"])))
            store.delete_dataset_files(dataset_id)
            for model_id in model_ids:
                store.delete_model_files(model_id)
            for export_id, extension in export_refs:
                store.delete_export_file(export_id, extension)
            with db.transaction(org_id=org_id, immediate=True) as session:
                session.execute(
                    "UPDATE model_runs SET status = 'deleted' "
                    "WHERE organization_id = ? AND dataset_id = ?",
                    (org_id, dataset_id),
                )
                session.execute(
                    "UPDATE datasets SET status = 'deleted' WHERE organization_id = ? AND id = ?",
                    (org_id, dataset_id),
                )
            repaired += 1

        for row in models:
            model_id = str(row["id"])
            with db.transaction(org_id=org_id) as session:
                jobs = session.fetchall(
                    "SELECT result FROM jobs WHERE organization_id = ? "
                    "AND model_run_id = ? AND status = 'succeeded'",
                    (org_id, model_id),
                )
            export_refs = set()
            for job in jobs:
                result = json_loads(job.get("result"), {})
                if isinstance(result, dict) and result.get("export_id") and result.get("extension"):
                    export_refs.add((str(result["export_id"]), str(result["extension"])))
            store.delete_model_files(model_id)
            for export_id, extension in export_refs:
                store.delete_export_file(export_id, extension)
            with db.transaction(org_id=org_id, immediate=True) as session:
                session.execute(
                    "UPDATE model_runs SET status = 'deleted' WHERE organization_id = ? AND id = ?",
                    (org_id, model_id),
                )
            repaired += 1

    print(f"Reconciled {repaired} dataset/model deletion(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
