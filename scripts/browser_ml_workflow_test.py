"""Authenticated browser E2E for training, job polling, scoring and report exports."""

from __future__ import annotations

import csv
import io
import os
import re
import sys
import uuid
from pathlib import Path
from urllib.parse import urljoin

from browser_accessibility import assert_axe_clean
from playwright.sync_api import sync_playwright

from bankpropensity.auth import create_organization, provision_user
from bankpropensity.db import Database

PASSWORD = "Browser-ML-E2E-Only-2026!"
EMAIL = f"browser-ml-{uuid.uuid4().hex[:12]}@example.test"
SECOND_PASSWORD = "Browser-ML-Tenant-B-Only-2026!"
SECOND_EMAIL = f"browser-ml-b-{uuid.uuid4().hex[:12]}@example.test"
REVIEWER_PASSWORD = "Browser-ML-Reviewer-Only-2026!"
REVIEWER_EMAIL = f"browser-ml-reviewer-{uuid.uuid4().hex[:12]}@example.test"
RELEASE_MANAGER_PASSWORD = "Browser-ML-Release-Only-2026!"
RELEASE_MANAGER_EMAIL = f"browser-ml-release-{uuid.uuid4().hex[:12]}@example.test"


def _seed_owner(instance: Path) -> str:
    """Create two isolated tenant owners in the ephemeral CI SQLite database."""
    database_path = instance / "bankpropensity.db"
    db = Database(f"sqlite:///{database_path.as_posix()}")
    try:
        organization = create_organization(
            db,
            name="BankPropensity Browser ML E2E",
            slug=f"browser-ml-{uuid.uuid4().hex[:12]}",
        )
        provision_user(
            db,
            organization_id=organization["id"],
            email=EMAIL,
            password=PASSWORD,
            display_name="Browser ML E2E Owner",
            role="owner",
        )
        provision_user(
            db,
            organization_id=organization["id"],
            email=REVIEWER_EMAIL,
            password=REVIEWER_PASSWORD,
            display_name="Browser ML E2E Independent Reviewer",
            role="owner",
        )
        provision_user(
            db,
            organization_id=organization["id"],
            email=RELEASE_MANAGER_EMAIL,
            password=RELEASE_MANAGER_PASSWORD,
            display_name="Browser ML E2E Release Manager",
            role="owner",
        )
        with db.transaction() as session:
            seeded = session.fetchone(
                "SELECT id, is_active FROM users WHERE email = ?",
                (EMAIL,),
            )
            membership = session.fetchone(
                "SELECT role FROM memberships WHERE organization_id = ? AND user_id = ?",
                (organization["id"], seeded["id"] if seeded else ""),
            )
        if not seeded or not seeded["is_active"] or not membership:
            raise AssertionError("The authenticated E2E owner was not persisted.")

        second_org = create_organization(
            db,
            name="BankPropensity Browser ML E2E Tenant B",
            slug=f"browser-ml-b-{uuid.uuid4().hex[:12]}",
        )
        second_user = provision_user(
            db,
            organization_id=second_org["id"],
            email=SECOND_EMAIL,
            password=SECOND_PASSWORD,
            display_name="Browser ML E2E Tenant B Owner",
            role="owner",
        )
        with db.transaction() as session:
            second_membership = session.fetchone(
                "SELECT role FROM memberships WHERE organization_id = ? AND user_id = ?",
                (second_org["id"], second_user["id"]),
            )
        if not second_membership:
            raise AssertionError("The second tenant owner was not persisted.")
    finally:
        db.close()
    return SECOND_EMAIL


def _training_csv() -> bytes:
    """Return a balanced deterministic synthetic binary-classification dataset."""
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["age", "balance", "job", "contact", "subscribed"])
    jobs = ("admin", "services", "retired", "technician")
    contacts = ("cellular", "telephone")
    for index in range(360):
        age = 20 + (index * 7) % 55
        balance = 400 + (index * 173) % 7_000
        job = jobs[index % len(jobs)]
        contact = contacts[(index // 2) % len(contacts)]
        positive = (
            (age > 43 and balance > 2_600 and index % 4 != 0)
            or (job == "retired" and index % 3 != 0)
            or index % 11 == 0
        )
        writer.writerow([age, balance, job, contact, "yes" if positive else "no"])
    return output.getvalue().encode("utf-8")


def _scoring_csv() -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["age", "balance", "job", "contact"])
    writer.writerows(
        [
            [29, 1_250, "admin", "cellular"],
            [51, 5_900, "retired", "telephone"],
            [37, 3_100, "technician", "cellular"],
            [62, 6_700, "services", "telephone"],
        ]
    )
    return output.getvalue().encode("utf-8")


def _wait_for_terminal_job(page, *, timeout_ms: int = 300_000) -> str:
    """Wait for the real page poller to reload with a terminal job state."""
    page.wait_for_function(
        """() => {
          const root = document.querySelector("#job-status-root");
          const terminal = ["succeeded", "failed", "cancelled"];
          return Boolean(root && terminal.includes(root.dataset.status));
        }""",
        timeout=timeout_ms,
    )
    root = page.locator("#job-status-root")
    status = root.get_attribute("data-status") or ""
    if status != "succeeded":
        details = page.locator("#job-result-area").inner_text()
        raise AssertionError(f"Background job ended as {status}: {details}")
    return status


def _assert_form_accessibility(page, selector: str, phase: str) -> None:
    """Require visible form controls to expose programmatic accessible names."""
    form = page.locator(selector)
    form.wait_for()
    result = form.evaluate(
        """form => {
          const controls = Array.from(
            form.querySelectorAll("input:not([type=hidden]), select, textarea, button")
          ).filter(element => element.getClientRects().length > 0);
          const missing = [];
          for (const element of controls) {
            const aria = element.getAttribute("aria-label") || "";
            const labelledBy = (element.getAttribute("aria-labelledby") || "")
              .split(/\\s+/)
              .map(id => document.getElementById(id)?.innerText || "")
              .join(" ")
              .trim();
            const labels = Array.from(element.labels || [])
              .map(label => label.innerText || "")
              .join(" ")
              .trim();
            const content = element.tagName === "BUTTON"
              ? (element.innerText || element.textContent || "").trim()
              : "";
            const name = aria || labelledBy || labels
              || element.getAttribute("placeholder")
              || element.getAttribute("title")
              || content
              || element.value
              || "";
            if (!String(name).trim()) {
              missing.push({
                tag: element.tagName.toLowerCase(),
                type: element.getAttribute("type") || "",
                id: element.id,
                name: element.getAttribute("name") || ""
              });
            }
          }
          return {
            language: document.documentElement.getAttribute("lang"),
            mainLandmark: Boolean(document.querySelector("main#main-content")),
            missing
          };
        }"""
    )
    if not result["language"] or not result["mainLandmark"]:
        raise AssertionError(
            f"{phase} is missing its document language or main landmark."
        )
    if result["missing"]:
        raise AssertionError(
            f"{phase} has unnamed visible controls: {result['missing']}."
        )


def _assert_no_horizontal_overflow(page, phase: str) -> None:
    """Check narrow mobile and zoom-equivalent CSS viewports for page overflow."""
    original_width = page.evaluate("() => window.innerWidth")
    for width in (320, 640):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(50)
        dimensions = page.evaluate(
            "() => ({client: document.documentElement.clientWidth, "
            "scroll: document.documentElement.scrollWidth})"
        )
        if dimensions["scroll"] > dimensions["client"] + 1:
            raise AssertionError(
                f"{phase} overflows horizontally at {width}px: {dimensions}."
            )
    page.set_viewport_size({"width": max(1280, original_width), "height": 900})


def _exercise_offline_job_poll_recovery(page) -> None:
    """Drop browser connectivity during job polling and verify clean reconnection."""
    page.context.set_offline(True)
    try:
        page.locator("#job-result-area [data-poll-error]").wait_for(
            state="visible",
            timeout=12_000,
        )
    finally:
        page.context.set_offline(False)
    _wait_for_terminal_job(page)
    if page.locator("#job-result-area [data-poll-error]").count():
        raise AssertionError(
            "The recovered job page retained a stale transient polling warning."
        )


def main() -> int:
    base_url = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8001"
    instance = Path(
        os.environ.get("BANKPROPENSITY_INSTANCE", Path.cwd() / "instance")
    ).resolve()
    second_owner_email = _seed_owner(instance)

    training_payload = _training_csv()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(20_000)
        page.goto(f"{base_url}/login", wait_until="networkidle")
        assert_axe_clean(page, "Login page")
        page.locator("#login-email").fill(EMAIL)
        page.locator("#login-password").fill(PASSWORD)
        with page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.endswith("/login")
            )
        ) as login_response_info:
            page.get_by_role("button", name=re.compile("Sign in")).click()
        login_response = login_response_info.value
        if login_response.status != 302:
            message = page.locator("body").inner_text()
            raise AssertionError(
                "The seeded owner login was rejected: "
                f"HTTP {login_response.status}, page={message!r}, email={EMAIL}."
            )
        page.wait_for_load_state("networkidle")
        if page.url.endswith("/login") or page.locator("#login-email").count():
            raise AssertionError(
                f"Login returned a redirect but the browser remained on the login page: {page.url}"
            )

        for route, phase in (
            ("/workspace", "Authenticated workspace"),
            ("/datasets", "Dataset collection"),
            ("/models", "Model collection"),
            ("/jobs", "Job collection"),
            ("/audit", "Audit event collection"),
        ):
            page.goto(f"{base_url}{route}", wait_until="networkidle")
            assert_axe_clean(page, phase)

        page.goto(f"{base_url}/datasets/upload", wait_until="networkidle")
        page.locator("#dataset-file").set_input_files(
            {
                "name": "browser-ml-training.csv",
                "mimeType": "text/csv",
                "buffer": training_payload,
            }
        )
        page.get_by_role("button", name=re.compile("Upload and profile")).click()
        page.wait_for_url(re.compile(r"/datasets/[a-f0-9]{32}$"), timeout=60_000)
        dataset_id = page.url.rstrip("/").split("/")[-1]
        page.get_by_role("heading", name="browser-ml-training.csv").wait_for()
        assert_axe_clean(page, "Dataset detail and training form")
        _assert_form_accessibility(page, "#training-form", "Training form")
        page.locator("#training-form").wait_for()

        page.locator("#target-column").select_option("subscribed")
        page.wait_for_function(
            """() => {
              const select = document.querySelector("#positive-label");
              return Boolean(
                select && Array.from(select.options).some(option => option.value === "yes")
              );
            }""",
            timeout=10_000,
        )
        page.locator("#positive-label").select_option("yes")
        page.locator("#test-size").fill("0.2")
        page.locator("#scratch-epochs").fill("200")
        page.locator("#rf-estimators").fill("25")
        confirmation = page.locator("#confirm-alternative-target")
        if confirmation.count() and confirmation.is_visible():
            confirmation.check()
        page.get_by_role("button", name=re.compile("Queue training job")).click()
        page.wait_for_url(re.compile(r"/jobs/[a-f0-9-]+$"), timeout=20_000)
        train_job_id = page.url.rstrip("/").split("/")[-1]
        _exercise_offline_job_poll_recovery(page)
        assert_axe_clean(page, "Completed training job page")

        model_link = page.get_by_role("link", name=re.compile("View trained model"))
        model_link.wait_for()
        model_href = model_link.get_attribute("href")
        if not model_href:
            raise AssertionError("Successful training did not publish a model link.")
        model_url = urljoin(base_url, model_href)
        model_id = model_url.rstrip("/").split("/")[-1]

        # The model card is a tenant-authorized JSON export with lineage and fingerprints.
        model_card_response = page.context.request.get(
            f"{base_url}/models/{model_id}/card.json"
        )
        if model_card_response.status != 200:
            raise AssertionError(
                f"Model card export failed: HTTP {model_card_response.status}."
            )
        model_card = model_card_response.json()
        if (
            model_card.get("model", {}).get("model_run_id") != model_id
            or not model_card.get("reproducibility", {}).get("dataset_fingerprint_sha256")
            or not model_card.get("lineage", {}).get("source_dataset_id")
        ):
            raise AssertionError(
                "Model card omitted its run identity, fingerprint or source lineage."
            )

        # The model page and the feature-drift report are checked by axe-core.
        page.goto(f"{base_url}/models/{model_id}", wait_until="networkidle")
        assert_axe_clean(page, "Model evaluation page")

        # Exercise the model registry through the authenticated owner UI.
        page.get_by_label("Registration reason").fill(
            "E2E registration after model-card review"
        )
        page.get_by_role("button", name="Register model version").click()
        page.wait_for_load_state("networkidle")
        # Enforce maker/checker using distinct authenticated users in the same tenant.
        reviewer_page = browser.new_page()
        reviewer_page.set_default_timeout(20_000)
        reviewer_page.goto(f"{base_url}/login", wait_until="networkidle")
        reviewer_page.locator("#login-email").fill(REVIEWER_EMAIL)
        reviewer_page.locator("#login-password").fill(REVIEWER_PASSWORD)
        with reviewer_page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.endswith("/login")
            )
        ) as reviewer_login_info:
            reviewer_page.get_by_role("button", name=re.compile("Sign in")).click()
        reviewer_login = reviewer_login_info.value
        if reviewer_login.status != 302:
            raise AssertionError(
                f"Independent reviewer login failed: HTTP {reviewer_login.status}."
            )
        reviewer_page.wait_for_load_state("networkidle")
        reviewer_page.goto(f"{base_url}/models/{model_id}", wait_until="networkidle")
        reviewer_page.get_by_label("Approval evidence / review reason").fill(
            "E2E independent reviewer checked validation evidence"
        )
        reviewer_page.get_by_role("button", name="Approve version").click()
        reviewer_page.wait_for_load_state("networkidle")

        release_page = browser.new_page()
        release_page.set_default_timeout(20_000)
        release_page.goto(f"{base_url}/login", wait_until="networkidle")
        release_page.locator("#login-email").fill(RELEASE_MANAGER_EMAIL)
        release_page.locator("#login-password").fill(RELEASE_MANAGER_PASSWORD)
        with release_page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.endswith("/login")
            )
        ) as release_login_info:
            release_page.get_by_role("button", name=re.compile("Sign in")).click()
        release_login = release_login_info.value
        if release_login.status != 302:
            raise AssertionError(
                f"Separate release-manager login failed: HTTP {release_login.status}."
            )
        release_page.wait_for_load_state("networkidle")
        release_page.goto(f"{base_url}/models/{model_id}", wait_until="networkidle")
        release_page.get_by_label("Promotion reason").fill(
            "E2E separate release manager promotes independently approved version"
        )
        release_page.get_by_role("button", name="Promote to production").click()
        release_page.wait_for_load_state("networkidle")
        registry_response = release_page.context.request.get(
            f"{base_url}/models/{model_id}/registry"
        )
        if registry_response.status != 200:
            raise AssertionError(
                f"Model registry read failed: HTTP {registry_response.status}."
            )
        registry_state = registry_response.json()
        reviewer_page.close()
        release_page.close()
        if (
            registry_state.get("entry", {}).get("lifecycle_state") != "production"
            or not any(
                event.get("action") == "promoted"
                for event in registry_state.get("events", [])
            )
        ):
            raise AssertionError(
                "Owner registry workflow did not persist production state and promotion history."
            )
        assert_axe_clean(page, "Model page after independent production promotion")

        drift_file = page.locator("#drift-file")
        if not drift_file.count():
            raise AssertionError("Model page does not expose the drift comparison form.")
        drift_file.set_input_files({
            "name": "browser-drift-comparison.csv",
            "mimeType": "text/csv",
            "buffer": _scoring_csv(),
        })
        page.get_by_role("button", name=re.compile("Run drift comparison")).click()
        page.get_by_role("heading", name="Drift comparison").wait_for()
        assert_axe_clean(page, "Unlabelled model drift report")
        drift_text = page.locator("body").inner_text()
        if "Performance not measurable" not in drift_text:
            raise AssertionError(
                "Unlabelled drift input was incorrectly treated as a labelled "
                "performance evaluation."
            )

        # Single-record prediction runs through the authenticated browser form.
        page.goto(f"{base_url}/models/{model_id}/predict", wait_until="networkidle")
        assert_axe_clean(page, "Single-record prediction page")
        _assert_form_accessibility(page, "#predict-form", "Single-record prediction form")
        _assert_no_horizontal_overflow(page, "Single-record prediction page")
        with page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.endswith(f"/models/{model_id}/predict")
            )
        ) as prediction_response_info:
            page.get_by_role("button", name=re.compile("Calculate propensity")).click()
        prediction_response = prediction_response_info.value
        if prediction_response.status != 200:
            page_values = page.locator(
                "#predict-form input[name^='field__'], "
                "#predict-form select[name^='field__']"
            ).evaluate_all(
                "elements => elements.map(item => [item.name, item.value])"
            )
            raise AssertionError(
                "Single-record scoring was rejected: "
                f"HTTP {prediction_response.status}, "
                f"page={page.locator('body').inner_text()!r}, "
                f"submitted_fields={page_values!r}."
            )
        page.locator(".probability-display strong").wait_for()
        predicted = page.locator(".probability-display strong").inner_text().strip()
        if not predicted or "%" not in predicted:
            raise AssertionError(
                "Single-record scoring returned no probability: "
                f"{predicted!r}; page={page.locator('body').inner_text()!r}."
            )

        # Batch scoring is queued and executed by the real worker process.
        page.goto(f"{base_url}/models/{model_id}/batch-score", wait_until="networkidle")
        assert_axe_clean(page, "Batch scoring page")
        _assert_form_accessibility(
            page, "form[enctype='multipart/form-data']", "Batch scoring form"
        )
        _assert_no_horizontal_overflow(page, "Batch scoring page")
        page.locator("#batch-file").set_input_files(
            {
                "name": "browser-ml-batch.csv",
                "mimeType": "text/csv",
                "buffer": _scoring_csv(),
            }
        )
        page.get_by_role("button", name=re.compile("Queue batch scoring job")).click()
        page.wait_for_url(re.compile(r"/jobs/[a-f0-9-]+$"), timeout=20_000)
        batch_job_id = page.url.rstrip("/").split("/")[-1]
        _wait_for_terminal_job(page)
        batch_download = page.locator("#job-result-area a[href^='/exports/']")
        batch_download.wait_for()
        batch_href = batch_download.get_attribute("href")
        if not batch_href:
            raise AssertionError("Successful batch scoring did not publish an export link.")
        batch_export_id = batch_href.rstrip("/").split("/")[-1]
        batch_response = page.context.request.get(urljoin(base_url, batch_href))
        batch_bytes = batch_response.body()
        if (
            batch_response.status != 200
            or b"propensity_probability" not in batch_bytes
        ):
            raise AssertionError(
                "Batch scoring export failed integrity checks: "
                f"HTTP {batch_response.status}."
            )

        # Verify direct model workbook export is authenticated and is a real XLSX.
        xlsx_response = page.context.request.get(
            f"{base_url}/models/{model_id}/metrics.xlsx"
        )
        if xlsx_response.status != 200 or not xlsx_response.body().startswith(b"PK"):
            raise AssertionError(
                f"Direct metrics workbook export failed: HTTP {xlsx_response.status}."
            )

        # The asynchronous PDF report path covers another worker job kind and export.
        page.goto(model_url, wait_until="networkidle")
        page.get_by_role("button", name=re.compile("Generate PDF as async job")).click()
        page.wait_for_url(re.compile(r"/jobs/[a-f0-9-]+$"), timeout=20_000)
        report_job_id = page.url.rstrip("/").split("/")[-1]
        _wait_for_terminal_job(page)
        report_download = page.locator("#job-result-area a[href^='/exports/']")
        report_download.wait_for()
        report_href = report_download.get_attribute("href")
        if not report_href:
            raise AssertionError("Successful PDF report job did not publish an export link.")
        report_export_id = report_href.rstrip("/").split("/")[-1]
        report_response = page.context.request.get(urljoin(base_url, report_href))
        if report_response.status != 200 or not report_response.body().startswith(b"%PDF-"):
            raise AssertionError(
                f"Asynchronous PDF export failed: HTTP {report_response.status}."
            )

        # Confirm that the owner can view all completed jobs and their persisted states.
        for job_id, kind in (
            (train_job_id, "training"),
            (batch_job_id, "batch scoring"),
            (report_job_id, "report"),
        ):
            page.goto(f"{base_url}/jobs/{job_id}", wait_until="networkidle")
            status = page.locator("#job-status-root").get_attribute("data-status")
            if status != "succeeded":
                raise AssertionError(f"Completed {kind} job is not visible to its owner.")

        # Preserve a second copy of the authenticated cookie to verify server-side
        # logout revocation, not merely deletion of the browser's local cookie.
        stale_context = browser.new_context()
        stale_context.add_cookies(page.context.cookies(base_url))
        stale_client = stale_context.request

        with page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.endswith("/logout")
            )
        ) as logout_response_info:
            page.locator("form[action='/logout'] button[type='submit']").click()
        logout_response = logout_response_info.value
        if logout_response.status != 302:
            raise AssertionError(
                "Owner logout did not complete successfully through its browser form: "
                f"HTTP {logout_response.status}, "
                f"page={page.locator('body').inner_text()!r}."
            )
        page.wait_for_url(re.compile(r"/login$"))
        revoked_response = stale_client.get(f"{base_url}/api/v1/models")
        if revoked_response.status != 401:
            raise AssertionError(
                "A copied pre-logout session remained valid after server-side revocation: "
                f"HTTP {revoked_response.status}."
            )
        stale_context.close()

        # After logout, anonymous API requests must not expose model/job/export metadata.
        anonymous_jobs = page.context.request.get(f"{base_url}/api/v1/jobs/{train_job_id}")
        if anonymous_jobs.status != 401:
            raise AssertionError(
                f"Anonymous job status must return 401, got {anonymous_jobs.status}."
            )

        # Sign in as a different tenant and attempt to enumerate Tenant A's resources.
        page.goto(f"{base_url}/login", wait_until="networkidle")
        page.locator("#login-email").fill(second_owner_email)
        page.locator("#login-password").fill(SECOND_PASSWORD)
        with page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.endswith("/login")
            )
        ) as second_login_info:
            page.get_by_role("button", name=re.compile("Sign in")).click()
        second_login = second_login_info.value
        if second_login.status != 302:
            raise AssertionError(
                f"Tenant B owner login failed: HTTP {second_login.status}."
            )
        page.wait_for_load_state("networkidle")
        assert_axe_clean(page, "Tenant B authenticated workspace")

        protected_resources = (
            f"/datasets/{dataset_id}",
            f"/models/{model_id}",
            f"/models/{model_id}/predict",
            f"/models/{model_id}/batch-score",
            f"/models/{model_id}/report.pdf",
            f"/models/{model_id}/metrics.xlsx",
            f"/jobs/{train_job_id}",
            f"/jobs/{batch_job_id}",
            f"/jobs/{report_job_id}",
            f"/api/v1/jobs/{train_job_id}",
            f"/exports/{batch_export_id}",
            f"/exports/{report_export_id}",
        )
        for path in protected_resources:
            response = page.context.request.get(f"{base_url}{path}")
            if response.status != 404:
                raise AssertionError(
                    "Cross-tenant resource lookup must be indistinguishable from missing: "
                    f"path={path}, HTTP {response.status}."
                )

        tenant_b_workspace = page.context.request.get(f"{base_url}/workspace")
        if tenant_b_workspace.status != 200:
            raise AssertionError(
                f"Tenant B could not access its own workspace: HTTP {tenant_b_workspace.status}."
            )

        print(
            "Authenticated ML browser workflow passed: "
            f"dataset={dataset_id}, model={model_id}, "
            f"training_job={train_job_id}, batch_job={batch_job_id}, "
            f"report_job={report_job_id}, prediction={predicted}; "
            "logout revocation, anonymous denial and cross-tenant isolation passed."
        )
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
