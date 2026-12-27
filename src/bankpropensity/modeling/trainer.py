"""Train, validate, compare, and package propensity models."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split

from bankpropensity.data.column_detection import infer_date_columns, infer_identifier_columns
from bankpropensity.data.validation import validate_binary_target
from bankpropensity.modeling.metrics import classification_metrics, select_f1_threshold
from bankpropensity.modeling.preprocessing import (
    build_preprocessor,
    normalize_input_features,
    reference_values,
)
from bankpropensity.models.logistic_regression import LogisticRegressionScratch

# Avoid using a second outcome/label field to predict a different outcome.
POTENTIAL_OUTCOME_FIELDS = {
    "subscribed",
    "subscription_status",
    "converted",
    "conversion",
    "response",
    "response_status",
    "campaign_outcome",
    "outcome",
    "target",
    "deposit",
    "y",
}

# Post-interaction fields flagged by profiler; warned prominently during training.
POST_OUTCOME_LEAKAGE_FIELDS = {
    "duration",
    "call_duration",
    "result_after_call",
    "subscription_status",
}


def _make_feature_map(
    feature_names: list[str], numeric: list[str], categorical: list[str]
) -> list[str]:
    mapping: list[str] = []
    for name in feature_names:
        cleaned = name.split("__", 1)[-1]
        if name.startswith("num__"):
            mapping.append(cleaned)
            continue
        candidates = [
            column
            for column in categorical
            if cleaned == column or cleaned.startswith(column + "_")
        ]
        if candidates:
            mapping.append(max(candidates, key=len))
        else:
            mapping.append(cleaned)
    return mapping


def train_models(
    frame: pd.DataFrame,
    target_column: str,
    positive_label: str,
    test_size: float = 0.2,
    random_state: int = 42,
    scratch_epochs: int = 1600,
    scratch_learning_rate: float = 0.05,
    scratch_l2: float = 0.01,
    rf_estimators: int = 120,
    exclude_columns: list[str] | None = None,
    progress_callback: Any = None,
) -> dict[str, Any]:
    """Fit three classifiers without fitting preprocessing on held-out rows.

    The model champion is selected using validation ROC-AUC (never test metrics).
    Each model's classification threshold is independently selected on validation
    data by F1. The untouched test set is used only for final reporting.

    Note: Scores estimate historical outcome propensity, NOT causal uplift.
    """
    if not 0.15 <= float(test_size) <= 0.35:
        raise ValueError("Test-set fraction must be between 0.15 and 0.35.")
    if not 200 <= int(scratch_epochs) <= 10_000:
        raise ValueError("Scratch-model epochs must be between 200 and 10,000.")
    if not 25 <= int(rf_estimators) <= 500:
        raise ValueError("Random-forest tree count must be between 25 and 500.")

    def _report(pct: int) -> None:
        if progress_callback is not None:
            progress_callback(pct)

    _report(5)
    X, y, negative_label = validate_binary_target(frame, target_column, str(positive_label))

    # Exclude secondary outcomes, explicit user exclusions, identifiers, and fields
    # that are only known after a customer interaction and would leak post-contact outcomes.
    explicit_excluded = {col.strip() for col in (exclude_columns or []) if col.strip()}
    excluded_outcome_columns = [
        str(column)
        for column in X.columns
        if str(column).strip().lower() in POTENTIAL_OUTCOME_FIELDS
        or str(column).strip() in explicit_excluded
    ]
    excluded_identifier_columns = infer_identifier_columns(X)
    excluded_post_outcome_columns = [
        str(column)
        for column in X.columns
        if str(column).strip().lower() in POST_OUTCOME_LEAKAGE_FIELDS
    ]
    columns_to_drop = list(
        dict.fromkeys(
            excluded_outcome_columns
            + excluded_identifier_columns
            + excluded_post_outcome_columns
        )
    )
    if columns_to_drop:
        X = X.drop(columns=columns_to_drop)

    leakage_warnings = excluded_post_outcome_columns

    if X.shape[1] == 0:
        raise ValueError(
            "No predictor columns remain after excluding other outcome/label fields. "
            "Provide genuine customer attributes available at prediction time."
        )

    # Normalise the raw schema once; scoring applies the exact same coercion rules.
    date_columns = infer_date_columns(X)
    boolean_columns = X.select_dtypes(include=["bool"]).columns.astype(str).tolist()
    raw_numeric = X.select_dtypes(include=[np.number, "bool"]).columns.astype(str).tolist()
    numeric_columns = list(dict.fromkeys(raw_numeric + date_columns))
    categorical_columns = [
        str(column) for column in X.columns if str(column) not in numeric_columns
    ]
    X = normalize_input_features(
        X,
        numeric_columns,
        categorical_columns,
        boolean_columns=boolean_columns,
        date_columns=date_columns,
    )

    X_train_val, X_test, y_train_val, y_test = train_test_split(
        X, y, test_size=test_size, random_state=random_state, stratify=y
    )
    validation_fraction = test_size / (1.0 - test_size)
    X_train, X_val, y_train, y_val = train_test_split(
        X_train_val,
        y_train_val,
        test_size=validation_fraction,
        random_state=random_state,
        stratify=y_train_val,
    )
    _report(15)

    preprocessor, numeric_columns, categorical_columns = build_preprocessor(X_train)
    preprocessor.fit(X_train)
    feature_names = [str(name) for name in preprocessor.get_feature_names_out()]
    if len(feature_names) > 600:
        raise ValueError(
            f"Preprocessing produced {len(feature_names):,} encoded features; "
            "this application caps dense from-scratch training at 600 encoded features "
            "to keep memory predictable. Remove high-cardinality identifier-like fields "
            "or consolidate rare categories, then retry."
        )

    # Conservative peak-memory budget accounting for train/val/test dense arrays,
    # GD temporaries (logits, errors, gradients), OHE intermediates, and RF overhead.
    max_dense_bytes = int(os.environ.get("BANKPROPENSITY_MAX_DENSE_BYTES", str(256 * 1024 * 1024)))
    if max_dense_bytes <= 0:
        raise RuntimeError("BANKPROPENSITY_MAX_DENSE_BYTES must be a positive integer.")
    single_matrix_bytes = int(len(X) * len(feature_names) * np.dtype(np.float64).itemsize)
    estimated_peak_bytes = single_matrix_bytes * 4
    if estimated_peak_bytes > max_dense_bytes:
        raise ValueError(
            "This dataset is estimated to require approximately "
            f"{estimated_peak_bytes / (1024**2):.1f} MiB of peak dense training memory; "
            f"the configured per-job limit is {max_dense_bytes / (1024**2):.1f} MiB. "
            "Remove high-cardinality columns or reduce the dataset size."
        )

    X_train_t = np.asarray(preprocessor.transform(X_train), dtype=np.float64)
    X_val_t = np.asarray(preprocessor.transform(X_val), dtype=np.float64)
    X_test_t = np.asarray(preprocessor.transform(X_test), dtype=np.float64)
    feature_map = _make_feature_map(feature_names, numeric_columns, categorical_columns)
    _report(25)

    estimators: dict[str, Any] = {
        "Logistic Regression (from scratch)": LogisticRegressionScratch(
            learning_rate=float(scratch_learning_rate),
            epochs=int(scratch_epochs),
            l2=float(scratch_l2),
            threshold=0.5,
        ),
        "Logistic Regression (reference)": LogisticRegression(
            max_iter=2500,
            solver="lbfgs",
            random_state=random_state,
        ),
        "Random Forest": RandomForestClassifier(
            n_estimators=int(rf_estimators),
            max_depth=14,
            min_samples_leaf=2,
            class_weight="balanced_subsample",
            random_state=random_state,
            n_jobs=1,
        ),
    }

    validation_results: dict[str, dict[str, Any]] = {}
    thresholds: dict[str, float] = {}
    test_results: dict[str, dict[str, Any]] = {}
    y_train_np = y_train.to_numpy(dtype=int)
    y_val_np = y_val.to_numpy(dtype=int)
    y_test_np = y_test.to_numpy(dtype=int)

    step_progress = [50, 70, 90]
    for idx, (name, estimator) in enumerate(estimators.items()):
        estimator.fit(X_train_t, y_train_np)
        val_probabilities = estimator.predict_proba(X_val_t)[:, 1]
        threshold = select_f1_threshold(y_val_np, val_probabilities)
        thresholds[name] = threshold
        validation_results[name] = classification_metrics(y_val_np, val_probabilities, threshold)
        test_probabilities = estimator.predict_proba(X_test_t)[:, 1]
        test_results[name] = classification_metrics(y_test_np, test_probabilities, threshold)
        _report(step_progress[idx])

    def validation_rank(name: str) -> tuple[float, float]:
        metrics = validation_results[name]
        roc = metrics.get("roc_auc")
        pr = metrics.get("pr_auc")
        return (float(roc if roc is not None else -1.0), float(pr if pr is not None else -1.0))

    champion_name = max(estimators, key=validation_rank)

    # Normalize relative_pct over ALL grouped features BEFORE truncating to top 25.
    # Signed direction is meaningful for numeric/boolean linear predictors only.
    # A categorical predictor is represented by multiple one-hot coefficients; their
    # aggregate absolute importance is useful, but their net sum is not one direction.
    numeric_feature_set = set(numeric_columns) | set(boolean_columns)
    categorical_feature_set = set(categorical_columns)
    importance_by_model: dict[str, list[dict[str, float | str | None]]] = {}
    for name, estimator in estimators.items():
        if hasattr(estimator, "coef_"):
            signed = np.asarray(estimator.coef_).reshape(-1)
            raw_importance = np.abs(signed)
        else:
            signed = None
            raw_importance = np.asarray(estimator.feature_importances_, dtype=float)
        grouped_abs: dict[str, float] = {}
        grouped_signed: dict[str, float] = {}
        for idx, (raw_name, value) in enumerate(zip(feature_map, raw_importance, strict=True)):
            grouped_abs[raw_name] = grouped_abs.get(raw_name, 0.0) + float(value)
            if signed is not None:
                grouped_signed[raw_name] = grouped_signed.get(raw_name, 0.0) + float(signed[idx])
        total_all_features = sum(grouped_abs.values()) or 1.0
        ranked = sorted(grouped_abs.items(), key=lambda pair: pair[1], reverse=True)[:25]
        importance_by_model[name] = []
        for key, value in ranked:
            feature_kind = (
                "numeric"
                if key in numeric_feature_set
                else "categorical"
                if key in categorical_feature_set
                else "unknown"
            )
            signed_weight: float | None = None
            if signed is None:
                direction = "unsigned"
            elif feature_kind == "categorical":
                # Do not collapse opposing one-hot level coefficients into one sign.
                direction = "not_applicable"
            elif feature_kind == "numeric":
                signed_weight = grouped_signed.get(key, 0.0)
                direction = (
                    "positive"
                    if signed_weight > 0
                    else "negative"
                    if signed_weight < 0
                    else "neutral"
                )
            else:
                direction = "not_applicable"

            importance_by_model[name].append(
                {
                    "feature": key,
                    "feature_kind": feature_kind,
                    "importance": value,
                    "relative_pct": 100.0 * value / total_all_features,
                    "signed_weight": signed_weight,
                    "direction": direction,
                }
            )

    # Build lightweight schema metadata to drive structured UI forms (no raw rows).
    feature_schema: list[dict[str, Any]] = []
    for column in X.columns:
        col_name = str(column)
        if col_name in date_columns:
            feature_schema.append({"name": col_name, "kind": "date"})
        elif col_name in boolean_columns:
            feature_schema.append(
                {"name": col_name, "kind": "boolean", "options": ["false", "true"]}
            )
        elif col_name in numeric_columns:
            feature_schema.append({"name": col_name, "kind": "numeric"})
        else:
            # Only expose low-cardinality training labels (<=25) for dropdown convenience.
            unique_vals = sorted(X_train[col_name].dropna().astype(str).unique().tolist())
            feature_schema.append(
                {
                    "name": col_name,
                    "kind": "categorical",
                    "options": unique_vals if len(unique_vals) <= 25 else [],
                }
            )

    _report(100)
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "preprocessor": preprocessor,
        "estimators": estimators,
        "champion_name": champion_name,
        "thresholds": thresholds,
        "validation_metrics": validation_results,
        "test_metrics": test_results,
        "feature_names": feature_names,
        "feature_map": feature_map,
        "feature_schema": feature_schema,
        "input_columns": [str(column) for column in X.columns],
        "excluded_outcome_columns": excluded_outcome_columns,
        "excluded_identifier_columns": excluded_identifier_columns,
        "excluded_post_outcome_columns": excluded_post_outcome_columns,
        "leakage_warning_columns": leakage_warnings,
        "numeric_columns": numeric_columns,
        "categorical_columns": categorical_columns,
        "boolean_columns": boolean_columns,
        "date_columns": date_columns,
        "target_column": target_column,
        "positive_label": str(positive_label),
        "negative_label": str(negative_label),
        "reference_values": reference_values(X_train, date_columns=date_columns),
        "split": {
            "method": "stratified_random_holdout",
            "train_rows": int(len(X_train)),
            "validation_rows": int(len(X_val)),
            "test_rows": int(len(X_test)),
            "train_positive_rate": float(y_train.mean()),
            "validation_positive_rate": float(y_val.mean()),
            "test_positive_rate": float(y_test.mean()),
            "random_state": int(random_state),
        },
        "validation_assumptions": (
            "Single stratified random holdout split. Temporal/out-of-time drift, subgroup "
            "fairness, and causal uplift (incremental treatment effect) are NOT evaluated."
        ),
        "row_count": int(len(frame)),
        "target_counts": {
            str(key): int(value)
            for key, value in frame[target_column].astype(str).str.strip().value_counts().items()
        },
        "champion_validation_metrics": validation_results[champion_name],
        "champion_test_metrics": test_results[champion_name],
        "importance_by_model": importance_by_model,
    }


def score_frame(bundle: dict[str, Any], frame: pd.DataFrame) -> pd.DataFrame:
    """Score rows using the fitted champion pipeline and return a copy with scores."""
    missing = [column for column in bundle["input_columns"] if column not in frame.columns]
    if missing:
        raise ValueError("Scoring data is missing required feature columns: " + ", ".join(missing))
    features = normalize_input_features(
        frame[bundle["input_columns"]],
        bundle["numeric_columns"],
        bundle["categorical_columns"],
        bundle.get("boolean_columns"),
        bundle.get("date_columns"),
    )
    transformed = bundle["preprocessor"].transform(features)
    estimator = bundle["estimators"][bundle["champion_name"]]
    probabilities = estimator.predict_proba(transformed)[:, 1]
    threshold = float(bundle["thresholds"][bundle["champion_name"]])
    output = frame.copy()
    output["propensity_probability"] = probabilities
    output["propensity_percent"] = np.round(probabilities * 100.0, 2)
    output["predicted_class"] = np.where(
        probabilities >= threshold,
        bundle["positive_label"],
        bundle["negative_label"],
    )
    output["decision_threshold"] = threshold
    output["model_used"] = bundle["champion_name"]
    return output
