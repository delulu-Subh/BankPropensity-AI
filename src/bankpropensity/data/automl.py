"""Fast, privacy-preserving AutoML task and leakage assessment."""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

_CLASSIFICATION_TARGET_NAMES = {
    "subscribed",
    "subscription",
    "subscriptionstatus",
    "churn",
    "churned",
    "ischurned",
    "churnflag",
    "churnstatus",
    "attrition",
    "attrited",
    "converted",
    "isconverted",
    "conversionflag",
    "conversion",
    "conversionstatus",
    "response",
    "responseflag",
    "responsestatus",
    "targetflag",
    "campaignoutcome",
    "outcome",
    "target",
    "label",
    "y",
    "deposit",
    "default",
    "defaulted",
    "isdefault",
    "defaultflag",
    "fraud",
    "purchased",
    "purchase",
    "clicked",
    "accepted",
    "survived",
}
_REGRESSION_TARGET_NAMES = {
    "revenue",
    "sales",
    "monthlyspend",
    "annualspend",
    "profit",
    "loss",
    "price",
    "demand",
    "amount",
    "value",
    "targetvalue",
}
_TARGET_WORDS = {
    "target",
    "label",
    "outcome",
    "response",
    "churn",
    "subscribed",
    "subscription",
    "converted",
    "conversion",
    "default",
    "fraud",
    "purchase",
    "revenue",
    "sales",
    "spend",
    "profit",
    "loss",
    "demand",
}
_POST_EVENT_FIELDS = {
    "duration",
    "callduration",
    "resultaftercall",
    "subscriptionstatus",
}
_POST_EVENT_PATTERN = re.compile(
    r"(?:aftercall|postcontact|postcampaign|resultafter|outcomeafter|"
    r"conversionresult|convertedat)",
    re.IGNORECASE,
)


def _normalise_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def _target_name_score(name: str, task_type: str) -> int:
    """Return a conservative semantic score; column names are only weak evidence."""
    normalized = _normalise_name(name)
    if task_type == "binary_classification" and normalized == "y":
        # Generic one-character target labels are common but weak evidence of intent.
        return 22
    if task_type == "binary_classification" and normalized in _CLASSIFICATION_TARGET_NAMES:
        return 40
    if task_type == "regression" and normalized in _REGRESSION_TARGET_NAMES:
        return 40
    tokens = set(re.findall(r"[a-z0-9]+", str(name).lower()))
    if task_type == "multiclass_classification" and tokens & {
        "class",
        "grade",
        "tier",
        "segment",
        "category",
        "status",
        "level",
    }:
        return 22
    return 22 if tokens & _TARGET_WORDS else 0


def _leakage_suspects(frame: pd.DataFrame, target_column: str) -> list[dict[str, Any]]:
    """Find high-confidence target copies and common post-event fields without storing values."""
    target = frame[target_column]
    minimum_pairs = max(20, int(np.ceil(len(frame) * 0.5)))
    suspects: list[dict[str, Any]] = []

    for column in frame.columns:
        name = str(column)
        if name == target_column:
            continue

        normalized = _normalise_name(name)
        if normalized in _POST_EVENT_FIELDS or _POST_EVENT_PATTERN.search(normalized):
            suspects.append(
                {
                    "column": name,
                    "severity": "warning",
                    "reason": "This field may only be available after a campaign interaction.",
                    "auto_exclude": True,
                    "agreement_pct": None,
                }
            )
            continue

        paired = pd.DataFrame(
            {
                "target": target.astype("string"),
                "feature": frame[column].astype("string"),
            }
        ).dropna()
        if len(paired) < minimum_pairs:
            continue

        agreement = float(
            paired["target"].str.strip().eq(paired["feature"].str.strip()).mean()
        )
        if agreement < 0.995:
            target_numeric = pd.to_numeric(paired["target"], errors="coerce")
            feature_numeric = pd.to_numeric(paired["feature"], errors="coerce")
            numeric_mask = target_numeric.notna() & feature_numeric.notna()
            if int(numeric_mask.sum()) >= minimum_pairs:
                agreement = max(
                    agreement,
                    float(
                        np.isclose(
                            target_numeric[numeric_mask].to_numpy(dtype=float),
                            feature_numeric[numeric_mask].to_numpy(dtype=float),
                            rtol=0,
                            atol=1e-12,
                        ).mean()
                    ),
                )

        if agreement >= 0.995:
            suspects.append(
                {
                    "column": name,
                    "severity": "critical",
                    "reason": (
                        "This field matches the selected target on at least 99.5% of "
                        "comparable rows and may be a copied outcome or target proxy."
                    ),
                    "auto_exclude": True,
                    "agreement_pct": round(agreement * 100.0, 2),
                }
            )

    return suspects[:12]


MAX_BINARY_TARGET_COPY_COMPARISONS = 64


def _binary_target_copy_relationships(
    frame: pd.DataFrame,
    candidates: list[dict[str, Any]],
) -> set[tuple[str, str]]:
    """Find copied binary target candidates with a bounded, pre-normalized scan.

    Every candidate remains eligible for ambiguity reporting. Once the comparison
    budget is exhausted, unexamined pairs are conservatively left distinct rather
    than silently discarding a possible business target.
    """
    score_by_name = {
        str(item.get("name")): int(item.get("score", 0))
        for item in candidates
        if str(item.get("name", "")) in frame.columns
    }
    names = sorted(score_by_name, key=lambda name: (-score_by_name[name], name))
    if len(names) < 2:
        return set()

    comparison_pairs: list[tuple[str, str]] = []
    for left_index, left_name in enumerate(names[:-1]):
        for right_name in names[left_index + 1:]:
            comparison_pairs.append((left_name, right_name))
            if len(comparison_pairs) >= MAX_BINARY_TARGET_COPY_COMPARISONS:
                break
        if len(comparison_pairs) >= MAX_BINARY_TARGET_COPY_COMPARISONS:
            break

    # Convert only columns participating in the bounded comparison set. Wide
    # datasets may contain thousands of binary predictors, so do not duplicate
    # every candidate column in memory just to compare the first bounded pairs.
    compared_names = {
        name for pair in comparison_pairs for name in pair
    }
    normalized = {
        name: frame[name].astype("string").str.strip()
        for name in compared_names
    }
    minimum_pairs = max(20, int(np.ceil(len(frame) * 0.5)))
    copied_pairs: set[tuple[str, str]] = set()

    for left_name, right_name in comparison_pairs:
            left = normalized[left_name]
            right = normalized[right_name]
            mask = left.notna() & right.notna()
            if int(mask.sum()) < minimum_pairs:
                continue

            comparable_left = left[mask]
            comparable_right = right[mask]
            agreement = float(comparable_left.eq(comparable_right).mean())
            if agreement < 0.995:
                numeric_left = pd.to_numeric(comparable_left, errors="coerce")
                numeric_right = pd.to_numeric(comparable_right, errors="coerce")
                numeric_mask = numeric_left.notna() & numeric_right.notna()
                if int(numeric_mask.sum()) >= minimum_pairs:
                    numeric_agreement = float(
                        np.isclose(
                            numeric_left[numeric_mask].to_numpy(dtype=float),
                            numeric_right[numeric_mask].to_numpy(dtype=float),
                            rtol=0,
                            atol=1e-12,
                        ).mean()
                    )
                    agreement = max(agreement, numeric_agreement)

            if agreement >= 0.995:
                copied_pairs.add((left_name, right_name))

    return copied_pairs


def build_automl_assessment(
    frame: pd.DataFrame,
    binary_targets: list[dict[str, Any]],
    columns: list[dict[str, Any]],
) -> dict[str, Any]:
    """Infer plausible target/problem types and a bounded model plan from aggregate data."""
    by_name = {str(item["name"]): item for item in columns}
    candidates: list[dict[str, Any]] = []
    binary_candidates: list[dict[str, Any]] = []

    for item in binary_targets:
        name = str(item["name"])
        minority_pct = float(item.get("minority_pct", 0.0))
        name_score = _target_name_score(name, "binary_classification")
        balance_score = 8 if 1.0 <= minority_pct <= 40.0 else 0
        sample_score = 5 if len(frame) >= 500 else 0
        score = min(99, 45 + name_score + balance_score + sample_score)
        candidate = {
            "name": name,
            "task_type": "binary_classification",
            "task_label": "Binary classification",
            "supported": True,
            "score": score,
            "confidence": (
                "high" if name_score >= 22 else "medium" if len(binary_targets) == 1 else "low"
            ),
            "class_count": 2,
            "classes": [str(label) for label in item.get("classes", [])],
            "minority_pct": minority_pct,
            "reason": (
                f"Two complete classes detected; the smaller class represents "
                f"{minority_pct:.2f}% of records."
            ),
        }
        candidates.append(candidate)
        binary_candidates.append(candidate)

    multiclass_candidates: list[dict[str, Any]] = []
    regression_candidates: list[dict[str, Any]] = []
    for name, item in by_name.items():
        if name not in frame.columns:
            continue
        series = frame[name]
        if (
            item.get("sensitive")
            or item.get("identifier_like")
            or item.get("date_like")
            or float(item.get("missing_pct", 100.0)) > 5.0
        ):
            continue

        counts = series.value_counts(dropna=True)
        unique_count = int(len(counts))
        if 3 <= unique_count <= 12 and int(counts.min()) >= 10:
            name_score = _target_name_score(name, "multiclass_classification")
            score = 35 + name_score + (5 if len(frame) >= 500 else 0)
            candidate = {
                "name": name,
                "task_type": "multiclass_classification",
                "task_label": "Multiclass classification",
                "supported": True,
                "score": min(99, score),
                "confidence": (
                    "high" if name_score >= 22 else "medium" if unique_count <= 5 else "low"
                ),
                "class_count": unique_count,
                "classes": sorted(str(label) for label in counts.index.tolist()),
                "minority_pct": round(100.0 * int(counts.min()) / len(series), 2),
                "reason": (
                    f"{unique_count} complete classes detected with at least "
                    f"{int(counts.min())} records in the smallest class."
                ),
            }
            candidates.append(candidate)
            multiclass_candidates.append(candidate)

        if pd.api.types.is_numeric_dtype(series.dtype) and unique_count >= 10:
            name_score = _target_name_score(name, "regression")
            candidate = {
                "name": name,
                "task_type": "regression",
                "task_label": "Regression",
                "supported": True,
                "score": (
                    min(99, 35 + name_score + (5 if len(frame) >= 500 else 0))
                    if name_score
                    else 20
                ),
                "confidence": "medium" if name_score >= 22 else "low",
                "manual_only": not bool(name_score),
                "class_count": None,
                "classes": [],
                "minority_pct": None,
                "reason": (
                    f"Numeric field with {unique_count:,} distinct values; "
                    + (
                        "its name suggests a continuous outcome."
                        if name_score
                        else "it may be a continuous outcome, but its name is ambiguous. "
                        "Select it only when it is the value you intend to predict."
                    )
                ),
            }
            candidates.append(candidate)
            regression_candidates.append(candidate)

    candidates.sort(
        key=lambda item: (
            int(item["score"]),
            item["task_type"] == "binary_classification",
            item["name"],
        ),
        reverse=True,
    )

    recommended: dict[str, Any] | None = None
    problem_type = "undetermined"
    problem_label = "Target not confidently identified"
    confidence = "low"
    supported = False
    rationale = (
        "No unambiguous outcome column was identified. Select the field that represents "
        "the result you want to predict."
    )

    binary_candidates.sort(key=lambda item: int(item["score"]), reverse=True)
    multiclass_candidates.sort(key=lambda item: int(item["score"]), reverse=True)
    regression_candidates.sort(key=lambda item: int(item["score"]), reverse=True)
    named_multiclass = [
        item for item in multiclass_candidates if int(item["score"]) >= 57
    ]
    named_regression = [
        item for item in regression_candidates if int(item["score"]) >= 57
    ]
    # Collapse exact/near-exact copies among binary target candidates with one
    # bounded pairwise pass. Do not run a full rows-by-columns leakage scan for
    # every possible target; that work is deferred until one target is selected.
    binary_by_name = {str(item["name"]): item for item in binary_candidates}
    target_proxy_names: set[str] = set()
    for left_name, right_name in _binary_target_copy_relationships(
        frame, binary_candidates
    ):
        left_candidate = binary_by_name[left_name]
        right_candidate = binary_by_name[right_name]
        left_score = int(left_candidate["score"])
        right_score = int(right_candidate["score"])
        if left_score > right_score:
            target_proxy_names.add(right_name)
        elif right_score > left_score:
            target_proxy_names.add(left_name)

    credible_binary_candidates = [
        item for item in binary_candidates
        if str(item["name"]) not in target_proxy_names
    ]
    plausible_targets: list[dict[str, Any]] = []
    # Multiple plausible binary labels, such as default and y, must remain
    # unresolved until the user confirms the business objective.
    plausible_targets.extend(
        item for item in credible_binary_candidates if int(item["score"]) >= 80
    )
    if named_multiclass:
        plausible_targets.append(named_multiclass[0])
    if named_regression:
        plausible_targets.append(named_regression[0])

    if len(plausible_targets) > 1:
        problem_type = "undetermined"
        problem_label = "Multiple plausible prediction targets"
        confidence = "low"
        supported = False
        names = ", ".join(
            f"'{item['name']}' ({item['task_label']})"
            for item in plausible_targets[:3]
        )
        rationale = (
            "More than one outcome-like field was found: "
            f"{names}. Choose the target that matches the business question; "
            "no task has been preselected."
        )
    elif plausible_targets:
        recommended = plausible_targets[0]
        problem_type = str(recommended["task_type"])
        problem_label = str(recommended["task_label"])
        confidence = str(recommended["confidence"])
        supported = bool(recommended.get("supported"))
        rationale = (
            f"'{recommended['name']}' is the strongest outcome candidate. "
            f"The {problem_label.lower()} training workflow supports this task."
        )
    elif len(binary_candidates) == 1:
        recommended = binary_candidates[0]
        problem_type = "binary_classification"
        problem_label = "Binary classification"
        confidence = "medium"
        supported = True
        rationale = (
            f"'{recommended['name']}' is the only eligible two-class column. "
            "Confirm that it is the outcome you intend to predict."
        )

    if recommended and recommended["task_type"] in {
        "binary_classification",
        "multiclass_classification",
        "regression",
    }:
        candidate_suspects = _leakage_suspects(frame, str(recommended["name"]))
        recommended["leakage_suspects"] = candidate_suspects
        recommended["auto_excluded_columns"] = [
            item["column"] for item in candidate_suspects if item.get("auto_exclude")
        ]

    leakage_suspects = (
        recommended.get("leakage_suspects", [])
        if recommended
        else []
    )
    auto_excluded = (
        recommended.get("auto_excluded_columns", [])
        if recommended
        else []
    )

    model_recommendations = []
    if supported and problem_type == "binary_classification":
        model_recommendations = [
            {
                "name": "Logistic Regression (from scratch)",
                "reason": (
                    "Fast, interpretable baseline trained with the project's NumPy "
                    "implementation."
                ),
            },
            {
                "name": "Logistic Regression (reference)",
                "reason": "Established linear benchmark for a stable comparison.",
            },
            {
                "name": "Random Forest Classifier",
                "reason": "Non-linear challenger that can capture feature interactions.",
            },
        ]
    elif supported and problem_type == "multiclass_classification":
        model_recommendations = [
            {
                "name": "Multinomial Logistic Regression",
                "reason": (
                    "Interpretable linear baseline with a probability distribution "
                    "across all classes."
                ),
            },
            {
                "name": "Random Forest Classifier",
                "reason": "Non-linear ensemble benchmark for class boundaries and interactions.",
            },
            {
                "name": "Histogram Gradient Boosting Classifier",
                "reason": "Boosted-tree challenger for non-linear tabular decision boundaries.",
            },
        ]
    elif supported and problem_type == "regression":
        model_recommendations = [
            {
                "name": "Ridge Regression",
                "reason": "Regularized linear baseline for a continuous numeric outcome.",
            },
            {
                "name": "Random Forest Regressor",
                "reason": "Non-linear ensemble for interactions and non-monotonic relationships.",
            },
            {
                "name": "Histogram Gradient Boosting Regressor",
                "reason": "Boosted-tree challenger for non-linear continuous outcomes.",
            },
        ]
    if model_recommendations:
        model_recommendations.append(
            {
                "name": "Validation-based champion",
                "reason": (
                    "Choose the champion using task-specific validation metrics; reserve "
                    "the held-out test partition for final reporting."
                ),
            }
        )

    large_dataset = len(frame) >= 10_000
    return {
        "schema_version": 1,
        "problem_type": problem_type,
        "problem_label": problem_label,
        "confidence": confidence,
        "training_supported": supported,
        "recommended_target": recommended["name"] if recommended else None,
        "rationale": rationale,
        "target_candidates": candidates[:20],
        "leakage_suspects": leakage_suspects,
        "auto_excluded_columns": auto_excluded,
        "model_recommendations": model_recommendations,
        "training_plan": {
            "profile_rows": int(len(frame)),
            "fit_sample_cap": 8000 if large_dataset else None,
            "mode": "bounded fast fit" if large_dataset else "full eligible training partition",
            "note": (
                "Large datasets use a stratified fit sample; validation and test rows remain "
                "separate and complete."
                if large_dataset
                else (
                    "The current workflow fits all eligible training rows, "
                    "subject to resource caps."
                )
            ),
        },
    }
