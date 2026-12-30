"""Authentication, RBAC, tenant isolation, and append-only audit logging."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any

from flask import abort, current_app, g, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from bankpropensity.db import Database, DbSession, json_dumps, utcnow_iso

VALID_ROLES = ("owner", "admin", "analyst", "viewer")
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"read", "export"}),
    "analyst": frozenset({"read", "export", "upload", "train", "score", "cancel_own_job"}),
    "admin": frozenset(
        {
            "read",
            "export",
            "upload",
            "train",
            "score",
            "cancel_any_job",
            "delete",
            "audit_read",
            "manage_models",
        }
    ),
    "owner": frozenset(
        {
            "read",
            "export",
            "upload",
            "train",
            "score",
            "cancel_any_job",
            "delete",
            "audit_read",
            "manage_members",
            "manage_models",
        }
    ),
}
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 12


class GuestWorkspaceRateLimitError(RuntimeError):
    """Raised when anonymous workspace creation exceeds its abuse-control budget."""


def hash_password(password: str) -> str:
    """Hash a password using memory-hard scrypt (stdlib OpenSSL via Werkzeug)."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    return generate_password_hash(password, method="scrypt", salt_length=16)


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash or not password:
        return False
    return check_password_hash(password_hash, password)


def hash_identifier_for_rate_limit(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()[:16]


def _api_error_response(code: int, message: str):
    return jsonify(
        {"error": message, "code": code, "request_id": getattr(g, "request_id", None)}
    ), code


def role_has_permission(role: str | None, permission: str) -> bool:
    if not role:
        return False
    return permission in ROLE_PERMISSIONS.get(role, frozenset())


def slugify_org(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    if len(slug) < 3:
        slug = f"org-{uuid.uuid4().hex[:8]}"
    slug = slug[:64].rstrip("-")
    return slug


def create_organization(db: Database, *, name: str, slug: str | None = None) -> dict[str, str]:
    clean_name = name.strip()
    if not 1 <= len(clean_name) <= 160:
        raise ValueError("Organization name must be between 1 and 160 characters.")
    final_slug = (slug or slugify_org(clean_name)).strip().lower()
    if not SLUG_RE.fullmatch(final_slug):
        raise ValueError("Organization slug must match ^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$.")
    org_id = str(uuid.uuid4())
    now = utcnow_iso()
    with db.transaction(org_id=org_id, immediate=True) as db_session:
        db_session.execute(
            "INSERT INTO organizations (id, name, slug, created_at) VALUES (?, ?, ?, ?)",
            (org_id, clean_name, final_slug, now),
        )
    return {"id": org_id, "name": clean_name, "slug": final_slug, "created_at": now}


def provision_user(
    db: Database,
    *,
    organization_id: str,
    email: str,
    password: str,
    display_name: str,
    role: str = "analyst",
) -> dict[str, str]:
    """Provision a user account and org membership explicitly (no open public signup)."""
    clean_email = email.strip().lower()
    if not EMAIL_RE.fullmatch(clean_email) or len(clean_email) > 320:
        raise ValueError("Provide a valid email address.")
    clean_name = display_name.strip()
    if not 1 <= len(clean_name) <= 160:
        raise ValueError("Display name must be between 1 and 160 characters.")
    if role not in VALID_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(VALID_ROLES)}.")
    password_hash = hash_password(password)
    user_id = str(uuid.uuid4())
    now = utcnow_iso()
    with db.transaction(org_id=organization_id, user_id=user_id, immediate=True) as db_session:
        org = db_session.fetchone(
            "SELECT id, disabled_at FROM organizations WHERE id = ?",
            (organization_id,),
        )
        if not org or org.get("disabled_at"):
            raise ValueError("Target organization does not exist or is disabled.")
        db_session.execute(
            "INSERT INTO users (id, email, password_hash, display_name, is_active, "
            "password_changed_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                clean_email,
                password_hash,
                clean_name,
                True if db.backend == "postgres" else 1,
                now,
                now,
            ),
        )
        db_session.execute(
            "INSERT INTO memberships (organization_id, user_id, role, created_at) "
            "VALUES (?, ?, ?, ?)",
            (organization_id, user_id, role, now),
        )
        record_audit_event(
            db_session,
            organization_id=organization_id,
            actor_user_id=None,
            action="user.provisioned",
            resource_type="user",
            resource_id=user_id,
            outcome="success",
            details={"role": role},
        )
    return {
        "id": user_id,
        "email": clean_email,
        "display_name": clean_name,
        "organization_id": organization_id,
        "role": role,
    }


def authenticate_user(
    db: Database,
    *,
    email: str,
    password: str,
    source_ip: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any] | None:
    """Verify credentials and return user + active membership without leaking which failed."""
    clean_email = email.strip().lower()
    if not clean_email or not password:
        return None
    # Constant-work dummy hash prevents timing oracle when email does not exist.
    dummy_hash = generate_password_hash(
        "dummy-timing-shield-password", method="scrypt", salt_length=16
    )

    with db.transaction() as db_session:
        if db.backend == "postgres":
            user = db_session.fetchone(
                "SELECT id, email, password_hash, display_name, is_active, password_changed_at "
                "FROM lookup_user_for_login(?)",
                (clean_email,),
            )
        else:
            user = db_session.fetchone(
                "SELECT id, email, password_hash, display_name, is_active, password_changed_at "
                "FROM users WHERE email = ?",
                (clean_email,),
            )
        if not user:
            check_password_hash(dummy_hash, password)
            return None
        password_ok = verify_password(str(user["password_hash"]), password)
        is_active = bool(user["is_active"])
        if db.backend == "postgres":
            db_session.execute(
                "SELECT set_config('app.current_user_id', %s, true)",
                (str(user["id"]),),
            )
        if not password_ok or not is_active:
            memberships = db_session.fetchall(
                "SELECT organization_id FROM memberships WHERE user_id = ? LIMIT 1",
                (str(user["id"]),),
            )
            if memberships:
                if db.backend == "postgres":
                    db_session.execute(
                        "SELECT set_config('app.current_org_id', %s, true)",
                        (str(memberships[0]["organization_id"]),),
                    )
                record_audit_event(
                    db_session,
                    organization_id=str(memberships[0]["organization_id"]),
                    actor_user_id=str(user["id"]),
                    action="auth.login_failed",
                    resource_type="session",
                    resource_id=None,
                    outcome="denied",
                    request_id=request_id,
                    source_ip=source_ip,
                    details={"reason": "inactive" if not is_active else "bad_credentials"},
                )
            return None

        session_row = db_session.fetchone(
            "SELECT session_version FROM users WHERE id = ?", (str(user["id"]),)
        )
        memberships = db_session.fetchall(
            "SELECT m.organization_id, m.role, "
            "o.name AS organization_name, o.slug AS organization_slug "
            "FROM memberships m JOIN organizations o ON o.id = m.organization_id "
            "WHERE m.user_id = ? AND o.disabled_at IS NULL "
            "ORDER BY m.created_at ASC",
            (str(user["id"]),),
        )
        if not memberships:
            return None

        active = memberships[0]
        if db.backend == "postgres":
            db_session.execute(
                "SELECT set_config('app.current_org_id', %s, true)",
                (str(active["organization_id"]),),
            )
        now = utcnow_iso()
        db_session.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (now, str(user["id"])),
        )
        record_audit_event(
            db_session,
            organization_id=str(active["organization_id"]),
            actor_user_id=str(user["id"]),
            action="auth.login_succeeded",
            resource_type="session",
            resource_id=None,
            outcome="success",
            request_id=request_id,
            source_ip=source_ip,
            details={"role": str(active["role"])},
        )
        return {
            "id": str(user["id"]),
            "email": str(user["email"]),
            "display_name": str(user["display_name"]),
            "password_changed_at": str(user["password_changed_at"]),
            "session_version": int((session_row or {}).get("session_version") or 1),
            "organization_id": str(active["organization_id"]),
            "organization_name": str(active["organization_name"]),
            "organization_slug": str(active["organization_slug"]),
            "role": str(active["role"]),
            "memberships": [
                {
                    "organization_id": str(m["organization_id"]),
                    "organization_name": str(m["organization_name"]),
                    "role": str(m["role"]),
                }
                for m in memberships
            ],
        }


def record_audit_event(
    db_session: DbSession,
    *,
    organization_id: str,
    actor_user_id: str | None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "success",
    request_id: str | None = None,
    source_ip: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Append an immutable audit record. Never pass passwords, tokens, or raw customer rows."""
    safe_details = {
        str(k): v
        for k, v in (details or {}).items()
        if str(k).lower() not in {"password", "password_hash", "token", "secret", "rows", "record"}
    }
    # Store a one-way identifier in a dedicated text column. PostgreSQL's legacy
    # source_ip column is inet and must remain NULL for hashed values.
    source_ip_hash = hashlib.sha256(source_ip.encode("utf-8")).hexdigest() if source_ip else None
    db_session.execute(
        "INSERT INTO audit_events "
        "(organization_id, actor_user_id, action, resource_type, resource_id, "
        "outcome, request_id, source_ip, source_ip_hash, details, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            organization_id,
            actor_user_id,
            action[:120],
            resource_type[:64],
            resource_id[:128] if resource_id else None,
            outcome if outcome in {"success", "denied", "failure"} else "failure",
            request_id[:64] if request_id else None,
            None,
            source_ip_hash,
            json_dumps(safe_details),
            utcnow_iso(),
        ),
    )


def load_authenticated_context(db: Database) -> dict[str, Any] | None:
    """Re-verify the logged-in user & active membership against the database on every request."""
    user_id = session.get("user_id")
    org_id = session.get("org_id")
    session_pw_changed = session.get("pw_changed_at")
    if not user_id or not org_id:
        return None
    with db.transaction(org_id=str(org_id), user_id=str(user_id)) as db_session:
        row = db_session.fetchone(
            "SELECT u.id, u.email, u.display_name, u.is_active, u.password_changed_at, "
            "u.session_version, m.organization_id, m.role, "
            "o.name AS organization_name, o.slug AS organization_slug, "
            "o.disabled_at "
            "FROM users u "
            "JOIN memberships m ON m.user_id = u.id "
            "JOIN organizations o ON o.id = m.organization_id "
            "WHERE u.id = ? AND m.organization_id = ?",
            (str(user_id), str(org_id)),
        )
    if not row or not bool(row["is_active"]) or row.get("disabled_at"):
        session.clear()
        return None
    # Invalidate sessions issued before a password change.
    if session_pw_changed and str(row["password_changed_at"]) != str(session_pw_changed):
        session.clear()
        return None
    session_version = session.get("session_version")
    if session_version is None or int(session_version) != int(row.get("session_version") or 1):
        session.clear()
        return None
    return {
        "user_id": str(row["id"]),
        "email": str(row["email"]),
        "display_name": str(row["display_name"]),
        "organization_id": str(row["organization_id"]),
        "organization_name": str(row["organization_name"]),
        "organization_slug": str(row["organization_slug"]),
        "role": str(row["role"]),
    }


def create_guest_workspace_context(
    db: Database, *, source_ip: str | None = None
) -> dict[str, Any]:
    """Create an isolated anonymous workspace for one signed browser session.

    The database-backed budget is deliberately independent of the browser cookie,
    so clearing cookies cannot reset guest-creation limits. This path is SQLite-only.
    """
    if db.backend != "sqlite":
        raise RuntimeError("Anonymous guest workspaces are supported only with SQLite.")

    organization_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    guest_key = uuid.uuid4().hex
    email = f"guest+{guest_key}@guest.bankpropensity.invalid"
    password_hash = hash_password(secrets.token_urlsafe(64))
    now = utcnow_iso()
    organization_name = "Private Guest Workspace"
    organization_slug = f"guest-{guest_key[:24]}"

    with db.transaction(org_id=organization_id, user_id=user_id, immediate=True) as s:
        window_start = (
            datetime.now(timezone.utc) - timedelta(hours=1)
        ).isoformat()
        global_count = int(
            s.scalar(
                "SELECT COUNT(*) FROM audit_events "
                "WHERE action = 'workspace.guest_created' AND created_at >= ?",
                (window_start,),
            ) or 0
        )
        if global_count >= 200:
            raise GuestWorkspaceRateLimitError(
                "The public demo has reached its guest-session capacity. Try again later."
            )
        if source_ip:
            source_ip_hash = hashlib.sha256(source_ip.encode("utf-8")).hexdigest()
            ip_count = int(
                s.scalar(
                    "SELECT COUNT(*) FROM audit_events "
                    "WHERE action = 'workspace.guest_created' AND source_ip_hash = ? "
                    "AND created_at >= ?",
                    (source_ip_hash, window_start),
                ) or 0
            )
            if ip_count >= 10:
                raise GuestWorkspaceRateLimitError(
                    "Too many new demo sessions were created from this network. Try again later."
                )
        s.execute(
            "INSERT INTO organizations (id, name, slug, created_at, last_activity_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (organization_id, organization_name, organization_slug, now, now),
        )
        s.execute(
            "INSERT INTO users (id, email, password_hash, display_name, is_active, "
            "password_changed_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, email, password_hash, "Guest", 1, now, now),
        )
        s.execute(
            "INSERT INTO memberships (organization_id, user_id, role, created_at) "
            "VALUES (?, ?, 'owner', ?)",
            (organization_id, user_id, now),
        )
        record_audit_event(
            s,
            organization_id=organization_id,
            actor_user_id=None,
            action="workspace.guest_created",
            resource_type="workspace",
            resource_id=organization_id,
            outcome="success",
            source_ip=source_ip,
        )

    return {
        "user_id": user_id,
        "email": email,
        "display_name": "Guest",
        "organization_id": organization_id,
        "organization_name": organization_name,
        "organization_slug": organization_slug,
        "role": "owner",
        "password_changed_at": now,
        "session_version": 1,
        "guest": True,
    }


def load_local_workspace_context(db: Database) -> dict[str, Any]:
    """Return a local SQLite workspace identity, provisioning a private owner if empty.

    This helper is intended only for loopback development mode. The request hook enforces
    that boundary; production and PostgreSQL deployments must use normal authentication.
    """
    if db.backend != "sqlite":
        raise RuntimeError("Automatic local workspace access is available only with SQLite.")

    with db.transaction(immediate=True) as s:
        row = s.fetchone(
            "SELECT u.id, u.email, u.display_name, m.organization_id, m.role, "
            "o.name AS organization_name, o.slug AS organization_slug "
            "FROM users u JOIN memberships m ON m.user_id = u.id "
            "JOIN organizations o ON o.id = m.organization_id "
            "WHERE u.is_active = 1 AND o.disabled_at IS NULL "
            "ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END, "
            "m.created_at ASC LIMIT 1"
        )
        if row is None:
            organization = s.fetchone(
                "SELECT id, name, slug, disabled_at FROM organizations WHERE slug = ?",
                ("local-dev",),
            )
            if organization and organization.get("disabled_at") is not None:
                raise RuntimeError(
                    "The local development organization is disabled; "
                    "an administrator must review it."
                )
            organization_id = (
                str(organization["id"]) if organization else str(uuid.uuid4())
            )
            user_id = str(uuid.uuid4())
            now = utcnow_iso()
            # The generated password is intentionally never returned or displayed. Local
            # access is granted by loopback-only request middleware, not this credential.
            password_hash = hash_password(secrets.token_urlsafe(48))
            if organization is None:
                s.execute(
                    "INSERT INTO organizations (id, name, slug, created_at) VALUES (?, ?, ?, ?)",
                    (organization_id, "Local Development Workspace", "local-dev", now),
                )
            local_email = f"local+{user_id}@localhost.invalid"
            s.execute(
                "INSERT INTO users (id, email, password_hash, display_name, is_active, "
                "password_changed_at, created_at) VALUES (?, ?, ?, ?, 1, ?, ?)",
                (user_id, local_email, password_hash, "Local Workspace", now, now),
            )
            s.execute(
                "INSERT INTO memberships (organization_id, user_id, role, created_at) "
                "VALUES (?, ?, 'owner', ?)",
                (organization_id, user_id, now),
            )
            record_audit_event(
                s,
                organization_id=organization_id,
                actor_user_id=None,
                action="local.workspace_bootstrapped",
                resource_type="organization",
                resource_id=organization_id,
                details={"mode": "loopback_sqlite"},
            )
            row = {
                "id": user_id,
                "email": local_email,
                "display_name": "Local Workspace",
                "organization_id": organization_id,
                "role": "owner",
                "organization_name": (
                    str(organization["name"]) if organization else "Local Development Workspace"
                ),
                "organization_slug": (str(organization["slug"]) if organization else "local-dev"),
            }

    return {
        "user_id": str(row["id"]),
        "email": str(row["email"]),
        "display_name": str(row["display_name"]),
        "organization_id": str(row["organization_id"]),
        "organization_name": str(row["organization_name"]),
        "organization_slug": str(row["organization_slug"]),
        "role": str(row["role"]),
        "local_auto_auth": True,
    }


def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if getattr(g, "user", None) is None:
            if request.path.startswith("/api/"):
                return _api_error_response(401, "Authentication is required.")
            next_target = request.full_path.rstrip("?") if request.method == "GET" else ""
            if next_target and next_target.startswith("/") and not next_target.startswith("//"):
                return redirect(url_for("main.login", next=next_target))
            return redirect(url_for("main.login"))
        return view(*args, **kwargs)

    return wrapped


def require_permission(permission: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorator(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            user = getattr(g, "user", None)
            if user is None:
                if request.path.startswith("/api/"):
                    return _api_error_response(401, "Authentication is required.")
                return redirect(url_for("main.login"))
            if not role_has_permission(user.get("role"), permission):
                try:
                    db: Database = current_app.extensions["db"]
                    with db.transaction(
                        org_id=user["organization_id"], user_id=user["user_id"]
                    ) as s:
                        record_audit_event(
                            s,
                            organization_id=user["organization_id"],
                            actor_user_id=user["user_id"],
                            action="authz.permission_denied",
                            resource_type="endpoint",
                            resource_id=request.endpoint,
                            outcome="denied",
                            request_id=getattr(g, "request_id", None),
                            source_ip=request.remote_addr,
                            details={"required_permission": permission, "role": user.get("role")},
                        )
                except Exception:
                    current_app.logger.exception("Failed recording permission denial audit event.")
                abort(403, description="You do not have permission to perform this action.")
            return view(*args, **kwargs)

        return wrapped

    return decorator
