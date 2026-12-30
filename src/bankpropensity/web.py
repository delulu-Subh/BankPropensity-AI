"""Flask web application for BankPropensity AI with auth, RBAC, tenant isolation, and jobs."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pandas as pd
from flask import (
    Blueprint,
    Flask,
    Response,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix

from bankpropensity.artifacts import (
    ArtifactIntegrityError,
    is_placeholder_secret,
    resolve_signing_key,
)
from bankpropensity.auth import (
    GuestWorkspaceRateLimitError,
    authenticate_user,
    create_guest_workspace_context,
    hash_identifier_for_rate_limit,
    load_authenticated_context,
    load_local_workspace_context,
    login_required,
    record_audit_event,
    require_permission,
    role_has_permission,
)
from bankpropensity.connection_security import secure_postgres_url, secure_redis_url
from bankpropensity.data.dates import date_value_to_epoch_days
from bankpropensity.data.io import (
    MAX_COLUMNS,
    MAX_ROWS,
    DatasetReadError,
    read_dataset,
    validate_and_sanitize_filename,
)
from bankpropensity.data.profiling import profile_dataset
from bankpropensity.data.request_validation import parse_prediction_record
from bankpropensity.db import (
    Database,
    DatabaseUnavailableError,
    json_dumps,
    json_loads,
    utcnow_iso,
    validate_postgres_runtime_role,
)
from bankpropensity.jobs import (
    IdempotencyConflictError,
    enqueue_job,
    get_job,
    list_jobs,
    request_cancel_job,
)
from bankpropensity.logging_utils import configure_logging
from bankpropensity.metrics_obs import metrics
from bankpropensity.model_registry import (
    ModelRegistryError,
    registry_snapshot,
    transition_model_registry,
)
from bankpropensity.modeling.explain import explain_record
from bankpropensity.modeling.exports import metrics_xlsx_bytes
from bankpropensity.modeling.forecasting import validate_time_series_history
from bankpropensity.modeling.governance import build_model_card
from bankpropensity.modeling.monitoring import analyze_model_drift
from bankpropensity.modeling.trainer import score_frame
from bankpropensity.reporting import (
    build_dataset_intelligence_report,
    build_decision_report,
)
from bankpropensity.storage import Storage, create_storage, new_id, validate_id
from bankpropensity.worker_health import worker_heartbeat_status

bp = Blueprint("main", __name__)
PAGE_SIZE = 20
MAX_TRUSTED_PROXY_HOPS = 5


def _rate_limit_key() -> str:
    """Key limits by authenticated org+user when available, falling back to verified client IP."""
    user = getattr(g, "user", None)
    if user:
        return f"org:{user['organization_id']}:user:{user['user_id']}"
    return f"ip:{get_remote_address() or 'unknown'}"


def _login_limit_key() -> str:
    email_hash = hash_identifier_for_rate_limit(request.form.get("email", ""))
    return f"login:{get_remote_address() or 'unknown'}:{email_hash}"


def _client_ip_rate_limit_key() -> str:
    """Stable abuse-control identity across guest-cookie resets."""
    return f"ip:{get_remote_address() or 'unknown'}"


def _service_rate_limit_key() -> str:
    """Shared process/service budget in addition to per-user and per-IP limits."""
    return "bankpropensity-public-service"


limiter = Limiter(key_func=_rate_limit_key, headers_enabled=True)


def _db() -> Database:
    return current_app.extensions["db"]


def _storage() -> Storage:
    if "storage" not in g:
        g.storage = create_storage(
            current_app.config["DATA_ROOT"],
            signing_key=current_app.config["ARTIFACT_SIGNING_KEY"],
            encryption_key=current_app.config["STORAGE_ENCRYPTION_KEY"],
        )
    return g.storage


def _recommended_target(target_options: list[dict[str, Any]]) -> str | None:
    by_normalized_name = {
        str(option["name"]).strip().lower(): str(option["name"]) for option in target_options
    }
    for candidate in (
        "subscribed",
        "subscription_status",
        "churned",
        "churn",
        "attrition",
        "converted",
        "conversion",
        "response",
        "deposit",
        "y",
    ):
        if candidate in by_normalized_name:
            return by_normalized_name[candidate]
    return None



def _training_recommended_target(
    automl_assessment: dict[str, Any],
    target_options: list[dict[str, Any]],
) -> str | None:
    """Use legacy name heuristics only when a stored profile has no AutoML assessment."""
    if automl_assessment:
        recommended = automl_assessment.get("recommended_target")
        return str(recommended) if recommended else None
    return _recommended_target(target_options)


def _safe_next_url(target: str | None) -> str:
    if not target:
        return url_for("main.index")
    decoded = unquote(target)
    parsed = urlparse(decoded)
    if (
        "\\" in decoded
        or parsed.scheme
        or parsed.netloc
        or not decoded.startswith("/")
        or decoded.startswith("//")
    ):
        return url_for("main.index")
    target = decoded
    return target


def _wants_json() -> bool:
    if request.path.startswith("/api/"):
        return True
    accept = request.accept_mimetypes
    return accept.best == "application/json" and accept["application/json"] > accept["text/html"]


def _parse_page() -> tuple[int, int]:
    """Bound offsets so hostile page numbers cannot overflow database integer types."""
    try:
        page = int(request.args.get("page", "1"))
    except (TypeError, ValueError):
        page = 1
    page = max(1, min(page, 100_000))
    return page, (page - 1) * PAGE_SIZE


def _asset_version(filename: str) -> str:
    cache: dict[str, str] = current_app.extensions.setdefault("asset_hashes", {})
    if filename not in cache:
        static_path = Path(current_app.static_folder or "") / filename
        if static_path.is_file():
            cache[filename] = hashlib.sha256(static_path.read_bytes()).hexdigest()[:8]
        else:
            cache[filename] = "0"
    return cache[filename]


def _get_org_dataset(dataset_id: str) -> dict[str, Any]:
    try:
        valid_id = validate_id(dataset_id)
    except ValueError:
        abort(404)
    user = g.user
    with _db().transaction(org_id=user["organization_id"]) as s:
        row = s.fetchone(
            "SELECT * FROM datasets WHERE organization_id = ? AND id = ? AND deleted_at IS NULL",
            (user["organization_id"], valid_id),
        )
    if not row:
        abort(404)
    row["metadata"] = json_loads(row.get("metadata"), {})
    return row


def _get_org_model(run_id: str) -> dict[str, Any]:
    try:
        valid_id = validate_id(run_id)
    except ValueError:
        abort(404)
    user = g.user
    with _db().transaction(org_id=user["organization_id"]) as s:
        row = s.fetchone(
            "SELECT * FROM model_runs WHERE organization_id = ? AND id = ? AND deleted_at IS NULL",
            (user["organization_id"], valid_id),
        )
    if not row:
        abort(404)
    row["metadata"] = json_loads(row.get("metadata"), {})
    return row


def _load_verified_bundle(run_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    row = _get_org_model(run_id)
    try:
        bundle = _storage().load_model(
            run_id,
            organization_id=g.user["organization_id"],
            require_signature=True,
        )
        return bundle, row["metadata"], row
    except ArtifactIntegrityError as exc:
        current_app.logger.error(
            "Artifact integrity check failed run_id=%s org_id=%s reason=%s",
            run_id,
            g.user["organization_id"],
            exc,
            extra={"request_id": g.request_id, "org_id": g.user["organization_id"]},
        )
        try:
            with _db().transaction(
                org_id=g.user["organization_id"], user_id=g.user["user_id"]
            ) as s:
                record_audit_event(
                    s,
                    organization_id=g.user["organization_id"],
                    actor_user_id=g.user["user_id"],
                    action="security.artifact_tamper_detected",
                    resource_type="model_run",
                    resource_id=run_id,
                    outcome="denied",
                    request_id=g.request_id,
                    source_ip=request.remote_addr,
                )
        except Exception:
            current_app.logger.exception("Failed auditing artifact integrity failure.")
        abort(500, description="Model artifact failed integrity verification.")
    except (ValueError, FileNotFoundError):
        abort(404)


def _redis_ping(uri: str) -> bool:
    import redis

    client = redis.Redis.from_url(uri, socket_connect_timeout=2, socket_timeout=2)
    try:
        return bool(client.ping())
    finally:
        try:
            client.close()
        except Exception:
            pass


def _parse_trusted_proxy_hops(raw_value: str | None) -> int:
    text = (raw_value or "0").strip()
    try:
        hops = int(text)
    except ValueError as exc:
        raise RuntimeError(
            "BANKPROPENSITY_TRUSTED_PROXIES must be an integer between 0 and 5."
        ) from exc
    if not 0 <= hops <= MAX_TRUSTED_PROXY_HOPS:
        raise RuntimeError(
            f"BANKPROPENSITY_TRUSTED_PROXIES must be between 0 and {MAX_TRUSTED_PROXY_HOPS}."
        )
    return hops


def _install_guest_session_context(guest: dict[str, Any], csrf_token: str | None) -> None:
    """Bind a freshly created guest workspace to the signed browser session."""
    session["user_id"] = guest["user_id"]
    session["org_id"] = guest["organization_id"]
    session["pw_changed_at"] = guest["password_changed_at"]
    session["session_version"] = guest["session_version"]
    session["guest_workspace"] = True
    session["_guest_activity_touch_at"] = int(time.time())
    session.permanent = True
    if csrf_token:
        session["csrf_token"] = csrf_token
    g.user = {
        key: value for key, value in guest.items()
        if key not in {"password_changed_at", "session_version"}
    }


@bp.before_app_request
def request_context_setup() -> None:
    g.request_id = secrets.token_hex(16)
    g.request_start = time.perf_counter()
    g.user = None

    if request.endpoint == "static":
        return

    is_health_probe = request.endpoint in {"main.health", "main.readiness"}
    is_public_document = request.endpoint in {"main.privacy_notice", "main.terms_of_use"}
    if (
        not is_health_probe
        and not is_public_document
        and current_app.config.get("CSRF_ENABLED", True)
        and "csrf_token" not in session
    ):
        session["csrf_token"] = secrets.token_urlsafe(32)

    if current_app.config.get("CSRF_ENABLED", True) and request.method in {
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
    }:
        supplied = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        expected = session.get("csrf_token", "")
        if not expected or not supplied or not secrets.compare_digest(supplied, expected):
            abort(
                400,
                description=(
                    "The form session expired or CSRF token was invalid. Reload and try again."
                ),
            )

    if not is_health_probe and not is_public_document:
        # Frictionless local access is strictly limited to development + SQLite + loopback.
        # TESTING uses explicit test authentication fixtures instead.
        request_host = (urlparse(f"//{request.host}").hostname or "").lower()
        local_mode = (
            current_app.config.get("LOCAL_AUTO_AUTH")
            and not current_app.testing
            and _db().backend == "sqlite"
            and int(current_app.config.get("TRUSTED_PROXIES", 0)) == 0
            and request.remote_addr in {"127.0.0.1", "::1"}
            and request_host in {"localhost", "127.0.0.1", "::1"}
        )
        if local_mode:
            g.user = load_local_workspace_context(_db())
        else:
            # Preserve CSRF before authentication may clear a disabled/expired guest session.
            csrf_token = session.get("csrf_token")
            g.user = load_authenticated_context(_db())
            if g.user is None and current_app.config.get("GUEST_ACCESS_ENABLED"):
                if _db().backend != "sqlite":
                    abort(503, description="Guest workspaces are unavailable on this database.")
                try:
                    guest = create_guest_workspace_context(
                        _db(), source_ip=request.remote_addr
                    )
                except GuestWorkspaceRateLimitError as exc:
                    abort(429, description=str(exc))
                _install_guest_session_context(guest, csrf_token)
            elif g.user is not None and session.get("guest_workspace"):
                g.user["guest"] = True

            if g.user is not None and g.user.get("guest"):
                now_epoch = int(time.time())
                last_touch = int(session.get("_guest_activity_touch_at", 0) or 0)
                touch_interval = max(
                    60, int(current_app.config.get("GUEST_ACTIVITY_TOUCH_INTERVAL_SECONDS", 300))
                )
                if now_epoch - last_touch >= touch_interval:
                    organization_id = g.user["organization_id"]
                    with _db().transaction(
                        org_id=organization_id,
                        user_id=g.user["user_id"],
                        immediate=True,
                    ) as guest_session:
                        touched = guest_session.fetchone(
                            "UPDATE organizations SET last_activity_at = ? "
                            "WHERE id = ? AND disabled_at IS NULL RETURNING id",
                            (utcnow_iso(), organization_id),
                        )
                    if touched is None:
                        # Cleanup won the race and disabled the old workspace. Rotate to a
                        # new guest identity rather than allowing access to deleted resources.
                        csrf_token = session.get("csrf_token")
                        session.clear()
                        try:
                            guest = create_guest_workspace_context(
                                _db(), source_ip=request.remote_addr
                            )
                        except GuestWorkspaceRateLimitError as exc:
                            abort(429, description=str(exc))
                        _install_guest_session_context(guest, csrf_token)
                    else:
                        session["_guest_activity_touch_at"] = now_epoch


@bp.app_context_processor
def inject_template_values() -> dict[str, Any]:
    return {
        "csrf_token": session.get("csrf_token", ""),
        "current_user": getattr(g, "user", None),
        "can": lambda perm: role_has_permission(
            getattr(g, "user", {}).get("role") if getattr(g, "user", None) else None,
            perm,
        ),
        "asset_url": lambda filename: url_for(
            "static", filename=filename, v=_asset_version(filename)
        ),
        "max_upload_mb": current_app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024),
        "max_rows": MAX_ROWS,
        "max_columns": MAX_COLUMNS,
        "active_endpoint": request.endpoint or "",
    }


@bp.after_app_request
def security_headers_and_metrics(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'",
    )
    if request.endpoint != "static":
        response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("X-Request-ID", getattr(g, "request_id", "unavailable"))
    if current_app.config.get("ENVIRONMENT") == "production":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )

    duration = time.perf_counter() - getattr(g, "request_start", time.perf_counter())
    endpoint_label = request.endpoint or "unknown"
    metrics.inc(
        "bankpropensity_http_requests_total",
        labels={
            "method": request.method,
            "endpoint": endpoint_label,
            "status": str(response.status_code),
        },
    )
    metrics.observe(
        "bankpropensity_http_request_duration_seconds",
        duration,
        labels={"method": request.method, "endpoint": endpoint_label},
    )
    if request.endpoint != "static":
        user = getattr(g, "user", None)
        current_app.logger.info(
            "http_request",
            extra={
                "request_id": getattr(g, "request_id", None),
                "org_id": user.get("organization_id") if user else None,
                "user_id": user.get("user_id") if user else None,
                "method": request.method,
                "path": request.path,
                "status_code": response.status_code,
                "duration_ms": duration * 1000.0,
            },
        )
    return response


@bp.get("/health")
def health():
    """Lightweight liveness probe with zero filesystem writes."""
    return jsonify({"status": "ok", "service": "BankPropensity AI"})


@bp.get("/health/ready")
def readiness():
    """Readiness probe verifying storage root, database, migrations, and Redis (when configured)."""
    checks: dict[str, str] = {}
    root = Path(current_app.config["DATA_ROOT"])
    if not root.is_dir():
        checks["storage"] = "missing"
    else:
        checks["storage"] = "ok"

    try:
        if not _db().ping():
            checks["database"] = "unavailable"
        else:
            pending = _db().check_migrations_applied()
            checks["database"] = "ok" if not pending else f"pending_migrations:{len(pending)}"
    except Exception:
        current_app.logger.exception("Database readiness check failed.")
        checks["database"] = "unavailable"

    rate_uri = str(current_app.config.get("RATELIMIT_STORAGE_URI", ""))
    if rate_uri.startswith(("redis://", "rediss://")):
        try:
            checks["redis"] = "ok" if _redis_ping(rate_uri) else "unavailable"
        except Exception:
            current_app.logger.exception("Redis readiness check failed.")
            checks["redis"] = "unavailable"

    if current_app.config.get("ENVIRONMENT") == "production":
        checks["worker"] = worker_heartbeat_status(
            current_app.config["WORKER_HEARTBEAT_FILE"],
            max_age_seconds=current_app.config["WORKER_HEARTBEAT_MAX_AGE_SECONDS"],
        )

    all_ok = all(value == "ok" for value in checks.values())
    status_code = 200 if all_ok else 503
    if not all_ok:
        # Keep dependency-level details in server logs; the unauthenticated probe must
        # not disclose database, storage, migration, or rate-limit topology.
        current_app.logger.warning("Readiness check failed: %s", checks)
    return jsonify({"status": "ready" if all_ok else "not_ready"}), status_code


@bp.get("/metrics")
def metrics_endpoint():
    """Expose Prometheus metrics to configured bearer token or authenticated admin/owner."""
    configured_token = current_app.config.get("METRICS_TOKEN")
    auth_header = request.headers.get("Authorization", "")
    authorized = False
    if configured_token and auth_header.startswith("Bearer "):
        supplied = auth_header[7:].strip()
        authorized = hmac.compare_digest(supplied, str(configured_token))
    elif g.user and role_has_permission(g.user.get("role"), "audit_read"):
        authorized = True
    if not authorized:
        abort(403, description="Metrics access requires an admin session or valid metrics token.")

    extra: dict[str, Any] = {}
    try:
        with _db().transaction() as s:
            if _db().backend == "sqlite":
                queued = int(s.scalar("SELECT COUNT(*) FROM jobs WHERE status = 'queued'") or 0)
                running = int(s.scalar("SELECT COUNT(*) FROM jobs WHERE status = 'running'") or 0)
                extra["bankpropensity_jobs_queued"] = queued
                extra["bankpropensity_jobs_running"] = running
    except Exception:
        current_app.logger.warning("Could not query job queue depth for /metrics.")
    return Response(metrics.render_prometheus(extra), mimetype="text/plain; version=0.0.4")


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"], key_func=_login_limit_key)
@limiter.limit(
    "40 per hour",
    methods=["POST"],
    key_func=lambda: f"login-ip:{get_remote_address() or 'unknown'}",
)
def login():
    if g.user is not None:
        return redirect(url_for("main.index"))
    if request.method == "POST":
        email = request.form.get("email", "")
        password = request.form.get("password", "")
        user = authenticate_user(
            _db(),
            email=email,
            password=password,
            source_ip=request.remote_addr,
            request_id=g.request_id,
        )
        if not user:
            flash("Invalid email or password.", "error")
            return render_template("login.html", email=email), 401
        # Prevent session fixation by clearing old session and rotating CSRF token.
        session.clear()
        session.permanent = True
        session["user_id"] = user["id"]
        session["org_id"] = user["organization_id"]
        session["pw_changed_at"] = user["password_changed_at"]
        session["session_version"] = user["session_version"]
        session["csrf_token"] = secrets.token_urlsafe(32)
        return redirect(_safe_next_url(request.args.get("next") or request.form.get("next")))
    return render_template("login.html", email="")


@bp.post("/logout")
def logout():
    user = g.user
    if user and not user.get("local_auto_auth"):
        # Revocation is the security-critical operation and commits independently. Audit
        # logging is best-effort so an audit insert failure cannot roll back revocation.
        try:
            with _db().transaction(
                org_id=user["organization_id"], user_id=user["user_id"], immediate=True
            ) as s:
                s.execute(
                    "UPDATE users SET session_version = session_version + 1 WHERE id = ?",
                    (user["user_id"],),
                )
        except Exception:
            current_app.logger.exception(
                "Session revocation failed; refusing to claim that logout succeeded."
            )
            abort(503, description="Could not revoke the session. Retry logout shortly.")
        try:
            with _db().transaction(
                org_id=user["organization_id"], user_id=user["user_id"]
            ) as s:
                record_audit_event(
                    s,
                    organization_id=user["organization_id"],
                    actor_user_id=user["user_id"],
                    action="auth.logout",
                    resource_type="session",
                    outcome="success",
                    request_id=g.request_id,
                    source_ip=request.remote_addr,
                )
        except Exception:
            current_app.logger.exception(
                "Session revoked, but logout audit event could not be written."
            )
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("main.login"))


@bp.get("/privacy")
def privacy_notice():
    """Public informational privacy notice; do not provision a guest workspace."""
    return render_template("privacy_notice.html")


@bp.get("/terms")
def terms_of_use():
    """Public demo terms; do not provision a guest workspace."""
    return render_template("terms_of_use.html")


@bp.get("/")
def landing():
    """Public product landing page; it does not query workspace or customer data."""
    return render_template("landing.html")


@bp.get("/workspace")
@login_required
def index():
    org_id = g.user["organization_id"]
    with _db().transaction(org_id=org_id) as s:
        dataset_count = int(
            s.scalar(
                "SELECT COUNT(*) FROM datasets WHERE organization_id = ? AND deleted_at IS NULL",
                (org_id,),
            )
            or 0
        )
        model_count = int(
            s.scalar(
                "SELECT COUNT(*) FROM model_runs WHERE organization_id = ? AND deleted_at IS NULL",
                (org_id,),
            )
            or 0
        )
        datasets = s.fetchall(
            "SELECT id, filename, extension, row_count AS rows, column_count AS columns_count, "
            "created_at FROM datasets WHERE organization_id = ? AND deleted_at IS NULL "
            "ORDER BY created_at DESC, id DESC LIMIT 6",
            (org_id,),
        )
        models = s.fetchall(
            "SELECT id, champion_name, target_column, metadata, created_at "
            "FROM model_runs WHERE organization_id = ? AND deleted_at IS NULL "
            "ORDER BY created_at DESC, id DESC LIMIT 6",
            (org_id,),
        )
    for model in models:
        meta = json_loads(model.get("metadata"), {})
        model["filename"] = meta.get("filename", "Dataset")
    jobs, active_job_count = list_jobs(_db(), organization_id=org_id, limit=5, offset=0)
    return render_template(
        "index.html",
        datasets=datasets,
        models=models,
        jobs=jobs,
        dataset_count=dataset_count,
        model_count=model_count,
        job_count=active_job_count,
    )


@bp.get("/datasets")
@login_required
@require_permission("read")
def list_datasets_page():
    org_id = g.user["organization_id"]
    page, offset = _parse_page()
    search = request.args.get("q", "").strip()[:100]
    with _db().transaction(org_id=org_id) as s:
        if search:
            like = f"%{search}%"
            total = int(
                s.scalar(
                    "SELECT COUNT(*) FROM datasets "
                    "WHERE organization_id = ? AND deleted_at IS NULL "
                    "AND filename LIKE ?",
                    (org_id, like),
                )
                or 0
            )
            rows = s.fetchall(
                "SELECT id, filename, extension, row_count AS rows, column_count AS columns_count, "
                "created_at FROM datasets WHERE organization_id = ? AND deleted_at IS NULL "
                "AND filename LIKE ? ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (org_id, like, PAGE_SIZE, offset),
            )
        else:
            total = int(
                s.scalar(
                    "SELECT COUNT(*) FROM datasets "
                    "WHERE organization_id = ? AND deleted_at IS NULL",
                    (org_id,),
                )
                or 0
            )
            rows = s.fetchall(
                "SELECT id, filename, extension, row_count AS rows, column_count AS columns_count, "
                "created_at FROM datasets WHERE organization_id = ? AND deleted_at IS NULL "
                "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (org_id, PAGE_SIZE, offset),
            )
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    return render_template(
        "datasets.html",
        datasets=rows,
        page=page,
        total_pages=total_pages,
        total=total,
        search=search,
    )


def _automatic_binary_positive_label(candidate: dict[str, Any]) -> str | None:
    """Choose a positive label only when its meaning is recognisable from the label itself."""
    classes = [str(value) for value in candidate.get("classes") or []]
    normalized = {value.strip().casefold(): value for value in classes}
    positive_tokens = (
        "yes", "true", "1", "positive", "success", "successful", "converted",
        "conversion", "accepted", "purchased", "passed", "completed", "graduated",
        "approved", "defaulted", "churned", "fraud", "survived", "active",
    )
    for token in positive_tokens:
        if token in normalized:
            return normalized[token]
    return None


def _automatic_forecast_date(
    frame: pd.DataFrame,
    profile: dict[str, Any],
) -> tuple[str | None, str | None]:
    """Choose one defensible event-time axis and infer its sampling cadence."""
    columns = {
        str(item.get("name")): item
        for item in profile.get("columns") or []
        if isinstance(item, dict) and item.get("name")
    }
    candidates: list[tuple[int, str, list[float]]] = []
    for name in profile.get("date_columns") or []:
        item = columns.get(str(name), {})
        summary = item.get("date_summary") or item.get("date_summary", {})
        if int(summary.get("unique_dates") or item.get("unique") or 0) < 20:
            continue
        lowered = str(name).casefold()
        if any(token in lowered for token in ("birth", "dob", "birthday")):
            continue
        values: list[float] = []
        for value in frame[str(name)].dropna().head(100_000):
            try:
                parsed = float(date_value_to_epoch_days(value))
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(parsed):
                values.append(parsed)
        unique_values = sorted(set(values))
        if len(unique_values) < 20:
            continue
        semantic_score = sum(
            2 for token in (
                "date", "time", "timestamp", "created", "updated", "transaction",
                "order", "event", "recorded", "admission", "enrollment", "visit",
                "attendance", "period", "month",
            )
            if token in lowered
        )
        candidates.append((semantic_score, str(name), unique_values))
    if not candidates:
        return None, None
    candidates.sort(key=lambda item: item[0], reverse=True)
    if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
        # More rows do not make one of two equally plausible event-time axes correct.
        return None, None
    gaps = [
        right - left
        for left, right in zip(candidates[0][2], candidates[0][2][1:])
        if right > left
    ]
    median_gap = sorted(gaps)[len(gaps) // 2] if gaps else 30.0
    frequency = "D" if median_gap <= 2 else "W" if median_gap <= 10 else "M"
    return candidates[0][1], frequency


def _automatic_forecast_measures(
    frame: pd.DataFrame,
    profile: dict[str, Any],
    *,
    limit: int = 5,
) -> list[tuple[str, str]]:
    """Return a bounded set of numeric measures with enough finite history."""
    columns = {
        str(item.get("name")): item
        for item in profile.get("columns") or []
        if isinstance(item, dict) and item.get("name")
    }
    identifiers = set(profile.get("identifier_columns") or [])
    candidates: list[tuple[int, str, str]] = []
    for name in profile.get("numeric_columns") or []:
        name = str(name)
        item = columns.get(name, {})
        if (
            name in identifiers
            or item.get("identifier_like")
            or item.get("sensitive")
            or item.get("date_like")
        ):
            continue
        source = (
            frame[name].astype("string").str.strip()
            .str.replace(r"^[£$€₹]\s*", "", regex=True)
            .str.replace(",", "", regex=False)
            .str.replace("%", "", regex=False)
        )
        numeric = pd.to_numeric(source, errors="coerce").replace(
            [float("inf"), float("-inf")], float("nan")
        ).dropna()
        if len(numeric) < 20 or int(numeric.nunique()) < 10:
            continue
        lowered = name.casefold()
        sum_score = sum(
            2
            for token in (
                "revenue",
                "sales",
                "amount",
                "volume",
                "count",
                "quantity",
                "enrollment",
                "admission",
                "orders",
                "transactions",
                "spend",
                "profit",
                "total",
            )
            if token in lowered
        )
        mean_score = sum(
            1
            for token in (
                "score",
                "rate",
                "average",
                "avg",
                "price",
                "balance",
                "temperature",
                "duration",
                "ratio",
                "percentage",
                "margin",
            )
            if token in lowered
        )
        semantic_score = max(sum_score, mean_score)
        if semantic_score == 0:
            continue
        # A mixed semantic signal is ambiguous even when one score is higher.
        # For example, "average_revenue" must not be summed just because the
        # revenue token has a larger weight than the average token.
        aggregation = (
            "review"
            if sum_score and mean_score
            else "sum" if sum_score else "mean"
        )
        candidates.append((semantic_score, name, aggregation))
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [(name, aggregation) for _score, name, aggregation in candidates[:limit]]


def _queue_automatic_dataset_analyses(
    dataset_id: str,
    frame: pd.DataFrame,
    profile: dict[str, Any],
) -> dict[str, Any]:
    """Queue supported analyses after upload; record unresolved decisions instead of guessing."""
    org_id = str(g.user["organization_id"])
    user_id = str(g.user["user_id"])
    state: dict[str, Any] = {
        "version": 1,
        "state": "queued",
        "profile_analysis": "completed",
        "jobs": [],
        "pending_decisions": [],
        "not_applicable": [],
        "errors": [],
    }

    def queue(kind: str, label: str, payload: dict[str, Any]) -> None:
        try:
            job = enqueue_job(
                _db(),
                organization_id=org_id,
                requested_by=user_id,
                kind=kind,
                dataset_id=dataset_id,
                payload={**payload, "auto_triggered": True},
                idempotency_key=hashlib.sha256(
                    (
                        "bankpropensity-auto-analysis-v1\0"
                        + dataset_id
                        + "\0"
                        + kind
                        + "\0"
                        + json.dumps(payload, sort_keys=True, separators=(",", ":"))
                    ).encode("utf-8")
                ).hexdigest(),
                idempotency_ttl_hours=24 * 365 * 10,
                request_id=getattr(g, "request_id", None),
                source_ip=request.remote_addr,
            )
            state["jobs"].append(
                {
                    "job_id": str(job["id"]),
                    "kind": kind,
                    "label": label,
                    "status": str(job.get("status") or "queued"),
                }
            )
        except Exception as exc:
            current_app.logger.exception(
                "Could not queue automatic dataset analysis dataset_id=%s kind=%s",
                dataset_id,
                kind,
            )
            state["errors"].append(
                {"kind": kind, "label": label, "reason": str(exc)[:300]}
            )

    automl = profile.get("automl") or {}
    candidates = automl.get("target_candidates") or []
    target_name = automl.get("recommended_target")
    target_candidate = next(
        (item for item in candidates if str(item.get("name")) == str(target_name)),
        None,
    )
    if (
        automl.get("training_supported")
        and target_candidate
        and target_candidate.get("supported")
        and not target_candidate.get("manual_only")
    ):
        task_type = str(target_candidate.get("task_type") or "")
        positive_label = ""
        if task_type == "binary_classification":
            chosen_positive = _automatic_binary_positive_label(target_candidate)
            if chosen_positive is None:
                state["pending_decisions"].append(
                    {
                        "task": "supervised_training",
                        "question": "Which class should be treated as the positive outcome?",
                        "reason": (
                            f"'{target_name}' is a supported binary target, but its class labels "
                            "do not identify a positive outcome reliably."
                        ),
                        "candidate": target_name,
                        "classes": target_candidate.get("classes") or [],
                    }
                )
            else:
                positive_label = chosen_positive
        if task_type in {"multiclass_classification", "regression"} or positive_label:
            queue(
                "train",
                f"Automatic {str(target_candidate.get('task_label') or task_type).lower()}",
                {
                    "target_column": str(target_name),
                    "task_type": task_type,
                    "positive_label": positive_label,
                    "test_size": 0.2,
                    "scratch_epochs": 200,
                    "rf_estimators": 50,
                    "exclude_columns": list(target_candidate.get("auto_excluded_columns") or []),
                    "include_columns": None,
                    "split_strategy": "random",
                    "threshold_objective": "f1",
                    "false_positive_cost": 1.0,
                    "false_negative_cost": 5.0,
                },
            )
    elif candidates:
        state["pending_decisions"].append(
            {
                "task": "supervised_training",
                "question": "Which column represents the outcome you want to predict?",
                "reason": str(
                    automl.get("rationale")
                    or "More than one possible outcome or an ambiguous target was found."
                ),
                "candidates": [
                    {
                        "name": item.get("name"),
                        "task_type": item.get("task_type"),
                        "confidence": item.get("confidence"),
                    }
                    for item in candidates[:8]
                ],
            }
        )
    else:
        state["not_applicable"].append(
            {
                "task": "supervised_training",
                "reason": (
                    "No supported target column was detected; target-free analyses "
                    "will still run."
                ),
            }
        )

    workflow_status = {
        str(item.get("key")): str(item.get("status"))
        for item in (profile.get("analysis_plan") or {}).get("workflows") or []
        if isinstance(item, dict)
    }
    if workflow_status.get("clustering") == "recommended":
        queue(
            "unsupervised_analysis",
            "Automatic record segmentation",
            {"method": "kmeans", "cluster_count": None, "contamination": 0.05},
        )
    else:
        state["not_applicable"].append(
            {
                "task": "clustering",
                "reason": "The dataset did not meet the current minimum feature/row requirements.",
            }
        )
    if workflow_status.get("anomaly") == "recommended":
        queue(
            "unsupervised_analysis",
            "Automatic anomaly detection",
            {"method": "isolation_forest", "cluster_count": None, "contamination": 0.05},
        )
    else:
        state["not_applicable"].append(
            {
                "task": "anomaly_detection",
                "reason": "The dataset did not meet the current minimum feature/row requirements.",
            }
        )

    date_column, frequency = _automatic_forecast_date(frame, profile)
    if date_column and frequency:
        measures = _automatic_forecast_measures(frame, profile, limit=6)
        if len(measures) > 5 or any(
            aggregation == "review" for _name, aggregation in measures
        ):
            state["pending_decisions"].append(
                {
                    "task": "forecasting",
                    "question": "Which numeric measure and aggregation should be forecast?",
                    "reason": (
                        "More than five plausible measures were found, or a measure name "
                        "does not establish whether sum or mean is appropriate. No forecast "
                        "was queued using an arbitrary aggregation."
                    ),
                    "date_column": date_column,
                    "measure_candidates": profile.get("numeric_columns") or [],
                    "aggregation_options": ["sum", "mean", "last"],
                }
            )
        elif measures:
            queued_forecasts = 0
            for target_column, aggregation in measures:
                try:
                    validate_time_series_history(
                        frame,
                        date_column=date_column,
                        target_column=target_column,
                        frequency=frequency,
                        aggregation=aggregation,
                    )
                except (TypeError, ValueError) as exc:
                    state["not_applicable"].append(
                        {
                            "task": "forecasting",
                            "measure": target_column,
                            "reason": (
                                "The selected date/measure/frequency does not contain "
                                f"eligible forecast history: {str(exc)[:240]}"
                            ),
                        }
                    )
                    continue
                queue(
                    "time_series_forecast",
                    f"Automatic forecast: {target_column}",
                    {
                        "date_column": date_column,
                        "target_column": target_column,
                        "frequency": frequency,
                        "aggregation": aggregation,
                        "horizon": 12,
                    },
                )
                queued_forecasts += 1
            if queued_forecasts == 0 and not any(
                item.get("task") == "forecasting" for item in state["not_applicable"]
            ):
                state["not_applicable"].append(
                    {
                        "task": "forecasting",
                        "reason": "No candidate measure has a valid, continuous forecast history.",
                    }
                )
        elif profile.get("numeric_columns"):
            state["pending_decisions"].append(
                {
                    "task": "forecasting",
                    "question": "Which numeric measure and aggregation should be forecast?",
                    "reason": (
                        "Numeric fields are present, but their names do not establish a "
                        "defensible measure or aggregation. Choose the measure explicitly."
                    ),
                    "date_column": date_column,
                    "measure_candidates": profile.get("numeric_columns") or [],
                    "aggregation_options": ["sum", "mean", "last"],
                }
            )
        else:
            state["not_applicable"].append(
                {
                    "task": "forecasting",
                    "reason": (
                        "No numeric measure had enough finite, varying observations to forecast."
                    ),
                }
            )
    elif profile.get("date_columns") and profile.get("numeric_columns"):
        state["pending_decisions"].append(
            {
                "task": "forecasting",
                "question": "Which date column should be used as the time axis?",
                "reason": (
                    "Multiple date columns were equally plausible, or none had sufficient "
                    "valid, distinct dates for a safe forecast."
                ),
                "date_candidates": profile.get("date_columns") or [],
                "measure_candidates": profile.get("numeric_columns") or [],
            }
        )
    else:
        state["not_applicable"].append(
            {
                "task": "forecasting",
                "reason": (
                    "A valid date axis and numeric measure with sufficient history "
                    "were not both present."
                ),
            }
        )

    if state["jobs"]:
        state["state"] = "queued"
    elif state["pending_decisions"]:
        state["state"] = "needs_input"
    else:
        state["state"] = "profiled"
    return state


def _resume_automatic_dataset_analyses(dataset_row: dict[str, Any]) -> bool:
    """Resume upload-triggered analysis after a crash or transient enqueue failure."""
    metadata = json_loads(dataset_row.get("metadata"), {})
    if not isinstance(metadata, dict):
        metadata = {}
    prior_state = metadata.get("auto_analysis")
    if isinstance(prior_state, dict) and not prior_state.get("errors"):
        return True

    dataset_id = str(dataset_row.get("id") or "")
    if not dataset_id:
        return False
    try:
        frame = _storage().load_dataset(dataset_id)
        profile = metadata.get("profile")
        if not isinstance(profile, dict):
            profile = profile_dataset(frame)
            metadata["profile"] = profile
        resumed_state = _queue_automatic_dataset_analyses(
            dataset_id,
            frame,
            profile,
        )
        metadata["auto_analysis"] = resumed_state
        with _db().transaction(
            org_id=g.user["organization_id"],
            user_id=g.user["user_id"],
        ) as session:
            updated = session.execute(
                "UPDATE datasets SET metadata = ? WHERE organization_id = ? AND id = ?",
                (
                    json_dumps(metadata),
                    g.user["organization_id"],
                    dataset_id,
                ),
            )
            if getattr(updated, "rowcount", 1) == 0:
                raise RuntimeError("Dataset disappeared during automatic-analysis recovery.")
        return True
    except Exception:
        current_app.logger.exception(
            "Could not resume automatic dataset analysis dataset_id=%s",
            dataset_id,
        )
        return False


def _upload_request_fingerprint(
    stream: Any,
    *,
    filename: str,
    sheet_name: str | None,
) -> str:
    """Hash the exact uploaded bytes and parsing options without buffering the full file."""
    digest = hashlib.sha256()
    digest.update(b"bankpropensity-dataset-upload-v1\0")
    digest.update(filename.encode("utf-8"))
    digest.update(b"\0")
    digest.update((sheet_name or "").encode("utf-8"))
    digest.update(b"\0")
    try:
        stream.seek(0)
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            if not isinstance(chunk, bytes):
                raise ValueError("The uploaded file stream returned invalid data.")
            digest.update(chunk)
        stream.seek(0)
    except (OSError, ValueError) as exc:
        raise DatasetReadError("The uploaded file could not be read safely.") from exc
    return digest.hexdigest()


def _render_upload_error(
    message: str,
    status_code: int,
    *,
    upload_request_key: str | None = None,
):
    flash(message, "error")
    return (
        render_template(
            "upload.html",
            upload_request_key=upload_request_key or secrets.token_hex(16),
        ),
        status_code,
    )


@bp.route("/datasets/upload", methods=["GET", "POST"])
@login_required
@require_permission("upload")
@limiter.limit("10 per hour", methods=["POST"])
@limiter.limit("30 per hour", methods=["POST"], key_func=_client_ip_rate_limit_key)
@limiter.limit("150 per day", methods=["POST"], key_func=_service_rate_limit_key)
def upload_dataset():
    if request.method != "POST":
        return render_template("upload.html", upload_request_key=secrets.token_hex(16))

    upload = request.files.get("file")
    if upload is None or not upload.filename:
        flash(
            "Choose a supported CSV, TSV, XLSX, JSON, JSONL/NDJSON, or Parquet file to upload.",
            "error",
        )
        return redirect(url_for("main.upload_dataset"))

    try:
        display_name, extension = validate_and_sanitize_filename(upload.filename)
        upload_request_key = str(request.form.get("upload_request_key") or "")
        if not upload_request_key:
            # Keep compatibility with older multipart clients that do not render the
            # upload form. Current browser forms always submit their stable token.
            upload_request_key = secrets.token_hex(16)
        elif (
            len(upload_request_key) != 32
            or any(character not in "0123456789abcdef" for character in upload_request_key)
        ):
            raise ValueError("The upload request token is invalid. Reload the upload form.")
        sheet_name = request.form.get("sheet_name", "").strip() or None
        upload_fingerprint = _upload_request_fingerprint(
            upload.stream,
            filename=display_name,
            sheet_name=sheet_name,
        )

        # Fast replay path avoids parsing/profiling a duplicate request.
        with _db().transaction(
            org_id=g.user["organization_id"], user_id=g.user["user_id"]
        ) as check:
            existing = check.fetchone(
                "SELECT id, upload_request_fingerprint, status, metadata FROM datasets "
                "WHERE organization_id = ? AND created_by = ? AND upload_request_key = ?",
                (
                    g.user["organization_id"],
                    g.user["user_id"],
                    upload_request_key,
                ),
            )
        if existing:
            same_payload = hmac.compare_digest(
                str(existing.get("upload_request_fingerprint") or ""),
                upload_fingerprint,
            )
            if same_payload and existing.get("status") == "ready":
                if not _resume_automatic_dataset_analyses(existing):
                    return _render_upload_error(
                        "The dataset was saved, but automatic analysis recovery failed. "
                        "Retry this same upload token to resume it.",
                        503,
                        upload_request_key=upload_request_key,
                    )
                return redirect(
                    url_for("main.dataset_detail", dataset_id=str(existing["id"]))
                )
            return _render_upload_error(
                "This upload token was already used for a different file or is still being "
                "processed. Reload the form before submitting another upload.",
                409,
            )

        frame = read_dataset(upload.stream, display_name, sheet_name=sheet_name)
        profile = profile_dataset(frame)
        dataset_id = new_id()
        now_iso = datetime.now(timezone.utc).isoformat()
        metadata = {
            "schema_version": 2,
            "filename": display_name,
            "extension": extension,
            "created_at": now_iso,
            "rows": int(len(frame)),
            "columns_count": int(len(frame.columns)),
            "organization_id": g.user["organization_id"],
            "profile": profile,
        }
        store = _storage()
        store.save_dataset(frame, metadata, dataset_id=dataset_id)
        try:
            saved_meta = store.dataset_metadata(dataset_id)
            with _db().transaction(
                org_id=g.user["organization_id"],
                user_id=g.user["user_id"],
                immediate=True,
            ) as session:
                session.execute(
                    "INSERT INTO datasets "
                    "(id, organization_id, created_by, filename, extension, object_key, "
                    "metadata, metadata_schema_version, row_count, column_count, size_bytes, "
                    "sha256, upload_request_key, upload_request_fingerprint, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 2, ?, ?, ?, ?, ?, ?, 'ready', ?)",
                    (
                        dataset_id,
                        g.user["organization_id"],
                        g.user["user_id"],
                        display_name,
                        extension,
                        f"datasets/{dataset_id}/data.csv",
                        json_dumps(saved_meta),
                        int(len(frame)),
                        int(len(frame.columns)),
                        int(saved_meta.get("size_bytes", 0)),
                        saved_meta.get("sha256"),
                        upload_request_key,
                        upload_fingerprint,
                        now_iso,
                    ),
                )
                record_audit_event(
                    session,
                    organization_id=g.user["organization_id"],
                    actor_user_id=g.user["user_id"],
                    action="dataset.uploaded",
                    resource_type="dataset",
                    resource_id=dataset_id,
                    outcome="success",
                    request_id=g.request_id,
                    source_ip=request.remote_addr,
                    details={
                        "rows": int(len(frame)),
                        "columns": int(len(frame.columns)),
                        "ext": extension,
                    },
                )
        except Exception:
            # The unique index serializes concurrent retries. Reconcile both the
            # request token and this attempt's dataset ID before removing any files.
            try:
                with _db().transaction(
                    org_id=g.user["organization_id"], user_id=g.user["user_id"]
                ) as check:
                    existing = check.fetchone(
                        "SELECT id, upload_request_fingerprint, status, metadata FROM datasets "
                        "WHERE organization_id = ? AND created_by = ? "
                        "AND upload_request_key = ?",
                        (
                            g.user["organization_id"],
                            g.user["user_id"],
                            upload_request_key,
                        ),
                    )
                    own_row = check.fetchone(
                        "SELECT id, upload_request_fingerprint, status FROM datasets "
                        "WHERE organization_id = ? AND id = ?",
                        (g.user["organization_id"], dataset_id),
                    )
            except Exception:
                current_app.logger.exception(
                    "Could not reconcile dataset upload commit; preserving files dataset_id=%s",
                    dataset_id,
                )
                raise

            if own_row:
                if not hmac.compare_digest(
                    str(own_row.get("upload_request_fingerprint") or ""),
                    upload_fingerprint,
                ):
                    raise
                # The INSERT and audit event committed but the client lost the commit
                # acknowledgement. Continue to queue automatic analysis exactly once.
            elif existing:
                store.delete_dataset_files(dataset_id)
                same_payload = hmac.compare_digest(
                    str(existing.get("upload_request_fingerprint") or ""),
                    upload_fingerprint,
                )
                if same_payload and existing.get("status") == "ready":
                    if not _resume_automatic_dataset_analyses(existing):
                        return _render_upload_error(
                            "The dataset was saved, but automatic analysis recovery failed. "
                            "Retry this same upload token to resume it.",
                            503,
                            upload_request_key=upload_request_key,
                        )
                    return redirect(
                        url_for("main.dataset_detail", dataset_id=str(existing["id"]))
                    )
                return _render_upload_error(
                    "This upload token was used concurrently for a different file. "
                    "Reload the form before submitting another upload.",
                    409,
                )
            else:
                # A follow-up query proved that neither this ID nor the request token
                # committed, so deleting this attempt's filesystem copy is safe.
                store.delete_dataset_files(dataset_id)
                raise
    except (DatasetReadError, ValueError, UnicodeDecodeError) as exc:
        return _render_upload_error(str(exc), 400)

    # Upload and profiling are committed before jobs are queued. Analysis failures
    # must never roll back or delete a successfully uploaded source dataset.
    auto_analysis = _queue_automatic_dataset_analyses(
        dataset_id,
        frame,
        metadata.get("profile") or {},
    )
    metadata["auto_analysis"] = auto_analysis
    with _db().transaction(org_id=g.user["organization_id"], user_id=g.user["user_id"]) as session:
        session.execute(
            "UPDATE datasets SET metadata = ? WHERE organization_id = ? AND id = ?",
            (
                json_dumps(metadata),
                g.user["organization_id"],
                dataset_id,
            ),
        )
    queued_count = len(auto_analysis.get("jobs") or [])
    pending_count = len(auto_analysis.get("pending_decisions") or [])
    summary = (
        f" {queued_count} automated analysis job(s) queued."
        if queued_count
        else " Dataset profiling completed."
    )
    if pending_count:
        summary += f" {pending_count} decision(s) need your input."
    flash(
        f"Dataset uploaded and profiled: {len(frame):,} rows, "
        f"{len(frame.columns)} columns.{summary}",
        "success",
    )
    return redirect(url_for("main.dataset_detail", dataset_id=dataset_id))

def _render_dataset_detail(
    dataset_row: dict[str, Any],
    *,
    form_values: dict[str, Any] | None = None,
    status_code: int = 200,
) -> tuple[str, int]:
    metadata = dataset_row["metadata"]
    profile = metadata.get("profile") or {}
    # Use precomputed binary_targets from metadata so GET never reloads the full CSV.
    target_options = profile.get("binary_targets")
    if target_options is None:
        # Backward compatibility for legacy schema_version=1 datasets created before remediation.
        try:
            frame = _storage().load_dataset(str(dataset_row["id"]))
            target_options = []
            for column in frame.columns:
                series = frame[column]
                if series.isna().any():
                    continue
                values = series.astype(str).value_counts()
                if len(values) == 2 and int(values.min()) >= 10:
                    target_options.append(
                        {"name": str(column), "classes": sorted(values.index.tolist())}
                    )
        except FileNotFoundError:
            target_options = []
    automl_assessment = profile.get("automl")
    if automl_assessment:
        candidates = automl_assessment.get("target_candidates") or []
        binary_classes = {
            str(option["name"]): list(option.get("classes") or [])
            for option in (target_options or [])
        }
        training_options = []
        for candidate in candidates:
            item = dict(candidate)
            if item.get("task_type") == "binary_classification":
                item["classes"] = item.get("classes") or binary_classes.get(
                    str(item.get("name")), []
                )
            else:
                item["classes"] = item.get("classes") or []
            training_options.append(item)
        recommended_target = (
            automl_assessment.get("recommended_target")
            if automl_assessment.get("training_supported")
            else None
        )
    else:
        # Preserve the legacy heuristic for datasets profiled before AutoML metadata.
        training_options = target_options or []
        recommended_target = _recommended_target(target_options or [])

    automatic_jobs: list[dict[str, Any]] = []
    auto_analysis = metadata.get("auto_analysis") or {}
    for entry in auto_analysis.get("jobs") or []:
        job_id = str(entry.get("job_id") or "")
        if not job_id:
            continue
        current = get_job(
            _db(),
            organization_id=str(g.user["organization_id"]),
            job_id=job_id,
        )
        item = dict(entry)
        if current:
            item["status"] = str(current.get("status") or item.get("status") or "queued")
            item["progress"] = int(current.get("progress") or 0)
            item["error"] = str(current.get("error_message") or "")[:300]
            item["result"] = current.get("result") or {}
        automatic_jobs.append(item)
    return (
        render_template(
            "dataset.html",
            dataset_id=str(dataset_row["id"]),
            metadata=metadata,
            target_options=target_options or [],
            training_options=training_options,
            automatic_jobs=automatic_jobs,
            recommended_target=recommended_target,
            form_values=form_values or {},
            idempotency_key=secrets.token_hex(16),
            analysis_idempotency_key=secrets.token_hex(16),
            forecast_idempotency_key=secrets.token_hex(16),
        ),
        status_code,
    )


@bp.get("/datasets/<dataset_id>/report.pdf")
@login_required
@require_permission("export")
@limiter.limit("20 per hour")
def export_dataset_intelligence_report(dataset_id: str):
    """Download the consolidated, tenant-scoped report for a dataset."""
    dataset_row = _get_org_dataset(dataset_id)
    org_id = str(g.user["organization_id"])
    with _db().transaction(org_id=org_id) as s:
        model_rows = s.fetchall(
            "SELECT id, champion_name, target_column, status, metadata, created_at "
            "FROM model_runs WHERE organization_id = ? AND dataset_id = ? "
            "AND deleted_at IS NULL ORDER BY created_at DESC, id DESC LIMIT 30",
            (org_id, dataset_id),
        )
        job_rows = s.fetchall(
            "SELECT id, kind, status, progress, error_code, created_at, started_at, completed_at "
            "FROM jobs WHERE organization_id = ? AND (dataset_id = ? OR model_run_id IN "
            "(SELECT id FROM model_runs WHERE organization_id = ? AND dataset_id = ?)) "
            "ORDER BY created_at DESC, id DESC LIMIT 50",
            (org_id, dataset_id, org_id, dataset_id),
        )
    for row in model_rows:
        row["metadata"] = json_loads(row.get("metadata"), {})
    report = build_dataset_intelligence_report(
        dataset_row,
        model_runs=model_rows,
        jobs=job_rows,
    )
    with _db().transaction(
        org_id=org_id,
        user_id=g.user["user_id"],
        immediate=True,
    ) as s:
        record_audit_event(
            s,
            organization_id=org_id,
            actor_user_id=g.user["user_id"],
            action="dataset.export_intelligence_pdf",
            resource_type="dataset",
            resource_id=dataset_id,
            outcome="success",
            request_id=g.request_id,
            source_ip=request.remote_addr,
            details={"model_runs": len(model_rows), "analysis_jobs": len(job_rows)},
        )
    return send_file(
        BytesIO(report),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"bankpropensity_dataset_report_{dataset_id[:8]}.pdf",
    )


@bp.get("/datasets/<dataset_id>")
@login_required
@require_permission("read")
def dataset_detail(dataset_id: str):
    dataset_row = _get_org_dataset(dataset_id)
    return _render_dataset_detail(dataset_row)


def _export_refs_from_jobs(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Extract validated export file references from completed job result records."""
    refs: set[tuple[str, str]] = set()
    for row in rows:
        result = json_loads(row.get("result"), {})
        export_id = result.get("export_id") if isinstance(result, dict) else None
        extension = result.get("extension") if isinstance(result, dict) else None
        if isinstance(export_id, str) and isinstance(extension, str):
            try:
                refs.add((validate_id(export_id), extension))
            except ValueError:
                current_app.logger.warning("Ignoring invalid export reference during cleanup.")
    return sorted(refs)


@bp.post("/datasets/<dataset_id>/delete")
@login_required
@require_permission("delete")
def delete_dataset(dataset_id: str):
    dataset_row = _get_org_dataset(dataset_id)
    org_id = g.user["organization_id"]
    now_iso = utcnow_iso()
    with _db().transaction(org_id=org_id, user_id=g.user["user_id"], immediate=True) as s:
        model_rows = s.fetchall(
            "SELECT id FROM model_runs WHERE organization_id = ? AND dataset_id = ? "
            "AND deleted_at IS NULL",
            (org_id, dataset_id),
        )
        model_ids = [str(row["id"]) for row in model_rows]
        active_count = int(
            s.scalar(
                "SELECT COUNT(*) FROM jobs WHERE organization_id = ? "
                "AND status IN ('queued', 'running') AND (dataset_id = ? OR model_run_id IN "
                "(SELECT id FROM model_runs WHERE organization_id = ? AND dataset_id = ?))",
                (org_id, dataset_id, org_id, dataset_id),
            ) or 0
        )
        if active_count:
            abort(409, description="Cancel or wait for active jobs before deleting this dataset.")
        job_rows = s.fetchall(
            "SELECT result FROM jobs WHERE organization_id = ? AND status = 'succeeded' "
            "AND (dataset_id = ? OR model_run_id IN "
            "(SELECT id FROM model_runs WHERE organization_id = ? AND dataset_id = ?))",
            (org_id, dataset_id, org_id, dataset_id),
        )
        export_refs = _export_refs_from_jobs(job_rows)
        s.execute(
            "UPDATE datasets SET status = 'deleting', deleted_at = ? "
            "WHERE organization_id = ? AND id = ?",
            (now_iso, org_id, dataset_id),
        )
        s.execute(
            "UPDATE model_runs SET status = 'deleting', deleted_at = ? "
            "WHERE organization_id = ? AND dataset_id = ? AND deleted_at IS NULL",
            (now_iso, org_id, dataset_id),
        )
        record_audit_event(
            s,
            organization_id=org_id,
            actor_user_id=g.user["user_id"],
            action="dataset.deletion_started",
            resource_type="dataset",
            resource_id=dataset_id,
            outcome="success",
            request_id=g.request_id,
            source_ip=request.remote_addr,
            details={"model_count": len(model_ids), "export_count": len(export_refs)},
        )

    try:
        store = _storage()
        store.delete_dataset_files(dataset_id)
        for model_id in model_ids:
            store.delete_model_files(model_id)
        for export_id, extension in export_refs:
            store.delete_export_file(export_id, extension)
    except Exception:
        current_app.logger.exception(
            "Dataset deletion storage cleanup incomplete; resource remains in deleting state."
        )
        flash("Dataset is hidden while storage cleanup is retried by the operator.", "warning")
        return redirect(url_for("main.list_datasets_page"))

    with _db().transaction(org_id=org_id, user_id=g.user["user_id"], immediate=True) as s:
        s.execute(
            "UPDATE model_runs SET status = 'deleted' WHERE organization_id = ? AND dataset_id = ?",
            (org_id, dataset_id),
        )
        s.execute(
            "UPDATE datasets SET status = 'deleted' WHERE organization_id = ? AND id = ?",
            (org_id, dataset_id),
        )
    flash(f"Dataset '{dataset_row['filename']}' and its derived files were deleted.", "success")
    return redirect(url_for("main.list_datasets_page"))


@bp.post("/datasets/<dataset_id>/unsupervised")
@login_required
@require_permission("train")
@limiter.limit("5 per hour")
@limiter.limit("10 per hour", key_func=_client_ip_rate_limit_key)
@limiter.limit("100 per day", key_func=_service_rate_limit_key)
def unsupervised_dataset_analysis(dataset_id: str):
    dataset_row = _get_org_dataset(dataset_id)
    method = request.form.get("analysis_method", "").strip().lower()
    cluster_count_raw = request.form.get("cluster_count", "auto").strip().lower()
    contamination_raw = request.form.get("contamination", "0.05").strip()
    idempotency_key = (
        request.form.get("idempotency_key")
        or request.headers.get("Idempotency-Key")
    )
    form_values = {
        "analysis_method": method,
        "cluster_count": cluster_count_raw,
        "contamination": contamination_raw,
    }

    try:
        if method not in {"kmeans", "isolation_forest"}:
            raise ValueError("Choose clustering or anomaly detection.")
        if cluster_count_raw in {"", "auto"}:
            cluster_count = None
        else:
            cluster_count = int(cluster_count_raw)
            if not 2 <= cluster_count <= 12:
                raise ValueError("Choose automatic cluster selection or a count from 2 to 12.")
        contamination = float(contamination_raw)
        if not 0.01 <= contamination <= 0.20:
            raise ValueError("Expected anomaly share must be between 1% and 20%.")
        if method == "kmeans" and cluster_count is not None:
            profile_rows = int(dataset_row.get("row_count") or 0)
            if profile_rows and cluster_count >= profile_rows:
                raise ValueError("The number of clusters must be smaller than the row count.")

        job = enqueue_job(
            _db(),
            organization_id=g.user["organization_id"],
            requested_by=g.user["user_id"],
            kind="unsupervised_analysis",
            dataset_id=dataset_id,
            payload={
                "method": method,
                "cluster_count": cluster_count,
                "contamination": contamination,
            },
            idempotency_key=idempotency_key,
            request_id=g.request_id,
            source_ip=request.remote_addr,
        )
    except IdempotencyConflictError as exc:
        flash(str(exc), "error")
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=409)
    except (ValueError, TypeError) as exc:
        flash(str(exc), "error")
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)

    if _wants_json():
        return jsonify({"job_id": job["id"], "status": job["status"]}), 202
    flash(
        "Unsupervised analysis queued. The XLSX report will be available when the worker finishes.",
        "success",
    )
    return redirect(url_for("main.job_detail", job_id=job["id"]))


@bp.post("/datasets/<dataset_id>/forecast")
@login_required
@require_permission("train")
@limiter.limit("5 per hour")
@limiter.limit("10 per hour", key_func=_client_ip_rate_limit_key)
@limiter.limit("100 per day", key_func=_service_rate_limit_key)
def forecast_dataset(dataset_id: str):
    dataset_row = _get_org_dataset(dataset_id)
    date_column = request.form.get("date_column", "").strip()
    target_column = request.form.get("target_column", "").strip()
    frequency = request.form.get("frequency", "M").strip().upper()
    aggregation = request.form.get("aggregation", "sum").strip().lower()
    horizon_raw = request.form.get("horizon", "12").strip()
    idempotency_key = (
        request.form.get("idempotency_key")
        or request.headers.get("Idempotency-Key")
    )
    form_values = {
        "forecast_date_column": date_column,
        "forecast_target_column": target_column,
        "forecast_frequency": frequency,
        "forecast_aggregation": aggregation,
        "forecast_horizon": horizon_raw,
    }

    try:
        profile = (dataset_row.get("metadata") or {}).get("profile") or {}
        numeric_columns = set(profile.get("numeric_columns") or [])
        known_columns = {
            str(column.get("name"))
            for column in (profile.get("columns") or [])
            if isinstance(column, dict) and column.get("name")
        }
        if not date_column:
            raise ValueError("Choose a date/time column for the forecast.")
        if not target_column:
            raise ValueError("Choose a numeric target to forecast.")
        if known_columns and date_column not in known_columns:
            raise ValueError("Choose a date/time column from this dataset.")
        if target_column not in numeric_columns:
            raise ValueError(
                f"'{target_column}' is not a numeric feature. Forecasting requires "
                "a numeric target column."
            )
        if target_column == date_column:
            raise ValueError("Date and numeric target columns must be different.")
        if frequency not in {"D", "W", "M"}:
            raise ValueError("Choose daily, weekly or monthly forecasting frequency.")
        if aggregation not in {"sum", "mean", "last"}:
            raise ValueError("Choose sum, mean or last for period aggregation.")
        horizon = int(horizon_raw)
        if not 1 <= horizon <= 24:
            raise ValueError("Forecast horizon must be between 1 and 24 periods.")

        # Validate the actual uploaded values and aggregated time axis before creating
        # an asynchronous job. This keeps unsuitable datasets out of the worker queue.
        validate_time_series_history(
            _storage().load_dataset(dataset_id),
            date_column=date_column,
            target_column=target_column,
            frequency=frequency,
            aggregation=aggregation,
        )

        job = enqueue_job(
            _db(),
            organization_id=g.user["organization_id"],
            requested_by=g.user["user_id"],
            kind="time_series_forecast",
            dataset_id=dataset_id,
            payload={
                "date_column": date_column,
                "target_column": target_column,
                "frequency": frequency,
                "aggregation": aggregation,
                "horizon": horizon,
            },
            idempotency_key=idempotency_key,
            request_id=g.request_id,
            source_ip=request.remote_addr,
        )
    except IdempotencyConflictError as exc:
        flash(str(exc), "error")
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=409)
    except (ValueError, TypeError) as exc:
        flash(str(exc), "error")
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)

    if _wants_json():
        return jsonify({"job_id": job["id"], "status": job["status"]}), 202
    flash(
        "Forecast job queued. The chronological backtest and forecast workbook will be "
        "available when the worker finishes.",
        "success",
    )
    return redirect(url_for("main.job_detail", job_id=job["id"]))


@bp.post("/datasets/<dataset_id>/train")
@login_required
@require_permission("train")
@limiter.limit("5 per hour")
@limiter.limit("10 per hour", key_func=_client_ip_rate_limit_key)
@limiter.limit("100 per day", key_func=_service_rate_limit_key)
def train_dataset(dataset_id: str):
    dataset_row = _get_org_dataset(dataset_id)
    metadata = dataset_row["metadata"]
    profile = metadata.get("profile") or {}
    target_options = profile.get("binary_targets") or []

    target_column = request.form.get("target_column", "").strip()
    positive_label = request.form.get("positive_label", "").strip()
    test_size_raw = request.form.get("test_size", "0.2").strip()
    epochs_raw = request.form.get("scratch_epochs", "200").strip()
    rf_raw = request.form.get("rf_estimators", "25").strip()
    split_strategy = request.form.get("split_strategy", "random").strip().lower()
    time_column = request.form.get("time_column", "").strip() or None
    group_column = request.form.get("group_column", "").strip() or None
    threshold_objective = request.form.get("threshold_objective", "f1").strip().lower()
    false_positive_cost_raw = request.form.get("false_positive_cost", "1").strip()
    false_negative_cost_raw = request.form.get("false_negative_cost", "5").strip()
    subgroup_column = request.form.get("subgroup_column", "").strip() or None
    confirm_alt = request.form.get("confirm_alternative_target") == "yes"
    idempotency_key = request.form.get("idempotency_key") or request.headers.get("Idempotency-Key")
    exclude_columns = [c.strip() for c in request.form.getlist("exclude_columns") if c.strip()]
    feature_selection_submitted = request.form.get("include_columns_present") == "yes"
    include_columns = (
        [c.strip() for c in request.form.getlist("include_columns") if c.strip()]
        if feature_selection_submitted
        else None
    )
    automl_assessment = profile.get("automl") or {}
    selected_target_assessment = next(
        (
            item
            for item in automl_assessment.get("target_candidates", [])
            if item.get("name") == target_column
        ),
        None,
    )
    task_type = (
        str(selected_target_assessment.get("task_type"))
        if selected_target_assessment
        else "binary_classification"
    )
    task_supported = (
        bool(selected_target_assessment.get("supported"))
        if selected_target_assessment
        else any(str(item.get("name")) == target_column for item in target_options)
    )
    automatic_leakage_exclusions = (
        selected_target_assessment.get("auto_excluded_columns", [])
        if selected_target_assessment
        else []
    )
    exclude_columns = list(
        dict.fromkeys(exclude_columns + [str(column) for column in automatic_leakage_exclusions])
    )

    form_values = {
        "target_column": target_column,
        "task_type": task_type,
        "positive_label": positive_label,
        "test_size": test_size_raw,
        "scratch_epochs": epochs_raw,
        "rf_estimators": rf_raw,
        "split_strategy": split_strategy,
        "time_column": time_column or "",
        "group_column": group_column or "",
        "threshold_objective": threshold_objective,
        "false_positive_cost": false_positive_cost_raw,
        "false_negative_cost": false_negative_cost_raw,
        "subgroup_column": subgroup_column or "",
        "confirm_alternative_target": confirm_alt,
        "include_columns": include_columns,
    }

    try:
        test_size = float(test_size_raw)
        if not 0.15 <= test_size <= 0.35:
            raise ValueError("Test-set fraction must be between 0.15 and 0.35.")
        epochs = int(epochs_raw)
        if task_type == "binary_classification" and not 200 <= epochs <= 10_000:
            raise ValueError("Scratch model epochs must be an integer between 200 and 10,000.")
        rf_estimators = int(rf_raw)
        if not 25 <= rf_estimators <= 500:
            raise ValueError("Random forest tree count must be an integer between 25 and 500.")
        false_positive_cost = float(false_positive_cost_raw)
        false_negative_cost = float(false_negative_cost_raw)
        if task_type == "binary_classification" and (
            not 0 <= false_positive_cost <= 1_000_000
            or not 0 <= false_negative_cost <= 1_000_000
            or false_positive_cost + false_negative_cost <= 0
        ):
            raise ValueError(
                "Error costs must be between 0 and 1,000,000, with at least one positive."
            )
        if split_strategy not in {"random", "time", "group"}:
            raise ValueError("Choose random, chronological, or customer-group validation.")
        if task_type == "binary_classification" and threshold_objective not in {
            "f1",
            "expected_cost",
        }:
            raise ValueError("Choose F1 or expected-cost threshold selection.")
    except ValueError:
        flash(
            "Invalid training hyperparameters. Choose test fraction 0.15–0.35, "
            "epochs 200–10,000, and trees 25–500.",
            "error",
        )
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)

    if not target_column or not task_supported:
        flash(
            "Select a supported binary, multiclass, or regression target candidate.",
            "error",
        )
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)
    if task_type == "binary_classification":
        recommended_target = _training_recommended_target(
            automl_assessment,
            target_options,
        )
        if recommended_target and target_column != recommended_target and not confirm_alt:
            flash(
                f"This dataset recommends '{recommended_target}' as the binary prediction "
                f"target. Confirm explicitly to train '{target_column}' instead.",
                "error",
            )
            return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)
        if not positive_label:
            flash("Select the positive class for binary classification.", "error")
            return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)
    elif subgroup_column:
        flash(
            "Subgroup diagnostics are currently available for binary classification only.",
            "error",
        )
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)

    profile_columns = profile.get("columns") or []
    profile_by_name = {
        str(item.get("name")): item for item in profile_columns if isinstance(item, dict)
    }
    if include_columns is not None:
        unknown_features = set(include_columns) - set(profile_by_name)
        if unknown_features or target_column in include_columns:
            flash(
                "Selected predictors must be existing non-target dataset columns.",
                "error",
            )
            return _render_dataset_detail(
                dataset_row, form_values=form_values, status_code=400
            )
        if not include_columns:
            flash("Select at least one predictor feature in addition to the target.", "error")
            return _render_dataset_detail(
                dataset_row, form_values=form_values, status_code=400
            )
    if split_strategy == "time" and (
        not time_column or time_column not in set(profile.get("date_columns") or [])
    ):
        flash("Chronological validation requires a recognised date column.", "error")
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)
    if split_strategy == "group" and (
        not group_column or group_column not in profile_by_name or group_column == target_column
    ):
        flash("Grouped validation requires a valid non-target customer/group column.", "error")
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)
    if subgroup_column:
        subgroup_profile = profile_by_name.get(subgroup_column)
        if (
            subgroup_profile is None
            or subgroup_column == target_column
            or int(subgroup_profile.get("unique") or 0) > 20
        ):
            flash(
                "Subgroup diagnostics require a non-target column with at most 20 distinct values.",
                "error",
            )
            return _render_dataset_detail(dataset_row, form_values=form_values, status_code=400)

    try:
        job = enqueue_job(
            _db(),
            organization_id=g.user["organization_id"],
            requested_by=g.user["user_id"],
            kind="train",
            dataset_id=dataset_id,
            payload={
                "target_column": target_column,
                "task_type": task_type,
                "positive_label": positive_label,
                "test_size": test_size,
                "scratch_epochs": epochs,
                "rf_estimators": rf_estimators,
                "exclude_columns": exclude_columns,
                "include_columns": include_columns,
                "split_strategy": split_strategy,
                "time_column": time_column,
                "group_column": group_column,
                "threshold_objective": threshold_objective,
                "false_positive_cost": false_positive_cost,
                "false_negative_cost": false_negative_cost,
                "subgroup_column": subgroup_column,
            },
            idempotency_key=idempotency_key,
            request_id=g.request_id,
            source_ip=request.remote_addr,
        )
    except IdempotencyConflictError as exc:
        flash(str(exc), "error")
        return _render_dataset_detail(dataset_row, form_values=form_values, status_code=409)

    if _wants_json():
        return jsonify({"job_id": job["id"], "status": job["status"]}), 202
    flash(
        "Training job queued. Follow progress below while the background worker runs.",
        "success",
    )
    return redirect(url_for("main.job_detail", job_id=job["id"]))


@bp.get("/models")
@login_required
@require_permission("read")
def list_models_page():
    org_id = g.user["organization_id"]
    page, offset = _parse_page()
    with _db().transaction(org_id=org_id) as s:
        total = int(
            s.scalar(
                "SELECT COUNT(*) FROM model_runs WHERE organization_id = ? AND deleted_at IS NULL",
                (org_id,),
            )
            or 0
        )
        rows = s.fetchall(
            "SELECT id, champion_name, target_column, positive_label, metadata, created_at "
            "FROM model_runs WHERE organization_id = ? AND deleted_at IS NULL "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (org_id, PAGE_SIZE, offset),
        )
    for row in rows:
        meta = json_loads(row.get("metadata"), {})
        row["filename"] = meta.get("filename", "Dataset")
        row["task_type"] = meta.get("task_type", "binary_classification")
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    return render_template(
        "models.html", models=rows, page=page, total_pages=total_pages, total=total
    )


@bp.get("/models/<run_id>")
@login_required
@require_permission("read")
def model_detail(run_id: str):
    bundle, metadata, _row = _load_verified_bundle(run_id)
    registry = registry_snapshot(
        _db(), organization_id=g.user["organization_id"], model_run_id=run_id
    )
    return render_template(
        "model.html", run_id=run_id, bundle=bundle, metadata=metadata,
        registry=registry,
        report_idempotency_key=secrets.token_urlsafe(24),
    )


@bp.get("/models/<run_id>/registry")
@login_required
@require_permission("read")
@limiter.limit("60 per minute")
def get_model_registry(run_id: str):
    _get_org_model(run_id)
    snapshot = registry_snapshot(
        _db(), organization_id=g.user["organization_id"], model_run_id=run_id
    )
    return jsonify(snapshot)


@bp.post("/models/<run_id>/registry")
@login_required
@require_permission("manage_models")
@limiter.limit("20 per hour")
def update_model_registry(run_id: str):
    _load_verified_bundle(run_id)
    payload = request.get_json(silent=True) or request.form
    action = str(payload.get("action", "")).strip().lower()
    target_model_run_id = str(payload.get("target_model_run_id", "")).strip() or None
    if action == "rollback" and target_model_run_id:
        _load_verified_bundle(target_model_run_id)
    try:
        snapshot = transition_model_registry(
            _db(),
            organization_id=g.user["organization_id"],
            actor_user_id=g.user["user_id"],
            model_run_id=run_id,
            action=action,
            note=str(payload.get("note", "")),
            target_model_run_id=target_model_run_id,
        )
    except ModelRegistryError:
        # Registry exceptions may wrap storage/driver failures. Never return their
        # detail text to a remote caller; expose a stable non-diagnostic response.
        safe_error = (
            "The model registry transition was rejected. Check model state and "
            "separation-of-duties permissions, then retry."
        )
        if request.is_json or _wants_json():
            return jsonify({"error": safe_error}), 409
        flash(safe_error, "error")
        return redirect(url_for("main.model_detail", run_id=run_id))

    entry = snapshot.get("entry") or {}
    with _db().transaction(
        org_id=g.user["organization_id"], user_id=g.user["user_id"]
    ) as session:
        record_audit_event(
            session,
            organization_id=g.user["organization_id"],
            actor_user_id=g.user["user_id"],
            action=f"model.registry.{action}",
            resource_type="model_registry",
            resource_id=str(entry.get("id") or run_id),
            outcome="success",
            request_id=g.request_id,
            source_ip=request.remote_addr,
            details={
                "model_run_id": str(entry.get("model_run_id") or run_id),
                "version": entry.get("version"),
                "lifecycle_state": entry.get("lifecycle_state"),
                "target_model_run_id": target_model_run_id,
            },
        )
    if request.is_json or _wants_json():
        return jsonify(snapshot)
    flash("Model registry transition recorded.", "success")
    return redirect(url_for("main.model_detail", run_id=run_id))

@bp.post("/models/<run_id>/delete")
@login_required
@require_permission("delete")
def delete_model(run_id: str):
    _get_org_model(run_id)
    org_id = g.user["organization_id"]
    with _db().transaction(org_id=org_id, user_id=g.user["user_id"], immediate=True) as s:
        active_count = int(
            s.scalar(
                "SELECT COUNT(*) FROM jobs WHERE organization_id = ? AND model_run_id = ? "
                "AND status IN ('queued', 'running')",
                (org_id, run_id),
            ) or 0
        )
        if active_count:
            abort(409, description="Cancel or wait for active jobs before deleting this model.")
        job_rows = s.fetchall(
            "SELECT result FROM jobs WHERE organization_id = ? AND model_run_id = ? "
            "AND status = 'succeeded'",
            (org_id, run_id),
        )
        export_refs = _export_refs_from_jobs(job_rows)
        s.execute(
            "UPDATE model_runs SET status = 'deleting', deleted_at = ? "
            "WHERE organization_id = ? AND id = ?",
            (utcnow_iso(), org_id, run_id),
        )
        record_audit_event(
            s,
            organization_id=org_id,
            actor_user_id=g.user["user_id"],
            action="model.deletion_started",
            resource_type="model_run",
            resource_id=run_id,
            outcome="success",
            request_id=g.request_id,
            source_ip=request.remote_addr,
            details={"export_count": len(export_refs)},
        )

    try:
        _storage().delete_model_files(run_id)
        for export_id, extension in export_refs:
            _storage().delete_export_file(export_id, extension)
    except Exception:
        current_app.logger.exception(
            "Model deletion storage cleanup incomplete; resource remains in deleting state."
        )
        flash("Model is hidden while storage cleanup is retried by the operator.", "warning")
        return redirect(url_for("main.list_models_page"))

    with _db().transaction(org_id=org_id, user_id=g.user["user_id"], immediate=True) as s:
        s.execute(
            "UPDATE model_runs SET status = 'deleted' WHERE organization_id = ? AND id = ?",
            (org_id, run_id),
        )
    flash("Model run and its generated exports were deleted.", "success")
    return redirect(url_for("main.list_models_page"))


@bp.route("/models/<run_id>/predict", methods=["GET", "POST"])
@login_required
@require_permission("score")
@limiter.limit("60 per minute", methods=["POST"])
@limiter.limit("180 per minute", methods=["POST"], key_func=_client_ip_rate_limit_key)
def predict_customer(run_id: str):
    bundle, metadata, _row = _load_verified_bundle(run_id)
    result = None
    status_code = 200
    input_mode = request.form.get("input_mode", "form") if request.method == "POST" else "form"
    default_record = json.dumps(bundle["reference_values"], indent=2, default=str)
    record_json = (
        request.form.get("record_json", default_record)
        if request.method == "POST"
        else default_record
    )
    form_record = dict(bundle.get("reference_values") or {})

    if request.method == "POST":
        try:
            if input_mode == "json":
                record = parse_prediction_record(record_json, bundle)
            else:
                record = {}
                for column in bundle["input_columns"]:
                    raw_val = request.form.get(f"field__{column}", "").strip()
                    form_record[column] = raw_val
                    if raw_val != "":
                        record[column] = raw_val
            if bundle.get("task_type", "binary_classification") == "binary_classification":
                result = explain_record(bundle, record)
            else:
                scoring_record = {
                    column: record.get(column)
                    for column in bundle["input_columns"]
                }
                scored = score_frame(bundle, pd.DataFrame([scoring_record]))
                if bundle["task_type"] == "multiclass_classification":
                    class_probabilities = {
                        str(column).removeprefix("class_probability__"): float(
                            scored.iloc[0][column]
                        )
                        for column in scored.columns
                        if str(column).startswith("class_probability__")
                    }
                    result = {
                        "task_type": "multiclass_classification",
                        "model": bundle["champion_name"],
                        "predicted_class": str(scored.iloc[0]["predicted_class"]),
                        "prediction_confidence": float(
                            scored.iloc[0]["prediction_confidence"]
                        ),
                        "class_probabilities": class_probabilities,
                    }
                else:
                    result = {
                        "task_type": "regression",
                        "model": bundle["champion_name"],
                        "predicted_value": float(scored.iloc[0]["predicted_value"]),
                    }
            missing_input_columns = [
                column
                for column in bundle["input_columns"]
                if column not in record or record.get(column) is None or record.get(column) == ""
            ]
            if missing_input_columns:
                result["missing_input_columns"] = missing_input_columns
            record_json = json.dumps(record, indent=2, default=str)
            with _db().transaction(
                org_id=g.user["organization_id"], user_id=g.user["user_id"]
            ) as s:
                record_audit_event(
                    s,
                    organization_id=g.user["organization_id"],
                    actor_user_id=g.user["user_id"],
                    action="model.predicted_single",
                    resource_type="model_run",
                    resource_id=run_id,
                    outcome="success",
                    request_id=g.request_id,
                    source_ip=request.remote_addr,
                )
        except (ValueError, TypeError, json.JSONDecodeError, RecursionError) as exc:
            flash(f"Prediction could not be generated: {exc}", "error")
            status_code = 400

    feature_schema = bundle.get("feature_schema") or [
        {
            "name": col,
            "kind": "numeric" if col in bundle["numeric_columns"] else "categorical",
            "options": [],
        }
        for col in bundle["input_columns"]
    ]
    return (
        render_template(
            "predict.html",
            run_id=run_id,
            bundle=bundle,
            metadata=metadata,
            result=result,
            record_json=record_json,
            feature_schema=feature_schema,
            form_record=form_record,
            input_mode=input_mode,
        ),
        status_code,
    )


@bp.route("/models/<run_id>/batch-score", methods=["GET", "POST"])
@login_required
@require_permission("score")
@limiter.limit("10 per hour", methods=["POST"])
@limiter.limit("20 per hour", methods=["POST"], key_func=_client_ip_rate_limit_key)
@limiter.limit("80 per day", methods=["POST"], key_func=_service_rate_limit_key)
def batch_score(run_id: str):
    bundle, metadata, _row = _load_verified_bundle(run_id)
    if request.method == "POST":
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            flash("Choose a supported tabular file containing the model input columns.", "error")
            return render_template(
                "batch.html", run_id=run_id, bundle=bundle, metadata=metadata
            ), 400
        staged_path: Path | None = None
        try:
            display_name, extension = validate_and_sanitize_filename(upload.filename)
            staged_dir = Path(current_app.config["DATA_ROOT"]) / "batch_inputs"
            if staged_dir.is_symlink():
                raise ValueError("Batch input storage path is not trusted.")
            staged_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            if staged_dir.is_symlink() or not staged_dir.is_dir():
                raise ValueError("Batch input storage path is not a regular directory.")
            staged_id = new_id()
            staged_path = staged_dir / f"{staged_id}{extension}"
            staged_bytes = upload.stream.read()
            if not staged_bytes:
                raise DatasetReadError("The uploaded file is empty.")
            # Validate in memory, then persist only the authenticated ciphertext.
            read_dataset(BytesIO(staged_bytes), display_name)
            digest = hashlib.sha256(staged_bytes).hexdigest()
            _storage().write_secure_file(staged_path, staged_bytes)
            fingerprint_payload = {
                "filename": display_name,
                "sha256": digest,
                "size_bytes": len(staged_bytes),
            }
            job = enqueue_job(
                _db(),
                organization_id=g.user["organization_id"],
                requested_by=g.user["user_id"],
                kind="batch_score",
                model_run_id=run_id,
                payload={"input_path": str(staged_path), "filename": display_name},
                idempotency_key=request.form.get("idempotency_key")
                or request.headers.get("Idempotency-Key"),
                fingerprint_payload=fingerprint_payload,
                request_id=g.request_id,
                source_ip=request.remote_addr,
            )
            if job.get("deduplicated") and staged_path is not None:
                try:
                    staged_path.unlink(missing_ok=True)
                except OSError:
                    current_app.logger.warning("Could not remove duplicate staged batch file.")
            staged_path = None
            if _wants_json():
                return jsonify({"job_id": job["id"], "status": job["status"]}), 202
            flash("Batch scoring job queued. Download the CSV once the worker finishes.", "success")
            return redirect(url_for("main.job_detail", job_id=job["id"]))
        except (DatasetReadError, ValueError, TypeError, IdempotencyConflictError) as exc:
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)
            flash(f"Batch scoring failed: {exc}", "error")
            return (
                render_template(
                    "batch.html",
                    run_id=run_id,
                    bundle=bundle,
                    metadata=metadata,
                    idempotency_key=secrets.token_hex(16),
                ),
                400,
            )
    return render_template(
        "batch.html",
        run_id=run_id,
        bundle=bundle,
        metadata=metadata,
        idempotency_key=secrets.token_hex(16),
    )


@bp.post("/models/<run_id>/report-job")
@login_required
@require_permission("export")
@limiter.limit("20 per hour")
def enqueue_report_job(run_id: str):
    _get_org_model(run_id)
    fmt = request.form.get("format", "pdf")
    kind = "report_pdf" if fmt == "pdf" else "metrics_xlsx" if fmt == "xlsx" else None
    if not kind:
        abort(400, description="Unsupported report format.")
    job = enqueue_job(
        _db(),
        organization_id=g.user["organization_id"],
        requested_by=g.user["user_id"],
        kind=kind,
        model_run_id=run_id,
        payload={"format": fmt},
        idempotency_key=(
            request.form.get("idempotency_key")
            or request.headers.get("Idempotency-Key")
        ),
        fingerprint_payload={"format": fmt, "model_run_id": run_id},
        request_id=g.request_id,
        source_ip=request.remote_addr,
    )
    return redirect(url_for("main.job_detail", job_id=job["id"]))


@bp.get("/models/<run_id>/report.pdf")
@login_required
@require_permission("export")
@limiter.limit("20 per hour")
def export_pdf_report(run_id: str):
    bundle, metadata, _row = _load_verified_bundle(run_id)
    payload = build_decision_report(metadata, bundle)
    with _db().transaction(org_id=g.user["organization_id"], user_id=g.user["user_id"]) as s:
        record_audit_event(
            s,
            organization_id=g.user["organization_id"],
            actor_user_id=g.user["user_id"],
            action="model.exported_pdf",
            resource_type="model_run",
            resource_id=run_id,
            outcome="success",
            request_id=g.request_id,
            source_ip=request.remote_addr,
        )
    return send_file(
        BytesIO(payload),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"bankpropensity_report_{run_id[:8]}.pdf",
    )


@bp.get("/models/<run_id>/metrics.xlsx")
@login_required
@require_permission("export")
@limiter.limit("20 per hour")
def export_metrics_xlsx(run_id: str):
    bundle, metadata, _row = _load_verified_bundle(run_id)
    payload = metrics_xlsx_bytes(bundle, metadata)
    with _db().transaction(org_id=g.user["organization_id"], user_id=g.user["user_id"]) as s:
        record_audit_event(
            s,
            organization_id=g.user["organization_id"],
            actor_user_id=g.user["user_id"],
            action="model.exported_xlsx",
            resource_type="model_run",
            resource_id=run_id,
            outcome="success",
            request_id=g.request_id,
            source_ip=request.remote_addr,
        )
    return send_file(
        BytesIO(payload),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"bankpropensity_metrics_{run_id[:8]}.xlsx",
    )


@bp.get("/models/<run_id>/card.json")
@login_required
@require_permission("export")
@limiter.limit("20 per hour")
def export_model_card_json(run_id: str):
    bundle, metadata, _row = _load_verified_bundle(run_id)
    card = bundle.get("model_card") or metadata.get("model_card")
    if not isinstance(card, dict) or not card:
        card = build_model_card(
            bundle,
            {
                "model_run_id": run_id,
                "dataset_id": metadata.get("dataset_id"),
                "filename": metadata.get("filename"),
            },
        )
    payload = json.dumps(card, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    with _db().transaction(org_id=g.user["organization_id"], user_id=g.user["user_id"]) as s:
        record_audit_event(
            s,
            organization_id=g.user["organization_id"],
            actor_user_id=g.user["user_id"],
            action="model.exported_card_json",
            resource_type="model_run",
            resource_id=run_id,
            outcome="success",
            request_id=g.request_id,
            source_ip=request.remote_addr,
        )
    return send_file(
        BytesIO(payload),
        mimetype="application/json",
        as_attachment=True,
        download_name=f"bankpropensity_model_card_{run_id[:8]}.json",
    )


@bp.post("/models/<run_id>/drift-check")
@login_required
@require_permission("score")
@limiter.limit("5 per hour")
def check_model_drift(run_id: str):
    bundle, metadata, _row = _load_verified_bundle(run_id)
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        flash("Choose a supported tabular file to compare with this model.", "error")
        return redirect(url_for("main.model_detail", run_id=run_id))
    try:
        display_name, _extension = validate_and_sanitize_filename(upload.filename)
        comparison_frame = read_dataset(
            upload.stream,
            display_name,
            sheet_name=request.form.get("sheet_name", "").strip() or None,
        )
        report = analyze_model_drift(bundle, comparison_frame)
        report["comparison_dataset"] = {
            "filename": display_name,
            "rows": int(len(comparison_frame)),
            "columns": int(len(comparison_frame.columns)),
        }
    except (DatasetReadError, ValueError, TypeError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.model_detail", run_id=run_id))

    with _db().transaction(
        org_id=g.user["organization_id"], user_id=g.user["user_id"]
    ) as session:
        record_audit_event(
            session,
            organization_id=g.user["organization_id"],
            actor_user_id=g.user["user_id"],
            action="model.drift_checked",
            resource_type="model_run",
            resource_id=run_id,
            outcome="success",
            request_id=g.request_id,
            source_ip=request.remote_addr,
            details={
                "comparison_rows": int(len(comparison_frame)),
                "labels_available": bool(
                    report.get("performance", {}).get("labels_available")
                ),
            },
        )
    if _wants_json():
        return jsonify(report)
    return render_template(
        "drift_report.html",
        run_id=run_id,
        metadata=metadata,
        report=report,
    )


@bp.get("/jobs")
@login_required
@require_permission("read")
def jobs_page():
    page, offset = _parse_page()
    jobs, total = list_jobs(
        _db(), organization_id=g.user["organization_id"], limit=PAGE_SIZE, offset=offset
    )
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    return render_template("jobs.html", jobs=jobs, page=page, total_pages=total_pages, total=total)


@bp.get("/jobs/<job_id>")
@login_required
@require_permission("read")
def job_detail(job_id: str):
    job = get_job(_db(), organization_id=g.user["organization_id"], job_id=job_id)
    if not job:
        abort(404)
    return render_template("job_detail.html", job=job)


@bp.post("/jobs/<job_id>/cancel")
@login_required
def cancel_job(job_id: str):
    role = g.user.get("role")
    allow_any = role_has_permission(role, "cancel_any_job")
    if not allow_any and not role_has_permission(role, "cancel_own_job"):
        abort(403, description="You do not have permission to cancel jobs.")
    result = request_cancel_job(
        _db(),
        organization_id=g.user["organization_id"],
        job_id=job_id,
        actor_user_id=g.user["user_id"],
        allow_any=allow_any,
        request_id=g.request_id,
        source_ip=request.remote_addr,
    )
    if result == "not_found":
        abort(404)
    if result == "forbidden":
        abort(403, description="You may only cancel jobs that you submitted.")
    flash(f"Job status updated: {result.replace('_', ' ')}.", "success")
    return redirect(url_for("main.job_detail", job_id=job_id))


@bp.get("/exports/<export_id>")
@login_required
@require_permission("export")
def download_export(export_id: str):
    """Download a background job export strictly verifying tenant job ownership."""
    try:
        valid_id = validate_id(export_id)
    except ValueError:
        abort(404)
    org_id = g.user["organization_id"]
    with _db().transaction(org_id=org_id) as s:
        if _db().backend == "postgres":
            row = s.fetchone(
                "SELECT result FROM jobs WHERE organization_id = ? AND status = 'succeeded' "
                "AND result->>'export_id' = ? LIMIT 1",
                (org_id, valid_id),
            )
        else:
            row = s.fetchone(
                "SELECT result FROM jobs WHERE organization_id = ? AND status = 'succeeded' "
                "AND json_extract(result, '$.export_id') = ? LIMIT 1",
                (org_id, valid_id),
            )
    matched = json_loads(row.get("result"), {}) if row else None
    if not matched:
        abort(404)
    extension = str(matched.get("extension", ".csv"))
    path = _storage().export_path(valid_id, extension)
    if not path.is_file() or path.is_symlink():
        abort(404)
    mimetype_map = {
        ".csv": "text/csv; charset=utf-8",
        ".pdf": "application/pdf",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }
    return send_file(
        BytesIO(_storage().read_secure_file(path, migrate_legacy=True)),
        mimetype=mimetype_map.get(extension, "application/octet-stream"),
        as_attachment=True,
        download_name=str(matched.get("download_name", f"export{extension}")),
    )


@bp.get("/audit")
@login_required
@require_permission("audit_read")
def audit_page():
    org_id = g.user["organization_id"]
    page, offset = _parse_page()
    with _db().transaction(org_id=org_id) as s:
        total = int(
            s.scalar("SELECT COUNT(*) FROM audit_events WHERE organization_id = ?", (org_id,)) or 0
        )
        events = s.fetchall(
            "SELECT id, actor_user_id, action, resource_type, resource_id, outcome, "
            "request_id, source_ip, details, created_at "
            "FROM audit_events WHERE organization_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (org_id, PAGE_SIZE, offset),
        )
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    return render_template(
        "audit.html", events=events, page=page, total_pages=total_pages, total=total
    )


@bp.get("/api/v1/jobs/<job_id>")
@login_required
@require_permission("read")
@limiter.limit("120 per minute")
def api_job_status(job_id: str):
    job = get_job(_db(), organization_id=g.user["organization_id"], job_id=job_id)
    if not job:
        return _error_response(404, "The requested resource was not found.")
    return jsonify(
        {
            "id": job["id"],
            "kind": job["kind"],
            "status": job["status"],
            "progress": job["progress"],
            "attempt_count": job["attempt_count"],
            "max_attempts": job["max_attempts"],
            "started_at": job.get("started_at"),
            "result": job["result"],
            "error_code": job["error_code"],
            "error_message": job["error_message"],
            "created_at": job["created_at"],
            "completed_at": job["completed_at"],
        }
    )


@bp.get("/api/v1/datasets")
@login_required
@require_permission("read")
@limiter.limit("120 per minute")
def api_datasets():
    org_id = g.user["organization_id"]
    page, offset = _parse_page()
    with _db().transaction(org_id=org_id) as s:
        total = int(
            s.scalar(
                "SELECT COUNT(*) FROM datasets WHERE organization_id = ? AND deleted_at IS NULL",
                (org_id,),
            )
            or 0
        )
        rows = s.fetchall(
            "SELECT id, filename, extension, row_count, column_count, created_at "
            "FROM datasets WHERE organization_id = ? AND deleted_at IS NULL "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (org_id, PAGE_SIZE, offset),
        )
    return jsonify({"items": rows, "page": page, "page_size": PAGE_SIZE, "total": total})


@bp.get("/api/v1/models")
@login_required
@require_permission("read")
@limiter.limit("120 per minute")
def api_models():
    org_id = g.user["organization_id"]
    page, offset = _parse_page()
    with _db().transaction(org_id=org_id) as s:
        total = int(
            s.scalar(
                "SELECT COUNT(*) FROM model_runs WHERE organization_id = ? AND deleted_at IS NULL",
                (org_id,),
            )
            or 0
        )
        rows = s.fetchall(
            "SELECT id, dataset_id, champion_name, target_column, "
            "positive_label, status, created_at "
            "FROM model_runs WHERE organization_id = ? AND deleted_at IS NULL "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (org_id, PAGE_SIZE, offset),
        )
    return jsonify({"items": rows, "page": page, "page_size": PAGE_SIZE, "total": total})


def _error_response(code: int, message: str):
    if _wants_json():
        return jsonify(
            {"error": message, "code": code, "request_id": getattr(g, "request_id", None)}
        ), code
    return render_template("error.html", code=code, message=message), code


@bp.app_errorhandler(400)
def bad_request(error):
    return _error_response(
        400, getattr(error, "description", "The request could not be validated.")
    )


@bp.app_errorhandler(403)
def forbidden(error):
    return _error_response(
        403, getattr(error, "description", "You do not have permission for this resource.")
    )


@bp.app_errorhandler(404)
def not_found(_error):
    return _error_response(404, "The requested resource was not found.")


@bp.app_errorhandler(405)
def method_not_allowed(_error):
    return _error_response(405, "That HTTP method is not allowed for this endpoint.")


@bp.app_errorhandler(413)
def upload_too_large(_error):
    return _error_response(413, "The upload exceeds the configured 20 MB file-size limit.")


@bp.app_errorhandler(429)
def rate_limited(_error):
    return _error_response(
        429, "The operation limit was reached. Wait before submitting another request."
    )


@bp.app_errorhandler(503)
def service_unavailable(_error):
    body, code = _error_response(
        503, "A required service is temporarily unavailable. Retry shortly."
    )
    resp = make_response(body, code)
    resp.headers["Retry-After"] = "30"
    return resp


@bp.app_errorhandler(DatabaseUnavailableError)
def database_unavailable(_error):
    return service_unavailable(_error)


@bp.app_errorhandler(500)
def internal_server_error(_error):
    request_id = getattr(g, "request_id", "unavailable")
    current_app.logger.exception("Unhandled application error request_id=%s", request_id)
    return _error_response(
        500,
        f"The request could not be completed. Reference {request_id} when contacting support.",
    )


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    instance_root = Path(
        os.environ.get("BANKPROPENSITY_INSTANCE", Path.cwd() / "instance")
    ).resolve()
    environment = os.environ.get("BANKPROPENSITY_ENV", "development").strip().lower()
    configured_secret = os.environ.get("BANKPROPENSITY_SECRET_KEY")
    cookie_secure = os.environ.get("BANKPROPENSITY_COOKIE_SECURE", "0") == "1"
    default_db_url = f"sqlite:///{(instance_root / 'bankpropensity.db').as_posix()}"
    db_url = os.environ.get("BANKPROPENSITY_DATABASE_URL", default_db_url)
    trusted_proxies = _parse_trusted_proxy_hops(
        os.environ.get("BANKPROPENSITY_TRUSTED_PROXIES", "0")
    )
    session_hours = int(os.environ.get("BANKPROPENSITY_SESSION_HOURS", "8"))

    app.config.from_mapping(
        ENVIRONMENT=environment,
        SECRET_KEY=(
            configured_secret
            or (None if environment == "production" else secrets.token_urlsafe(48))
        ),
        ARTIFACT_SIGNING_KEY=os.environ.get("BANKPROPENSITY_ARTIFACT_SIGNING_KEY"),
        STORAGE_ENCRYPTION_KEY=os.environ.get("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY"),
        DATA_ROOT=instance_root,
        WORKER_HEARTBEAT_FILE=os.environ.get(
            "BANKPROPENSITY_WORKER_HEARTBEAT_FILE", str(instance_root / ".worker-heartbeat")
        ),
        WORKER_HEARTBEAT_MAX_AGE_SECONDS=90,
        DATABASE_URL=db_url,
        MAX_CONTENT_LENGTH=20 * 1024 * 1024,
        MAX_FORM_MEMORY_SIZE=512 * 1024,
        MAX_FORM_PARTS=250,
        CSRF_ENABLED=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=cookie_secure,
        SESSION_COOKIE_NAME="__Host-bp_session" if cookie_secure else "bp_session",
        SESSION_REFRESH_EACH_REQUEST=False,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=max(1, min(session_hours, 24))),
        RATELIMIT_STORAGE_URI=os.environ.get("BANKPROPENSITY_RATE_LIMIT_STORAGE_URI", "memory://"),
        RATELIMIT_HEADERS_ENABLED=True,
        RATELIMIT_SWALLOW_ERRORS=False,
        TRUSTED_PROXIES=trusted_proxies,
        METRICS_TOKEN=os.environ.get("BANKPROPENSITY_METRICS_TOKEN"),
        AUTO_MIGRATE=environment != "production",
        LOCAL_AUTO_AUTH=environment == "development",
        GUEST_ACCESS_ENABLED=os.environ.get("BANKPROPENSITY_GUEST_ACCESS", "0") == "1",
        GUEST_ACTIVITY_TOUCH_INTERVAL_SECONDS=300,
        DATABASE_POOL_REQUIRED=environment == "production",
    )
    if test_config:
        app.config.update(test_config)
        if "LOCAL_AUTO_AUTH" not in test_config:
            app.config["LOCAL_AUTO_AUTH"] = (
                app.config.get("ENVIRONMENT") == "development" and not app.config.get("TESTING")
            )
        if "DATABASE_POOL_REQUIRED" not in test_config:
            app.config["DATABASE_POOL_REQUIRED"] = app.config.get("ENVIRONMENT") == "production"

    configure_logging(
        level=os.environ.get("BANKPROPENSITY_LOG_LEVEL", "INFO"),
        json_format=app.config.get("ENVIRONMENT") == "production"
        or os.environ.get("BANKPROPENSITY_LOG_FORMAT", "json") == "json",
    )

    # Resolve after test_config so explicit test/development keys remain authoritative.
    secret = app.config.get("SECRET_KEY")
    if is_placeholder_secret(secret):
        raise RuntimeError(
            "BANKPROPENSITY_SECRET_KEY contains a sample placeholder; configure a unique secret."
        )
    if app.config.get("ENVIRONMENT") == "production" and (
        not isinstance(secret, str) or len(secret) < 32
    ):
        raise RuntimeError(
            "Production requires BANKPROPENSITY_SECRET_KEY with at least 32 characters."
        )

    app.config["ARTIFACT_SIGNING_KEY"] = resolve_signing_key(
        app.config.get("ARTIFACT_SIGNING_KEY"),
        environment=str(app.config.get("ENVIRONMENT", environment)),
        key_path=Path(app.config["DATA_ROOT"]) / ".artifact-signing-key",
    )

    effective_environment = str(app.config.get("ENVIRONMENT", environment))
    if (
        not app.testing
        and (effective_environment == "production" or app.config.get("GUEST_ACCESS_ENABLED"))
    ):
        encryption_key = app.config.get("STORAGE_ENCRYPTION_KEY")
        if (
            not isinstance(encryption_key, str)
            or len(encryption_key) < 32
            or is_placeholder_secret(encryption_key)
        ):
            raise RuntimeError(
                "Production and public guest-demo deployments require "
                "BANKPROPENSITY_STORAGE_ENCRYPTION_KEY with at least 32 characters."
            )

    if app.config.get("ENVIRONMENT") == "production":
        secret = app.config.get("SECRET_KEY")
        if not isinstance(secret, str) or len(secret) < 32:
            raise RuntimeError(
                "Production requires BANKPROPENSITY_SECRET_KEY with at least 32 characters."
            )
        resolve_signing_key(app.config.get("ARTIFACT_SIGNING_KEY"), environment="production")
        if not app.config.get("SESSION_COOKIE_SECURE"):
            raise RuntimeError("Production requires BANKPROPENSITY_COOKIE_SECURE=1 behind HTTPS.")
        if not app.config.get("CSRF_ENABLED"):
            raise RuntimeError("CSRF protection cannot be disabled in production.")
        rate_store = str(app.config.get("RATELIMIT_STORAGE_URI", ""))
        app.config["RATELIMIT_STORAGE_URI"] = secure_redis_url(
            rate_store, os.environ.get("BANKPROPENSITY_REDIS_CA_FILE")
        )
        db_url_cfg = str(app.config.get("DATABASE_URL", ""))
        app.config["DATABASE_URL"] = secure_postgres_url(
            db_url_cfg, os.environ.get("BANKPROPENSITY_POSTGRES_CA_FILE")
        )
        if app.config.get("RATELIMIT_SWALLOW_ERRORS"):
            raise RuntimeError("Rate limiting must not fail open in production.")

    # Never blindly trust arbitrary X-Forwarded-For headers; apply exact hop count only.
    hops = int(app.config.get("TRUSTED_PROXIES", 0))
    if not 0 <= hops <= MAX_TRUSTED_PROXY_HOPS:
        raise RuntimeError(f"TRUSTED_PROXIES must be between 0 and {MAX_TRUSTED_PROXY_HOPS}.")
    if hops > 0:
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=hops,
            x_proto=hops,
            x_host=0,
        )  # type: ignore[method-assign]

    db = Database(
        str(app.config["DATABASE_URL"]),
        require_tls=app.config.get("ENVIRONMENT") == "production",
        ca_file=os.environ.get("BANKPROPENSITY_POSTGRES_CA_FILE"),
    )
    if app.config.get("LOCAL_AUTO_AUTH") and (
        app.config.get("ENVIRONMENT") != "development" or db.backend != "sqlite"
    ):
        raise RuntimeError(
            "LOCAL_AUTO_AUTH is permitted only in development with a SQLite database."
        )
    if app.config.get("GUEST_ACCESS_ENABLED") and db.backend != "sqlite":
        raise RuntimeError(
            "GUEST_ACCESS_ENABLED requires SQLite; do not expose anonymous workspaces "
            "through the PostgreSQL production role model."
        )
    if (
        app.config.get("DATABASE_POOL_REQUIRED")
        and db.backend == "postgres"
        and not db.uses_postgres_pool
    ):
        raise RuntimeError(
            "Production requires psycopg-pool. Install the production extra "
            "with pip install '.[prod]'."
        )
    if app.config.get("ENVIRONMENT") == "production" and not app.testing:
        validate_postgres_runtime_role(db, worker=False)
    if app.config.get("AUTO_MIGRATE"):
        db.apply_migrations()
    app.extensions["db"] = db

    limiter.init_app(app)

    # Explicit fail-closed handler if Redis/Valkey rate-limit backend is unavailable.
    try:
        from redis.exceptions import RedisError

        @app.errorhandler(RedisError)
        def handle_redis_error(_err):
            current_app.logger.error("Rate-limit backend unavailable; failing closed with 503.")
            body, code = _error_response(
                503, "Rate-limit service temporarily unavailable. Retry shortly."
            )
            resp = make_response(body, code)
            resp.headers["Retry-After"] = "30"
            return resp
    except ImportError:
        pass

    app.register_blueprint(bp)
    return app
