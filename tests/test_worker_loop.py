from __future__ import annotations

from types import SimpleNamespace

import bankpropensity.worker as worker_module


def test_postgres_worker_loop_runs_deletion_reconciliation(monkeypatch):
    calls = {"reconcile": 0}

    class FakeDatabase:
        backend = "postgres"

    def reconcile(db, store):
        assert db.backend == "postgres"
        calls["reconcile"] += 1
        return 0

    monkeypatch.setattr(worker_module, "write_worker_heartbeat", lambda *_args: None)
    monkeypatch.setattr(worker_module, "reclaim_stale_jobs", lambda _db: 0)
    monkeypatch.setattr(worker_module, "claim_next_job", lambda _db, *, worker_id: None)
    monkeypatch.setattr(worker_module, "reconcile_deleting_resources", reconcile)

    processed = worker_module.run_worker_loop(
        FakeDatabase(),
        SimpleNamespace(),
        once=True,
    )

    assert processed == 0
    assert calls["reconcile"] == 1


def test_sqlite_worker_loop_keeps_guest_cleanup_and_deletion_reconciliation(monkeypatch):
    calls = {"guest_cleanup": 0, "reconcile": 0}

    class FakeDatabase:
        backend = "sqlite"

    def cleanup(_db, _store):
        calls["guest_cleanup"] += 1
        return 0

    def reconcile(_db, _store):
        calls["reconcile"] += 1
        return 0

    monkeypatch.setattr(worker_module, "write_worker_heartbeat", lambda *_args: None)
    monkeypatch.setattr(worker_module, "cleanup_expired_guest_workspaces", cleanup)
    monkeypatch.setattr(worker_module, "reclaim_stale_jobs", lambda _db: 0)
    monkeypatch.setattr(worker_module, "claim_next_job", lambda _db, *, worker_id: None)
    monkeypatch.setattr(worker_module, "reconcile_deleting_resources", reconcile)

    processed = worker_module.run_worker_loop(
        FakeDatabase(),
        SimpleNamespace(),
        once=True,
    )

    assert processed == 0
    assert calls == {"guest_cleanup": 1, "reconcile": 1}
