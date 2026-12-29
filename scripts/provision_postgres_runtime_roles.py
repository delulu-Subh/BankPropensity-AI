"""Provision restricted PostgreSQL web and worker login roles for production."""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RuntimeRole:
    login_name: str
    group_name: str
    password: str


def _load_roles(environment: dict[str, str] | None = None) -> tuple[RuntimeRole, RuntimeRole]:
    values = os.environ if environment is None else environment
    web_password = values.get("BANKPROPENSITY_WEB_DB_PASSWORD", "")
    worker_password = values.get("BANKPROPENSITY_WORKER_DB_PASSWORD", "")
    if len(web_password) < 32 or len(worker_password) < 32:
        raise ValueError(
            "Set separate WEB and WORKER database passwords with at least 32 characters."
        )
    if web_password == worker_password:
        raise ValueError("Web and worker database passwords must be different.")
    return (
        RuntimeRole(
            "bankpropensity_web_login",
            "bankpropensity_web_runtime",
            web_password,
        ),
        RuntimeRole(
            "bankpropensity_worker_login",
            "bankpropensity_worker_runtime",
            worker_password,
        ),
    )


def _require_safe_group(connection: Any, group_name: str) -> None:
    row = connection.execute(
        "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, "
        "rolinherit, rolbypassrls FROM pg_roles WHERE rolname = %s",
        (group_name,),
    ).fetchone()
    if row is None:
        raise RuntimeError(
            f"Required runtime privilege group {group_name} is missing; migrations did not finish."
        )
    can_login, is_superuser, can_create_db, can_create_role, inherits, bypasses_rls = row
    if (
        can_login
        or is_superuser
        or can_create_db
        or can_create_role
        or not inherits
        or bypasses_rls
    ):
        raise RuntimeError(
            f"Runtime privilege group {group_name} has unsafe PostgreSQL role attributes."
        )


def _ensure_login_role(connection: Any, sql: Any, spec: RuntimeRole) -> None:
    memberships = {
        item[0]
        for item in connection.execute(
            "SELECT parent.rolname "
            "FROM pg_auth_members membership "
            "JOIN pg_roles parent ON parent.oid = membership.roleid "
            "JOIN pg_roles member ON member.oid = membership.member "
            "WHERE member.rolname = %s",
            (spec.login_name,),
        ).fetchall()
    }
    unexpected = memberships - {spec.group_name}
    if unexpected:
        raise RuntimeError(
            f"Login {spec.login_name} has unexpected privilege-group memberships: "
            + ", ".join(sorted(unexpected))
        )

    row = connection.execute(
        "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, "
        "rolinherit, rolbypassrls, rolreplication FROM pg_roles WHERE rolname = %s",
        (spec.login_name,),
    ).fetchone()
    if row is None:
        statement = sql.SQL(
            "CREATE ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "INHERIT NOBYPASSRLS NOREPLICATION PASSWORD {}"
        ).format(sql.Identifier(spec.login_name), sql.Literal(spec.password))
        connection.execute(statement)
    else:
        (
            can_login,
            is_superuser,
            can_create_db,
            can_create_role,
            inherits,
            bypasses_rls,
            replication,
        ) = row
        if (
            not can_login
            or is_superuser
            or can_create_db
            or can_create_role
            or not inherits
            or bypasses_rls
            or replication
        ):
            raise RuntimeError(
                f"Existing login {spec.login_name} has unsafe role attributes; "
                "refusing to weaken or rewrite it automatically."
            )
        statement = sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            sql.Identifier(spec.login_name),
            sql.Literal(spec.password),
        )
        connection.execute(statement)

    if spec.group_name not in memberships:
        connection.execute(
            sql.SQL("GRANT {} TO {}").format(
                sql.Identifier(spec.group_name),
                sql.Identifier(spec.login_name),
            )
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply pending migrations and provision the two restricted login roles.",
    )
    args = parser.parse_args(argv)

    try:
        roles = _load_roles()
    except ValueError as exc:
        parser.error(str(exc))

    admin_dsn = os.environ.get("BANKPROPENSITY_ADMIN_DATABASE_URL", "").strip()
    ca_file = os.environ.get("BANKPROPENSITY_POSTGRES_CA_FILE", "").strip()
    if not admin_dsn or not ca_file or not Path(ca_file).is_file():
        parser.error(
            "Set BANKPROPENSITY_ADMIN_DATABASE_URL and BANKPROPENSITY_POSTGRES_CA_FILE "
            "to a verified-TLS migration-owner connection and readable CA."
        )

    if not args.apply:
        print("Preflight passed. No database changes were made.")
        print("Migrations will run before provisioning the two runtime login roles:")
        print("  bankpropensity_web_login -> bankpropensity_web_runtime")
        print("  bankpropensity_worker_login -> bankpropensity_worker_runtime")
        print("Re-run with --apply from an operator shell to make the changes.")
        return 0

    try:
        from psycopg import connect, sql

        from bankpropensity.connection_security import secure_postgres_url
        from bankpropensity.db import Database

        secure_dsn = secure_postgres_url(admin_dsn, ca_file)

        # Check cluster privileges before applying any migration. Migration 0003
        # creates an isolated BYPASSRLS function-owner role and requires superuser.
        with connect(secure_dsn) as connection:
            is_superuser = connection.execute(
                "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            if not is_superuser or not is_superuser[0]:
                raise RuntimeError(
                    "The migration DSN must connect as a PostgreSQL superuser because "
                    "migration 0003 provisions the isolated BYPASSRLS function-owner role."
                )

        database = Database(
            secure_dsn,
            require_tls=True,
            ca_file=ca_file,
        )
        migration_results = database.apply_migrations()
        if not migration_results:
            raise RuntimeError(
                "Migration runner returned no results; aborting role provisioning."
            )

        with connect(secure_dsn) as connection:
            _require_safe_group(connection, "bankpropensity_web_runtime")
            _require_safe_group(connection, "bankpropensity_worker_runtime")
            for role in roles:
                _ensure_login_role(connection, sql, role)
    except Exception as exc:
        print(
            "Runtime-role provisioning failed: "
            f"{exc.__class__.__name__}: database changes were not reported as complete.",
            file=sys.stderr,
        )
        return 1

    print("Production PostgreSQL migrations applied.")
    print("Created or rotated the restricted web/worker login roles.")
    print("Web login: bankpropensity_web_login (bankpropensity_web_runtime only).")
    print("Worker login: bankpropensity_worker_login (bankpropensity_worker_runtime only).")
    print("No passwords or connection strings were written to output.")
    print("Verify role memberships before configuring the web and worker DSNs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
