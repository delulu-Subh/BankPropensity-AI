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
    "transactionamount",
    "salesamount",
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
    "callduration",
    "resultaftercall",
    "durationaftercall",
    "timeoncall",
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
    """Find target copies, secondary labels, and common post-event fields."""
    target = frame[target_column]
    minimum_pairs = max(20, int(np.ceil(len(frame) * 0.5)))
    suspects: list[dict[str, Any]] = []

    for column in frame.columns:
        name = str(column)
        if name == target_column:
            continue

        normalized = _normalise_name(name)
        if (
            normalized in _POST_EVENT_FIELDS
            or _POST_EVENT_PATTERN.search(normalized)
            or is_post_call_duration(frame, name)
        ):
            suspects.append(
                {
                    "column": name,
                    "severity": "warning",
                    "category": "post_outcome",
                    "reason": (
                        "This field strongly suggests information recorded after an event "
                        "or interaction."
                    ),
                    "auto_exclude": True,
                    "agreement_pct": None,
                }
            )
            continue

        secondary_outcome = is_secondary_outcome_candidate(frame, name, target_column)
        paired = pd.DataFrame(
            {
                "target": target.astype("string"),
                "feature": frame[column].astype("string"),
            }
        ).dropna()
        if len(paired) < minimum_pairs:
            if secondary_outcome:
                suspects.append(
                    {
                        "column": name,
                        "severity": "warning",
                        "category": "secondary_outcome",
                        "reason": (
                            "This field looks like a separate classification outcome or label. "
                            "It is excluded by default because it may not be available when new "
                            "records are scored; select it explicitly only after checking "
                            "prediction-time availability."
                        ),
                        "auto_exclude": True,
                    }
                )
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
                    "category": "target_copy",
                    "reason": (
                        "This field matches the selected target on at least 99.5% of "
                        "comparable rows and may be a copied outcome or target proxy."
                    ),
                    "auto_exclude": True,
                    "agreement_pct": round(agreement * 100.0, 2),
                }
            )
        elif secondary_outcome:
            suspects.append(
                {
                    "column": name,
                    "severity": "warning",
                    "category": "secondary_outcome",
                    "reason": (
                        "This field looks like a separate classification outcome or label. "
                        "It is excluded by default because it may not be available when new "
                        "records are scored; select it explicitly only after checking "
                        "prediction-time availability."
                    ),
                    "auto_exclude": True,
                }
            )

    return suspects[:12]


def is_secondary_outcome_candidate(
    frame: pd.DataFrame,
    column_name: str,
    target_column: str | None = None,
) -> bool:
    """Identify a separate, plausible label field that should not default to a predictor.

    Names are only a conservative first gate. The observed values must also form a
    reasonably supported classification target. Continuous business measures such as
    revenue and sales are not classified as secondary labels by this helper.
    """
    name = str(column_name)
    if name not in frame.columns or name == target_column:
        return False

    binary_name_score = _target_name_score(name, "binary_classification")
    multiclass_name_score = _target_name_score(name, "multiclass_classification")
    if (
        binary_name_score <= 0
        and multiclass_name_score <= 0
        and not is_explicit_target_field_name(name)
    ):
        return False

    labels = frame[name].astype("string").str.strip()
    labels = labels.loc[frame[name].notna() & labels.notna() & labels.ne("")]
    counts = labels.value_counts()
    class_count = len(counts)
    if class_count == 2:
        return int(counts.min()) >= 10
    if multiclass_name_score > 0 and 3 <= class_count <= 12:
        return int(counts.min()) >= 10
    if is_explicit_target_field_name(name) and 2 <= class_count <= 12:
        return int(counts.min()) >= 10
    return False


def _numeric_values(series: pd.Series) -> pd.Series:
    """Parse numbers stored as ordinary text, including currency and percentages."""
    source = (
        series.astype("string")
        .str.strip()
        .str.replace(r"^[£$€₹]\s*", "", regex=True)
        .str.replace(",", "", regex=False)
        .str.replace("%", "", regex=False)
    )
    return pd.to_numeric(source, errors="coerce").replace([np.inf, -np.inf], np.nan)



def is_post_call_duration(frame: pd.DataFrame, column_name: str) -> bool:
    """Treat a generic duration field as post-contact only with call/campaign evidence."""
    normalized = _normalise_name(column_name)
    if normalized not in {"duration", "durationseconds", "durationsec"}:
        return False
    names = {_normalise_name(column) for column in frame.columns}
    explicit_call_context = bool(
        names
        & {
            "callduration",
            "timeoncall",
            "durationaftercall",
            "resultaftercall",
        }
    )
    campaign_context = (
        "contact" in names
        and len(names & {"campaign", "pdays", "previous", "poutcome"}) >= 2
    )
    return explicit_call_context or campaign_context



def is_explicit_target_field_name(column_name: str) -> bool:
    """Recognize unambiguous label/target field names, not domain-specific outcomes."""
    normalized = _normalise_name(column_name)
    return (
        normalized in {
            "target",
            "outcome",
            "label",
            "class",
            "response",
            "dependentvariable",
            "dependent",
        }
        or normalized.endswith(("outcome", "target", "label"))
    )


def detect_target_leakage(
    frame: pd.DataFrame,
    target_column: str,
) -> list[dict[str, Any]]:
    """Expose the shared, target-specific leakage assessment to model trainers."""
    if target_column not in frame.columns:
        raise ValueError("The selected target column is not present in the dataset.")
    return _leakage_suspects(frame, target_column)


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
        target_rows = int(item.get("rows_with_target", len(frame)))
        missing_target_rows = int(item.get("rows_without_target", len(frame) - target_rows))
        name_score = _target_name_score(name, "binary_classification")
        balance_score = 8 if 1.0 <= minority_pct <= 40.0 else 0
        sample_score = 5 if target_rows >= 500 else 0
        score = min(99, 45 + name_score + balance_score + sample_score)
        candidate = {
            "name": name,
            "task_type": "binary_classification",
            "manual_only": bool(item.get("manual_only")),
            "manual_only_reasons": list(item.get("manual_only_reasons") or []),
            "task_label": "Binary classification",
            "supported": True,
            "score": score,
            "confidence": (
                "high" if name_score >= 22 else "medium" if len(binary_targets) == 1 else "low"
            ),
            "class_count": 2,
            "classes": [str(label) for label in item.get("classes", [])],
            "minority_pct": minority_pct,
            "rows_with_target": target_rows,
            "rows_without_target": missing_target_rows,
            "target_coverage_pct": float(
                item.get("target_coverage_pct", 100.0)
            ),
            "reason": (
                f"Two classes detected across {target_rows:,} labelled rows; "
                f"the smaller class represents {minority_pct:.2f}% of labelled records."
                + (
                    f" {missing_target_rows:,} rows with missing/blank targets will be omitted."
                    if missing_target_rows
                    else ""
                )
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
        if item.get("sensitive") or item.get("date_like"):
            continue

        labels = series.astype("string").str.strip()
        valid_labels = labels.loc[series.notna() & labels.notna() & labels.ne("")]
        counts = valid_labels.value_counts()
        unique_count = int(len(counts))
        target_rows = int(len(valid_labels))
        missing_target_rows = int(len(frame) - target_rows)
        if (
            not item.get("identifier_like")
            and 3 <= unique_count <= 12
            and int(counts.min()) >= 10
        ):
            name_score = _target_name_score(name, "multiclass_classification")
            score = 35 + name_score + (5 if target_rows >= 500 else 0)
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
                "minority_pct": round(100.0 * int(counts.min()) / target_rows, 2),
                "rows_with_target": target_rows,
                "rows_without_target": missing_target_rows,
                "target_coverage_pct": round(
                    100.0 * target_rows / max(1, len(frame)), 2
                ),
                "reason": (
                    f"{unique_count} classes detected across {target_rows:,} labelled rows; "
                    f"the smallest class has {int(counts.min())} records."
                    + (
                        f" {missing_target_rows:,} rows with missing/blank targets will be omitted."
                        if missing_target_rows
                        else ""
                    )
                ),
            }
            candidates.append(candidate)
            multiclass_candidates.append(candidate)

        # Numeric outcomes can arrive as XLSX/CSV strings. Permit them when at least
        # 95% of non-empty values parse as finite numbers and enough observations remain.
        raw_present = series.notna()
        if pd.api.types.is_string_dtype(series.dtype) or pd.api.types.is_object_dtype(
            series.dtype
        ):
            raw_text = series.astype("string").str.strip()
            raw_present = raw_present & raw_text.notna() & raw_text.ne("")
        numeric = _numeric_values(series)
        valid_numeric = numeric.loc[numeric.notna()]
        numeric_share = (
            float(len(valid_numeric) / max(1, int(raw_present.sum())))
            if int(raw_present.sum())
            else 0.0
        )
        numeric_target = pd.api.types.is_numeric_dtype(series.dtype) or numeric_share >= 0.95
        unique_numeric = int(valid_numeric.nunique(dropna=True))
        if numeric_target and len(valid_numeric) >= 30 and unique_numeric >= 10:
            name_score = _target_name_score(name, "regression")
            # A business-outcome name can legitimately be a continuous measure even
            # when its values look sequential; generic numeric IDs remain suppressed.
            if item.get("identifier_like") and not name_score:
                continue
            score = (
                min(99, 35 + name_score + (5 if len(valid_numeric) >= 500 else 0))
                if name_score
                else 20
            )
            candidate = {
                "name": name,
                "task_type": "regression",
                "task_label": "Regression",
                "supported": True,
                "score": score,
                "confidence": "medium" if name_score >= 22 else "low",
                "manual_only": not bool(name_score),
                "class_count": None,
                "classes": [],
                "minority_pct": None,
                "rows_with_target": int(len(valid_numeric)),
                "rows_without_target": int(len(frame) - len(valid_numeric)),
                "target_coverage_pct": round(
                    100.0 * len(valid_numeric) / max(1, len(frame)), 2
                ),
                "numeric_parse_pct": round(numeric_share * 100.0, 2),
                "reason": (
                    f"Numeric outcome with {unique_numeric:,} distinct finite values across "
                    f"{len(valid_numeric):,} usable rows; "
                    + (
                        "its name suggests a continuous outcome."
                        if name_score
                        else "its name is ambiguous, so select it only if it is the value "
                        "you intend to predict."
                    )
                    + (
                        f" {len(frame) - len(valid_numeric):,} missing or non-numeric target "
                        "rows will be omitted."
                        if len(valid_numeric) < len(frame)
                        else ""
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
    for candidate in binary_candidates[:5]:
        candidate_suspects = _leakage_suspects(frame, str(candidate["name"]))
        candidate["leakage_suspects"] = candidate_suspects
        candidate["auto_excluded_columns"] = [
            item["column"]
            for item in candidate_suspects
            if item.get("auto_exclude")
        ]

    # Every high-confidence supervised target participates in ambiguity checks.
    # Considering only the top binary candidate can silently choose churn over
    # subscription (or another outcome) when a dataset contains multiple labels.
    plausible_targets: list[dict[str, Any]] = [
        item
        for item in binary_candidates
        if int(item["score"]) >= 80 and not item.get("manual_only")
    ]
    plausible_targets.extend(named_multiclass)
    plausible_targets.extend(named_regression)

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
    elif len(binary_candidates) == 1 and not binary_candidates[0].get("manual_only"):
        recommended = binary_candidates[0]
        problem_type = "binary_classification"
        problem_label = "Binary classification"
        confidence = "medium"
        supported = True
        rationale = (
            f"'{recommended['name']}' is the only eligible two-class column. "
            "Confirm that it is the outcome you intend to predict."
        )
    elif len(binary_candidates) == 1 and binary_candidates[0].get("manual_only"):
        candidate = binary_candidates[0]
        problem_type = "undetermined"
        problem_label = "Manual target confirmation required"
        confidence = "low"
        supported = False
        reasons = ", ".join(candidate.get("manual_only_reasons") or [])
        rationale = (
            f"'{candidate['name']}' is a two-class field but is flagged as {reasons}. "
            "It will not be auto-selected. Choose it explicitly only if it is genuinely "
            "the outcome you intend to model."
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
