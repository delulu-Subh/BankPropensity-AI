"""Training-reference feature drift and optional labelled performance diagnostics."""
from __future__ import annotations

import hashlib
from typing import Any

import numpy as np
import pandas as pd


def _category_key(value: Any) -> str:
    return hashlib.sha256(str(value).strip().encode("utf-8")).hexdigest()[:20]


def build_feature_drift_reference(frame: pd.DataFrame) -> dict[str, Any]:
    """Summarize training-partition feature distributions without retaining raw categories."""
    references: dict[str, Any] = {}
    for column in frame.columns:
        series = frame[column]
        missing_rate = float(series.isna().mean())
        if pd.api.types.is_numeric_dtype(series):
            values = pd.to_numeric(series, errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            ).dropna().to_numpy(dtype=float)
            if not len(values):
                references[str(column)] = {
                    "kind": "numeric", "available": False, "missing_rate": missing_rate
                }
                continue
            quantiles = np.quantile(values, np.linspace(0.0, 1.0, 11))
            interior = np.unique(quantiles[1:-1])
            if len(np.unique(values)) == 1:
                center = float(values[0])
                epsilon = max(1e-9, abs(center) * 1e-6)
                interior = np.array([center - epsilon, center + epsilon], dtype=float)
            edges = np.unique(np.concatenate((
                np.array([-np.finfo(float).max]),
                interior,
                np.array([np.finfo(float).max]),
            )))
            counts = np.histogram(values, bins=edges)[0]
            proportions = counts.astype(float) / max(1, int(counts.sum()))
            references[str(column)] = {
                "kind": "numeric",
                "available": True,
                "missing_rate": missing_rate,
                "edges": [float(value) for value in edges],
                "proportions": [float(value) for value in proportions],
                "median": float(np.median(values)),
                "mean": float(np.mean(values)),
                "std": float(np.std(values)),
                "rows": int(len(values)),
            }
        else:
            values = series.dropna().astype(str)
            counts = values.value_counts()
            top = counts.head(50)
            total = max(1, int(len(values)))
            proportions = {
                _category_key(label): float(count / total)
                for label, count in top.items()
            }
            proportions["__other__"] = float(
                max(0, len(values) - int(top.sum())) / total
            )
            references[str(column)] = {
                "kind": "categorical",
                "available": True,
                "missing_rate": missing_rate,
                "proportions": proportions,
                "known_category_hashes": [
                    key for key in proportions if key != "__other__"
                ],
                "top_category_limit": 50,
                "rows": int(len(values)),
            }
    return {
        "version": 1,
        "reference_rows": int(len(frame)),
        "features": references,
        "note": (
            "Reference statistics are calculated on the training partition only; "
            "categorical labels are stored as hashes."
        ),
    }


def _population_stability_index(expected: list[float], actual: list[float]) -> float | None:
    if not expected or len(expected) != len(actual):
        return None
    exp = np.clip(np.asarray(expected, dtype=float), 1e-6, 1.0)
    obs = np.clip(np.asarray(actual, dtype=float), 1e-6, 1.0)
    if not np.all(np.isfinite(exp)) or not np.all(np.isfinite(obs)):
        return None
    return float(np.sum((obs - exp) * np.log(obs / exp)))


def compare_feature_drift(
    reference: dict[str, Any],
    current: pd.DataFrame,
    *,
    missing_columns: list[str] | None = None,
    unexpected_columns: list[str] | None = None,
) -> dict[str, Any]:
    """Compare current features with training-only distributions and return heuristic signals."""
    if not isinstance(reference, dict) or reference.get("version") != 1:
        raise ValueError("This model has no compatible training drift reference.")
    feature_results: list[dict[str, Any]] = []
    high = moderate = unavailable = 0
    for column, baseline in (reference.get("features") or {}).items():
        if not isinstance(baseline, dict) or not baseline.get("available"):
            unavailable += 1
            continue
        series = current[column] if column in current.columns else pd.Series(
            [np.nan] * len(current), name=column
        )
        missing_rate = float(series.isna().mean()) if len(series) else 0.0
        record: dict[str, Any] = {
            "feature": str(column),
            "kind": baseline["kind"],
            "training_missing_pct": round(100.0 * float(baseline["missing_rate"]), 2),
            "current_missing_pct": round(100.0 * missing_rate, 2),
            "missingness_change_pp": round(
                100.0 * (missing_rate - float(baseline["missing_rate"])), 2
            ),
            "psi": None,
            "drift_band": "not_computable",
        }
        valid = series.dropna()
        if baseline["kind"] == "numeric":
            values = pd.to_numeric(valid, errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            ).dropna().to_numpy(dtype=float)
            edges = np.asarray(baseline.get("edges") or [], dtype=float)
            if len(values) and len(edges) >= 2:
                counts = np.histogram(values, bins=edges)[0]
                actual = (counts.astype(float) / max(1, int(counts.sum()))).tolist()
                record["psi"] = _population_stability_index(
                    list(baseline.get("proportions") or []), actual
                )
                record["current_median"] = float(np.median(values))
        else:
            value_hashes = valid.astype(str).map(_category_key)
            known = set(baseline.get("known_category_hashes") or [])
            # Only the top 50 training categories are retained as individual hashes.
            # Values outside that set may be new or may belong to the pooled training tail.
            outside_top50 = (
                float((~value_hashes.isin(known)).mean()) if len(value_hashes) else 0.0
            )
            counts: dict[str, int] = {}
            for key in value_hashes:
                bucket = key if key in known and key != "__other__" else "__other__"
                counts[bucket] = counts.get(bucket, 0) + 1
            total = max(1, len(value_hashes))
            keys = list((baseline.get("proportions") or {}).keys())
            actual = [counts.get(key, 0) / total for key in keys]
            record["psi"] = _population_stability_index(
                [float((baseline.get("proportions") or {}).get(key, 0.0)) for key in keys],
                actual,
            )
            record["outside_top50_training_levels_pct"] = round(
                100.0 * outside_top50, 2
            )
        psi = record["psi"]
        if psi is not None:
            if psi >= 0.25:
                record["drift_band"] = "high"
                high += 1
            elif psi >= 0.10:
                record["drift_band"] = "moderate"
                moderate += 1
            else:
                record["drift_band"] = "low"
        feature_results.append(record)
    missing = sorted(set(missing_columns or []))
    unexpected = sorted(set(unexpected_columns or []))
    if high or missing:
        status = "high_drift_signal"
    elif moderate or unexpected:
        status = "moderate_drift_signal"
    elif not feature_results:
        status = "insufficient_reference"
    else:
        status = "low_drift_signal"
    return {
        "reference_version": 1,
        "reference_rows": int(reference.get("reference_rows", 0)),
        "comparison_rows": int(len(current)),
        "status": status,
        "summary": {
            "features_compared": len(feature_results),
            "high_psi_features": high,
            "moderate_psi_features": moderate,
            "unavailable_reference_features": unavailable,
            "missing_columns": missing,
            "unexpected_columns": unexpected,
        },
        "features": feature_results,
        "interpretation": (
            "PSI bands are heuristic screening thresholds (0.10 and 0.25), not hypothesis "
            "tests or proof of harmful drift. Investigate data contracts, sampling and "
            "business context before acting."
        ),
    }


def analyze_model_drift(bundle: dict[str, Any], frame: pd.DataFrame) -> dict[str, Any]:
    """Compare new data with training references; evaluate performance only when labelled."""
    if frame.empty:
        raise ValueError("The comparison dataset contains no records.")
    if frame.columns.duplicated().any():
        raise ValueError("Comparison dataset columns must be unique.")
    target_column = str(bundle.get("target_column") or "")
    target_present = bool(target_column and target_column in frame.columns)
    raw_features = frame.drop(columns=[target_column]) if target_present else frame.copy()
    input_columns = [str(column) for column in bundle.get("input_columns", [])]
    unexpected = sorted(
        str(column)
        for column in raw_features.columns
        if str(column) not in input_columns
    )

    from bankpropensity.modeling.preprocessing import (
        align_scoring_features,
        normalize_input_features,
    )

    aligned, missing = align_scoring_features(raw_features, input_columns)
    numeric = list(bundle.get("numeric_columns") or [])
    categorical = list(bundle.get("categorical_columns") or [])
    normalized = normalize_input_features(
        aligned,
        numeric,
        categorical,
        boolean_columns=list(bundle.get("boolean_columns") or []),
        date_columns=list(bundle.get("date_columns") or []),
    )
    drift = compare_feature_drift(
        bundle.get("drift_reference") or {},
        normalized,
        missing_columns=missing,
        unexpected_columns=unexpected,
    )
    performance = evaluate_labelled_performance(bundle, frame)
    return {
        "drift": drift,
        "performance": performance,
        "performance_note": (
            "Predictive-performance drift cannot be measured until a comparison dataset "
            "includes the actual target labels. Unlabeled feature drift does not establish "
            "accuracy change."
        ),
    }


def evaluate_labelled_performance(
    bundle: dict[str, Any], frame: pd.DataFrame
) -> dict[str, Any]:
    """Evaluate fresh predictions only when the comparison file contains valid target labels."""
    target_column = bundle.get("target_column")
    if not target_column or target_column not in frame.columns:
        return {
            "labels_available": False,
            "note": (
                "No target column was supplied; predictive-performance drift cannot be "
                "measured from unlabeled rows."
            ),
        }
    features = frame.drop(columns=[target_column])
    from bankpropensity.modeling.trainer import score_frame

    task = str(bundle.get("task_type") or "binary_classification")
    baseline = bundle.get("champion_test_metrics") or {}
    if task == "binary_classification":
        labels = frame[target_column].astype("string").str.strip()
        positive = str(bundle.get("positive_label") or "").strip()
        negative = str(bundle.get("negative_label") or "").strip()
        valid = labels.isin([positive, negative])
        if int(valid.sum()) < 2 or labels.loc[valid].nunique() < 2:
            return {
                "labels_available": True,
                "evaluation_available": False,
                "rows_used": int(valid.sum()),
                "rows_dropped": int(len(frame) - valid.sum()),
                "note": (
                    "At least two rows from both known classes are required to evaluate "
                    "binary metrics."
                ),
            }
        scored = score_frame(bundle, features.loc[valid])
        from bankpropensity.modeling.metrics import classification_metrics

        y_true = (labels.loc[valid] == positive).astype(int).to_numpy()
        probabilities = scored["propensity_probability"].to_numpy(dtype=float)
        threshold = float((bundle.get("thresholds") or {}).get(bundle.get("champion_name"), 0.5))
        metrics = classification_metrics(y_true, probabilities, threshold)
        current_rate = float(np.mean(y_true))
        training_rate = float((bundle.get("split") or {}).get("train_positive_rate", 0.0))
        compared_keys = ("roc_auc", "pr_auc", "f1", "balanced_accuracy")
        return {
            "labels_available": True,
            "evaluation_available": True,
            "rows_used": int(valid.sum()),
            "rows_dropped": int(len(frame) - valid.sum()),
            "current_target_positive_rate": round(current_rate, 6),
            "training_target_positive_rate": round(training_rate, 6),
            "target_rate_change_pp": round(100.0 * (current_rate - training_rate), 3),
            "current_metrics": metrics,
            "original_held_out_metrics": baseline,
            "metric_deltas_vs_original_holdout": {
                key: (
                    float(metrics[key]) - float(baseline[key])
                    if metrics.get(key) is not None and baseline.get(key) is not None
                    else None
                )
                for key in compared_keys
            },
        }
    if task == "multiclass_classification":
        from sklearn.metrics import accuracy_score, balanced_accuracy_score, f1_score

        labels = frame[target_column].astype("string").str.strip()
        supported = set(bundle.get("target_classes") or [])
        valid = labels.notna() & labels.ne("") & labels.isin(supported)
        if int(valid.sum()) < 2:
            return {
                "labels_available": True, "evaluation_available": False,
                "rows_used": int(valid.sum()), "rows_dropped": int(len(frame) - valid.sum()),
                "note": "No sufficient rows with known target classes were supplied.",
            }
        scored = score_frame(bundle, features.loc[valid])
        y_true = labels.loc[valid].astype(str).to_numpy()
        y_pred = scored["predicted_class"].astype(str).to_numpy()
        current = {
            "accuracy": float(accuracy_score(y_true, y_pred)),
            "balanced_accuracy": float(balanced_accuracy_score(y_true, y_pred)),
            "macro_f1": float(f1_score(y_true, y_pred, average="macro", zero_division=0)),
        }
        keys = tuple(current)
        return {
            "labels_available": True, "evaluation_available": True,
            "rows_used": int(valid.sum()), "rows_dropped": int(len(frame) - valid.sum()),
            "current_metrics": current, "original_held_out_metrics": baseline,
            "metric_deltas_vs_original_holdout": {
                key: current[key] - float(baseline[key])
                if baseline.get(key) is not None else None for key in keys
            },
        }
    from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

    numeric_source = (
        frame[target_column].astype("string").str.strip()
        .str.replace(r"^[£$€₹]\s*", "", regex=True)
        .str.replace(",", "", regex=False)
        .str.replace("%", "", regex=False)
    )
    actual = pd.to_numeric(numeric_source, errors="coerce").astype(float)
    valid = pd.Series(np.isfinite(actual.to_numpy()), index=actual.index)
    if int(valid.sum()) < 2:
        return {
            "labels_available": True, "evaluation_available": False,
            "rows_used": int(valid.sum()), "rows_dropped": int(len(frame) - valid.sum()),
            "note": (
                "At least two finite numeric target values are required for regression metrics."
            ),
        }
    scored = score_frame(bundle, features.loc[valid])
    y_true = actual.loc[valid].to_numpy(dtype=float)
    y_pred = scored["predicted_value"].to_numpy(dtype=float)
    current = {
        "mae": float(mean_absolute_error(y_true, y_pred)),
        "rmse": float(np.sqrt(mean_squared_error(y_true, y_pred))),
        "r2": float(r2_score(y_true, y_pred)),
    }
    keys = tuple(current)
    return {
        "labels_available": True, "evaluation_available": True,
        "rows_used": int(valid.sum()), "rows_dropped": int(len(frame) - valid.sum()),
        "current_metrics": current, "original_held_out_metrics": baseline,
        "metric_deltas_vs_original_holdout": {
            key: current[key] - float(baseline[key])
            if baseline.get(key) is not None else None for key in keys
        },
    }
