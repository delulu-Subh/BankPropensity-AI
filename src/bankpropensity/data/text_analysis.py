"""Privacy-preserving diagnostics for free-text columns.

This module deliberately stores only aggregate shape and quality measures. It does
not persist words, phrases, text samples, sentiment labels, or inferred topics.
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

TOKEN_PATTERN = re.compile(r"[^\\W_]+", flags=re.UNICODE)
EMAIL_PATTERN = re.compile(r"\\b[^\\s@]+@[^\\s@]+\\.[^\\s@]+\\b", flags=re.IGNORECASE)
URL_PATTERN = re.compile(r"(?:https?://|www\\.)\\S+", flags=re.IGNORECASE)
PLACEHOLDERS = frozenset(
    {"na", "n/a", "none", "null", "unknown", "not available", "not applicable", "-", "--"}
)


def summarize_text_columns(
    frame: pd.DataFrame,
    profile_columns: list[dict[str, Any]],
    *,
    max_columns: int = 12,
) -> list[dict[str, Any]]:
    """Return aggregate-only free-text quality metrics for eligible text columns."""
    if frame.empty:
        return []

    summaries: list[dict[str, Any]] = []
    for item in profile_columns:
        name = str(item.get("name", ""))
        if (
            not name
            or name not in frame.columns
            or item.get("detected_type") != "text"
            or bool(item.get("sensitive"))
            or bool(item.get("identifier_like"))
            or item.get("feature_role") in {"identifier", "outcome_candidate"}
        ):
            continue
        source = frame[name].dropna().astype(str).str.strip()
        if source.empty:
            continue

        total_non_missing = int(len(source))
        non_empty = source[source.ne("")]
        if non_empty.empty:
            summaries.append(
                {
                    "column": name,
                    "sample_rows": total_non_missing,
                    "non_empty_rows": 0,
                    "empty_content_pct": 100.0,
                    "mean_characters": 0.0,
                    "median_characters": 0.0,
                    "p90_characters": 0.0,
                    "median_tokens": 0.0,
                    "mean_sentences": 0.0,
                    "distinct_text_pct": 0.0,
                    "placeholder_pct": 0.0,
                    "email_like_pct": 0.0,
                    "url_like_pct": 0.0,
                    "numeric_only_pct": 0.0,
                    "token_diversity_pct": 0.0,
                }
            )
            continue

        lengths = non_empty.str.len().to_numpy(dtype=float)
        token_lists = [TOKEN_PATTERN.findall(value.casefold()) for value in non_empty]
        token_counts = np.asarray([len(tokens) for tokens in token_lists], dtype=float)
        all_tokens = [token for tokens in token_lists for token in tokens]
        token_diversity = (
            len(set(all_tokens)) / len(all_tokens) * 100.0 if all_tokens else 0.0
        )
        placeholder_mask = non_empty.str.casefold().isin(PLACEHOLDERS)
        numeric_only = non_empty.str.fullmatch(r"[\\d\\W_]+", na=False)
        email_like = non_empty.str.contains(EMAIL_PATTERN, na=False)
        url_like = non_empty.str.contains(URL_PATTERN, na=False)
        sentence_counts = non_empty.str.count(r"[.!?]+").to_numpy(dtype=float) + 1.0

        summaries.append(
            {
                "column": name,
                "sample_rows": total_non_missing,
                "non_empty_rows": int(len(non_empty)),
                "empty_content_pct": round(
                    (total_non_missing - len(non_empty)) / total_non_missing * 100.0,
                    2,
                ),
                "mean_characters": round(float(np.mean(lengths)), 2),
                "median_characters": round(float(np.median(lengths)), 2),
                "p90_characters": round(float(np.percentile(lengths, 90)), 2),
                "median_tokens": round(float(np.median(token_counts)), 2),
                "mean_sentences": round(float(np.mean(sentence_counts)), 2),
                "distinct_text_pct": round(
                    non_empty.nunique(dropna=True) / len(non_empty) * 100.0,
                    2,
                ),
                "placeholder_pct": round(float(placeholder_mask.mean()) * 100.0, 2),
                "email_like_pct": round(float(email_like.mean()) * 100.0, 2),
                "url_like_pct": round(float(url_like.mean()) * 100.0, 2),
                "numeric_only_pct": round(float(numeric_only.mean()) * 100.0, 2),
                "token_diversity_pct": round(float(token_diversity), 2),
            }
        )
        if len(summaries) >= max(1, min(int(max_columns), 12)):
            break

    return summaries
