"""Worker heartbeat freshness and shared-path regression tests."""

from __future__ import annotations

import time

import pytest

from bankpropensity.worker_health import (
    heartbeat_path,
    worker_heartbeat_status,
    write_worker_heartbeat,
)


def test_worker_heartbeat_reports_missing_fresh_stale_and_future_states(tmp_path):
    heartbeat = tmp_path / ".worker-heartbeat"
    assert worker_heartbeat_status(heartbeat) == "missing"
    heartbeat.write_text("alive", encoding="ascii")
    modified = heartbeat.stat().st_mtime
    assert worker_heartbeat_status(heartbeat, now=modified + 20) == "ok"
    assert worker_heartbeat_status(heartbeat, now=modified + 91) == "stale"
    assert worker_heartbeat_status(heartbeat, now=modified - 1) == "invalid"


def test_worker_and_web_default_to_the_same_instance_volume(monkeypatch, tmp_path):
    monkeypatch.setenv("BANKPROPENSITY_INSTANCE", str(tmp_path))
    monkeypatch.delenv("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", raising=False)
    expected = tmp_path / ".worker-heartbeat"
    assert heartbeat_path() == expected
    write_worker_heartbeat()
    assert expected.is_file()
    assert worker_heartbeat_status(expected) == "ok"
    assert not list(tmp_path.glob("*.tmp"))


def test_worker_heartbeat_falls_back_to_instance_directory(monkeypatch, tmp_path):
    monkeypatch.delenv("BANKPROPENSITY_INSTANCE", raising=False)
    monkeypatch.delenv("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    assert heartbeat_path() == tmp_path / "instance" / ".worker-heartbeat"


def test_worker_heartbeat_override_is_honored(monkeypatch, tmp_path):
    override = tmp_path / "shared" / "worker-health" / "heartbeat"
    monkeypatch.setenv("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", str(override))
    assert heartbeat_path() == override
    write_worker_heartbeat()
    assert worker_heartbeat_status(override) == "ok"


def test_worker_heartbeat_rejects_unreasonable_staleness_window(tmp_path):
    heartbeat = tmp_path / ".worker-heartbeat"
    heartbeat.write_text("alive", encoding="ascii")
    try:
        worker_heartbeat_status(heartbeat, max_age_seconds=0)
    except ValueError as exc:
        assert "between 1 and 3600" in str(exc)
    else:
        raise AssertionError("Expected invalid heartbeat age to be rejected.")


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.expiries = {}
        self.fail_get = False
        self.fail_set = False

    def get(self, key):
        if self.fail_get:
            raise OSError("redis unavailable")
        return self.values.get(key)

    def set(self, key, value, *, ex):
        if self.fail_set:
            raise OSError("redis unavailable")
        self.values[key] = value
        self.expiries[key] = ex
        return True


def use_redis_backend(monkeypatch, client):
    from bankpropensity import worker_health

    monkeypatch.setenv("BANKPROPENSITY_WORKER_HEARTBEAT_BACKEND", "redis")
    monkeypatch.setattr(worker_health, "_redis_client", lambda: client)


def test_redis_heartbeat_write_and_read_with_ttl(monkeypatch):
    from bankpropensity import worker_health

    client = FakeRedis()
    use_redis_backend(monkeypatch, client)

    worker_health.write_worker_heartbeat()

    assert client.expiries[worker_health.REDIS_HEARTBEAT_KEY] == 180
    assert worker_health.worker_heartbeat_status(now=time.time()) == "ok"


def test_redis_heartbeat_reports_missing_stale_and_invalid(monkeypatch):
    from bankpropensity import worker_health

    client = FakeRedis()
    use_redis_backend(monkeypatch, client)

    assert worker_health.worker_heartbeat_status(now=1000) == "missing"

    client.values[worker_health.REDIS_HEARTBEAT_KEY] = "800"
    assert worker_health.worker_heartbeat_status(now=1000) == "stale"

    client.values[worker_health.REDIS_HEARTBEAT_KEY] = "not-a-timestamp"
    assert worker_health.worker_heartbeat_status(now=1000) == "invalid"

    client.values[worker_health.REDIS_HEARTBEAT_KEY] = "1001"
    assert worker_health.worker_heartbeat_status(now=1000) == "invalid"


def test_redis_heartbeat_failure_is_unavailable_for_readiness(monkeypatch):
    from bankpropensity import worker_health

    client = FakeRedis()
    client.fail_get = True
    use_redis_backend(monkeypatch, client)

    assert worker_health.worker_heartbeat_status(now=1000) == "unavailable"


def test_redis_heartbeat_write_failure_fails_worker_heartbeat(monkeypatch):
    from bankpropensity import worker_health

    client = FakeRedis()
    client.fail_set = True
    use_redis_backend(monkeypatch, client)

    with pytest.raises(OSError, match="redis unavailable"):
        worker_health.write_worker_heartbeat()


def test_unknown_heartbeat_backend_fails_closed(monkeypatch):
    from bankpropensity import worker_health

    monkeypatch.setenv("BANKPROPENSITY_WORKER_HEARTBEAT_BACKEND", "filesystem-v2")
    with pytest.raises(RuntimeError, match="must be file or redis"):
        worker_health.worker_heartbeat_status(now=time.time())
