"""Real-browser smoke test for upload/profile/delete and uncertain network retries."""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

from browser_accessibility import assert_axe_clean
from playwright.sync_api import sync_playwright


def _assert_responsive_layout(page, phase: str) -> None:
    """Check the rendered page does not create horizontal viewport overflow."""
    for width in (320, 640, 768, 1024, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_function(
            "(expected) => document.documentElement.clientWidth === expected "
            "&& window.matchMedia('(max-width: 680px)').matches === (expected <= 680)",
            arg=width,
            timeout=1500,
        )
        page.evaluate(
            """() => {
              for (const animation of document.getAnimations({subtree: true})) {
                try {
                  animation.finish();
                } catch (error) {
                  animation.cancel();
                }
              }
            }"""
        )
        page.wait_for_function(
            """(expectedWidth) => {
              const main = document.querySelector(".app-main.has-sidebar");
              const content = document.querySelector(".app-content.container");
              if (main) {
                const margin = Number.parseFloat(getComputedStyle(main).marginLeft);
                const expected = expectedWidth <= 900
                  ? 0
                  : expectedWidth <= 1120 ? 228 : 254;
                if (Math.abs(margin - expected) > 1) return false;
              }
              if (content && expectedWidth <= 680) {
                const padding = Number.parseFloat(getComputedStyle(content).paddingLeft);
                if (Math.abs(padding - 15) > 1) return false;
              }
              return true;
            }""",
            arg=width,
            timeout=2500,
        )
        dimensions = page.evaluate(
            """() => {
              const client = document.documentElement.clientWidth;
              const scroll = document.documentElement.scrollWidth;
              const offenders = Array.from(document.body.querySelectorAll("*"))
                .map(element => {
                  const rect = element.getBoundingClientRect();
                  const style = getComputedStyle(element);
                  return {
                    tag: element.tagName,
                    id: element.id,
                    className: typeof element.className === "string" ? element.className : "",
                    left: Math.round(rect.left),
                    right: Math.round(rect.right),
                    width: Math.round(rect.width),
                    minWidth: style.minWidth,
                    position: style.position,
                    overflowX: style.overflowX,
                    text: (element.innerText || "").trim().slice(0, 90)
                  };
                })
                .filter(item => item.right > client + 1 && item.width > 0)
                .sort((a, b) => b.right - a.right)
                .slice(0, 12);
              const selectors = [
                "html",
                "body",
                ".app-layout",
                ".app-main",
                ".app-content",
                ".app-footer",
                ".app-sidebar"
              ];
              const layout = selectors.map(selector => {
                const element = document.querySelector(selector);
                if (!element) return {selector, present: false};
                const rect = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return {
                  selector,
                  left: Math.round(rect.left),
                  right: Math.round(rect.right),
                  width: Math.round(rect.width),
                  scrollWidth: element.scrollWidth,
                  clientWidth: element.clientWidth,
                  minWidth: style.minWidth,
                  maxWidth: style.maxWidth,
                  marginLeft: style.marginLeft,
                  paddingLeft: style.paddingLeft,
                  paddingRight: style.paddingRight,
                  flex: style.flex,
                  position: style.position,
                  overflowX: style.overflowX,
                  inlineStyle: element.getAttribute("style")
                };
              });
              const matchedRules = [];
              function walkRules(rules, conditions, href) {
                for (const rule of Array.from(rules || [])) {
                  if (rule.cssRules && !rule.selectorText) {
                    const condition = rule.conditionText
                      || rule.media?.mediaText
                      || rule.cssText.slice(0, 100);
                    const nextConditions = [...conditions, condition];
                    walkRules(rule.cssRules, nextConditions, href);
                  } else if (
                    rule.selectorText
                    && (
                      rule.selectorText.includes(".app-main")
                      || rule.selectorText.includes(".app-content.container")
                    )
                  ) {
                    matchedRules.push({
                      href,
                      selector: rule.selectorText,
                      cssText: rule.style?.cssText || "",
                      conditions,
                      conditionsMatch: conditions.every(condition =>
                        !condition.startsWith("(") || window.matchMedia(condition).matches
                      )
                    });
                  }
                }
              }
              const styleSheetDiagnostics = [];
              for (const sheet of Array.from(document.styleSheets)) {
                try {
                  const rules = Array.from(sheet.cssRules || []);
                  styleSheetDiagnostics.push({
                    href: sheet.href,
                    disabled: sheet.disabled,
                    type: sheet.type,
                    ruleCount: rules.length,
                    ruleSamples: rules.slice(0, 6).map(rule => ({
                      constructor: rule.constructor?.name || "",
                      type: rule.type,
                      selectorText: rule.selectorText || "",
                      cssText: rule.cssText?.slice(0, 180) || "",
                      hasNestedRules: Boolean(rule.cssRules),
                      nestedRuleCount: rule.cssRules?.length ?? null
                    }))
                  });
                  walkRules(rules, [], sheet.href);
                } catch (error) {
                  styleSheetDiagnostics.push({
                    href: sheet.href,
                    inaccessible: String(error)
                  });
                }
              }
              return {
                client,
                scroll,
                scrollX: window.scrollX,
                innerWidth: window.innerWidth,
                screenWidth: window.screen.width,
                devicePixelRatio: window.devicePixelRatio,
                visualViewport: window.visualViewport ? {
                  width: window.visualViewport.width,
                  height: window.visualViewport.height,
                  scale: window.visualViewport.scale
                } : null,
                mediaQueries: {
                  max680: window.matchMedia("(max-width: 680px)").matches,
                  max900: window.matchMedia("(max-width: 900px)").matches,
                  max1120: window.matchMedia("(max-width: 1120px)").matches
                },
                layout,
                matchedRules,
                styleSheetDiagnostics,
                stylesheets: Array.from(document.styleSheets).map(sheet => sheet.href),
                offenders
              };
            }"""
        )
        if dimensions["scroll"] > dimensions["client"] + 1:
            raise AssertionError(
                f"{phase} overflows horizontally at {width}px: {dimensions}"
            )



def _assert_upload_accessibility(page) -> None:
    """Check upload help/error associations and keyboard access to every action."""
    file_input = page.locator("#dataset-file")
    if file_input.evaluate("(element) => element.labels.length") != 1:
        raise AssertionError("The dataset file input must have one programmatic label.")

    file_descriptions = set((file_input.get_attribute("aria-describedby") or "").split())
    if file_descriptions != {"dataset-file-help", "dataset-file-error"}:
        raise AssertionError(
            f"The file input has incomplete help/error associations: {file_descriptions}."
        )
    error_region = page.locator("#dataset-file-error")
    if error_region.get_attribute("role") != "alert":
        raise AssertionError("Upload validation errors must use role=alert.")
    if error_region.get_attribute("aria-live") != "assertive":
        raise AssertionError("Upload validation errors must be announced assertively.")

    sheet_input = page.locator("#sheet-name")
    if sheet_input.evaluate("(element) => element.labels.length") != 1:
        raise AssertionError("The worksheet name input must have one programmatic label.")
    if sheet_input.get_attribute("aria-describedby") != "sheet-name-help":
        raise AssertionError("The worksheet name input is missing its help-text association.")

    # Verify a keyboard-only path from the file picker through worksheet input,
    # cancel link and primary submit button.
    file_input.focus()
    active_file = page.evaluate(
        "() => document.activeElement && document.activeElement.id"
    )
    if active_file != "dataset-file":
        raise AssertionError("The dataset file picker is not keyboard focusable.")
    page.keyboard.press("Tab")
    active_sheet = page.evaluate(
        "() => document.activeElement && document.activeElement.id"
    )
    if active_sheet != "sheet-name":
        raise AssertionError("Tab from the file picker must reach worksheet name.")
    page.keyboard.press("Tab")
    if not page.evaluate("() => document.activeElement.matches('a.text-link')"):
        raise AssertionError("Tab from worksheet name must reach the Cancel link.")
    page.keyboard.press("Tab")
    if not page.evaluate("() => document.activeElement.matches('button[type=submit]')"):
        raise AssertionError("Tab from Cancel must reach the primary upload action.")

    # A 640 CSS-pixel viewport approximates 200% zoom on a 1280px desktop viewport.
    page.set_viewport_size({"width": 640, "height": 900})
    _assert_responsive_layout(page, "Upload page at 200%-zoom-equivalent width")
    page.set_viewport_size({"width": 640, "height": 900})
    for selector in (
        "#sheet-name",
        "form.upload-panel a.text-link",
        "form.upload-panel button[type=submit]",
    ):
        if not page.locator(selector).is_visible():
            raise AssertionError(
                f"Critical upload control is not visible at the zoom-equivalent width: {selector}"
            )

    # Invalid extensions must be announced and rejected before any upload is sent.
    file_input.set_input_files(
        {"name": "unsupported.txt", "mimeType": "text/plain", "buffer": b"not a dataset"}
    )
    if "Unsupported file type" not in error_region.inner_text():
        raise AssertionError("An unsupported file selection did not produce an accessible error.")
    if file_input.input_value():
        raise AssertionError("The unsupported file remained selected after validation.")
    if page.locator("[data-file-name]").inner_text() != "No file selected":
        raise AssertionError("The file-name announcement was not reset after validation.")


def _simulate_lost_upload_response(page, base_url: str, csv_data: bytes) -> None:
    """Exercise offline failure and post-commit lost-response retries in a real browser."""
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

    # Simulate a genuine browser-offline submission while the user still has the
    # original form open. The request must fail before reaching the server; reconnecting
    # must leave the request token and selected file intact for a safe retry.
    page.context.set_offline(True)
    try:
        offline_result = page.evaluate(
            """async () => {
              const form = document.querySelector("form.upload-panel");
              if (!form) throw new Error("Upload form is missing.");
              try {
                const response = await fetch(form.action || window.location.href, {
                  method: "POST",
                  body: new FormData(form),
                  credentials: "same-origin"
                });
                return {networkError: false, status: response.status};
              } catch (error) {
                return {networkError: true, name: error?.name || "Error"};
              }
            }"""
        )
    finally:
        page.context.set_offline(False)
    if not offline_result.get("networkError"):
        raise AssertionError(
            "A browser-offline upload unexpectedly reached the server: "
            f"{offline_result}."
        )

    # The browser remains on the original form and must retry with exactly the same key.
    if not page.url.endswith("/datasets/upload"):
        raise AssertionError("The simulated lost acknowledgement unexpectedly navigated the UI.")
    token = page.locator('input[name="upload_request_key"]').input_value()
    if token != original_token:
        raise AssertionError(
            "The upload request token changed after a failed or discarded response."
        )

    duplicate_submit_state = {"post_count": 0}

    def delay_and_count_upload(route) -> None:
        if route.request.method == "POST":
            duplicate_submit_state["post_count"] += 1
            # Keep the request pending long enough to exercise the submit lock.
            time.sleep(0.5)
        route.continue_()

    upload_route = f"{base_url}/datasets/upload"
    page.route(upload_route, delay_and_count_upload)
    try:
        submit_state = page.evaluate(
            """() => {
              const form = document.querySelector("form.upload-panel");
              const button = form && form.querySelector('button[type="submit"]');
              if (!form || !button) throw new Error("Upload submit button is missing.");
              button.click();
              const disabledAfterFirstClick = button.disabled;
              button.click();
              return {
                disabledAfterFirstClick,
                disabledAfterSecondClick: button.disabled,
                submitting: form.dataset.submitting,
                busy: form.getAttribute("aria-busy")
              };
            }"""
        )
        if (
            not submit_state["disabledAfterFirstClick"]
            or not submit_state["disabledAfterSecondClick"]
        ):
            raise AssertionError(
                f"The upload button was not locked synchronously: {submit_state}."
            )
        if submit_state["submitting"] != "true" or submit_state["busy"] != "true":
            raise AssertionError(
                f"The upload form did not expose its submitting state: {submit_state}."
            )
        page.wait_for_url(re.compile(r"/datasets/[a-f0-9]{32}$"), timeout=15_000)
    finally:
        page.unroute(upload_route, delay_and_count_upload)
    if duplicate_submit_state["post_count"] != 1:
        raise AssertionError(
            "Rapid double activation must emit exactly one upload POST; "
            f"observed {duplicate_submit_state['post_count']}."
        )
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
        page = browser.new_page(
            reduced_motion="reduce",
            viewport={"width": 320, "height": 900},
        )
        page.goto(base_url, wait_until="networkidle")
        if "BankPropensity AI" not in page.title():
            raise AssertionError("The application home page did not render.")
        assert_axe_clean(page, "Public landing page")

        page.keyboard.press("Tab")
        skip_link_focused = page.locator(".skip-link").evaluate(
            "(element) => element === document.activeElement"
        )
        if not skip_link_focused:
            raise AssertionError("The skip-to-main-content link is not first in keyboard order.")

        page.goto(f"{base_url}/datasets/upload", wait_until="networkidle")
        assert_axe_clean(page, "Dataset upload page")
        _assert_upload_accessibility(page)
        page.set_viewport_size({"width": 1280, "height": 900})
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
        assert_axe_clean(page, "Dataset profile page")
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
