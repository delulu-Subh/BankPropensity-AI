from __future__ import annotations

import pytest

pytest.importorskip("flask")

from bankpropensity.auth import load_local_workspace_context
from bankpropensity.db import Database


def _database(tmp_path):
    db = Database(f"sqlite:///{(tmp_path / 'local.sqlite3').as_posix()}")
    db.apply_migrations()
    return db


def test_local_workspace_bootstrap_is_repeatable_and_reuses_owner(tmp_path):
    db = _database(tmp_path)

    first = load_local_workspace_context(db)
    second = load_local_workspace_context(db)

    assert first["local_auto_auth"] is True
    assert first["user_id"] == second["user_id"]
    assert first["organization_id"] == second["organization_id"]
    assert first["role"] == "owner"

    with db.transaction() as session:
        assert session.scalar("SELECT COUNT(*) FROM organizations") == 1
        assert session.scalar("SELECT COUNT(*) FROM users") == 1

def test_local_workspace_reuses_preexisting_local_dev_organization_without_members(tmp_path):
    db = _database(tmp_path)
    existing_org_id = "f" * 32
    with db.transaction(immediate=True) as session:
        session.execute(
            "INSERT INTO organizations (id, name, slug, created_at) VALUES (?, ?, ?, ?)",
            (existing_org_id, "Existing Local Workspace", "local-dev", "2026-12-26T00:00:00+00:00"),
        )

    context = load_local_workspace_context(db)

    assert context["organization_id"] == existing_org_id
    assert context["organization_name"] == "Existing Local Workspace"
    with db.transaction() as session:
        assert session.scalar("SELECT COUNT(*) FROM organizations WHERE slug = 'local-dev'") == 1
