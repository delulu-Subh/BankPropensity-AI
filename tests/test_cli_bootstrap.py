"""Regression tests for reliable, repeatable Windows-friendly CLI bootstrap."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from bankpropensity import cli
from bankpropensity.db import Database


def _configure_instance(monkeypatch, tmp_path: Path) -> Path:
    instance = tmp_path / "instance"
    monkeypatch.setenv("BANKPROPENSITY_ENV", "development")
    monkeypatch.setenv("BANKPROPENSITY_INSTANCE", str(instance))
    monkeypatch.delenv("BANKPROPENSITY_DATABASE_URL", raising=False)
    return instance


def test_bootstrap_dev_reads_password_from_stdin_and_is_idempotent(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    instance = _configure_instance(monkeypatch, tmp_path)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("A-long-local-password-2026!\n"))

    assert cli.main(["bootstrap-dev", "--password-stdin"]) == 0
    first_output = json.loads(capsys.readouterr().out)
    assert first_output["user"]["role"] == "owner"
    assert first_output["user"]["email"] == "admin@localhost.test"

    # A second bootstrap must not ask for or replace the existing owner's password.
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(""))
    assert cli.main(["bootstrap-dev", "--password-stdin"]) == 0
    second_output = json.loads(capsys.readouterr().out)
    assert second_output["status"] == "already_initialized"

    db = Database(f"sqlite:///{(instance / 'bankpropensity.db').as_posix()}")
    with db.transaction() as session:
        assert session.scalar("SELECT COUNT(*) FROM organizations") == 1
        assert session.scalar("SELECT COUNT(*) FROM users") == 1


def test_bootstrap_dev_rejects_short_password_without_creating_org(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    instance = _configure_instance(monkeypatch, tmp_path)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("short\n"))

    assert cli.main(["bootstrap-dev", "--password-stdin"]) == 1
    assert "at least 12 characters" in capsys.readouterr().err

    db = Database(f"sqlite:///{(instance / 'bankpropensity.db').as_posix()}")
    with db.transaction() as session:
        assert session.scalar("SELECT COUNT(*) FROM organizations") == 0
        assert session.scalar("SELECT COUNT(*) FROM users") == 0


def test_bootstrap_dev_handles_interrupted_hidden_prompt_without_traceback(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    instance = _configure_instance(monkeypatch, tmp_path)

    def interrupt_prompt(_prompt: str) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.getpass, "getpass", interrupt_prompt)

    assert cli.main(["bootstrap-dev"]) == 130
    assert "--password-stdin" in capsys.readouterr().err

    db = Database(f"sqlite:///{(instance / 'bankpropensity.db').as_posix()}")
    with db.transaction() as session:
        assert session.scalar("SELECT COUNT(*) FROM organizations") == 0
        assert session.scalar("SELECT COUNT(*) FROM users") == 0


def test_migrate_command_does_not_import_heavy_jobs_module(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    """Database migrations must not import the ML job/training dependency graph."""
    _configure_instance(monkeypatch, tmp_path)
    monkeypatch.setenv("BANKPROPENSITY_MIGRATION_PROGRESS", "1")
    monkeypatch.setitem(sys.modules, "bankpropensity.jobs", None)

    assert cli.main(["migrate"]) == 0

    captured = capsys.readouterr()
    output = json.loads(captured.out)
    assert output
    assert "[bankpropensity.migrations] starting sqlite migration check" in captured.err
    assert "[bankpropensity.migrations] migration check complete" in captured.err
