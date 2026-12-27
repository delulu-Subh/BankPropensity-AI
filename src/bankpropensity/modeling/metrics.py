"""Binary classification metrics used by BankPropensity AI."""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    balanced_accuracy_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    log_loss,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
)


def select_f1_threshold(y_true: np.ndarray, probabilities: np.ndarray) -> float:
    """Select the F1-maximising threshold in O(N log N) time using PR curve counts.

    Clamps the chosen threshold into [0.05, 0.95] and breaks ties by preferring
    thresholds closest to 0.5.
    """
    y_arr = np.asarray(y_true, dtype=int)
    prob_arr = np.asarray(probabilities, dtype=float)
    if y_arr.size == 0 or prob_arr.size == 0 or y_arr.size != prob_arr.size:
        return 0.5
    if np.unique(y_arr).size < 2:
        return 0.5

    precision, recall, thresholds = precision_recall_curve(y_arr, prob_arr)
    if thresholds.size == 0:
        return 0.5

    # Only evaluate thresholds inside [0.05, 0.95] so the reported F1 matches
    # the exact returned threshold (never scoring an out-of-range cutoff then clipping).
    p = precision[:-1]
    r = recall[:-1]
    in_range = (thresholds >= 0.05) & (thresholds <= 0.95)
    t_valid = thresholds[in_range]
    p_valid = p[in_range]
    r_valid = r[in_range]
    denom = p_valid + r_valid
    f1_scores = np.divide(
        2.0 * p_valid * r_valid,
        denom,
        out=np.zeros_like(denom, dtype=float),
        where=denom > 0.0,
    )

    anchors = np.array([0.05, 0.5, 0.95], dtype=float)
    anchor_scores = np.array(
        [
            float(f1_score(y_arr, (prob_arr >= anchor).astype(int), zero_division=0))
            for anchor in anchors
        ],
        dtype=float,
    )
    candidate_thresholds = np.concatenate((t_valid, anchors))
    candidate_scores = np.concatenate((f1_scores, anchor_scores))

    best_score = float(np.max(candidate_scores))
    tied_indices = np.flatnonzero(np.isclose(candidate_scores, best_score, rtol=0.0, atol=1e-12))
    best_idx = min(tied_indices, key=lambda idx: abs(float(candidate_thresholds[idx]) - 0.5))
    return float(candidate_thresholds[best_idx])


def select_cost_threshold(
    y_true: np.ndarray,
    probabilities: np.ndarray,
    *,
    false_positive_cost: float,
    false_negative_cost: float,
) -> float:
    """Choose a validation-only threshold minimizing explicitly weighted error cost."""
    y_arr = np.asarray(y_true, dtype=int)
    prob_arr = np.asarray(probabilities, dtype=float)
    fp_cost = float(false_positive_cost)
    fn_cost = float(false_negative_cost)
    if (
        y_arr.size == 0
        or prob_arr.size == 0
        or y_arr.size != prob_arr.size
        or not np.isfinite(fp_cost)
        or not np.isfinite(fn_cost)
        or fp_cost < 0
        or fn_cost < 0
        or fp_cost + fn_cost <= 0
    ):
        raise ValueError(
            "Provide finite non-negative error costs, with at least one positive cost."
        )

    # With the application's >= comparison, a threshold of exactly 1.0 still
    # predicts rows scored 1.0 as positive. Include the next representable float
    # above the maximum score so the all-negative decision is always available.
    all_negative_threshold = float(np.nextafter(float(np.max(prob_arr)), np.inf))
    candidates = np.unique(
        np.concatenate(
            (np.array([0.0, 0.01, 0.5, 0.99, 1.0, all_negative_threshold]), prob_arr)
        )
    )
    best_cost = float("inf")
    best_threshold = 0.5
    for candidate in candidates:
        predicted = prob_arr >= candidate
        false_positives = int(np.sum(predicted & (y_arr == 0)))
        false_negatives = int(np.sum((~predicted) & (y_arr == 1)))
        cost = fp_cost * false_positives + fn_cost * false_negatives
        if cost < best_cost - 1e-12 or (
            abs(cost - best_cost) <= 1e-12
            and abs(float(candidate) - 0.5) < abs(best_threshold - 0.5)
        ):
            best_cost = float(cost)
            best_threshold = float(candidate)
    return best_threshold


def calibration_diagnostics(
    y_true: np.ndarray,
    probabilities: np.ndarray,
    *,
    bins: int = 10,
) -> dict[str, Any]:
    """Return equal-width reliability bins and expected calibration error."""
    y_arr = np.asarray(y_true, dtype=int)
    prob_arr = np.asarray(probabilities, dtype=float)
    if y_arr.size == 0 or prob_arr.size != y_arr.size:
        raise ValueError("Calibration diagnostics require matching non-empty labels and scores.")
    if not np.all(np.isfinite(prob_arr)) or np.any((prob_arr < 0) | (prob_arr > 1)):
        raise ValueError("Calibration probabilities must be finite values in [0, 1].")
    bin_count = max(2, min(int(bins), 20))
    edges = np.linspace(0.0, 1.0, bin_count + 1)
    records: list[dict[str, float | int]] = []
    weighted_error = 0.0
    for index in range(bin_count):
        lower, upper = float(edges[index]), float(edges[index + 1])
        mask = (
            (prob_arr >= lower)
            & ((prob_arr < upper) if index < bin_count - 1 else (prob_arr <= upper))
        )
        count = int(mask.sum())
        if not count:
            continue
        mean_probability = float(prob_arr[mask].mean())
        observed_rate = float(y_arr[mask].mean())
        absolute_error = abs(mean_probability - observed_rate)
        weighted_error += count / len(y_arr) * absolute_error
        records.append(
            {
                "lower": lower,
                "upper": upper,
                "count": count,
                "mean_probability": mean_probability,
                "observed_rate": observed_rate,
                "absolute_error": absolute_error,
            }
        )
    return {
        "expected_calibration_error": float(weighted_error),
        "calibration_bins": records,
        "calibration_bin_count": bin_count,
        "calibration_note": (
            "Equal-width reliability bins. This is a descriptive diagnostic, not a "
            "probability calibration correction or guarantee."
        ),
    }


def classification_metrics(
    y_true: np.ndarray,
    probabilities: np.ndarray,
    threshold: float,
) -> dict[str, Any]:
    labels = (probabilities >= threshold).astype(int)
    matrix = confusion_matrix(y_true, labels, labels=[0, 1])
    try:
        roc_auc = float(roc_auc_score(y_true, probabilities))
    except ValueError:
        roc_auc = None
    try:
        pr_auc = float(average_precision_score(y_true, probabilities))
    except ValueError:
        pr_auc = None
    calibration = calibration_diagnostics(y_true, probabilities)
    return {
        **calibration,
        "threshold": float(threshold),
        "accuracy": float(accuracy_score(y_true, labels)),
        "balanced_accuracy": float(balanced_accuracy_score(y_true, labels)),
        "precision": float(precision_score(y_true, labels, zero_division=0)),
        "recall": float(recall_score(y_true, labels, zero_division=0)),
        "f1": float(f1_score(y_true, labels, zero_division=0)),
        "roc_auc": roc_auc,
        "pr_auc": pr_auc,
        "log_loss": float(
            log_loss(
                y_true,
                np.column_stack([1 - probabilities, probabilities]),
                labels=[0, 1],
            )
        ),
        "brier_score": float(brier_score_loss(y_true, probabilities)),
        "confusion_matrix": {
            "tn": int(matrix[0, 0]),
            "fp": int(matrix[0, 1]),
            "fn": int(matrix[1, 0]),
            "tp": int(matrix[1, 1]),
        },
    }
