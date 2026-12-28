"""Train, validate, compare, and package propensity models."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupShuffleSplit, train_test_split

from bankpropensity.data.column_detection import (
    infer_date_columns,
    infer_identifier_columns,
    is_sensitive_like,
)
from bankpropensity.data.validation import validate_binary_target
from bankpropensity.modeling.metrics import (
    classification_metrics,
    select_cost_threshold,
    select_f1_threshold,
)
from bankpropensity.modeling.monitoring import build_feature_reference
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
    "churn",
    "churned",
    "is_churned",
    "churn_status",
    "churn_flag",
    "attrition",
    "attrited",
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

# Fields that are only known after contact and must not enter a pre-contact model.
# Keep this conservative: campaign teams must still review every feature's availability.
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


def _wilson_interval(successes: int, total: int) -> list[float] | None:
    """Approximate a binomial proportion's 95% Wilson confidence interval."""
    if total <= 0:
        return None
    z = 1.96
    proportion = max(0.0, min(1.0, float(successes) / float(total)))
    denominator = 1.0 + (z * z / total)
    center = (proportion + (z * z / (2.0 * total))) / denominator
    margin = (
        z
        * np.sqrt(
            (proportion * (1.0 - proportion) / total)
            + (z * z / (4.0 * total * total))
        )
        / denominator
    )
    return [max(0.0, center - margin), min(1.0, center + margin)]


def _has_both_classes(y: pd.Series, indices: np.ndarray) -> bool:
    counts = y.iloc[indices].value_counts()
    return len(counts) == 2 and int(counts.min()) >= 2


def _validate_split_classes(y: pd.Series, indices: np.ndarray, name: str) -> None:
    counts = y.iloc[indices].value_counts()
    if len(counts) != 2 or int(counts.min()) < 2:
        raise ValueError(
            f"The {name} partition must contain at least two rows from each target class. "
            "Choose a different validation strategy or provide more representative data."
        )


def _split_indices(
    X: pd.DataFrame,
    y: pd.Series,
    *,
    strategy: str,
    test_size: float,
    random_state: int,
    time_column: str | None,
    group_column: str | None,
    group_values: pd.Series | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build leakage-aware train/validation/test indices for random, time, or group splits."""
    indices = np.arange(len(X), dtype=int)
    validation_fraction = test_size / (1.0 - test_size)

    if strategy == "random":
        train_val, test = train_test_split(
            indices, test_size=test_size, random_state=random_state,
            stratify=y.to_numpy(dtype=int)
        )
        train, validation = train_test_split(
            train_val,
            test_size=validation_fraction,
            random_state=random_state,
            stratify=y.iloc[train_val].to_numpy(dtype=int),
        )
    elif strategy == "time":
        if not time_column or time_column not in X.columns:
            raise ValueError("Choose a valid date column for chronological validation.")
        # X is already normalized: date features are numeric UTC epoch days.
        time_days = pd.to_numeric(X[time_column], errors="coerce")
        if time_days.isna().any():
            invalid = int(time_days.isna().sum())
            raise ValueError(
                f"The selected time column '{time_column}' contains {invalid} values "
                "that cannot be parsed consistently. Correct them before training."
            )
        unique_times = np.sort(np.unique(time_days.to_numpy(dtype=float)))
        if len(unique_times) < 10:
            raise ValueError(
                "Chronological validation requires at least 10 distinct time values "
                "to create meaningful training, validation, and test windows."
            )
        train_boundary = max(1, int(np.floor(len(unique_times) * (1.0 - 2.0 * test_size))))
        validation_boundary = max(
            train_boundary + 1, int(np.floor(len(unique_times) * (1.0 - test_size)))
        )
        if validation_boundary >= len(unique_times):
            raise ValueError("Not enough distinct time values for the selected test fraction.")
        first_cut = unique_times[train_boundary]
        second_cut = unique_times[validation_boundary]
        time_values = time_days.to_numpy(dtype=float)
        train = np.flatnonzero(time_values < first_cut)
        validation = np.flatnonzero((time_values >= first_cut) & (time_values < second_cut))
        test = np.flatnonzero(time_values >= second_cut)
    elif strategy == "group":
        if not group_column or group_values is None or len(group_values) != len(X):
            raise ValueError("Choose a valid customer/group column for grouped validation.")
        if group_values.isna().any():
            raise ValueError(
                f"The selected group column '{group_column}' contains missing values. "
                "Resolve them before grouped validation."
            )
        group_array = group_values.astype(str).to_numpy()
        if pd.Series(group_array).nunique() < 6:
            raise ValueError(
                "Grouped validation requires at least six distinct customer/group values."
            )
        train = validation = test = None
        outer = GroupShuffleSplit(
            n_splits=100, test_size=test_size, random_state=random_state
        )
        for train_val_candidate, test_candidate in outer.split(X, y, group_array):
            if not _has_both_classes(y, train_val_candidate):
                continue
            if not _has_both_classes(y, test_candidate):
                continue
            inner = GroupShuffleSplit(
                n_splits=100,
                test_size=validation_fraction,
                random_state=random_state + 1,
            )
            candidate_groups = group_array[train_val_candidate]
            for train_candidate, validation_candidate in inner.split(
                X.iloc[train_val_candidate],
                y.iloc[train_val_candidate],
                candidate_groups,
            ):
                train_candidate = train_val_candidate[train_candidate]
                validation_candidate = train_val_candidate[validation_candidate]
                if (
                    _has_both_classes(y, train_candidate)
                    and _has_both_classes(y, validation_candidate)
                ):
                    train = train_candidate
                    validation = validation_candidate
                    test = test_candidate
                    break
            if train is not None:
                break
        if train is None:
            raise ValueError(
                "Could not create group-disjoint train, validation, and test partitions "
            "with at least two examples from each target class. Add more customers/groups "
            "or use a different split."
            )
    else:
        raise ValueError("Validation strategy must be random, time, or group.")

    train = np.asarray(train, dtype=int)
    validation = np.asarray(validation, dtype=int)
    test = np.asarray(test, dtype=int)
    _validate_split_classes(y, train, "training")
    _validate_split_classes(y, validation, "validation")
    _validate_split_classes(y, test, "test")

    if strategy == "group" and group_values is not None:
        groups = group_values.astype(str).to_numpy()
        train_groups = set(groups[train])
        validation_groups = set(groups[validation])
        test_groups = set(groups[test])
        if (
            (train_groups & validation_groups)
            or (train_groups & test_groups)
            or (validation_groups & test_groups)
        ):
            raise RuntimeError(
                "Grouped validation produced customer overlap between partitions."
            )
    if strategy == "time":
        times = pd.to_numeric(X[time_column], errors="coerce").to_numpy(dtype=float)
        if not (
            times[train].max() < times[validation].min()
            and times[validation].max() < times[test].min()
        ):
            raise RuntimeError("Chronological validation produced overlapping time windows.")
    return train, validation, test


def _stratified_training_sample(
    features: pd.DataFrame,
    target: pd.Series,
    max_rows: int,
    random_state: int,
) -> tuple[pd.DataFrame, pd.Series]:
    """Select a deterministic class-stratified fit sample without touching holdout rows."""
    limit = int(max_rows)
    if limit < 2:
        raise ValueError("The maximum training sample must contain at least two rows.")
    if len(features) <= limit:
        return features, target

    values = target.to_numpy()
    labels, counts = np.unique(values, return_counts=True)
    if len(labels) != 2:
        raise ValueError("Training requires exactly two target classes.")
    ideal = counts.astype(float) * (limit / len(values))
    quotas = np.maximum(1, np.floor(ideal).astype(int))
    while int(quotas.sum()) > limit:
        eligible = np.flatnonzero(quotas > 1)
        if eligible.size == 0:
            raise ValueError("The requested training sample is too small for both classes.")
        reduce_at = eligible[int(np.argmax(quotas[eligible] - ideal[eligible]))]
        quotas[reduce_at] -= 1

    rng = np.random.default_rng(random_state)
    selected: list[int] = []
    remaining: list[int] = []
    for label, quota in zip(labels, quotas, strict=True):
        positions = np.flatnonzero(values == label)
        rng.shuffle(positions)
        selected.extend(positions[: int(quota)].tolist())
        remaining.extend(positions[int(quota) :].tolist())

    if len(selected) < limit:
        rng.shuffle(remaining)
        selected.extend(remaining[: limit - len(selected)])
    rng.shuffle(selected)
    positions = np.asarray(selected, dtype=int)
    return features.iloc[positions], target.iloc[positions]


def train_models(
    frame: pd.DataFrame,
    target_column: str,
    positive_label: str | None,
    test_size: float = 0.2,
    random_state: int = 42,
    scratch_epochs: int = 200,
    scratch_learning_rate: float = 0.05,
    scratch_l2: float = 0.01,
    rf_estimators: int = 25,
    max_fit_rows: int | None = None,
    exclude_columns: list[str] | None = None,
    progress_callback: Any = None,
    split_strategy: str = "random",
    time_column: str | None = None,
    group_column: str | None = None,
    threshold_objective: str = "f1",
    false_positive_cost: float = 1.0,
    false_negative_cost: float = 5.0,
    subgroup_column: str | None = None,
    task_type: str = "binary_classification",
    allow_sensitive_features: bool = False,
    sensitive_feature_justification: str | None = None,
) -> dict[str, Any]:
    """Fit, compare, and package a task-appropriate tabular model family.

    Binary propensity keeps its established scratch/reference logistic and forest
    workflow. Multiclass classification and regression use a separate task-aware
    pipeline with metrics and scoring contracts appropriate to those targets.
    """
    if task_type in {"multiclass_classification", "regression"}:
        from bankpropensity.modeling.multitask import train_multitask_models

        return train_multitask_models(
            frame,
            target_column,
            task_type=task_type,
            test_size=test_size,
            random_state=random_state,
            rf_estimators=rf_estimators,
            max_fit_rows=max_fit_rows,
            exclude_columns=exclude_columns,
            progress_callback=progress_callback,
            split_strategy=split_strategy,
            time_column=time_column,
            group_column=group_column,
            allow_sensitive_features=allow_sensitive_features,
            sensitive_feature_justification=sensitive_feature_justification,
        )
    if task_type != "binary_classification":
        raise ValueError("Choose binary classification, multiclass classification, or regression.")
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
    if not positive_label:
        raise ValueError("Select the positive class for binary classification.")
    X, y, negative_label = validate_binary_target(frame, target_column, str(positive_label))

    if split_strategy not in {"random", "time", "group"}:
        raise ValueError("Choose random, chronological, or customer-group validation.")
    if threshold_objective not in {"f1", "expected_cost"}:
        raise ValueError("Choose F1 or expected-cost threshold selection.")
    try:
        fp_cost = float(false_positive_cost)
        fn_cost = float(false_negative_cost)
    except (TypeError, ValueError) as exc:
        raise ValueError("Error costs must be finite non-negative numbers.") from exc
    if (
        not np.isfinite(fp_cost) or not np.isfinite(fn_cost)
        or fp_cost < 0 or fn_cost < 0 or fp_cost + fn_cost <= 0
    ):
        raise ValueError(
            "Provide finite non-negative error costs, with at least one positive cost."
        )
    if split_strategy == "time" and (not time_column or time_column not in X.columns):
        raise ValueError("Select a valid date column for chronological validation.")
    if split_strategy == "group" and (not group_column or group_column not in X.columns):
        raise ValueError("Select a valid customer/group column for grouped validation.")

    group_values = X[group_column].copy() if split_strategy == "group" else None
    subgroup_values = None
    if subgroup_column:
        if subgroup_column not in X.columns:
            raise ValueError("The selected subgroup field is not present in the dataset.")
        if int(X[subgroup_column].nunique(dropna=True)) > 20:
            raise ValueError(
                "Subgroup diagnostics are limited to fields with 20 or fewer distinct values."
            )
        subgroup_values = X[subgroup_column].copy()

    # Exclude secondary outcomes, explicit exclusions, identifiers, customer-group IDs,
    # and the user-selected subgroup field from model predictors.
    explicit_excluded = {col.strip() for col in (exclude_columns or []) if col.strip()}
    sensitive_columns = [str(column) for column in X.columns if is_sensitive_like(str(column))]
    included_sensitive_columns = (
        [
            column for column in sensitive_columns
            if allow_sensitive_features and column not in explicit_excluded
        ]
    )
    excluded_sensitive_columns = [
        column for column in sensitive_columns
        if column not in included_sensitive_columns
    ]
    if (
        included_sensitive_columns
        and len((sensitive_feature_justification or "").strip()) < 30
    ):
        raise ValueError(
            "Including sensitive features requires a documented justification "
            "of at least 30 characters."
        )
    excluded_outcome_columns = [
        str(column)
        for column in X.columns
        if str(column).strip().lower() in POTENTIAL_OUTCOME_FIELDS
        or str(column).strip() in explicit_excluded
    ]
    excluded_identifier_columns = infer_identifier_columns(X)
    excluded_group_columns = [group_column] if split_strategy == "group" and group_column else []
    excluded_subgroup_columns = [subgroup_column] if subgroup_column else []
    # Capture post-contact fields before identifier inference drops near-unique
    # numeric columns such as call duration. Report the actual exclusion reason.
    excluded_post_outcome_columns = [
        str(column)
        for column in X.columns
        if str(column).strip().lower() in POST_OUTCOME_LEAKAGE_FIELDS
        and str(column) not in excluded_outcome_columns
    ]
    columns_to_drop = list(
        dict.fromkeys(
            excluded_outcome_columns
            + excluded_identifier_columns
            + excluded_group_columns
            + excluded_subgroup_columns
            + excluded_post_outcome_columns
            + excluded_sensitive_columns
        )
    )
    if columns_to_drop:
        X = X.drop(columns=[column for column in columns_to_drop if column in X.columns])

    # Retain the warning field for older UI consumers; known post-contact fields
    # are now excluded, so the warning list should be empty for new model bundles.
    leakage_warnings = [
        str(column)
        for column in X.columns
        if str(column).strip().lower() in POST_OUTCOME_LEAKAGE_FIELDS
    ]

    if X.shape[1] == 0:
        raise ValueError(
            "No predictor columns remain after excluding outcome, identifier, group, and "
            "subgroup fields. Provide genuine customer attributes available at prediction time."
        )

    # Normalise the raw schema once; scoring applies the exact same coercion rules.
    date_columns = infer_date_columns(X)
    if split_strategy == "time" and time_column not in date_columns:
        date_columns.append(str(time_column))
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

    train_idx, validation_idx, test_idx = _split_indices(
        X,
        y,
        strategy=split_strategy,
        test_size=test_size,
        random_state=random_state,
        time_column=time_column,
        group_column=group_column,
        group_values=group_values,
    )
    X_train, X_val, X_test = X.iloc[train_idx], X.iloc[validation_idx], X.iloc[test_idx]
    y_train, y_val, y_test = y.iloc[train_idx], y.iloc[validation_idx], y.iloc[test_idx]
    feature_reference = build_feature_reference(
        X_train, numeric_columns, categorical_columns
    )
    _report(15)

    configured_fit_rows = (
        max_fit_rows
        if max_fit_rows is not None
        else int(os.environ.get("BANKPROPENSITY_MAX_FIT_ROWS", "8000"))
    )
    if configured_fit_rows < 2:
        raise ValueError("BANKPROPENSITY_MAX_FIT_ROWS must be at least 2.")
    _report(18)
    X_fit, y_fit = _stratified_training_sample(
        X_train, y_train, configured_fit_rows, random_state
    )
    sampled_training = len(X_fit) < len(X_train)
    large_dataset = len(frame) >= 10_000 or sampled_training
    effective_scratch_epochs = min(int(scratch_epochs), 200 if large_dataset else 500)
    effective_rf_estimators = min(int(rf_estimators), 25 if large_dataset else 50)

    preprocessor, numeric_columns, categorical_columns = build_preprocessor(X_fit)
    preprocessor.fit(X_fit)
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

    X_train_t = np.asarray(preprocessor.transform(X_fit), dtype=np.float64)
    X_val_t = np.asarray(preprocessor.transform(X_val), dtype=np.float64)
    X_test_t = np.asarray(preprocessor.transform(X_test), dtype=np.float64)
    feature_map = _make_feature_map(feature_names, numeric_columns, categorical_columns)
    _report(25)

    estimators: dict[str, Any] = {
        "Logistic Regression (from scratch)": LogisticRegressionScratch(
            learning_rate=float(scratch_learning_rate),
            epochs=effective_scratch_epochs,
            l2=float(scratch_l2),
            threshold=0.5,
        ),
        "Logistic Regression (reference)": LogisticRegression(
            max_iter=300,
            solver="lbfgs",
            random_state=random_state,
        ),
        "Random Forest": RandomForestClassifier(
            n_estimators=effective_rf_estimators,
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
    y_train_np = y_fit.to_numpy(dtype=int)
    y_val_np = y_val.to_numpy(dtype=int)
    y_test_np = y_test.to_numpy(dtype=int)

    step_progress = [50, 70, 90]
    _report(28)
    for idx, (name, estimator) in enumerate(estimators.items()):
        if name == "Logistic Regression (from scratch)":
            estimator.fit(
                X_train_t,
                y_train_np,
                progress_callback=lambda epoch, total: _report(
                    28 + int(17 * epoch / max(1, total))
                ),
            )
        else:
            estimator.fit(X_train_t, y_train_np)
        val_probabilities = estimator.predict_proba(X_val_t)[:, 1]
        threshold = (
            select_cost_threshold(
                y_val_np, val_probabilities,
                false_positive_cost=fp_cost,
                false_negative_cost=fn_cost,
            )
            if threshold_objective == "expected_cost"
            else select_f1_threshold(y_val_np, val_probabilities)
        )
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

    subgroup_metrics: list[dict[str, Any]] = []
    subgroup_note = None
    if subgroup_values is not None:
        champion_probabilities = estimators[champion_name].predict_proba(X_test_t)[:, 1]
        group_labels = (
            subgroup_values.iloc[test_idx].astype("string").fillna("<missing>")
        )
        subgroup_note = (
            "Descriptive test-set metrics only; not a legal fairness certification. "
            "Groups with fewer than 20 test records are suppressed."
        )
        for group_name, row_indices in group_labels.groupby(group_labels).groups.items():
            local_positions = group_labels.index.get_indexer(row_indices)
            if len(local_positions) < 20:
                continue
            local_y = y_test_np[local_positions]
            local_probabilities = champion_probabilities[local_positions]
            local_metrics = classification_metrics(
                local_y, local_probabilities, thresholds[champion_name]
            )
            matrix = local_metrics["confusion_matrix"]
            positive_total = matrix["tp"] + matrix["fn"]
            negative_total = matrix["tn"] + matrix["fp"]
            predicted_positive = int(
                np.sum(local_probabilities >= thresholds[champion_name])
            )
            subgroup_metrics.append(
                {
                    "group": str(group_name)[:80],
                    "rows": len(local_positions),
                    "positive_rate": float(np.mean(local_y)),
                    "selection_rate": float(predicted_positive / len(local_positions)),
                    "selection_rate_ci95": _wilson_interval(
                        predicted_positive, len(local_positions)
                    ),
                    "true_positive_rate": (
                        matrix["tp"] / positive_total if positive_total else None
                    ),
                    "true_positive_rate_ci95": _wilson_interval(
                        matrix["tp"], positive_total
                    ),
                    "false_positive_rate": (
                        matrix["fp"] / negative_total if negative_total else None
                    ),
                    "false_positive_rate_ci95": _wilson_interval(
                        matrix["fp"], negative_total
                    ),
                    "precision": local_metrics["precision"],
                }
            )

    fairness_summary: dict[str, Any] = {}
    if subgroup_metrics:
        selection_rates = [float(item["selection_rate"]) for item in subgroup_metrics]
        tpr_values = [
            float(item["true_positive_rate"])
            for item in subgroup_metrics
            if item["true_positive_rate"] is not None
        ]
        fpr_values = [
            float(item["false_positive_rate"])
            for item in subgroup_metrics
            if item["false_positive_rate"] is not None
        ]
        selection_min, selection_max = min(selection_rates), max(selection_rates)
        fairness_summary = {
            "group_count": len(subgroup_metrics),
            "selection_rate_gap": float(selection_max - selection_min),
            "selection_rate_ratio": (
                float(selection_min / selection_max) if selection_max > 0 else None
            ),
            "true_positive_rate_gap": (
                float(max(tpr_values) - min(tpr_values)) if len(tpr_values) >= 2 else None
            ),
            "false_positive_rate_gap": (
                float(max(fpr_values) - min(fpr_values)) if len(fpr_values) >= 2 else None
            ),
            "minimum_group_rows": min(int(item["rows"]) for item in subgroup_metrics),
            "interpretation": (
                "Descriptive screening statistics only; investigate sample sizes, uncertainty, "
                "feature proxies, calibration, and applicable law before operational use."
            ),
        }

    _report(100)
    if split_strategy == "time":
        validation_assumptions = (
            f"Chronological split by '{time_column}': earlier records are used for training, "
            "later records for validation, and the latest records for held-out testing. "
            "This reduces future-to-past leakage but does not replace ongoing drift monitoring."
        )
    elif split_strategy == "group":
        validation_assumptions = (
            f"Customer/group-disjoint split by '{group_column}'. A group is present in only "
            "one partition; both target classes are required in train, validation, and test."
        )
    else:
        validation_assumptions = (
            "Single stratified random holdout split. Repeated-customer and temporal leakage "
            "may remain unless records are independently and identically distributed."
        )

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
        "excluded_sensitive_columns": excluded_sensitive_columns,
        "included_sensitive_columns": included_sensitive_columns,
        "leakage_warning_columns": leakage_warnings,
        "numeric_columns": numeric_columns,
        "categorical_columns": categorical_columns,
        "boolean_columns": boolean_columns,
        "date_columns": date_columns,
        "target_column": target_column,
        "positive_label": str(positive_label),
        "negative_label": str(negative_label),
        "reference_values": reference_values(X_train, date_columns=date_columns),
        "feature_reference": feature_reference,
        "training_sample": {
            "sampled": sampled_training,
            "fit_rows": int(len(X_fit)),
            "available_train_rows": int(len(X_train)),
            "fit_fraction": float(len(X_fit) / max(1, len(X_train))),
            "scratch_epochs_requested": int(scratch_epochs),
            "scratch_epochs_used": int(effective_scratch_epochs),
            "rf_estimators_requested": int(rf_estimators),
            "rf_estimators_used": int(effective_rf_estimators),
        },
        "split": {
            "method": split_strategy,
            "time_column": time_column if split_strategy == "time" else None,
            "group_column": group_column if split_strategy == "group" else None,
            "train_rows": int(len(X_train)),
            "validation_rows": int(len(X_val)),
            "test_rows": int(len(X_test)),
            "train_positive_rate": float(y_train.mean()),
            "validation_positive_rate": float(y_val.mean()),
            "test_positive_rate": float(y_test.mean()),
            "random_state": int(random_state),
        },
        "validation_assumptions": validation_assumptions,
        "threshold_objective": threshold_objective,
        "false_positive_cost": fp_cost,
        "false_negative_cost": fn_cost,
        "subgroup_column": subgroup_column,
        "subgroup_metrics": subgroup_metrics,
        "fairness_summary": fairness_summary,
        "subgroup_note": subgroup_note,
        "excluded_group_columns": excluded_group_columns,
        "excluded_subgroup_columns": excluded_subgroup_columns,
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
    """Score rows using the fitted champion pipeline and return a copy with task outputs."""
    if bundle.get("task_type", "binary_classification") != "binary_classification":
        from bankpropensity.modeling.multitask import score_multitask_frame

        return score_multitask_frame(bundle, frame)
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
