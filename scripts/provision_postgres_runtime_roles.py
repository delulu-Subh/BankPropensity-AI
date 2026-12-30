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


def _load_roles(
    environment: dict[str, str] | None = None,
    *,
    include_monitor: bool = False,
) -> tuple[RuntimeRole, ...]:
    values = os.environ if environment is None else environment
    web_password = values.get("BANKPROPENSITY_WEB_DB_PASSWORD", "")
    worker_password = values.get("BANKPROPENSITY_WORKER_DB_PASSWORD", "")
    if len(web_password) < 32 or len(worker_password) < 32:
        raise ValueError(
            "Set separate WEB and WORKER database passwords with at least 32 characters."
        )
    if web_password == worker_password:
        raise ValueError("Web and worker database passwords must be different.")
    roles = [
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
    ]
    if include_monitor:
        monitor_password = values.get("BANKPROPENSITY_MONITOR_DB_PASSWORD", "")
        if len(monitor_password) < 32:
            raise ValueError(
                "Set BANKPROPENSITY_MONITOR_DB_PASSWORD with at least 32 characters."
            )
        if monitor_password in {web_password, worker_password}:
            raise ValueError("Monitor, web and worker database passwords must be different.")
        roles.append(
            RuntimeRole(
                "bankpropensity_monitor_login",
                "bankpropensity_monitor_runtime",
                monitor_password,
            )
        )
    return tuple(roles)


def _migration_privilege_sufficient(
    *,
    is_superuser: bool,
    can_create_role: bool,
    managed_no_superuser: bool,
) -> bool:
    """Managed databases may use CREATEROLE; self-hosted bootstrap remains superuser-only."""
    if managed_no_superuser:
        return is_superuser or can_create_role
    return is_superuser


def _apply_migrations_with_profile(database: Any, *, managed_no_superuser: bool):
    """Apply migrations under the selected, narrowly scoped profile and restore env."""
    key = "BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE"
    previous = os.environ.get(key)
    if managed_no_superuser:
        os.environ[key] = "managed-no-superuser"
    else:
        os.environ.pop(key, None)
    try:
        return database.apply_migrations()
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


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
    parser.add_argument(
        "--include-monitor",
        action="store_true",
        help=(
            "Also provision the dedicated bankpropensity_monitor_login for "
            "scheduled drift monitoring."
        ),
    )
    parser.add_argument(
        "--managed-postgres-no-superuser",
        action="store_true",
        help=(
            "Use the managed PostgreSQL migration profile. Requires CREATEROLE and "
            "defers legacy superuser-only SQL to the scoped NOBYPASSRLS migration 0013."
        ),
    )
    args = parser.parse_args(argv)

    try:
        roles = _load_roles(include_monitor=args.include_monitor)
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
        profile = (
            "managed PostgreSQL without superuser"
            if args.managed_postgres_no_superuser
            else "self-hosted PostgreSQL superuser"
        )
        print(f"Migration profile: {profile}")
        print("Migrations will run before provisioning these restricted login roles:")
        for role in roles:
            print(f"  {role.login_name} -> {role.group_name}")
        print("Re-run with --apply from an operator shell to make the changes.")
        return 0

    try:
        from psycopg import connect, sql

        from bankpropensity.connection_security import secure_postgres_url
        from bankpropensity.db import Database

        secure_dsn = secure_postgres_url(admin_dsn, ca_file)

        # Render-managed PostgreSQL does not grant superuser. The managed profile
        # records checksums for 0003/0007 without running their superuser-only SQL,
        # then 0013 builds a scoped NOLOGIN/NOBYPASSRLS function owner with table RLS.
        with connect(secure_dsn) as connection:
            privileges = connection.execute(
                "SELECT rolsuper, rolcreaterole "
                "FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            if not privileges or not _migration_privilege_sufficient(
                is_superuser=bool(privileges[0]),
                can_create_role=bool(privileges[1]),
                managed_no_superuser=args.managed_postgres_no_superuser,
            ):
                if args.managed_postgres_no_superuser:
                    requirement = "CREATEROLE (or superuser)"
                else:
                    requirement = (
                        "superuser; use --managed-postgres-no-superuser "
                        "on managed PostgreSQL"
                    )
                raise RuntimeError(
                    f"The migration DSN requires {requirement} for runtime-role provisioning."
                )

        database = Database(
            secure_dsn,
            require_tls=True,
            ca_file=ca_file,
        )
        migration_results = _apply_migrations_with_profile(
            database,
            managed_no_superuser=args.managed_postgres_no_superuser,
        )
        if not migration_results:
            raise RuntimeError(
                "Migration runner returned no results; aborting role provisioning."
            )

        with connect(secure_dsn) as connection:
            _require_safe_group(connection, "bankpropensity_web_runtime")
            _require_safe_group(connection, "bankpropensity_worker_runtime")
            if args.include_monitor:
                _require_safe_group(connection, "bankpropensity_monitor_runtime")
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
    if args.managed_postgres_no_superuser:
        print("Managed profile: legacy 0003/0007 SQL deferred to scoped migration 0013.")
    print("Created or rotated the selected restricted PostgreSQL login roles.")
    for role in roles:
        print(f"Login: {role.login_name} ({role.group_name} only).")
    print("No passwords or connection strings were written to output.")
    print("Verify role memberships before configuring the web and worker DSNs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
