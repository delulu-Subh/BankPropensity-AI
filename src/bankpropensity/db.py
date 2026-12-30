"""Database abstraction supporting SQLite (local/dev/test) and PostgreSQL (production RLS)."""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import sqlite3
import sys
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bankpropensity.connection_security import secure_postgres_url


def _migration_progress(message: str) -> None:
    """Emit optional, low-volume migration progress to stderr for deployment logs."""
    enabled = os.environ.get("BANKPROPENSITY_MIGRATION_PROGRESS", "").strip().lower()
    if enabled in {"1", "true", "yes", "on"}:
        print(f"[bankpropensity.migrations] {message}", file=sys.stderr, flush=True)


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_migrations_root() -> Path:
    """Locate migrations in editable installs and production containers.

    Wheels do not automatically include the repository-level ``migrations`` folder.
    Deployments can set BANKPROPENSITY_MIGRATIONS_DIR explicitly; otherwise we check
    the current working directory first (the Docker image uses /app) and then the
    source-checkout root.
    """
    configured = os.environ.get("BANKPROPENSITY_MIGRATIONS_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()

    package_root = Path(__file__).resolve().parent / "migrations"
    source_tree_root = Path(__file__).resolve().parents[2] / "migrations"
    candidates = (
        source_tree_root,
        package_root,
        Path.cwd() / "migrations",
    )
    for candidate in candidates:
        if (candidate / "sqlite").is_dir() or (candidate / "postgres").is_dir():
            return candidate.resolve()
    return candidates[0].resolve()


class MigrationError(RuntimeError):
    """Raised when applying or verifying database migrations fails."""


class DatabaseUnavailableError(RuntimeError):
    """Raised when PostgreSQL connectivity or the bounded connection pool is unavailable."""


MANAGED_POSTGRES_MIGRATION_PROFILE = "managed-no-superuser"
MANAGED_POSTGRES_DEFERRED_MIGRATIONS = frozenset(
    {"0003_security_definer_role", "0007_web_worker_identity_privileges"}
)


def _should_defer_managed_postgres_migration(
    backend: str,
    version: str,
    profile: str,
) -> bool:
    """Defer legacy superuser-only migrations to the scoped 0013 replacement."""
    if profile not in {"", MANAGED_POSTGRES_MIGRATION_PROFILE}:
        raise MigrationError("Unknown BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE.")
    return (
        backend == "postgres"
        and profile == MANAGED_POSTGRES_MIGRATION_PROFILE
        and version in MANAGED_POSTGRES_DEFERRED_MIGRATIONS
    )


def _bounded_pool_sizes(pool_min_size: int, pool_max_size: int) -> tuple[int, int]:
    """Clamp PostgreSQL connection-pool sizing to a conservative hard ceiling."""
    minimum = max(1, min(int(pool_min_size), 64))
    maximum = max(minimum, min(max(1, int(pool_max_size)), 64))
    return minimum, maximum


def _is_database_unavailable(error: Exception) -> bool:
    error_type = type(error)
    if error_type.__module__.startswith("psycopg_pool") and error_type.__name__ in {
        "PoolTimeout",
        "PoolClosed",
    }:
        return True
    if error_type.__module__.startswith("psycopg"):
        try:
            import psycopg
        except ImportError:
            return False
        return isinstance(error, (psycopg.OperationalError, psycopg.InterfaceError))
    return False


class DbSession:
    """Thin parameterized query wrapper shared by SQLite and PostgreSQL backends."""

    def __init__(self, backend: str, conn: Any) -> None:
        self.backend = backend
        self.conn = conn

    def _sql(self, query: str) -> str:
        if self.backend == "postgres":
            return query.replace("?", "%s")
        return query

    def execute(self, query: str, params: Sequence[Any] = ()) -> Any:
        sql = self._sql(query)
        if self.backend == "sqlite":
            return self.conn.execute(sql, tuple(params))
        cursor = self.conn.cursor()
        cursor.execute(sql, tuple(params))
        return cursor

    @staticmethod
    def _plain(value: Any) -> Any:
        """Normalize driver-specific values before templates/API code consume rows."""
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, uuid.UUID):
            return str(value)
        return value

    def _row_dict(self, columns: Sequence[str], row: Sequence[Any]) -> dict[str, Any]:
        return {column: self._plain(value) for column, value in zip(columns, row, strict=True)}

    def fetchone(self, query: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        cursor = self.execute(query, params)
        row = cursor.fetchone()
        if row is None:
            return None
        columns = [desc[0] for desc in cursor.description]
        return self._row_dict(columns, row)

    def fetchall(self, query: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        cursor = self.execute(query, params)
        rows = cursor.fetchall()
        if not rows:
            return []
        columns = [desc[0] for desc in cursor.description]
        return [self._row_dict(columns, row) for row in rows]

    def scalar(self, query: str, params: Sequence[Any] = ()) -> Any:
        cursor = self.execute(query, params)
        row = cursor.fetchone()
        if row is None:
            return None
        return row[0]


def _parse_sqlite_path(url: str) -> str:
    if url == "sqlite:///:memory:":
        return ":memory:"
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///") :]
    if url.startswith("sqlite://"):
        return url[len("sqlite://") :]
    raise ValueError(f"Unsupported SQLite URL: {url}")


class Database:
    """Dual-backend database manager with tenant-context enforcement on PostgreSQL."""

    def __init__(
        self,
        url: str,
        *,
        pool_min_size: int = 1,
        pool_max_size: int = 10,
        require_tls: bool = False,
        ca_file: str | None = None,
    ) -> None:
        if require_tls and url.lower().startswith(("postgresql://", "postgres://")):
            url = secure_postgres_url(url, ca_file)
        self.url = url
        self._postgres_pool: Any | None = None
        lowered = url.lower()
        if lowered.startswith(("postgresql://", "postgres://")):
            self.backend = "postgres"
            try:
                from psycopg_pool import ConnectionPool
            except ImportError:
                # Lightweight development/test installations can still construct a Database;
                # production app startup explicitly requires the pool extra.
                self._postgres_pool = None
            else:
                minimum, maximum = _bounded_pool_sizes(pool_min_size, pool_max_size)
                self._postgres_pool = ConnectionPool(
                    conninfo=url,
                    min_size=minimum,
                    max_size=maximum,
                    timeout=10.0,
                    kwargs={"connect_timeout": 5},
                    open=False,
                )
                self._postgres_pool.open(wait=True, timeout=10.0)
                atexit.register(self.close)
        elif lowered.startswith("sqlite://"):
            self.backend = "sqlite"
            sqlite_path = _parse_sqlite_path(url)
            self._sqlite_memory_uri: str | None = None
            self._sqlite_memory_keeper: sqlite3.Connection | None = None
            if sqlite_path == ":memory:":
                # Each transaction opens a fresh connection. Use a named shared-memory
                # database and retain an anchor connection so migrations and later
                # transactions see the same schema/data.
                self._sqlite_memory_uri = (
                    f"file:bankpropensity_{uuid.uuid4().hex}?mode=memory&cache=shared"
                )
                self._sqlite_memory_keeper = sqlite3.connect(
                    self._sqlite_memory_uri, uri=True, timeout=30.0, isolation_level=None
                )
                self._sqlite_memory_keeper.execute("PRAGMA foreign_keys = ON")
                self._sqlite_memory_keeper.execute("PRAGMA busy_timeout = 30000")
                self._sqlite_memory_keeper.row_factory = sqlite3.Row
            else:
                Path(sqlite_path).parent.mkdir(parents=True, exist_ok=True)
        else:
            raise ValueError(
                "Unsupported database URL scheme. Use postgresql:// (production) "
                "or sqlite:/// (local development/testing)."
            )

    def _connect_sqlite(self) -> sqlite3.Connection:
        path = self._sqlite_memory_uri or _parse_sqlite_path(self.url)
        conn = sqlite3.connect(
            path,
            uri=path.startswith("file:"),
            timeout=30.0,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        if path != ":memory:" and not path.startswith("file:"):
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def _connect_postgres(self) -> Any:
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL backend requires psycopg. Install with: pip install '.[prod]'"
            ) from exc
        return psycopg.connect(self.url, autocommit=False, connect_timeout=5)

    @contextmanager
    def transaction(
        self,
        *,
        org_id: str | None = None,
        user_id: str | None = None,
        immediate: bool = False,
    ) -> Iterator[DbSession]:
        """Open an ACID transaction, setting PostgreSQL RLS tenant/user context safely."""
        if self.backend == "sqlite":
            conn = self._connect_sqlite()
            try:
                conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
                session = DbSession("sqlite", conn)
                yield session
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        else:
            try:
                if self._postgres_pool is not None:
                    with self._postgres_pool.connection(timeout=5.0) as conn:
                        with self._run_postgres_transaction(
                            conn, org_id=org_id, user_id=user_id
                        ) as session:
                            yield session
                else:
                    conn = self._connect_postgres()
                    try:
                        with self._run_postgres_transaction(
                            conn, org_id=org_id, user_id=user_id
                        ) as session:
                            yield session
                    finally:
                        conn.close()
            except Exception as exc:
                if _is_database_unavailable(exc):
                    raise DatabaseUnavailableError(
                        "The database is temporarily unavailable."
                    ) from exc
                raise

    @staticmethod
    @contextmanager
    def _run_postgres_transaction(
        conn: Any, *, org_id: str | None, user_id: str | None
    ) -> Iterator[DbSession]:
        try:
            session = DbSession("postgres", conn)
            # Always reset/set transaction-local context so pooled connections cannot leak tenants.
            session.execute(
                "SELECT set_config('app.current_org_id', %s, true)", (org_id or "",)
            )
            session.execute(
                "SELECT set_config('app.current_user_id', %s, true)", (user_id or "",)
            )
            yield session
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def close(self) -> None:
        """Close the process-local PostgreSQL pool during orderly shutdown."""
        if self._postgres_pool is not None:
            self._postgres_pool.close(timeout=5.0)
            self._postgres_pool = None

    @property
    def uses_postgres_pool(self) -> bool:
        return self._postgres_pool is not None

    def ping(self) -> bool:
        """Fast connectivity probe for readiness endpoints."""
        with self.transaction() as session:
            result = session.scalar("SELECT 1")
            return result == 1

    def check_migrations_applied(self, migrations_root: Path | None = None) -> list[str]:
        """Return list of pending migration version names without modifying state."""
        root = (migrations_root or default_migrations_root()) / self.backend
        if not root.is_dir():
            raise MigrationError(f"Migrations directory does not exist: {root}")
        available = sorted(path.stem for path in root.glob("*.sql"))
        if not available:
            raise MigrationError(f"No SQL migration files found in: {root}")
        try:
            with self.transaction() as session:
                rows = session.fetchall("SELECT version FROM schema_migrations")
            applied = {str(row["version"]) for row in rows}
        except Exception:
            return available
        return [version for version in available if version not in applied]

    def apply_migrations(
        self,
        migrations_root: Path | None = None,
        *,
        dry_run: bool = False,
    ) -> list[dict[str, str]]:
        """Apply pending SQL migrations transactionally with SHA-256 drift detection."""
        root = (migrations_root or default_migrations_root()) / self.backend
        if not root.is_dir():
            raise MigrationError(f"Migrations directory does not exist: {root}")

        files = sorted(root.glob("*.sql"))
        if not files:
            raise MigrationError(f"No SQL migration files found in: {root}")

        _migration_progress(
            f"starting {self.backend} migration check; {len(files)} migration files found"
        )
        results: list[dict[str, str]] = []
        migration_profile = os.environ.get(
            "BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE", ""
        ).strip().lower()
        if migration_profile not in {"", MANAGED_POSTGRES_MIGRATION_PROFILE}:
            raise MigrationError(
                "BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE is not supported."
            )
        # Check existing migrations table if present.
        applied_map: dict[str, str] = {}
        try:
            with self.transaction() as session:
                rows = session.fetchall("SELECT version, checksum_sha256 FROM schema_migrations")
                applied_map = {str(row["version"]): str(row["checksum_sha256"]) for row in rows}
        except Exception:
            applied_map = {}

        for path in files:
            version = path.stem
            _migration_progress(f"checking {version}")
            sql_text = path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql_text.encode("utf-8")).hexdigest()
            if version in applied_map:
                if applied_map[version] != checksum:
                    raise MigrationError(
                        f"Checksum mismatch for already-applied migration '{version}'. "
                        "Never edit applied migrations; add a new migration file instead."
                    )
                results.append(
                    {"version": version, "status": "already_applied", "checksum": checksum}
                )
                _migration_progress(f"{version}: already applied")
                continue

            if _should_defer_managed_postgres_migration(
                self.backend,
                version,
                migration_profile,
            ):
                if dry_run:
                    results.append(
                        {
                            "version": version,
                            "status": "would_defer_to_0013",
                            "checksum": checksum,
                        }
                    )
                    continue
                conn = self._connect_postgres()
                try:
                    with conn.cursor() as cursor:
                        cursor.execute(
                            "INSERT INTO schema_migrations "
                            "(version, checksum_sha256, applied_at) VALUES (%s, %s, %s)",
                            (version, checksum, utcnow_iso()),
                        )
                    conn.commit()
                except Exception as exc:
                    conn.rollback()
                    raise MigrationError(
                        f"Could not record deferred managed migration '{version}': {exc}"
                    ) from exc
                finally:
                    conn.close()
                results.append(
                    {
                        "version": version,
                        "status": "deferred_to_managed_0013",
                        "checksum": checksum,
                    }
                )
                continue

            if dry_run:
                results.append({"version": version, "status": "would_apply", "checksum": checksum})
                continue

            if self.backend == "sqlite":
                conn = self._connect_sqlite()
                try:
                    # Migration SQL uses idempotent DDL (IF NOT EXISTS). SQLite's
                    # executescript commits any pending transaction implicitly, so
                    # record schema_migrations immediately after successful execution.
                    conn.executescript(sql_text)
                    conn.execute(
                        "INSERT INTO schema_migrations (version, checksum_sha256, applied_at) "
                        "VALUES (?, ?, ?)",
                        (version, checksum, utcnow_iso()),
                    )
                except Exception as exc:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise MigrationError(f"Failed applying migration '{version}': {exc}") from exc
                finally:
                    conn.close()
            else:
                conn = self._connect_postgres()
                try:
                    with conn.cursor() as cursor:
                        cursor.execute(sql_text)
                        cursor.execute(
                            "INSERT INTO schema_migrations (version, checksum_sha256, applied_at) "
                            "VALUES (%s, %s, %s)",
                            (version, checksum, utcnow_iso()),
                        )
                    conn.commit()
                except Exception as exc:
                    conn.rollback()
                    raise MigrationError(f"Failed applying migration '{version}': {exc}") from exc
                finally:
                    conn.close()

            results.append({"version": version, "status": "applied", "checksum": checksum})
            _migration_progress(f"{version}: applied")
        if not dry_run:
            # Managed migration 0013 performs the one-time audit privacy backfill
            # within its migration transaction as the table owner, restoring FORCE
            # ROW LEVEL SECURITY before commit. No runtime role performs this update.
            managed_postgres = (
                self.backend == "postgres"
                and migration_profile == MANAGED_POSTGRES_MIGRATION_PROFILE
            )
            if not managed_postgres:
                _migration_progress("backfilling legacy audit source IP values")
                backfilled = self._backfill_legacy_source_ip_hashes()
                _migration_progress(f"audit source IP backfill complete; rows={backfilled}")
        _migration_progress("migration check complete")
        return results

    def _backfill_legacy_source_ip_hashes(self) -> int:
        """Hash historical audit IP values and clear the legacy raw-IP column."""
        try:
            with self.transaction(immediate=self.backend == "sqlite") as session:
                if self.backend == "sqlite":
                    # SQLite enforces audit append-only semantics with a trigger. The
                    # controlled privacy backfill is the sole migration-time exception;
                    # recreate the trigger before committing the transaction.
                    session.execute("DROP TRIGGER IF EXISTS audit_events_no_update")
                rows = session.fetchall(
                    "SELECT id, source_ip FROM audit_events WHERE source_ip IS NOT NULL"
                )
                for row in rows:
                    source_ip_hash = hashlib.sha256(
                        str(row["source_ip"]).encode("utf-8")
                    ).hexdigest()
                    session.execute(
                        "UPDATE audit_events SET source_ip = NULL, source_ip_hash = ? "
                        "WHERE id = ?",
                        (source_ip_hash, row["id"]),
                    )
                if self.backend == "sqlite":
                    session.execute(
                        "CREATE TRIGGER IF NOT EXISTS audit_events_no_update "
                        "BEFORE UPDATE ON audit_events BEGIN "
                        "SELECT RAISE(ABORT, 'audit_events is append-only'); END"
                    )
            return len(rows)
        except Exception as exc:
            raise MigrationError(
                "Could not hash and clear historical audit source IP values after migrations."
            ) from exc


def validate_postgres_runtime_role(db: Database, *, worker: bool) -> None:
    """Fail closed unless a production process uses its intended least-privilege role."""
    if db.backend != "postgres":
        raise RuntimeError("Production runtime roles require PostgreSQL.")

    try:
        with db.transaction() as session:
            role = session.fetchone(
                "SELECT current_user AS role_name, r.rolsuper, r.rolbypassrls, "
                "r.rolcanlogin, r.rolinherit, "
                "pg_has_role(current_user, 'bankpropensity_runtime', 'MEMBER') AS runtime_member, "
                "pg_has_role(current_user, 'bankpropensity_web_runtime', 'MEMBER') AS web_member, "
                "pg_has_role(current_user, 'bankpropensity_worker_runtime', 'MEMBER') "
                "AS worker_member, "
                "pg_has_role(current_user, 'bankpropensity_definer', 'MEMBER') AS definer_member, "
                "has_function_privilege(current_user, 'lookup_user_for_login(citext)', "
                "'EXECUTE') AS can_lookup_login, "
                "has_function_privilege(current_user, 'claim_next_queued_job(text)', "
                "'EXECUTE') AS can_claim, "
                "has_function_privilege(current_user, 'reclaim_stale_jobs(integer)', "
                "'EXECUTE') AS can_reclaim, "
                "has_function_privilege(current_user, 'purge_expired_idempotency_keys(integer)', "
                "'EXECUTE') AS can_purge, "
                "has_schema_privilege(current_user, 'public', 'CREATE') AS can_create_public, "
                "has_table_privilege(current_user, 'organizations', 'SELECT') "
                "AS can_read_organizations, "
                "has_table_privilege(current_user, 'memberships', 'SELECT') "
                "AS can_read_memberships, "
                "has_table_privilege(current_user, 'users', 'SELECT') AS can_read_all_users, "
                "has_column_privilege(current_user, 'users', 'id', 'SELECT') AS can_read_user_id, "
                "has_column_privilege(current_user, 'users', 'email', 'SELECT') "
                "AS can_read_user_email, "
                "has_column_privilege(current_user, 'users', 'display_name', 'SELECT') "
                "AS can_read_user_name, "
                "has_column_privilege(current_user, 'users', 'is_active', 'SELECT') "
                "AS can_read_user_active, "
                "has_column_privilege(current_user, 'users', 'password_changed_at', 'SELECT') "
                "AS can_read_password_changed_at, "
                "has_column_privilege(current_user, 'users', 'session_version', 'SELECT') "
                "AS can_read_session_version, "
                "has_column_privilege(current_user, 'users', 'password_hash', 'SELECT') "
                "AS can_read_password_hash, "
                "EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname='public' AND c.relname IN ('organizations','users','memberships',"
                "'datasets','model_runs','jobs','job_outbox','idempotency_keys','audit_events') "
                "AND c.relowner=r.oid) AS owns_tenant_tables "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
            rls = session.fetchone(
                "SELECT COUNT(*) AS total, "
                "COUNT(*) FILTER (WHERE c.relrowsecurity AND c.relforcerowsecurity) AS protected "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r','p') "
                "AND c.relname IN ('organizations','users','memberships','datasets',"
                "'model_runs','jobs','job_outbox','idempotency_keys','audit_events')"
            )
    except Exception as exc:
        process = "worker" if worker else "web"
        raise RuntimeError(
            f"Could not validate the production PostgreSQL {process} role. "
            "Apply the complete PostgreSQL migration set and configure the dedicated "
            "restricted login."
        ) from exc

    process = "worker" if worker else "web"
    if not role:
        raise RuntimeError(f"The production PostgreSQL {process} login was not found in pg_roles.")
    if bool(role["rolsuper"]) or bool(role["rolbypassrls"]):
        raise RuntimeError(
            f"The production PostgreSQL {process} login must be NOSUPERUSER and NOBYPASSRLS."
        )
    if not bool(role["rolcanlogin"]) or not bool(role["rolinherit"]):
        raise RuntimeError(
            f"The production PostgreSQL {process} login must have LOGIN and INHERIT enabled."
        )
    if not bool(role["runtime_member"]):
        raise RuntimeError(
            f"The production PostgreSQL {process} login must inherit bankpropensity_runtime."
        )
    if bool(role["can_create_public"]):
        raise RuntimeError(
            f"The production PostgreSQL {process} login must not have CREATE on schema public."
        )
    if bool(role["definer_member"]) or bool(role["owns_tenant_tables"]):
        raise RuntimeError(
            f"The production PostgreSQL {process} login must not own tenant tables "
            "or inherit bankpropensity_definer."
        )
    if not rls or int(rls["total"] or 0) != 9 or int(rls["protected"] or 0) != 9:
        raise RuntimeError(
            "Production PostgreSQL requires ENABLE ROW LEVEL SECURITY and "
            "FORCE ROW LEVEL SECURITY on all nine tenant tables."
        )

    if worker:
        if (
            not bool(role["worker_member"])
            or bool(role["web_member"])
            or not bool(role["can_claim"])
            or not bool(role["can_reclaim"])
            or bool(role["can_purge"])
            or bool(role["can_lookup_login"])
            or bool(role["can_read_organizations"])
            or bool(role["can_read_memberships"])
            or any(
                bool(role[key])
                for key in (
                    "can_read_all_users",
                    "can_read_user_id",
                    "can_read_user_email",
                    "can_read_user_name",
                    "can_read_user_active",
                    "can_read_password_changed_at",
                    "can_read_session_version",
                    "can_read_password_hash",
                )
            )
        ):
            raise RuntimeError(
                "The production worker login must inherit worker/runtime job privileges only; "
                "it must not inherit web identity access or user-login/password-hash privileges."
            )
    else:
        if (
            not bool(role["web_member"])
            or bool(role["worker_member"])
            or not bool(role["can_lookup_login"])
            or not bool(role["can_read_organizations"])
            or not bool(role["can_read_memberships"])
            or bool(role["can_read_all_users"])
            or bool(role["can_read_password_hash"])
            or any(
                not bool(role[key])
                for key in (
                    "can_read_user_id",
                    "can_read_user_email",
                    "can_read_user_name",
                    "can_read_user_active",
                    "can_read_password_changed_at",
                    "can_read_session_version",
                )
            )
            or any(bool(role[key]) for key in ("can_claim", "can_reclaim", "can_purge"))
        ):
            raise RuntimeError(
                "The production web login must inherit bankpropensity_web_runtime, "
                "read only the required non-secret user columns, and lack global "
                "queue-maintenance privileges."
            )


def validate_postgres_monitor_role(db: Database) -> None:
    """Fail closed unless a scheduled drift-monitor process uses its narrow DB identity."""
    if db.backend != "postgres":
        raise RuntimeError("Production drift monitoring requires PostgreSQL.")

    try:
        with db.transaction() as session:
            role = session.fetchone(
                "SELECT current_user AS role_name, r.rolsuper, r.rolbypassrls, "
                "r.rolcanlogin, r.rolinherit, "
                "pg_has_role(current_user, 'bankpropensity_monitor_runtime', 'MEMBER') "
                "AS monitor_member, "
                "pg_has_role(current_user, 'bankpropensity_runtime', 'MEMBER') AS runtime_member, "
                "pg_has_role(current_user, 'bankpropensity_web_runtime', 'MEMBER') AS web_member, "
                "pg_has_role(current_user, 'bankpropensity_worker_runtime', 'MEMBER') "
                "AS worker_member, "
                "pg_has_role(current_user, 'bankpropensity_definer', 'MEMBER') AS definer_member, "
                "has_schema_privilege(current_user, 'public', 'CREATE') AS can_create_public, "
                "has_table_privilege(current_user, 'datasets', 'SELECT') AS can_read_datasets, "
                "has_table_privilege(current_user, 'model_runs', 'SELECT') AS can_read_models, "
                "has_table_privilege(current_user, 'model_registry_versions', 'SELECT') "
                "AS can_read_registry, "
                "has_table_privilege(current_user, 'model_drift_monitor_runs', 'SELECT') "
                "AS can_read_monitor_runs, "
                "has_table_privilege(current_user, 'model_drift_monitor_runs', 'INSERT') "
                "AS can_insert_monitor_runs, "
                "has_table_privilege(current_user, 'model_drift_monitor_runs', 'UPDATE') "
                "AS can_update_monitor_runs, "
                "has_table_privilege(current_user, 'model_drift_alert_outbox', 'SELECT') "
                "AS can_read_alert_outbox, "
                "has_table_privilege(current_user, 'model_drift_alert_outbox', 'INSERT') "
                "AS can_insert_alert_outbox, "
                "has_table_privilege(current_user, 'model_drift_alert_outbox', 'UPDATE') "
                "AS can_update_alert_outbox, "
                "has_table_privilege(current_user, 'audit_events', 'INSERT') AS can_insert_audit, "
                "has_sequence_privilege(current_user, 'public.audit_events_id_seq', 'USAGE') "
                "AS can_use_audit_sequence, "
                "has_table_privilege(current_user, 'audit_events', 'SELECT') AS can_read_audit, "
                "has_table_privilege(current_user, 'organizations', 'SELECT') "
                "AS can_read_organizations, "
                "has_table_privilege(current_user, 'memberships', 'SELECT') "
                "AS can_read_memberships, "
                "has_table_privilege(current_user, 'users', 'SELECT') AS can_read_users, "
                "has_table_privilege(current_user, 'jobs', 'SELECT') AS can_read_jobs, "
                "has_table_privilege(current_user, 'job_outbox', 'SELECT') AS can_read_job_outbox, "
                "has_table_privilege(current_user, 'idempotency_keys', 'SELECT') "
                "AS can_read_idempotency, "
                "has_function_privilege(current_user, 'lookup_user_for_login(citext)', 'EXECUTE') "
                "AS can_lookup_login, "
                "has_function_privilege(current_user, 'claim_next_queued_job(text)', 'EXECUTE') "
                "AS can_claim, "
                "EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname='public' AND c.relname IN ('organizations','users','memberships',"
                "'datasets','model_runs','jobs','job_outbox','idempotency_keys','audit_events',"
                "'model_registry_versions','model_drift_monitor_runs','model_drift_alert_outbox') "
                "AND c.relowner=r.oid) AS owns_tenant_tables "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
            rls = session.fetchone(
                "SELECT COUNT(*) AS total, "
                "COUNT(*) FILTER (WHERE c.relrowsecurity AND c.relforcerowsecurity) AS protected "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r','p') "
                "AND c.relname IN ('datasets','model_runs','model_registry_versions',"
                "'model_drift_monitor_runs','model_drift_alert_outbox','audit_events')"
            )
    except Exception as exc:
        raise RuntimeError(
            "Could not validate the production PostgreSQL monitor role. "
            "Apply migration 0017 and configure a dedicated monitor login."
        ) from exc

    if not role:
        raise RuntimeError("The production PostgreSQL monitor login was not found.")
    if bool(role["rolsuper"]) or bool(role["rolbypassrls"]):
        raise RuntimeError("The production monitor login must be NOSUPERUSER and NOBYPASSRLS.")
    if not bool(role["rolcanlogin"]) or not bool(role["rolinherit"]):
        raise RuntimeError("The production monitor login must have LOGIN and INHERIT enabled.")
    if (
        not bool(role["monitor_member"])
        or bool(role["runtime_member"])
        or bool(role["web_member"])
        or bool(role["worker_member"])
        or bool(role["definer_member"])
    ):
        raise RuntimeError(
            "The monitor login must inherit only bankpropensity_monitor_runtime; "
            "web, worker, shared-runtime and definer memberships are forbidden."
        )
    if bool(role["can_create_public"]) or bool(role["owns_tenant_tables"]):
        raise RuntimeError("The monitor login must not create in public or own tenant tables.")

    required = (
        "can_read_datasets",
        "can_read_models",
        "can_read_registry",
        "can_read_monitor_runs",
        "can_insert_monitor_runs",
        "can_update_monitor_runs",
        "can_read_alert_outbox",
        "can_insert_alert_outbox",
        "can_update_alert_outbox",
        "can_insert_audit",
        "can_use_audit_sequence",
    )
    if any(not bool(role[key]) for key in required):
        raise RuntimeError(
            "The monitor role lacks required dataset/model/registry read or "
            "monitor-report/audit insert and sequence privileges."
        )
    forbidden = (
        "can_read_audit",
        "can_read_organizations",
        "can_read_memberships",
        "can_read_users",
        "can_read_jobs",
        "can_read_job_outbox",
        "can_read_idempotency",
        "can_lookup_login",
        "can_claim",
    )
    if any(bool(role[key]) for key in forbidden):
        raise RuntimeError(
            "The monitor role has privileges outside its scheduled drift-monitor scope."
        )
    if not rls or int(rls["total"] or 0) != 6 or int(rls["protected"] or 0) != 6:
        raise RuntimeError(
            "Production monitoring requires ENABLE and FORCE ROW LEVEL SECURITY "
            "on datasets, models, registry, monitor reports and audit events."
        )


def json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def json_loads(raw: Any, default: Any = None) -> Any:
    if raw is None:
        return {} if default is None else default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {} if default is None else default
