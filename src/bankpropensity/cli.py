"""Administrative CLI for migrations, orgs, user provisioning, and maintenance."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any

from bankpropensity.auth import (
    EMAIL_RE,
    MIN_PASSWORD_LENGTH,
    VALID_ROLES,
    create_organization,
    provision_user,
)
from bankpropensity.db import Database


def _build_db() -> Database:
    data_root = Path(os.environ.get("BANKPROPENSITY_INSTANCE", Path.cwd() / "instance")).resolve()
    default_db_url = f"sqlite:///{(data_root / 'bankpropensity.db').as_posix()}"
    environment = os.environ.get("BANKPROPENSITY_ENV", "development").strip().lower()
    admin_url = os.environ.get("BANKPROPENSITY_ADMIN_DATABASE_URL", "").strip()
    if environment == "production" and not admin_url:
        raise RuntimeError(
            "Production administrative commands require BANKPROPENSITY_ADMIN_DATABASE_URL "
            "using a migration/provisioning role. Do not use the application runtime DSN."
        )
    return Database(
        admin_url or os.environ.get("BANKPROPENSITY_DATABASE_URL", default_db_url),
        require_tls=environment == "production",
        ca_file=os.environ.get("BANKPROPENSITY_POSTGRES_CA_FILE"),
    )


def _add_password_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--password-env",
        default=None,
        metavar="VARIABLE",
        help="Read password from this process environment variable.",
    )
    group.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read one password line from stdin (use a hidden PowerShell prompt).",
    )


def _read_password(args: Any, prompt: str) -> str | None:
    """Read a password without echoing it and handle Windows terminal cancellation."""
    if getattr(args, "password_env", None):
        password = os.environ.get(args.password_env, "")
        if not password:
            print(
                f"Password environment variable {args.password_env!r} is empty or unset.",
                file=sys.stderr,
            )
            return None
    elif getattr(args, "password_stdin", False):
        line = sys.stdin.readline()
        if line == "":
            print("No password was received on stdin.", file=sys.stderr)
            return None
        password = line.rstrip("\r\n")
    else:
        try:
            password = getpass.getpass(prompt)
        except (KeyboardInterrupt, EOFError):
            print(
                "\nPassword prompt was interrupted. In Windows PowerShell, retry using "
                "--password-stdin with Read-Host -AsSecureString. The setup was not completed.",
                file=sys.stderr,
            )
            return None

    if len(password) < MIN_PASSWORD_LENGTH:
        print(
            f"Password must contain at least {MIN_PASSWORD_LENGTH} characters. "
            "No account or organization was created.",
            file=sys.stderr,
        )
        return None
    return password


def _find_local_bootstrap_state(
    db: Database, email: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return the local-dev organization and an owner account already attached to it."""
    with db.transaction() as session:
        org = session.fetchone(
            "SELECT id, name, slug, created_at FROM organizations WHERE slug = ?",
            ("local-dev",),
        )
        if not org:
            return None, None
        user = session.fetchone(
            "SELECT u.id, u.email, u.display_name, m.role "
            "FROM users u JOIN memberships m ON m.user_id = u.id "
            "WHERE m.organization_id = ? AND lower(u.email) = ?",
            (str(org["id"]), email.strip().lower()),
        )
        return org, user


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bankpropensity-cli")
    sub = parser.add_subparsers(dest="command", required=True)

    migrate_p = sub.add_parser("migrate", help="Apply pending SQL database migrations.")
    migrate_p.add_argument("--dry-run", action="store_true")

    org_p = sub.add_parser("create-org", help="Create a tenant organization.")
    org_p.add_argument("--name", required=True)
    org_p.add_argument("--slug", default=None)

    user_p = sub.add_parser("provision-user", help="Provision a user inside an organization.")
    user_p.add_argument("--org-id", required=True)
    user_p.add_argument("--email", required=True)
    user_p.add_argument("--name", required=True)
    user_p.add_argument("--role", choices=VALID_ROLES, default="analyst")
    _add_password_arguments(user_p)

    boot_p = sub.add_parser(
        "bootstrap-dev",
        help="Run local migrations and create a local development org and owner account.",
    )
    boot_p.add_argument("--org-name", default="Local Dev Workspace")
    boot_p.add_argument("--email", default="admin@localhost.test")
    boot_p.add_argument("--name", default="Local Admin")
    _add_password_arguments(boot_p)

    sub.add_parser("purge-idempotency", help="Delete expired idempotency keys.")

    args = parser.parse_args(argv)
    db = _build_db()

    if args.command == "migrate":
        results = db.apply_migrations(dry_run=args.dry_run)
        print(json.dumps(results, indent=2))
        return 0

    if args.command == "create-org":
        org = create_organization(db, name=args.name, slug=args.slug)
        print(json.dumps(org, indent=2))
        return 0

    if args.command == "provision-user":
        password = _read_password(args, "Password (min 12 chars): ")
        if password is None:
            return 130 if not getattr(args, "password_env", None) and not getattr(
                args, "password_stdin", False
            ) else 1
        user = provision_user(
            db,
            organization_id=args.org_id,
            email=args.email,
            password=password,
            display_name=args.name,
            role=args.role,
        )
        print(json.dumps(user, indent=2))
        return 0

    if args.command == "bootstrap-dev":
        env = os.environ.get("BANKPROPENSITY_ENV", "development").strip().lower()
        if env == "production":
            print("bootstrap-dev is disabled in production.", file=sys.stderr)
            return 1

        # Apply schema first, then check for a previous successful bootstrap. This makes
        # rerunning the command safe after a terminal interruption or app restart.
        db.apply_migrations()
        org, existing_user = _find_local_bootstrap_state(db, args.email)
        if existing_user:
            if existing_user["role"] != "owner":
                print(
                    f"The local-dev account {args.email!r} exists but is not an owner. "
                    "Ask an existing owner to correct its role.",
                    file=sys.stderr,
                )
                return 1
            print(
                json.dumps(
                    {
                        "status": "already_initialized",
                        "organization": org,
                        "user": {
                            "email": existing_user["email"],
                            "display_name": existing_user["display_name"],
                            "role": existing_user["role"],
                        },
                    },
                    indent=2,
                )
            )
            return 0

        clean_email = args.email.strip().lower()
        if not EMAIL_RE.fullmatch(clean_email) or len(clean_email) > 320:
            print("Provide a valid email address.", file=sys.stderr)
            return 1

        # Check global email uniqueness before creating the organization, so a conflict
        # cannot leave an empty local-dev tenant behind.
        with db.transaction() as session:
            existing_email = session.fetchone(
                "SELECT id FROM users WHERE lower(email) = ?",
                (clean_email,),
            )
        if existing_email:
            print(
                f"An account for {args.email!r} already exists outside the local-dev "
                "workspace. Use provision-user with the intended organization instead.",
                file=sys.stderr,
            )
            return 1

        password = _read_password(args, "Choose local admin password (min 12 chars): ")
        if password is None:
            return 130 if not getattr(args, "password_env", None) and not getattr(
                args, "password_stdin", False
            ) else 1

        if org is None:
            org = create_organization(db, name=args.org_name, slug="local-dev")
        user = provision_user(
            db,
            organization_id=str(org["id"]),
            email=args.email,
            password=password,
            display_name=args.name,
            role="owner",
        )
        print(json.dumps({"organization": org, "user": user}, indent=2))
        return 0

    if args.command == "purge-idempotency":
        # Keep the migration/bootstrap CLI lightweight. Importing jobs at module load
        # pulls in pandas, SciPy and scikit-learn even when only SQL migrations are run.
        from bankpropensity.jobs import purge_expired_idempotency_keys

        deleted = purge_expired_idempotency_keys(db)
        print(json.dumps({"deleted_expired_keys": deleted}))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
