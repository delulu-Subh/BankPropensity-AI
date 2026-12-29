"""Real-browser smoke test for upload/profile/delete and uncertain network retries."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright


def _assert_responsive_layout(page, phase: str) -> None:
    """Check the rendered page does not create horizontal viewport overflow."""
    for width in (320, 768, 1024, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(40)
        dimensions = page.evaluate(
            "() => ({client: document.documentElement.clientWidth, "
            "scroll: document.documentElement.scrollWidth})"
        )
        if dimensions["scroll"] > dimensions["client"] + 1:
            raise AssertionError(
                f"{phase} overflows horizontally at {width}px: {dimensions}"
            )


def _simulate_lost_upload_response(page, base_url: str, csv_data: bytes) -> None:
    """Commit an upload, discard its acknowledgement, then retry through the real browser form."""
    original_token = page.locator('input[name="upload_request_key"]').input_value()
    csrf_token = page.locator('form.upload-panel input[name="csrf_token"]').input_value()
    if not original_token or len(original_token) != 32:
        raise AssertionError("Upload request token is missing or malformed before submission.")
    if not csrf_token:
        raise AssertionError("Upload form did not expose its CSRF token.")

    # Use the browser context's cookie-sharing API client for the first POST. Deliberately
    # do not navigate or render its success response: from the UI's perspective the outcome
    # is uncertain, so the user retries the original form with its unchanged request token.
    first_response = page.context.request.post(
        f"{base_url}/datasets/upload",
        multipart={
            "csrf_token": csrf_token,
            "upload_request_key": original_token,
            "file": {
                "name": "browser-smoke.csv",
                "mimeType": "text/csv",
                "buffer": csv_data,
            },
        },
    )
    if first_response.status not in {200, 201, 302, 303}:
        raise AssertionError(
            "The first upload did not commit successfully before its acknowledgement "
            f"was discarded: status={first_response.status}."
        )
    first_committed_url = first_response.url.rstrip("/")
    if not re.search(r"/datasets/[a-f0-9]{32}$", first_committed_url):
        raise AssertionError(
            f"The first upload did not resolve to a saved dataset: {first_committed_url}."
        )

    # The browser remains on the original form and must retry with exactly the same key.
    if not page.url.endswith("/datasets/upload"):
        raise AssertionError("The simulated lost acknowledgement unexpectedly navigated the UI.")
    token = page.locator('input[name="upload_request_key"]').input_value()
    if token != original_token:
        raise AssertionError("The upload request token changed after the discarded response.")

    page.get_by_role("button", name=re.compile("Upload and profile")).click()
    page.wait_for_url(re.compile(r"/datasets/[a-f0-9]{32}$"), timeout=15_000)
    if page.locator("body").inner_text().count("browser-smoke.csv") < 1:
        raise AssertionError("The idempotent retry did not reach the saved dataset page.")
    if page.url.rstrip("/") != first_committed_url:
        raise AssertionError(
            "Retry created or opened a different dataset instead of replaying the first commit: "
            f"first={first_committed_url}, retry={page.url}"
        )


def main() -> int:
    base_url = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    browser_name = sys.argv[2].lower() if len(sys.argv) > 2 else "chromium"
    if browser_name not in {"chromium", "firefox", "webkit"}:
        raise ValueError("Browser must be one of: chromium, firefox, webkit.")
    csv_data = (
        b"age,segment,subscribed\n"
        b"24,retail,yes\n"
        b"28,small_business,no\n"
        b"31,retail,yes\n"
        b"35,small_business,no\n"
        b"42,retail,yes\n"
        b"48,small_business,no\n"
        b"53,retail,yes\n"
        b"61,small_business,no\n"
    )

    with sync_playwright() as playwright:
        browser_type = getattr(playwright, browser_name)
        browser = browser_type.launch()
        page = browser.new_page()
        page.goto(base_url, wait_until="networkidle")
        if "BankPropensity AI" not in page.title():
            raise AssertionError("The application home page did not render.")

        page.keyboard.press("Tab")
        skip_link_focused = page.locator(".skip-link").evaluate(
            "(element) => element === document.activeElement"
        )
        if not skip_link_focused:
            raise AssertionError("The skip-to-main-content link is not first in keyboard order.")

        page.goto(f"{base_url}/datasets/upload", wait_until="networkidle")
        file_input_labelled = page.locator("#dataset-file").evaluate(
            "(element) => Boolean(element.labels && element.labels.length === 1)"
        )
        if not file_input_labelled:
            raise AssertionError("The dataset file input has no programmatic label.")
        _assert_responsive_layout(page, "Upload page")
        page.locator('input[type="file"][name="file"]').set_input_files(
            {
                "name": "browser-smoke.csv",
                "mimeType": "text/csv",
                "buffer": csv_data,
            }
        )

        # Exercise uncertain-commit recovery in every supported browser engine: the
        # server accepts the first upload, the response is dropped, and the same form
        # token is submitted again. Exactly one dataset should be created.
        _simulate_lost_upload_response(page, base_url, csv_data)

        page.get_by_role("heading", name="browser-smoke.csv").wait_for()
        page.get_by_text("Column profile").wait_for()
        _assert_responsive_layout(page, "Dataset profile")
        page.set_viewport_size({"width": 1280, "height": 900})

        page.on("dialog", lambda dialog: dialog.accept())
        delete_responses = []
        page.on(
            "response",
            lambda response: delete_responses.append(
                (response.status, response.url)
            )
            if response.request.method == "POST" and "/datasets/" in response.url
            else None,
        )
        page.get_by_role("button", name="Delete dataset").click()
        try:
            page.wait_for_url(re.compile(r"/datasets$"), timeout=15_000)
        except Exception:
            print(f"Delete ended at: {page.url}")
            print("Delete page content:", page.locator("body").inner_text()[:5_000])
            print("Dataset POST responses:", delete_responses)
            log_path = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "gunicorn-e2e.log"
            if log_path.exists():
                print("Gunicorn server log:", log_path.read_text(errors="replace")[-15_000:])
            raise
        page.get_by_text("No matching datasets found").wait_for()
        browser.close()

    print(
        f"Browser smoke test passed ({browser_name}): lost-response retry, "
        "upload, profile, responsive layout and delete."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
