"""Reusable axe-core accessibility checks for isolated Playwright E2E flows."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def assert_axe_clean(page: Any, phase: str) -> None:
    """Fail on automated WCAG A/AA violations; manual AT review remains separate."""
    axe_path = Path(os.environ.get("AXE_CORE_JS", ""))
    if not axe_path.is_file():
        raise AssertionError(
            "AXE_CORE_JS must point to the installed axe-core browser bundle."
        )

    page.add_script_tag(path=str(axe_path))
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
