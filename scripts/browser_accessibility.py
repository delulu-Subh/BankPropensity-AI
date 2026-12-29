"""Reusable axe-core accessibility checks for isolated Playwright E2E flows."""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin


def assert_axe_clean(page: Any, phase: str) -> None:
    """Fail on automated WCAG A/AA violations; manual AT review remains separate."""
    axe_url = urljoin(page.url, "/static/axe-core.min.js")
    response = page.request.get(axe_url)
    if response.status != 200:
        raise AssertionError(
            f"The same-origin axe-core bundle is unavailable: HTTP {response.status}."
        )
    page.add_script_tag(url=axe_url)
    result = page.evaluate(
        """async () => {
          const audit = await window.axe.run(document, {
            runOnly: {
              type: "tag",
              values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa"]
            }
          });
          return audit.violations.map(violation => ({
            id: violation.id,
            impact: violation.impact,
            help: violation.help,
            nodes: violation.nodes.map(node => ({
              target: node.target,
              summary: node.failureSummary
            }))
          }));
        }"""
    )
    if result:
        details = result[:25]
        raise AssertionError(
            f"{phase} has axe-core WCAG violations: {details!r}"
        )
