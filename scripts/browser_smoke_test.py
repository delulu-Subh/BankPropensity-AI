"""Real-browser smoke test for the local authenticated upload/profile/delete flow."""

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
        page.get_by_role("button", name=re.compile("Upload and profile")).click()
        try:
            page.wait_for_url(re.compile(r"/datasets/[a-f0-9]{32}$"), timeout=15_000)
        except Exception:
            print(f"Upload ended at: {page.url}")
            print("Upload page content:", page.locator("body").inner_text()[:5_000])
            log_path = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "gunicorn-e2e.log"
            if log_path.exists():
                print("Gunicorn server log:", log_path.read_text(errors="replace")[-15_000:])
            raise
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

    print(f"Browser smoke test passed ({browser_name}): upload, profile, and delete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
