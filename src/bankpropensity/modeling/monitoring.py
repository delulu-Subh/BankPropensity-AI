"""Training-reference drift summaries for scored customer batches.

The report uses population stability index (PSI) as a screening statistic. Its
thresholds are operational heuristics, not hypothesis tests or proof of model decay.
Only aggregate distributions are persisted; customer-level rows are never stored.
Constant-valued and two-valued numeric predictors have dedicated binning rules.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from bankpropensity.modeling.preprocessing import normalize_input_features

_OTHER = "__bp_other__"
_MISSING = "__bp_missing__"
_EPSILON = 1e-6


def build_feature_reference(
    frame: pd.DataFrame,
    numeric_columns: list[str],
    categorical_columns: list[str],
    *,
    max_categories: int = 50,
) -> dict[str, dict[str, Any]]:
    """Build aggregate per-feature baselines using the training partition only."""
    reference: dict[str, dict[str, Any]] = {}
    numeric = set(numeric_columns)
    categorical = set(categorical_columns)

    for column in frame.columns:
        name = str(column)
        series = frame[name]
        if name in numeric:
            values = pd.to_numeric(series, errors="coerce").to_numpy(dtype=float)
            finite_mask = np.isfinite(values)
            finite = values[finite_mask]
            missing_count = int(len(values) - len(finite))
            if finite.size == 0:
                reference[name] = {
                    "kind": "numeric_bins",
                    "edges": [float("-inf"), float("inf")],
                    "counts": [0, missing_count],
                }
                continue
            unique_edges = np.unique(np.quantile(finite, np.linspace(0.0, 1.0, 11)))
            if unique_edges.size < 2:
                reference[name] = {
                    "kind": "numeric_constant",
                    "value": float(unique_edges[0]),
                    "counts": [int(finite.size), 0, missing_count],
                }
                continue
            if unique_edges.size == 2:
                midpoint = float(np.mean(unique_edges))
                edges = np.asarray([-np.inf, midpoint, np.inf], dtype=float)
            else:
                edges = np.concatenate(
                    ([-np.inf], unique_edges[1:-1], [np.inf])
                ).astype(float)
            counts = np.histogram(finite, bins=edges)[0].astype(int).tolist()
            counts.append(missing_count)
            reference[name] = {
                "kind": "numeric_bins",
                "edges": edges.tolist(),
                "counts": counts,
            }
        elif name in categorical:
            values = series.astype("string")
            missing_count = int(values.isna().sum())
            counts = values.dropna().value_counts()
            categories = [
                str(value)
                for value in counts.head(max(1, int(max_categories))).index.tolist()
            ]
            category_counts = [int(counts.get(value, 0)) for value in categories]
            other_count = int(
                sum(int(count) for key, count in counts.items() if str(key) not in categories)
            )
            reference[name] = {
                "kind": "categorical",
                "categories": categories,
                "counts": category_counts + [other_count, missing_count],
            }
    return reference


def _psi(expected_counts: list[int], actual_counts: list[int]) -> float:
    expected = np.asarray(expected_counts, dtype=float)
    actual = np.asarray(actual_counts, dtype=float)
    if expected.size != actual.size or expected.size == 0:
        return 0.0
    expected = (expected + _EPSILON) / (expected.sum() + _EPSILON * expected.size)
    actual = (actual + _EPSILON) / (actual.sum() + _EPSILON * actual.size)
    if np.allclose(expected, actual, rtol=0.0, atol=1e-9):
        return 0.0
    score = float(np.sum((actual - expected) * np.log(actual / expected)))
    # Epsilon smoothing can produce tiny positive round-off for identical histograms.
    return 0.0 if score < 1e-6 else score


def calculate_feature_drift(
    frame: pd.DataFrame,
    reference: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    """Compare a normalized scoring batch with aggregate training distributions."""
    if not reference:
        return {
            "available": False,
            "reason": "This model has no stored training feature baseline.",
            "rows_compared": int(len(frame)),
            "feature_count": 0,
            "feature_scores": [],
        }
    if frame.empty:
        return {
            "available": False,
            "reason": "The scoring batch contains no rows.",
            "rows_compared": 0,
            "feature_count": 0,
            "feature_scores": [],
        }

    reports: list[dict[str, Any]] = []
    for column, baseline in reference.items():
        if column not in frame.columns:
            continue
        series = frame[column]
        kind = baseline.get("kind")
        if kind == "numeric_bins":
            values = pd.to_numeric(series, errors="coerce").to_numpy(dtype=float)
            finite_mask = np.isfinite(values)
            edges = np.asarray(baseline.get("edges") or [], dtype=float)
            if edges.size < 2:
                continue
            actual_counts = np.histogram(values[finite_mask], bins=edges)[0].astype(int).tolist()
            actual_counts.append(int(len(values) - int(finite_mask.sum())))
            expected_counts = [int(value) for value in baseline.get("counts", [])]
        elif kind == "numeric_constant":
            values = pd.to_numeric(series, errors="coerce").to_numpy(dtype=float)
            finite_mask = np.isfinite(values)
            finite = values[finite_mask]
            center = float(baseline.get("value", 0.0))
            unchanged = int(np.isclose(finite, center, rtol=0.0, atol=1e-9).sum())
            changed = int(len(finite) - unchanged)
            missing = int(len(values) - len(finite))
            actual_counts = [unchanged, changed, missing]
            expected_counts = [int(value) for value in baseline.get("counts", [])]
        elif kind == "categorical":
            values = series.astype("string")
            categories = [str(value) for value in baseline.get("categories", [])]
            actual_counts = [
                int((values == category).sum()) for category in categories
            ]
            other = int((values.notna() & ~values.isin(categories)).sum())
            missing = int(values.isna().sum())
            actual_counts.extend([other, missing])
            expected_counts = [int(value) for value in baseline.get("counts", [])]
        else:
            continue

        if len(actual_counts) != len(expected_counts):
            continue
        reports.append(
            {
                "feature": str(column),
                "psi": _psi(expected_counts, actual_counts),
                "batch_rows": int(len(series)),
                "missing_pct": round(
                    100.0 * actual_counts[-1] / max(1, len(series)), 2
                ),
            }
        )

    reports.sort(key=lambda item: float(item["psi"]), reverse=True)
    scores = [float(item["psi"]) for item in reports]
    maximum = max(scores, default=0.0)
    average = float(np.mean(scores)) if scores else 0.0
    risk = "high" if maximum >= 0.25 else "moderate" if maximum >= 0.10 else "low"
    return {
        "available": bool(reports),
        "rows_compared": int(len(frame)),
        "feature_count": len(reports),
        "average_psi": average,
        "max_psi": maximum,
        "risk_level": risk,
        "feature_scores": reports[:20],
        "interpretation": (
            "PSI is a screening heuristic based on aggregate distributions. "
            "Review data quality, seasonality, sample size and model performance; "
            "this score alone does not establish model decay."
        ),
    }


def feature_drift_report(
    bundle: dict[str, Any],
    frame: pd.DataFrame,
) -> dict[str, Any]:
    """Normalize scoring predictors with the saved schema before drift comparison."""
    columns = list(bundle.get("input_columns") or [])
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(
            "Scoring data is missing required feature columns: " + ", ".join(missing)
        )
    features = normalize_input_features(
        frame[columns],
        bundle.get("numeric_columns", []),
        bundle.get("categorical_columns", []),
        bundle.get("boolean_columns"),
        bundle.get("date_columns"),
    )
    return calculate_feature_drift(features, bundle.get("feature_reference"))
