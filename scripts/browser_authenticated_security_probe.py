"""Authenticated dynamic security probes against a disposable local CI instance.

This supplements, but never replaces, independent penetration testing or DAST.
It exercises real HTTP/session/CSRF/tenant boundaries without attacking public hosts.
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright

from bankpropensity.auth import create_organization, provision_user
from bankpropensity.db import Database, utcnow_iso

PASSWORD = "Authenticated-Dast-CI-Only-2026!"
EMAIL_A = f"dast-owner-a-{uuid.uuid4().hex[:10]}@example.test"
EMAIL_B = f"dast-owner-b-{uuid.uuid4().hex[:10]}@example.test"


def _seed_two_tenants(instance: Path) -> str:
    """Create two tenant owners and one foreign dataset row in the isolated CI database."""
    database = Database(f"sqlite:///{(instance / 'bankpropensity.db').as_posix()}")
    foreign_dataset_id = uuid.uuid4().hex
    try:
        org_a = create_organization(
            database,
            name="Authenticated DAST Tenant A",
            slug=f"dast-a-{uuid.uuid4().hex[:10]}",
        )
        provision_user(
            database,
            organization_id=org_a["id"],
            email=EMAIL_A,
            password=PASSWORD,
            display_name="Authenticated DAST Owner A",
            role="owner",
        )
        org_b = create_organization(
            database,
            name="Authenticated DAST Tenant B",
            slug=f"dast-b-{uuid.uuid4().hex[:10]}",
        )
        owner_b = provision_user(
            database,
            organization_id=org_b["id"],
            email=EMAIL_B,
            password=PASSWORD,
            display_name="Authenticated DAST Owner B",
            role="owner",
        )
        now = utcnow_iso()
        with database.transaction(
            org_id=org_b["id"],
            user_id=owner_b["id"],
            immediate=True,
        ) as session:
            session.execute(
                "INSERT INTO datasets "
                "(id, organization_id, created_by, filename, extension, object_key, "
                "metadata, metadata_schema_version, row_count, column_count, size_bytes, "
                "sha256, status, created_at) "
                "VALUES (?, ?, ?, ?, '.csv', ?, '{}', 2, 3, 2, 128, ?, 'ready', ?)",
                (
                    foreign_dataset_id,
                    org_b["id"],
                    owner_b["id"],
                    "tenant-b-private.csv",
                    f"org/{org_b['id']}/datasets/{foreign_dataset_id}.csv",
                    "a" * 64,
                    now,
                ),
            )
    finally:
        database.close()
    return foreign_dataset_id


def _assert(condition: bool, name: str, details: str, results: list[dict[str, str]]) -> None:
    if not condition:
        raise AssertionError(f"{name}: {details}")
    results.append({"check": name, "result": "passed", "details": details})


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python scripts/browser_authenticated_security_probe.py BASE_URL")
    base_url = sys.argv[1].rstrip("/") + "/"
    if not base_url.startswith("http://127.0.0.1:"):
        raise SystemExit("Security probes may only run against a local loopback CI server.")
    instance = Path(
        os.environ.get("BANKPROPENSITY_INSTANCE", "instance")
    ).resolve()
    foreign_dataset_id = _seed_two_tenants(instance)
    results: list[dict[str, str]] = []
    started = time.perf_counter()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        anonymous = browser.new_context()
        anonymous_page = anonymous.new_page()
        anonymous_page.goto(urljoin(base_url, "login"), wait_until="networkidle")
        csrf_token = anonymous_page.locator('input[name="csrf_token"]').input_value()
        xss_payload = '<img src=x onerror="alert(1)">'
        reflected = anonymous.request.post(
            urljoin(base_url, "login"),
            form={
                "email": xss_payload,
                "password": "not-a-valid-password",
                "csrf_token": csrf_token,
            },
        )
        reflected_body = reflected.text()
        _assert(
            reflected.status == 401 and xss_payload not in reflected_body,
            "reflected-xss-output-encoding",
            "Invalid-login email input is rendered escaped rather than as executable markup.",
            results,
        )

        login_page = anonymous.new_page()
        login_page.goto(
            urljoin(base_url, "login?next=https%3A%2F%2Fevil.example"),
            wait_until="networkidle",
        )
        pre_login_cookies = anonymous.cookies(base_url)
        session_cookie_names = {"bp_session", "__Host-bp_session"}
        login_page.locator("#login-email").fill(EMAIL_A)
        login_page.locator("#login-password").fill(PASSWORD)
        with login_page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.split("?", 1)[0].rstrip("/").endswith("/login")
            )
        ) as login_response_info:
            login_page.get_by_role("button", name="Sign in").click()
        login_response = login_response_info.value
        _assert(
            login_response.status == 302,
            "authenticated-login-success",
            (
                "The synthetic owner login must succeed before session rotation is checked; "
                f"HTTP {login_response.status}, URL={login_page.url!r}, "
                f"response_location={login_response.headers.get('location', '')!r}."
            ),
            results,
        )
        login_page.wait_for_load_state("networkidle")
        _assert(
            login_page.url.startswith(base_url)
            and "evil.example" not in login_page.url
            and not login_page.url.rstrip("/").endswith("/login"),
            "open-redirect-login-next",
            (
                "A successful authentication remains on the application origin and "
                "does not return to the login form."
            ),
            results,
        )
        post_login_cookies = anonymous.cookies(base_url)
        pre_session = next(
            (
                cookie["value"]
                for cookie in pre_login_cookies
                if cookie["name"] in session_cookie_names
            ),
            "",
        )
        post_session = next(
            (
                cookie["value"]
                for cookie in post_login_cookies
                if cookie["name"] in session_cookie_names
            ),
            "",
        )
        session_cookie = next(
            (
                cookie
                for cookie in post_login_cookies
                if cookie["name"] in session_cookie_names
            ),
            {},
        )
        _assert(
            bool(post_session) and post_session != pre_session,
            "session-fixation-rotation",
            (
                "The signed session cookie changes at successful authentication; "
                f"cookie_name={session_cookie.get('name', '')!r}, "
                f"pre_present={bool(pre_session)}, post_present={bool(post_session)}, "
                f"cookie_changed={post_session != pre_session}."
            ),
            results,
        )
        _assert(
            session_cookie.get("name") in session_cookie_names
            and bool(session_cookie.get("httpOnly"))
            and session_cookie.get("sameSite", "").lower() == "lax",
            "session-cookie-flags",
            "Authenticated session cookie is HttpOnly and SameSite=Lax.",
            results,
        )

        workspace_response = login_page.goto(
            urljoin(base_url, "workspace"), wait_until="networkidle"
        )
        headers = {
            key.lower(): value
            for key, value in (workspace_response.headers if workspace_response else {}).items()
        }
        required_headers = {
            "x-content-type-options": "nosniff",
            "x-frame-options": "DENY",
            "referrer-policy": "strict-origin-when-cross-origin",
        }
        for header, expected in required_headers.items():
            _assert(
                headers.get(header, "").lower() == expected.lower(),
                f"security-header-{header}",
                f"{header} is set to {expected}.",
                results,
            )
        csp = headers.get("content-security-policy", "")
        _assert(
            "default-src 'self'" in csp
            and "object-src 'none'" in csp
            and "frame-ancestors 'none'" in csp,
            "content-security-policy",
            "CSP applies same-origin defaults and denies plugins and framing.",
            results,
        )
        _assert(
            headers.get("cache-control", "").lower().find("no-store") >= 0,
            "authenticated-response-no-store",
            "Authenticated workspace responses are marked no-store.",
            results,
        )

        csrf_rejected = anonymous.request.post(
            urljoin(base_url, "logout"),
            form={},
        )
        _assert(
            csrf_rejected.status == 400,
            "csrf-missing-token-rejected",
            "Authenticated state-changing logout rejects a request without a CSRF token.",
            results,
        )
        still_authenticated = anonymous.request.get(urljoin(base_url, "workspace"))
        _assert(
            still_authenticated.status == 200,
            "csrf-rejection-preserves-session",
            "Rejected CSRF request does not revoke or corrupt the active session.",
            results,
        )

        dataset_page = anonymous.request.get(urljoin(base_url, "api/v1/datasets"))
        _assert(
            dataset_page.status == 200,
            "authenticated-dataset-api",
            "Authenticated tenant can read its own dataset collection.",
            results,
        )
        listed_ids = {
            str(item.get("id"))
            for item in dataset_page.json().get("items", [])
        }
        _assert(
            foreign_dataset_id not in listed_ids,
            "cross-tenant-dataset-list-isolation",
            "Tenant A dataset API response excludes Tenant B's seeded dataset.",
            results,
        )
        foreign_page = anonymous.request.get(
            urljoin(base_url, f"datasets/{foreign_dataset_id}")
        )
        _assert(
            foreign_page.status == 404,
            "cross-tenant-dataset-idor",
            "Tenant A receives indistinguishable 404 for Tenant B's dataset.",
            results,
        )
        foreign_api = anonymous.request.get(
            urljoin(base_url, f"api/v1/jobs/{foreign_dataset_id}")
        )
        _assert(
            foreign_api.status == 404,
            "cross-tenant-api-resource-enumeration",
            "Unknown/foreign job identifiers return 404 without cross-tenant disclosure.",
            results,
        )

        injection_value = "' OR 1=1--"
        injection_page = anonymous.request.get(
            urljoin(base_url, "datasets/" + injection_value.replace(" ", "%20"))
        )
        _assert(
            injection_page.status in {400, 404},
            "identifier-injection-handled",
            "SQL-like resource identifier payload is rejected as invalid or not found.",
            results,
        )

        anonymous_page.close()
        login_page.close()
        anonymous.dispose()
        browser.close()

    report = {
        "probe_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "target": "local disposable CI instance only",
        "authenticated_identity": "synthetic owner account in isolated SQLite database",
        "checks_passed": len(results),
        "checks_failed": 0,
        "duration_seconds": round(time.perf_counter() - started, 4),
        "results": results,
        "scope_note": (
            "Automated authenticated dynamic security regression probes. This is not an "
            "OWASP ZAP full scan, independent penetration test, authenticated DAST certification, "
            "or assessment of the public demo/production deployment."
        ),
    }
    output = Path("artifacts/authenticated_security_probe.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
