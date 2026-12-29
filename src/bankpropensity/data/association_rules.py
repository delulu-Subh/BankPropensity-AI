"""Privacy-preserving association-rule mining for structured tabular datasets.

The miner converts categories into frequency-ranked, anonymized levels and numeric
features into quantile bands. Raw category values are used only in memory and are
never returned or persisted in profile metadata.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter
from typing import Any

import numpy as np
import pandas as pd


MAX_ASSOCIATION_FEATURES = 8
MAX_CATEGORY_LEVELS = 6
MAX_SAMPLE_ROWS = 2_500
MAX_RULES = 8
MIN_SUPPORT_FRACTION = 0.02
MIN_CONFIDENCE = 0.60
MIN_LIFT = 1.15


def _numeric_values(series: pd.Series) -> pd.Series:
    """Parse common formatted numeric strings without changing the source frame."""
    values = (
        series.astype("string")
        .str.strip()
        .str.replace(r"^[£$€₹]\\s*", "", regex=True)
        .str.replace(",", "", regex=False)
        .str.replace("%", "", regex=False)
    )
    numeric = pd.to_numeric(values, errors="coerce")
    return numeric.replace([np.inf, -np.inf], np.nan)


def _candidate_items(
    frame: pd.DataFrame,
    profile_columns: list[dict[str, Any]],
) -> dict[str, pd.Series]:
    """Create one anonymized item per usable feature and row."""
    candidates: dict[str, pd.Series] = {}
    for item in profile_columns:
        name = str(item.get("name", ""))
        if not name or name not in frame.columns:
            continue
        if (
            bool(item.get("sensitive"))
            or bool(item.get("identifier_like"))
            or item.get("feature_role") in {"identifier", "outcome_candidate", "constant"}
            or item.get("detected_type") == "text"
            or item.get("detected_type") == "date"
        ):
            continue

        series = frame[name]
        kind = item.get("detected_type")
        unique_count = int(series.nunique(dropna=True))
        if unique_count < 2:
            continue

        if kind == "numeric":
            numeric = _numeric_values(series)
            if int(numeric.nunique(dropna=True)) < 5:
                continue
            try:
                bands = pd.qcut(numeric, q=3, labels=False, duplicates="drop")
            except (TypeError, ValueError):
                continue
            band_values = bands.map(
                lambda value: f"quantile_band_{int(value) + 1}"
                if pd.notna(value)
                else pd.NA
            ).astype("string")
            if int(band_values.nunique(dropna=True)) < 2:
                continue
            candidates[name] = band_values
            continue

        if kind not in {"categorical", "boolean"} or unique_count > 50:
            continue
        labels = series.astype("string").str.strip()
        counts = labels.value_counts(dropna=True)
        if len(counts) < 2:
            continue
        top_labels = counts.head(MAX_CATEGORY_LEVELS).index.tolist()
        mapping = {value: f"category_level_{index + 1}" for index, value in enumerate(top_labels)}
        mapped = labels.map(mapping).astype("string")
        if len(counts) > MAX_CATEGORY_LEVELS:
            mapped = mapped.fillna("other_category_level")
        candidates[name] = mapped

    return candidates


def mine_association_rules(
    frame: pd.DataFrame,
    profile_columns: list[dict[str, Any]],
    *,
    max_rules: int = MAX_RULES,
) -> list[dict[str, Any]]:
    """Mine compact pairwise association rules using bounded support/confidence/lift.

    Rules describe co-occurrence, not causality. The returned item labels are
    anonymized and no source category values or row-level examples are retained.
    """
    if frame.empty or len(frame) < 50:
        return []

    sample = frame
    if len(sample) > MAX_SAMPLE_ROWS:
        sample = sample.sample(n=MAX_SAMPLE_ROWS, random_state=37)

    encoded = _candidate_items(sample, profile_columns)
    if len(encoded) < 2:
        return []

    # Prefer the most informative low-cardinality fields while preserving
    # deterministic output and the source's column order for ties.
    scored: list[tuple[float, str]] = []
    for name, values in encoded.items():
        counts = values.value_counts(dropna=True)
        total = int(counts.sum())
        if total == 0 or len(counts) < 2:
            continue
        probabilities = counts.to_numpy(dtype=float) / total
        entropy = float(-(probabilities * np.log2(probabilities)).sum())
        scored.append((entropy, name))
    scored.sort(key=lambda pair: (-pair[0], list(encoded).index(pair[1])))
    chosen_names = [name for _score, name in scored[:MAX_ASSOCIATION_FEATURES]]
    if len(chosen_names) < 2:
        return []

    row_items: list[list[str]] = []
    item_counts: Counter[str] = Counter()
    pair_counts: Counter[tuple[str, str]] = Counter()
    for values in zip(*(encoded[name] for name in chosen_names), strict=True):
        items = [
            f"{name} = {value}"
            for name, value in zip(chosen_names, values, strict=True)
            if pd.notna(value)
        ]
        if len(items) < 2:
            continue
        items = sorted(set(items))
        row_items.append(items)
        item_counts.update(items)
        pair_counts.update(itertools.combinations(items, 2))

    transaction_count = len(row_items)
    if transaction_count < 50:
        return []
    min_support_count = max(10, int(math.ceil(transaction_count * MIN_SUPPORT_FRACTION)))
    rules: list[dict[str, Any]] = []
    for (left, right), joint_count in pair_counts.items():
        if joint_count < min_support_count:
            continue
        left_feature = left.split(" = ", 1)[0]
        right_feature = right.split(" = ", 1)[0]
        if left_feature == right_feature:
            continue
        left_count = item_counts[left]
        right_count = item_counts[right]
        if not left_count or not right_count:
            continue
        support = joint_count / transaction_count
        for antecedent, consequent, antecedent_count, consequent_count in (
            (left, right, left_count, right_count),
            (right, left, right_count, left_count),
        ):
            confidence = joint_count / antecedent_count
            lift = confidence / (consequent_count / transaction_count)
            if confidence < MIN_CONFIDENCE or lift < MIN_LIFT:
                continue
            rules.append(
                {
                    "antecedent": antecedent,
                    "consequent": consequent,
                    "support_pct": round(support * 100.0, 2),
                    "confidence_pct": round(confidence * 100.0, 2),
                    "lift": round(float(lift), 3),
                    "supporting_rows": int(joint_count),
                    "sample_rows": int(transaction_count),
                }
            )

    # Drop duplicate directions and cap the persisted report size.
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for rule in sorted(
        rules,
        key=lambda row: (
            -row["lift"],
            -row["confidence_pct"],
            -row["support_pct"],
            row["antecedent"],
            row["consequent"],
        ),
    ):
        unique.setdefault((rule["antecedent"], rule["consequent"]), rule)
    return list(unique.values())[: max(0, min(int(max_rules), MAX_RULES))]
