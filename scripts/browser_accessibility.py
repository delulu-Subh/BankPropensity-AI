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
    # Let first-paint transitions settle before measuring color contrast.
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
    page.wait_for_timeout(100)
    result = page.evaluate(
        """async () => {
          const audit = await window.axe.run(document, {
            runOnly: {
              type: "tag",
              values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa"]
            }
          });
          return {
            stylesheets: Array.from(document.styleSheets)
              .map(sheet => sheet.href)
              .filter(Boolean),
            violations: audit.violations.map(violation => ({
              id: violation.id,
              impact: violation.impact,
              help: violation.help,
              nodes: violation.nodes.map(node => {
                const element = document.querySelector(node.target[0]);
                const style = element ? getComputedStyle(element) : null;
                const parent = element?.parentElement;
                const parentStyle = parent ? getComputedStyle(parent) : null;
                return {
                  target: node.target,
                  html: node.html,
                  summary: node.failureSummary,
                  checkData: {
                    any: node.any.map(check => ({
                      message: check.message,
                      data: check.data,
                      relatedNodes: check.relatedNodes
                    })),
                    all: node.all.map(check => ({
                      message: check.message,
                      data: check.data,
                      relatedNodes: check.relatedNodes
                    })),
                    none: node.none.map(check => ({
                      message: check.message,
                      data: check.data,
                      relatedNodes: check.relatedNodes
                    }))
                  },
                  computed: style ? {
                    color: style.color,
                    backgroundColor: style.backgroundColor,
                    backgroundImage: style.backgroundImage,
                    opacity: style.opacity,
                    fontSize: style.fontSize,
                    fontWeight: style.fontWeight,
                    beforeColor: getComputedStyle(element, "::before").color,
                    beforeBackground: getComputedStyle(element, "::before").backgroundColor,
                    afterColor: getComputedStyle(element, "::after").color,
                    afterBackground: getComputedStyle(element, "::after").backgroundColor
                  } : null,
                  parentBackground: parentStyle ? {
                    color: parentStyle.color,
                    backgroundColor: parentStyle.backgroundColor,
                    backgroundImage: parentStyle.backgroundImage
                  } : null,
                  descendants: element ? Array.from(element.querySelectorAll("*")).map(child => {
                    const childStyle = getComputedStyle(child);
                    return {
                      tag: child.tagName,
                      text: child.textContent,
                      color: childStyle.color,
                      backgroundColor: childStyle.backgroundColor,
                      backgroundImage: childStyle.backgroundImage,
                      opacity: childStyle.opacity
                    };
                  }) : [],
                  checks: [...node.any, ...node.all, ...node.none].map(check => ({
                    id: check.id,
                    impact: check.impact,
                    message: check.message,
                    data: check.data,
                    relatedNodes: check.relatedNodes?.map(related => ({
                      target: related.target,
                      html: related.html,
                      text: related.text
                    }))
                  }))
                };
              })
            }))
          };
        }"""
    )
    if result["violations"]:
        details = result["violations"][:25]
        raise AssertionError(
            f"{phase} has axe-core WCAG violations: {details!r}; "
            f"loaded stylesheets={result['stylesheets']!r}"
        )
