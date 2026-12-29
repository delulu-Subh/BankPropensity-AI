"""Task-aware training for multiclass classification and regression.

The established binary propensity trainer remains separate so these task types
cannot accidentally inherit probability thresholds or binary-only metrics.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd
from sklearn.ensemble import (
    HistGradientBoostingClassifier,
    HistGradientBoostingRegressor,
    RandomForestClassifier,
    RandomForestRegressor,
)
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    confusion_matrix,
    f1_score,
    log_loss,
    mean_absolute_error,
    mean_squared_error,
    median_absolute_error,
    precision_recall_fscore_support,
    r2_score,
    roc_auc_score,
)
from sklearn.model_selection import GroupShuffleSplit, train_test_split

from bankpropensity.data.automl import (
    detect_target_leakage,
    is_secondary_outcome_candidate,
)
from bankpropensity.data.column_detection import (
    infer_boolean_columns,
    infer_date_columns,
    infer_identifier_columns,
    infer_numeric_columns,
    is_sensitive_column_name,
)
from bankpropensity.modeling.monitoring import build_feature_drift_reference
from bankpropensity.modeling.preprocessing import (
    align_scoring_features,
    build_preprocessor,
    normalize_input_features,
    reference_values,
    resolve_scoring_chunk_rows,
    scoring_missing_columns,
)

# Predictor exclusions use the selected target and dataset evidence.
MIN_CLASS_ROWS = 10
MIN_REGRESSION_ROWS = 30


def _target_copy_columns(frame: pd.DataFrame, target_column: str) -> list[str]:
    """Find high-confidence copied outcome fields without retaining customer values."""
    target = frame[target_column]
    minimum_pairs = max(20, int(np.ceil(len(frame) * 0.5)))
    excluded: list[str] = []
    for column in frame.columns:
        if column == target_column:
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
            mask = target_numeric.notna() & feature_numeric.notna()
            if int(mask.sum()) >= minimum_pairs:
                agreement = max(
                    agreement,
                    float(
                        np.isclose(
                            target_numeric[mask].to_numpy(dtype=float),
                            feature_numeric[mask].to_numpy(dtype=float),
                            rtol=0,
                            atol=1e-12,
                        ).mean()
                    ),
                )
        if agreement >= 0.995:
            excluded.append(str(column))
    return excluded


def _feature_map(
    feature_names: list[str], numeric: list[str], categorical: list[str]
) -> list[str]:
    mapping: list[str] = []
    for name in feature_names:
        cleaned = name.split("__", 1)[-1]
        if name.startswith("num__"):
            mapping.append(cleaned)
            continue
        candidates = [
            column for column in categorical
            if cleaned == column or cleaned.startswith(column + "_")
        ]
        mapping.append(max(candidates, key=len) if candidates else cleaned)
    return mapping


def _distribution(values: pd.Series, task_type: str) -> dict[str, Any]:
    if task_type == "regression":
        numeric = pd.to_numeric(values, errors="coerce").astype(float)
        return {
            "count": int(numeric.notna().sum()),
            "mean": float(numeric.mean()),
            "std": float(numeric.std(ddof=0)),
            "min": float(numeric.min()),
            "p25": float(numeric.quantile(0.25)),
            "median": float(numeric.median()),
            "p75": float(numeric.quantile(0.75)),
            "max": float(numeric.max()),
        }
    counts = values.astype(str).value_counts().sort_index()
    total = max(1, int(counts.sum()))
    return {
        "counts": {str(label): int(count) for label, count in counts.items()},
        "proportions": {
            str(label): float(count / total) for label, count in counts.items()
        },
    }


def _has_class_support(y: pd.Series, indices: np.ndarray, *, minimum: int = 2) -> bool:
    counts = y.iloc[indices].value_counts(dropna=False)
    return len(counts) == int(y.nunique()) and int(counts.min()) >= minimum


def _split_indices(
    X: pd.DataFrame,
    y: pd.Series,
    *,
    task_type: str,
    strategy: str,
    test_size: float,
    random_state: int,
    time_column: str | None,
    group_column: str | None,
    group_values: pd.Series | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    indices = np.arange(len(X), dtype=int)
    validation_fraction = test_size / (1.0 - test_size)
    stratify_all = y if task_type == "multiclass_classification" else None

    if strategy == "random":
        train_val, test = train_test_split(
            indices,
            test_size=test_size,
            random_state=random_state,
            stratify=stratify_all,
        )
        stratify_train_val = (
            y.iloc[train_val] if task_type == "multiclass_classification" else None
        )
        train, validation = train_test_split(
            train_val,
            test_size=validation_fraction,
            random_state=random_state,
            stratify=stratify_train_val,
        )
    elif strategy == "time":
        if not time_column or time_column not in X.columns:
            raise ValueError("Choose a valid date column for chronological validation.")
        times = pd.to_numeric(X[time_column], errors="coerce")
        if times.isna().any():
            raise ValueError(
                f"The selected time column '{time_column}' contains values "
                "that cannot be parsed consistently."
            )
        unique_times = np.sort(np.unique(times.to_numpy(dtype=float)))
        if len(unique_times) < 10:
            raise ValueError("Chronological validation requires at least 10 distinct time values.")
        train_boundary = max(
            1, int(np.floor(len(unique_times) * (1.0 - 2.0 * test_size)))
        )
        validation_boundary = max(
            train_boundary + 1,
            int(np.floor(len(unique_times) * (1.0 - test_size))),
        )
        if validation_boundary >= len(unique_times):
            raise ValueError("Not enough distinct time values for the requested split.")
        first_cut = unique_times[train_boundary]
        second_cut = unique_times[validation_boundary]
        time_values = times.to_numpy(dtype=float)
        train = np.flatnonzero(time_values < first_cut)
        validation = np.flatnonzero(
            (time_values >= first_cut) & (time_values < second_cut)
        )
        test = np.flatnonzero(time_values >= second_cut)
    elif strategy == "group":
        if not group_column or group_values is None or len(group_values) != len(X):
            raise ValueError("Choose a valid customer/group column for grouped validation.")
        if group_values.isna().any():
            raise ValueError(f"The selected group column '{group_column}' contains missing values.")
        groups = group_values.astype(str).to_numpy()
        if pd.Series(groups).nunique() < 6:
            raise ValueError("Grouped validation requires at least six distinct groups.")
        train = validation = test = None
        outer = GroupShuffleSplit(
            n_splits=100, test_size=test_size, random_state=random_state
        )
        for train_val_candidate, test_candidate in outer.split(X, y, groups):
            if task_type == "multiclass_classification" and not _has_class_support(
                y, train_val_candidate
            ):
                continue
            if task_type == "multiclass_classification" and not _has_class_support(
                y, test_candidate
            ):
                continue
            inner = GroupShuffleSplit(
                n_splits=100,
                test_size=validation_fraction,
                random_state=random_state + 1,
            )
            for train_candidate, validation_candidate in inner.split(
                X.iloc[train_val_candidate],
                y.iloc[train_val_candidate],
                groups[train_val_candidate],
            ):
                train_candidate = train_val_candidate[train_candidate]
                validation_candidate = train_val_candidate[validation_candidate]
                if task_type == "multiclass_classification" and (
                    not _has_class_support(y, train_candidate)
                    or not _has_class_support(y, validation_candidate)
                ):
                    continue
                train = train_candidate
                validation = validation_candidate
                test = test_candidate
                break
            if train is not None:
                break
        if train is None:
            raise ValueError(
                "Could not create group-disjoint train, validation, and test partitions "
                "with sufficient support for every target class. Add more groups or use "
                "a different validation strategy."
            )
    else:
        raise ValueError("Validation strategy must be random, time, or group.")

    train = np.asarray(train, dtype=int)
    validation = np.asarray(validation, dtype=int)
    test = np.asarray(test, dtype=int)
    if min(len(train), len(validation), len(test)) < 2:
        raise ValueError(
            "Each train, validation, and test partition must contain at least two rows."
        )
    if task_type == "multiclass_classification":
        expected_classes = int(y.nunique())
        for name, part in (("training", train), ("validation", validation), ("test", test)):
            counts = y.iloc[part].value_counts()
            if len(counts) != expected_classes or int(counts.min()) < 2:
                raise ValueError(
                    f"The {name} partition needs at least two records from every target class. "
                    "Add representative rows or use a different validation strategy."
                )

    if strategy == "group" and group_values is not None:
        groups = group_values.astype(str).to_numpy()
        partitions = [set(groups[part]) for part in (train, validation, test)]
        if (
            partitions[0] & partitions[1]
            or partitions[0] & partitions[2]
            or partitions[1] & partitions[2]
        ):
            raise RuntimeError("Grouped validation produced overlap between partitions.")
    if strategy == "time":
        values = pd.to_numeric(X[time_column], errors="coerce").to_numpy(dtype=float)
        if not (
            values[train].max() < values[validation].min()
            and values[validation].max() < values[test].min()
        ):
            raise RuntimeError("Chronological validation produced overlapping windows.")
    return train, validation, test


def _sample_fit_rows(
    X: pd.DataFrame,
    y: pd.Series,
    task_type: str,
    maximum: int,
    random_state: int,
) -> tuple[pd.DataFrame, pd.Series]:
    limit = int(maximum)
    if limit < 2:
        raise ValueError("The maximum training sample must contain at least two rows.")
    if len(X) <= limit:
        return X, y
    rng = np.random.default_rng(random_state)
    selected: list[int] = []
    remaining: list[int] = []
    if task_type == "multiclass_classification":
        labels, counts = np.unique(y.to_numpy(), return_counts=True)
        if len(labels) < 3:
            raise ValueError("Multiclass training requires at least three target classes.")
        ideal = counts.astype(float) * (limit / len(y))
        quotas = np.maximum(1, np.floor(ideal).astype(int))
        while int(quotas.sum()) > limit:
            eligible = np.flatnonzero(quotas > 1)
            if eligible.size == 0:
                raise ValueError("The fit sample is too small to represent every target class.")
            reduce_at = eligible[int(np.argmax(quotas[eligible] - ideal[eligible]))]
            quotas[reduce_at] -= 1
        for label, quota in zip(labels, quotas, strict=True):
            positions = np.flatnonzero(y.to_numpy() == label)
            rng.shuffle(positions)
            selected.extend(positions[: int(quota)].tolist())
            remaining.extend(positions[int(quota):].tolist())
        if len(selected) < limit:
            rng.shuffle(remaining)
            selected.extend(remaining[: limit - len(selected)])
    else:
        selected = rng.choice(len(X), size=limit, replace=False).tolist()
    rng.shuffle(selected)
    positions = np.asarray(selected, dtype=int)
    return X.iloc[positions], y.iloc[positions]


def _multiclass_metrics(
    y_true: pd.Series,
    estimator: Any,
    X: np.ndarray,
) -> dict[str, Any]:
    labels = [str(item) for item in estimator.classes_]
    probabilities = np.asarray(estimator.predict_proba(X), dtype=float)
    predictions = estimator.predict(X).astype(str)
    truth = y_true.astype(str).to_numpy()
    precision, recall, f1, support = precision_recall_fscore_support(
        truth, predictions, labels=labels, zero_division=0
    )
    try:
        encoded_truth = np.asarray([labels.index(item) for item in truth], dtype=int)
        roc_auc = float(
            roc_auc_score(
                encoded_truth,
                probabilities,
                labels=np.arange(len(labels)),
                multi_class="ovr",
                average="macro",
            )
        )
    except (ValueError, IndexError):
        roc_auc = None
    try:
        loss = float(log_loss(truth, probabilities, labels=labels))
    except ValueError:
        loss = None
    matrix = confusion_matrix(truth, predictions, labels=labels)
    return {
        "accuracy": float(accuracy_score(truth, predictions)),
        "balanced_accuracy": float(balanced_accuracy_score(truth, predictions)),
        "macro_precision": float(np.mean(precision)),
        "macro_recall": float(np.mean(recall)),
        "macro_f1": float(np.mean(f1)),
        "weighted_f1": float(
            f1_score(truth, predictions, labels=labels, average="weighted", zero_division=0)
        ),
        "macro_roc_auc_ovr": roc_auc,
        "log_loss": loss,
        "class_labels": labels,
        "confusion_matrix": matrix.astype(int).tolist(),
        "per_class": [
            {
                "class": labels[index],
                "precision": float(precision[index]),
                "recall": float(recall[index]),
                "f1": float(f1[index]),
                "support": int(support[index]),
            }
            for index in range(len(labels))
        ],
    }


def _regression_metrics(y_true: pd.Series, predictions: np.ndarray) -> dict[str, Any]:
    truth = np.asarray(y_true, dtype=float)
    predicted = np.asarray(predictions, dtype=float)
    residuals = truth - predicted
    nonzero = np.abs(truth) > 1e-12
    mape = (
        float(np.mean(np.abs(residuals[nonzero] / truth[nonzero])) * 100.0)
        if bool(nonzero.any())
        else None
    )
    return {
        "mae": float(mean_absolute_error(truth, predicted)),
        "rmse": float(np.sqrt(mean_squared_error(truth, predicted))),
        "median_absolute_error": float(median_absolute_error(truth, predicted)),
        "r2": float(r2_score(truth, predicted)) if len(truth) >= 2 else None,
        "mape_pct": mape,
        "target_mean": float(np.mean(truth)),
        "target_std": float(np.std(truth)),
    }


def _validation_rank(task_type: str, metrics: dict[str, Any]) -> tuple[float, ...]:
    if task_type == "multiclass_classification":
        return (
            float(metrics.get("macro_f1", -1.0)),
            float(metrics.get("balanced_accuracy", -1.0)),
            float(metrics.get("macro_roc_auc_ovr") or -1.0),
        )
    return (
        -float(metrics.get("rmse", float("inf"))),
        -float(metrics.get("mae", float("inf"))),
        float(metrics.get("r2") if metrics.get("r2") is not None else -1.0),
    )


def _importance(
    estimators: dict[str, Any],
    feature_map: list[str],
    numeric_columns: list[str],
    categorical_columns: list[str],
) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    numeric = set(numeric_columns)
    categorical = set(categorical_columns)
    for name, estimator in estimators.items():
        if hasattr(estimator, "feature_importances_"):
            raw = np.asarray(estimator.feature_importances_, dtype=float).reshape(-1)
        elif hasattr(estimator, "coef_"):
            coefficients = np.asarray(estimator.coef_, dtype=float)
            raw = (
                np.mean(np.abs(coefficients), axis=0)
                if coefficients.ndim > 1
                else np.abs(coefficients)
            )
        else:
            continue
        grouped: dict[str, float] = {}
        for field, value in zip(feature_map, raw, strict=True):
            grouped[field] = grouped.get(field, 0.0) + float(value)
        total = float(sum(grouped.values())) or 1.0
        result[name] = []
        for feature, value in sorted(grouped.items(), key=lambda item: item[1], reverse=True):
            kind = (
                "numeric"
                if feature in numeric
                else "categorical" if feature in categorical else "unknown"
            )
            result[name].append(
                {
                    "feature": feature,
                    "feature_kind": kind,
                    "importance": float(value),
                    "relative_pct": float(100.0 * value / total),
                    "signed_weight": None,
                    "direction": "unsigned",
                }
            )
    return result


def train_multitask_models(
    frame: pd.DataFrame,
    target_column: str,
    *,
    task_type: str,
    test_size: float = 0.2,
    random_state: int = 42,
    rf_estimators: int = 25,
    max_fit_rows: int | None = None,
    exclude_columns: list[str] | None = None,
    include_columns: list[str] | None = None,
    progress_callback: Any = None,
    split_strategy: str = "random",
    time_column: str | None = None,
    group_column: str | None = None,
) -> dict[str, Any]:
    """Train and compare supported multiclass or regression model families.

    Preprocessing is fitted on the fit sample only. Model selection uses validation
    metrics and never the held-out test set.
    """
    if task_type not in {"multiclass_classification", "regression"}:
        raise ValueError("Task type must be multiclass_classification or regression.")
    if not 0.15 <= float(test_size) <= 0.35:
        raise ValueError("Test-set fraction must be between 0.15 and 0.35.")
    if not 25 <= int(rf_estimators) <= 500:
        raise ValueError("Random-forest tree count must be between 25 and 500.")
    if target_column not in frame.columns:
        raise ValueError("Select a target column that exists in the dataset.")
    if frame.columns.duplicated().any():
        raise ValueError("Dataset column names must be unique.")
    input_row_count = int(len(frame))
    target = frame[target_column]

    if task_type == "multiclass_classification":
        labels = target.astype("string").str.strip()
        valid_target = target.notna() & labels.notna() & labels.ne("")
        target_rows_dropped = int((~valid_target).sum())
        labelled_frame = frame.loc[valid_target].copy()
        y = labels.loc[valid_target].astype(str)
        if len(y) < MIN_REGRESSION_ROWS:
            raise ValueError(
                f"Multiclass training requires at least {MIN_REGRESSION_ROWS} non-empty "
                "labelled rows after missing/blank outcomes are removed."
            )
        counts = y.value_counts()
        if not 3 <= len(counts) <= 12:
            raise ValueError("Multiclass training supports 3–12 target classes.")
        if int(counts.min()) < MIN_CLASS_ROWS:
            raise ValueError(
                f"Each target class must contain at least {MIN_CLASS_ROWS} labelled rows "
                "for train/validation/test evaluation."
            )
    else:
        numeric_source = (
            target.astype("string")
            .str.strip()
            .str.replace(r"^[£$€₹]\s*", "", regex=True)
            .str.replace(",", "", regex=False)
            .str.replace("%", "", regex=False)
        )
        numeric_target = pd.to_numeric(numeric_source, errors="coerce").astype(float)
        valid_target = pd.Series(
            np.isfinite(numeric_target.to_numpy(dtype=float)),
            index=numeric_target.index,
        )
        target_rows_dropped = int((~valid_target).sum())
        labelled_frame = frame.loc[valid_target].copy()
        y = numeric_target.loc[valid_target].astype(float)
        if len(y) < MIN_REGRESSION_ROWS or int(y.nunique()) < 10:
            raise ValueError(
                f"Regression requires at least {MIN_REGRESSION_ROWS} finite numeric target "
                "rows and 10 distinct values after missing or invalid targets are removed."
            )

    frame = labelled_frame
    if frame.empty:
        raise ValueError("No labelled rows remain after removing missing or invalid targets.")
    X = frame.drop(columns=[target_column]).copy()
    if X.shape[1] == 0:
        raise ValueError(
            "At least one predictor column is required in addition to the target."
        )
    if split_strategy not in {"random", "time", "group"}:
        raise ValueError("Choose random, chronological, or customer-group validation.")
    if split_strategy == "time" and (not time_column or time_column not in X.columns):
        raise ValueError("Select a valid date column for chronological validation.")
    if split_strategy == "group" and (not group_column or group_column not in X.columns):
        raise ValueError("Select a valid customer/group column for grouped validation.")

    group_values = X[group_column].copy() if split_strategy == "group" else None
    explicit_included = (
        {
            str(column).strip()
            for column in include_columns
            if str(column).strip() and str(column).strip() != target_column
        }
        if include_columns is not None
        else None
    )
    original_predictors = X.columns.astype(str).tolist()
    if explicit_included is not None:
        unknown = explicit_included - set(original_predictors)
        if unknown:
            raise ValueError(
                "Selected predictor fields are not present in this dataset: "
                + ", ".join(sorted(unknown))
            )
        if not explicit_included:
            raise ValueError("Select at least one predictor feature for training.")
        excluded_user_columns = [
            column for column in original_predictors if column not in explicit_included
        ]
        excluded_time_columns = (
            [str(time_column)]
            if split_strategy == "time"
            and time_column
            and time_column not in explicit_included
            else []
        )
        selected_for_pipeline = explicit_included | set(excluded_time_columns)
        X = X[
            [column for column in original_predictors if column in selected_for_pipeline]
        ].copy()
    else:
        excluded_user_columns = []
        excluded_time_columns = []

    explicit_excluded = {
        str(column).strip()
        for column in (exclude_columns or [])
        if str(column).strip()
    }
    leakage_assessment = detect_target_leakage(frame, target_column)
    excluded_target_proxy_columns = [
        str(item["column"])
        for item in leakage_assessment
        if item.get("severity") == "critical" and item.get("auto_exclude")
    ]
    excluded_post_outcome_columns = [
        str(item["column"])
        for item in leakage_assessment
        if item.get("severity") == "warning"
        and item.get("category") != "secondary_outcome"
        and item.get("auto_exclude")
    ]
    secondary_outcome_columns = [
        str(column)
        for column in frame.columns
        if is_secondary_outcome_candidate(frame, str(column), target_column)
    ]
    excluded_secondary_outcome_columns = [
        column
        for column in secondary_outcome_columns
        if explicit_included is None or column not in explicit_included
    ]
    explicitly_included_secondary_outcome_columns = [
        column
        for column in secondary_outcome_columns
        if explicit_included is not None and column in explicit_included
    ]
    excluded_outcome_columns = [
        str(column) for column in X.columns if str(column).strip() in explicit_excluded
    ]
    detected_identifier_columns = infer_identifier_columns(
        frame.drop(columns=[target_column])
    )
    included_identifier_columns = [
        column for column in detected_identifier_columns
        if explicit_included is not None and column in explicit_included
    ]
    excluded_identifier_columns = [
        column for column in detected_identifier_columns
        if column not in included_identifier_columns
    ]
    excluded_constant_columns = [
        str(column) for column in X.columns if int(X[column].nunique(dropna=True)) <= 1
    ]
    excluded_group_columns = (
        [str(group_column)]
        if split_strategy == "group" and group_column
        else []
    )
    columns_to_drop = list(
        dict.fromkeys(
            excluded_outcome_columns
            + excluded_target_proxy_columns
            + excluded_identifier_columns
            + excluded_constant_columns
            + excluded_secondary_outcome_columns
            + excluded_group_columns
            + excluded_post_outcome_columns
        )
    )
    X = X.drop(columns=[column for column in columns_to_drop if column in X.columns])
    detected_sensitive_columns = [
        str(column)
        for column in frame.columns
        if str(column) != target_column and is_sensitive_column_name(str(column))
    ]
    included_sensitive_columns = [
        column for column in detected_sensitive_columns if column in X.columns
    ]
    excluded_sensitive_columns = [
        column for column in detected_sensitive_columns if column not in included_sensitive_columns
    ]

    if X.shape[1] == 0:
        raise ValueError("No predictor columns remain after leakage and identifier exclusions.")

    date_columns = infer_date_columns(X)
    if split_strategy == "time" and time_column not in date_columns:
        date_columns.append(str(time_column))
    boolean_columns = infer_boolean_columns(X)
    raw_numeric = infer_numeric_columns(X)
    numeric_columns = list(dict.fromkeys(raw_numeric + boolean_columns + date_columns))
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
    date_parse_diagnostics = X.attrs.get("date_parse_diagnostics", [])

    train_idx, validation_idx, test_idx = _split_indices(
        X,
        y,
        task_type=task_type,
        strategy=split_strategy,
        test_size=float(test_size),
        random_state=int(random_state),
        time_column=time_column,
        group_column=group_column,
        group_values=group_values,
    )
    if excluded_time_columns:
        X = X.drop(columns=excluded_time_columns, errors="ignore")
        numeric_columns = [
            column for column in numeric_columns if column not in excluded_time_columns
        ]
        categorical_columns = [
            column for column in categorical_columns if column not in excluded_time_columns
        ]
        boolean_columns = [
            column for column in boolean_columns if column not in excluded_time_columns
        ]
        date_columns = [
            column for column in date_columns if column not in excluded_time_columns
        ]
    X_train = X.iloc[train_idx]
    X_val = X.iloc[validation_idx]
    X_test = X.iloc[test_idx]
    y_train = y.iloc[train_idx]
    y_val = y.iloc[validation_idx]
    y_test = y.iloc[test_idx]
    report = progress_callback or (lambda _value: None)
    report(15)

    configured_fit_rows = (
        int(max_fit_rows)
        if max_fit_rows is not None
        else int(os.environ.get("BANKPROPENSITY_MAX_FIT_ROWS", "8000"))
    )
    if configured_fit_rows < 2:
        raise ValueError("BANKPROPENSITY_MAX_FIT_ROWS must be at least 2.")
    X_fit, y_fit = _sample_fit_rows(
        X_train, y_train, task_type, configured_fit_rows, int(random_state)
    )
    sampled = len(X_fit) < len(X_train)
    large_dataset = len(frame) >= 10_000 or sampled
    effective_trees = min(int(rf_estimators), 25 if large_dataset else 50)
    effective_boosting_rounds = 80 if large_dataset else 140

    preprocessor, fitted_numeric, fitted_categorical = build_preprocessor(X_fit)
    preprocessor.fit(X_fit)
    feature_names = [str(name) for name in preprocessor.get_feature_names_out()]
    if len(feature_names) > 600:
        raise ValueError(
            f"Preprocessing produced {len(feature_names):,} encoded features; "
            "this application caps task-aware models at 600 encoded features."
        )
    memory_limit = int(
        os.environ.get("BANKPROPENSITY_MAX_DENSE_BYTES", str(256 * 1024 * 1024))
    )
    if memory_limit <= 0:
        raise RuntimeError("BANKPROPENSITY_MAX_DENSE_BYTES must be a positive integer.")
    estimated_peak = int(len(X) * len(feature_names) * 8 * 4)
    if estimated_peak > memory_limit:
        raise ValueError(
            f"This task is estimated to require {estimated_peak / (1024**2):.1f} MiB "
            f"of dense memory; the per-job limit is {memory_limit / (1024**2):.1f} MiB. "
            "Reduce the dataset or remove high-cardinality columns."
        )

    X_fit_t = np.asarray(preprocessor.transform(X_fit), dtype=np.float64)
    X_val_t = np.asarray(preprocessor.transform(X_val), dtype=np.float64)
    X_test_t = np.asarray(preprocessor.transform(X_test), dtype=np.float64)
    feature_map = _feature_map(feature_names, fitted_numeric, fitted_categorical)
    report(28)

    if task_type == "multiclass_classification":
        estimators: dict[str, Any] = {
            "Multinomial Logistic Regression": LogisticRegression(
                max_iter=500,
                solver="lbfgs",
                class_weight="balanced",
                random_state=random_state,
            ),
            "Random Forest Classifier": RandomForestClassifier(
                n_estimators=effective_trees,
                max_depth=14,
                min_samples_leaf=2,
                class_weight="balanced_subsample",
                random_state=random_state,
                n_jobs=1,
            ),
            "Histogram Gradient Boosting Classifier": HistGradientBoostingClassifier(
                max_iter=effective_boosting_rounds,
                max_leaf_nodes=31,
                l2_regularization=0.1,
                random_state=random_state,
            ),
        }
    else:
        estimators = {
            "Ridge Regression": Ridge(alpha=1.0),
            "Random Forest Regressor": RandomForestRegressor(
                n_estimators=effective_trees,
                max_depth=14,
                min_samples_leaf=2,
                random_state=random_state,
                n_jobs=1,
            ),
            "Histogram Gradient Boosting Regressor": HistGradientBoostingRegressor(
                max_iter=effective_boosting_rounds,
                max_leaf_nodes=31,
                l2_regularization=0.1,
                random_state=random_state,
            ),
        }

    validation_results: dict[str, dict[str, Any]] = {}
    test_results: dict[str, dict[str, Any]] = {}
    total_models = len(estimators)
    for index, (name, estimator) in enumerate(estimators.items()):
        estimator.fit(X_fit_t, y_fit.to_numpy())
        if task_type == "multiclass_classification":
            validation_results[name] = _multiclass_metrics(y_val, estimator, X_val_t)
            test_results[name] = _multiclass_metrics(y_test, estimator, X_test_t)
        else:
            validation_results[name] = _regression_metrics(
                y_val, estimator.predict(X_val_t)
            )
            test_results[name] = _regression_metrics(
                y_test, estimator.predict(X_test_t)
            )
        report(28 + int(62 * (index + 1) / total_models))

    champion_name = max(
        estimators,
        key=lambda name: _validation_rank(task_type, validation_results[name]),
    )
    importance = _importance(
        estimators, feature_map, fitted_numeric, fitted_categorical
    )

    feature_schema: list[dict[str, Any]] = []
    for column in X.columns:
        name = str(column)
        if name in date_columns:
            feature_schema.append({"name": name, "kind": "date"})
        elif name in boolean_columns:
            feature_schema.append(
                {"name": name, "kind": "boolean", "options": ["false", "true"]}
            )
        elif name in fitted_numeric:
            feature_schema.append({"name": name, "kind": "numeric"})
        else:
            options = sorted(X_train[name].dropna().astype(str).unique().tolist())
            feature_schema.append(
                {
                    "name": name,
                    "kind": "categorical",
                    "options": options if len(options) <= 25 else [],
                }
            )
    distributions = {
        name: _distribution(values, task_type)
        for name, values in (
            ("train", y_train),
            ("validation", y_val),
            ("test", y_test),
        )
    }
    if task_type == "multiclass_classification":
        target_counts = {
            str(label): int(count)
            for label, count in y.value_counts().sort_index().items()
        }
        class_labels = [str(label) for label in sorted(y.unique().tolist())]
    else:
        target_counts = {
            "count": int(y.count()),
            "mean": float(y.mean()),
            "std": float(y.std(ddof=0)),
            "min": float(y.min()),
            "median": float(y.median()),
            "max": float(y.max()),
        }
        class_labels = []

    if split_strategy == "time":
        assumptions = (
            f"Chronological split by '{time_column}': older rows train, middle rows validate, "
            "latest rows test. This reduces future-to-past leakage but does not "
            "replace drift monitoring."
        )
    elif split_strategy == "group":
        assumptions = (
            f"Customer/group-disjoint split by '{group_column}'. A group appears in only one "
            "partition; every multiclass partition is required to contain all target classes."
        )
    else:
        assumptions = (
            "Single random holdout split. Stratification is used for multiclass classification. "
            "Temporal or repeated-customer leakage may remain unless records are independent."
        )

    report(100)
    split = {
        "method": split_strategy,
        "time_column": time_column if split_strategy == "time" else None,
        "group_column": group_column if split_strategy == "group" else None,
        "train_rows": int(len(train_idx)),
        "validation_rows": int(len(validation_idx)),
        "test_rows": int(len(test_idx)),
        "random_state": int(random_state),
        "train_target_distribution": distributions["train"],
        "validation_target_distribution": distributions["validation"],
        "test_target_distribution": distributions["test"],
    }
    return {
        "task_type": task_type,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "preprocessor": preprocessor,
        "estimators": estimators,
        "champion_name": champion_name,
        "thresholds": {},
        "validation_metrics": validation_results,
        "test_metrics": test_results,
        "champion_validation_metrics": validation_results[champion_name],
        "champion_test_metrics": test_results[champion_name],
        "feature_names": feature_names,
        "feature_map": feature_map,
        "feature_schema": feature_schema,
        "input_columns": [str(column) for column in X.columns],
        "excluded_outcome_columns": excluded_outcome_columns,
        "excluded_user_columns": excluded_user_columns,
        "excluded_time_columns": excluded_time_columns,
        "included_identifier_columns": included_identifier_columns,
        "excluded_constant_columns": excluded_constant_columns,
        "excluded_target_proxy_columns": excluded_target_proxy_columns,
        "excluded_secondary_outcome_columns": excluded_secondary_outcome_columns,
        "explicitly_included_secondary_outcome_columns": (
            explicitly_included_secondary_outcome_columns
        ),
        "excluded_identifier_columns": excluded_identifier_columns,
        "included_sensitive_columns": included_sensitive_columns,
        "excluded_sensitive_columns": excluded_sensitive_columns,
        "excluded_post_outcome_columns": excluded_post_outcome_columns,
        "leakage_warning_columns": [
            str(item["column"])
            for item in leakage_assessment
            if not item.get("auto_exclude")
        ],
        "numeric_columns": fitted_numeric,
        "categorical_columns": fitted_categorical,
        "boolean_columns": boolean_columns,
        "date_columns": date_columns,
        "date_parse_diagnostics": date_parse_diagnostics,
        "target_column": target_column,
        "target_rows_used": int(len(y)),
        "target_rows_dropped": target_rows_dropped,
        "positive_label": None,
        "negative_label": None,
        "target_classes": class_labels,
        "target_counts": target_counts,
        "reference_values": reference_values(X_train, date_columns=date_columns),
        "drift_reference": build_feature_drift_reference(X_train),
        "training_sample": {
            "sampled": sampled,
            "fit_rows": int(len(X_fit)),
            "available_train_rows": int(len(X_train)),
            "fit_fraction": float(len(X_fit) / max(1, len(X_train))),
            "rf_estimators_requested": int(rf_estimators),
            "rf_estimators_used": int(effective_trees),
            "boosting_rounds_used": int(effective_boosting_rounds),
        },
        "split": split,
        "validation_assumptions": assumptions,
        "subgroup_column": None,
        "subgroup_metrics": [],
        "subgroup_note": None,
        "excluded_group_columns": excluded_group_columns,
        "excluded_subgroup_columns": [],
        "row_count": input_row_count,
        "importance_by_model": importance,
    }


def score_multitask_frame(
    bundle: dict[str, Any],
    frame: pd.DataFrame,
    *,
    chunk_rows: int | None = None,
    progress_callback: Any = None,
) -> pd.DataFrame:
    """Score multiclass/regression rows in bounded chunks."""
    input_columns = list(bundle["input_columns"])
    missing = scoring_missing_columns(frame, input_columns)
    size = resolve_scoring_chunk_rows(chunk_rows)
    estimator = bundle["estimators"][bundle["champion_name"]]
    output = frame.copy()
    for column in missing:
        output[column] = np.nan
    output["model_used"] = bundle["champion_name"]

    if bundle["task_type"] == "multiclass_classification":
        class_count = len(estimator.classes_)
        probabilities = np.empty((len(frame), class_count), dtype=float)
        predictions = np.empty(len(frame), dtype=object)
        for start in range(0, len(frame), size):
            end = min(len(frame), start + size)
            raw_features, _ = align_scoring_features(frame.iloc[start:end], input_columns)
            features = normalize_input_features(
                raw_features,
                bundle["numeric_columns"],
                bundle["categorical_columns"],
                bundle.get("boolean_columns"),
                bundle.get("date_columns"),
            )
            transformed = np.asarray(bundle["preprocessor"].transform(features), dtype=float)
            probabilities[start:end] = np.asarray(estimator.predict_proba(transformed), dtype=float)
            predictions[start:end] = estimator.predict(transformed).astype(str)
            if progress_callback is not None:
                progress_callback(int(100 * end / len(frame)))
        output["predicted_class"] = predictions
        output["prediction_confidence"] = probabilities.max(axis=1)
        output["prediction_confidence_pct"] = np.round(
            probabilities.max(axis=1) * 100.0, 2
        )
        for index, label in enumerate(estimator.classes_):
            safe_label = str(label).replace("\\", "_").replace("/", "_")[:80]
            output[f"class_probability__{safe_label}"] = probabilities[:, index]
    else:
        predictions = np.empty(len(frame), dtype=float)
        for start in range(0, len(frame), size):
            end = min(len(frame), start + size)
            raw_features, _ = align_scoring_features(frame.iloc[start:end], input_columns)
            features = normalize_input_features(
                raw_features,
                bundle["numeric_columns"],
                bundle["categorical_columns"],
                bundle.get("boolean_columns"),
                bundle.get("date_columns"),
            )
            transformed = np.asarray(bundle["preprocessor"].transform(features), dtype=float)
            predictions[start:end] = np.asarray(estimator.predict(transformed), dtype=float)
            if progress_callback is not None:
                progress_callback(int(100 * end / len(frame)))
        output["predicted_value"] = predictions
        output["prediction"] = predictions
    output.attrs["missing_input_columns"] = missing
    return output
