"""Tenant-scoped, audited model registry lifecycle and rollback operations."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from bankpropensity.db import Database, json_loads, utcnow_iso


class ModelRegistryError(ValueError):
    """Raised when a model registry lifecycle transition is invalid."""


def _registry_key(dataset_id: str, target_column: str, task_type: str) -> str:
    identity = "\0".join((dataset_id, target_column, task_type)).encode("utf-8")
    return hashlib.sha256(b"bankpropensity-registry-v1\0" + identity).hexdigest()


def _event(
    session: Any,
    *,
    organization_id: str,
    registry_id: str,
    model_run_id: str,
    actor_user_id: str,
    action: str,
    from_state: str | None,
    to_state: str,
    note: str,
    created_at: str,
) -> None:
    session.execute(
        "INSERT INTO model_registry_events "
        "(id, organization_id, registry_id, model_run_id, actor_user_id, action, "
        "from_state, to_state, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            uuid.uuid4().hex,
            organization_id,
            registry_id,
            model_run_id,
            actor_user_id,
            action,
            from_state,
            to_state,
            note,
            created_at,
        ),
    )


def registry_snapshot(
    db: Database, *, organization_id: str, model_run_id: str
) -> dict[str, Any]:
    """Return one registry version, its siblings and immutable lifecycle events."""
    with db.transaction(org_id=organization_id) as session:
        model = session.fetchone(
            "SELECT id, dataset_id, target_column, metadata FROM model_runs "
            "WHERE organization_id = ? AND id = ? AND deleted_at IS NULL",
            (organization_id, model_run_id),
        )
        if not model:
            return {"entry": None, "versions": [], "events": []}
        metadata = json_loads(model.get("metadata"), {})
        task_type = str(metadata.get("task_type") or "binary_classification")
        key = _registry_key(
            str(model["dataset_id"]), str(model.get("target_column") or ""), task_type
        )
        versions = session.fetchall(
            "SELECT * FROM model_registry_versions WHERE organization_id = ? "
            "AND registry_key = ? ORDER BY version DESC",
            (organization_id, key),
        )
        version_ids = [str(row["id"]) for row in versions]
        events: list[dict[str, Any]] = []
        if version_ids:
            placeholders = ", ".join("?" for _ in version_ids)
            events = session.fetchall(
                "SELECT * FROM model_registry_events WHERE organization_id = ? "
                f"AND registry_id IN ({placeholders}) ORDER BY created_at DESC, id DESC",
                (organization_id, *version_ids),
            )
        entry = next(
            (row for row in versions if str(row["model_run_id"]) == str(model_run_id)),
            None,
        )
    return {"entry": entry, "versions": versions, "events": events}


def transition_model_registry(
    db: Database,
    *,
    organization_id: str,
    actor_user_id: str,
    model_run_id: str,
    action: str,
    note: str,
    target_model_run_id: str | None = None,
) -> dict[str, Any]:
    """Register, approve, promote, roll back, or retire a verified model version.

    A registry key represents the same source dataset, target and task. Only one
    version may be production at a time. Every transition and supersession is
    written to the append-only event table in the same transaction.
    """
    allowed_actions = {"register", "approve", "promote", "rollback", "retire"}
    if action not in allowed_actions:
        raise ModelRegistryError("Unsupported model registry action.")
    clean_note = str(note or "").strip()
    if len(clean_note) < 8:
        raise ModelRegistryError("Provide an auditable reason of at least 8 characters.")
    if len(clean_note) > 500:
        raise ModelRegistryError("Registry reason must not exceed 500 characters.")

    now = utcnow_iso()
    lock = " FOR UPDATE" if db.backend == "postgres" else ""
    with db.transaction(
        org_id=organization_id,
        user_id=actor_user_id,
        immediate=True,
    ) as session:
        model = session.fetchone(
            "SELECT id, dataset_id, target_column, metadata, status, created_by FROM model_runs "
            "WHERE organization_id = ? AND id = ? AND deleted_at IS NULL" + lock,
            (organization_id, model_run_id),
        )
        if not model:
            raise ModelRegistryError("The model run does not exist in this organization.")
        if model["status"] != "succeeded":
            raise ModelRegistryError("Only a successfully completed model can enter the registry.")
        metadata = json_loads(model.get("metadata"), {})
        task_type = str(metadata.get("task_type") or "binary_classification")
        key = _registry_key(
            str(model["dataset_id"]), str(model.get("target_column") or ""), task_type
        )
        if db.backend == "postgres":
            # Serialize changes to one registry even when two model runs are
            # registered/promoted concurrently by separate web workers.
            session.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (key,)
            )

        if action == "register":
            existing = session.fetchone(
                "SELECT * FROM model_registry_versions WHERE organization_id = ? "
                "AND model_run_id = ?" + lock,
                (organization_id, model_run_id),
            )
            if existing:
                raise ModelRegistryError("This model run is already registered.")
            version = int(
                session.scalar(
                    "SELECT COALESCE(MAX(version), 0) + 1 FROM model_registry_versions "
                    "WHERE organization_id = ? AND registry_key = ?",
                    (organization_id, key),
                )
                or 1
            )
            registry_id = uuid.uuid4().hex
            session.execute(
                "INSERT INTO model_registry_versions "
                "(id, organization_id, registry_key, model_run_id, version, lifecycle_state, "
                "created_by, notes, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'registered', ?, ?, ?, ?)",
                (
                    registry_id, organization_id, key, model_run_id, version,
                    actor_user_id, clean_note, now, now,
                ),
            )
            _event(
                session, organization_id=organization_id, registry_id=registry_id,
                model_run_id=model_run_id, actor_user_id=actor_user_id,
                action="registered", from_state=None, to_state="registered",
                note=clean_note, created_at=now,
            )
        else:
            current = session.fetchone(
                "SELECT * FROM model_registry_versions WHERE organization_id = ? "
                "AND model_run_id = ?" + lock,
                (organization_id, model_run_id),
            )
            if not current:
                raise ModelRegistryError("Register this model version before changing its state.")
            registry_id = str(current["id"])
            state = str(current["lifecycle_state"])

            if action == "approve":
                if str(model["created_by"]) == str(actor_user_id):
                    raise ModelRegistryError(
                        "The model creator cannot independently approve their own model."
                    )
                if state != "registered":
                    raise ModelRegistryError("Only a registered model can be approved.")
                session.execute(
                    "UPDATE model_registry_versions SET lifecycle_state = 'approved', "
                    "approved_by = ?, approved_at = ?, notes = ?, updated_at = ? "
                    "WHERE organization_id = ? AND id = ?",
                    (actor_user_id, now, clean_note, now, organization_id, registry_id),
                )
                _event(
                    session, organization_id=organization_id, registry_id=registry_id,
                    model_run_id=model_run_id, actor_user_id=actor_user_id,
                    action="approved", from_state=state, to_state="approved",
                    note=clean_note, created_at=now,
                )
            elif action in {"promote", "rollback"}:
                target_id = model_run_id if action == "promote" else str(
                    target_model_run_id or ""
                )
                target = session.fetchone(
                    "SELECT * FROM model_registry_versions WHERE organization_id = ? "
                    "AND model_run_id = ? AND registry_key = ?" + lock,
                    (organization_id, target_id, key),
                )
                if not target:
                    raise ModelRegistryError("The selected model version is not in this registry.")
                target_state = str(target["lifecycle_state"])
                if target_state != "approved":
                    raise ModelRegistryError("Only an approved model version can be promoted.")
                if str(target.get("approved_by") or "") == str(actor_user_id):
                    raise ModelRegistryError(
                        "The model approver cannot independently promote "
                        "or roll back the same version."
                    )
                target_model = session.fetchone(
                    "SELECT created_by FROM model_runs WHERE organization_id = ? "
                    "AND id = ? AND deleted_at IS NULL",
                    (organization_id, target_id),
                )
                if not target_model:
                    raise ModelRegistryError("The selected model version is no longer available.")
                if str(target_model["created_by"]) == str(actor_user_id):
                    raise ModelRegistryError(
                        "The model creator cannot promote or roll back their own model."
                    )
                active = session.fetchone(
                    "SELECT * FROM model_registry_versions WHERE organization_id = ? "
                    "AND registry_key = ? AND lifecycle_state = 'production'" + lock,
                    (organization_id, key),
                )
                if action == "rollback" and not active:
                    raise ModelRegistryError("There is no production model to roll back from.")
                previous_id = str(active["model_run_id"]) if active else None
                if active and str(active["id"]) != str(target["id"]):
                    session.execute(
                        "UPDATE model_registry_versions SET lifecycle_state = 'approved', "
                        "updated_at = ? WHERE organization_id = ? AND id = ?",
                        (now, organization_id, str(active["id"])),
                    )
                    _event(
                        session, organization_id=organization_id,
                        registry_id=str(active["id"]), model_run_id=previous_id or "",
                        actor_user_id=actor_user_id, action="superseded",
                        from_state="production", to_state="approved",
                        note=clean_note, created_at=now,
                    )
                session.execute(
                    "UPDATE model_registry_versions SET lifecycle_state = 'production', "
                    "promoted_by = ?, promoted_at = ?, rollback_from_model_run_id = ?, "
                    "notes = ?, updated_at = ? WHERE organization_id = ? AND id = ?",
                    (
                        actor_user_id, now, previous_id, clean_note, now,
                        organization_id, str(target["id"]),
                    ),
                )
                _event(
                    session, organization_id=organization_id,
                    registry_id=str(target["id"]), model_run_id=target_id,
                    actor_user_id=actor_user_id,
                    action="rollback" if action == "rollback" else "promoted",
                    from_state="approved", to_state="production",
                    note=clean_note, created_at=now,
                )
                registry_id = str(target["id"])
            elif action == "retire":
                if state not in {"registered", "approved"}:
                    raise ModelRegistryError(
                        "A production model must be replaced before it can be retired."
                    )
                session.execute(
                    "UPDATE model_registry_versions SET lifecycle_state = 'retired', "
                    "notes = ?, updated_at = ? WHERE organization_id = ? AND id = ?",
                    (clean_note, now, organization_id, registry_id),
                )
                _event(
                    session, organization_id=organization_id, registry_id=registry_id,
                    model_run_id=model_run_id, actor_user_id=actor_user_id,
                    action="retired", from_state=state, to_state="retired",
                    note=clean_note, created_at=now,
                )
    return registry_snapshot(
        db, organization_id=organization_id, model_run_id=model_run_id
    )
