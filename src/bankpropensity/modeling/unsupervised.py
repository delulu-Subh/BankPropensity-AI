"""Target-free customer segmentation and anomaly detection."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from io import BytesIO
from math import ceil, isfinite
from typing import Any

import numpy as np
import pandas as pd
from openpyxl import Workbook
from scipy import sparse
from sklearn.cluster import MiniBatchKMeans
from sklearn.covariance import EllipticEnvelope
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import IsolationForest
from sklearn.impute import SimpleImputer
from sklearn.metrics import adjusted_rand_score, silhouette_score
from sklearn.neighbors import LocalOutlierFactor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from bankpropensity.data.automl import (
    is_explicit_target_field_name,
    is_post_call_duration,
    is_secondary_outcome_candidate,
)
from bankpropensity.data.column_detection import (
    infer_boolean_columns,
    infer_date_columns,
    infer_identifier_columns,
    infer_numeric_columns,
)
from bankpropensity.data.dates import date_value_to_epoch_days
from bankpropensity.data.profiling import POST_OUTCOME_TERMS, profile_dataset
from bankpropensity.modeling.preprocessing import normalize_input_features

MIN_CLUSTER_ROWS = 10
MIN_ANOMALY_ROWS = 20
MAX_AUTO_CLUSTER_SAMPLE = 4_000
MAX_SILHOUETTE_SAMPLE = 1_200
MAX_ANOMALY_COMPARISON_SAMPLE = 2_000
MAX_CATEGORICAL_VALUES = 20
RANDOM_STATE = 42

_OUTCOME_FIELD_NAMES = {
    "attrition",
    "attrited",
    "campaign_outcome",
    "churn",
    "churn_flag",
    "churn_status",
    "churned",
    "converted",
    "conversion",
    "deposit",
    "label",
    "outcome",
    "response",
    "response_status",
    "subscribed",
    "subscription_status",
    "target",
    "y",
}


def _notify(callback: Callable[[int], None] | None, value: int) -> None:
    if callback is not None:
        callback(max(0, min(100, int(value))))


def _feature_schema(
    frame: pd.DataFrame,
    dataset_profile: dict[str, Any] | None,
) -> tuple[list[str], list[str], list[str], list[str], dict[str, str]]:
    """Select useful features while excluding protected, key, outcome and constant fields."""
    profile = dataset_profile or profile_dataset(frame)
    column_profiles = {
        str(item.get("name")): item
        for item in (profile.get("columns") or [])
        if isinstance(item, dict)
    }
    automl = profile.get("automl") or {}
    recommended_target = automl.get("recommended_target")
    target_names = (
        {str(recommended_target)}
        if recommended_target and automl.get("problem_type") != "undetermined"
        else set()
    )
    date_names = set(profile.get("date_columns") or infer_date_columns(frame))
    identifier_names = set(profile.get("identifier_columns") or infer_identifier_columns(frame))
    detected_numeric = set(infer_numeric_columns(frame))
    detected_boolean = set(infer_boolean_columns(frame))

    selected: list[str] = []
    excluded: dict[str, str] = {}
    for column in frame.columns:
        name = str(column)
        series = frame[column]
        column_profile = column_profiles.get(name, {})
        lowered = name.strip().lower()

        if bool(column_profile.get("sensitive")):
            excluded[name] = "sensitive or protected attribute; manual review required"
            continue
        if name in identifier_names or bool(column_profile.get("identifier_like")):
            excluded[name] = "identifier-like field"
            continue
        if name in target_names:
            excluded[name] = "selected target for the supported supervised task"
            continue
        recommended_target_name = (
            str(recommended_target) if recommended_target else None
        )
        if column_profile.get("feature_role") == "outcome_candidate" or (
            is_secondary_outcome_candidate(frame, name, recommended_target_name)
        ):
            excluded[name] = (
                "possible outcome/label field; excluded from target-free feature analysis"
            )
            continue
        if is_explicit_target_field_name(name):
            excluded[name] = "explicit outcome/target label, not a descriptive feature"
            continue
        if any(term in lowered for term in POST_OUTCOME_TERMS) or is_post_call_duration(
            frame, name
        ):
            excluded[name] = "post-outcome or campaign-interaction field"
            continue
        if int(series.nunique(dropna=True)) <= 1:
            excluded[name] = "constant or entirely missing"
            continue

        if name in date_names:
            parsed = series.dropna().map(
                lambda value: np.isfinite(date_value_to_epoch_days(value))
            )
            if not bool(parsed.any()):
                excluded[name] = "no interpretable date values"
                continue
        elif name in detected_numeric or pd.api.types.is_numeric_dtype(series.dtype):
            numeric_source = (
                series.astype("string")
                .str.strip()
                .str.replace(r"^[£$€₹]\s*", "", regex=True)
                .str.replace(",", "", regex=False)
                .str.replace("%", "", regex=False)
            )
            numeric = pd.to_numeric(numeric_source, errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            )
            if numeric.notna().sum() == 0:
                excluded[name] = "no finite numeric values"
                continue
        elif (
            pd.api.types.is_object_dtype(series.dtype)
            or pd.api.types.is_string_dtype(series.dtype)
        ):
            unique_count = int(series.nunique(dropna=True))
            if unique_count >= 500 and unique_count / max(1, len(frame)) >= 0.8:
                excluded[name] = "high-cardinality free-text or opaque field"
                continue

        selected.append(name)

    if not selected:
        raise ValueError(
            "No suitable unsupervised features remain after excluding sensitive, "
            "identifier-like, target, constant and unusable columns."
        )

    boolean_columns = [name for name in selected if name in detected_boolean]
    numeric_columns = [
        name
        for name in selected
        if name in detected_numeric or name in date_names or name in boolean_columns
    ]
    categorical_columns = [
        name
        for name in selected
        if name not in numeric_columns
    ]
    selected_dates = [name for name in selected if name in date_names]
    return (
        selected,
        numeric_columns,
        categorical_columns,
        selected_dates,
        excluded,
    )


def _build_feature_matrix(
    frame: pd.DataFrame,
    *,
    selected: list[str],
    numeric_columns: list[str],
    categorical_columns: list[str],
    boolean_columns: list[str],
    date_columns: list[str],
) -> sparse.csr_matrix:
    """Fit bounded-cardinality preprocessing and return a float32 CSR matrix."""
    normalized = normalize_input_features(
        frame[selected].copy(),
        numeric_columns,
        categorical_columns,
        boolean_columns=boolean_columns,
        date_columns=date_columns,
    )
    transformers: list[tuple[str, Any, list[str]]] = []
    if numeric_columns:
        numeric_pipeline = Pipeline(
            steps=[
                ("imputer", SimpleImputer(strategy="median", keep_empty_features=True)),
                ("scaler", StandardScaler()),
            ]
        )
        transformers.append(("numeric", numeric_pipeline, numeric_columns))
    if categorical_columns:
        minimum_frequency = max(2, min(20, int(ceil(len(frame) * 0.01))))
        categorical_pipeline = Pipeline(
            steps=[
                (
                    "imputer",
                    SimpleImputer(
                        strategy="most_frequent",
                        keep_empty_features=True,
                    ),
                ),
                (
                    "onehot",
                    OneHotEncoder(
                        handle_unknown="infrequent_if_exist",
                        min_frequency=minimum_frequency,
                        max_categories=MAX_CATEGORICAL_VALUES,
                        sparse_output=True,
                        dtype=np.float32,
                    ),
                ),
            ]
        )
        transformers.append(("categorical", categorical_pipeline, categorical_columns))

    if not transformers:
        raise ValueError("No numeric or categorical predictors are available for analysis.")

    preprocessor = ColumnTransformer(
        transformers=transformers,
        remainder="drop",
        sparse_threshold=1.0,
    )
    transformed = preprocessor.fit_transform(normalized)
    if sparse.issparse(transformed):
        matrix = transformed.tocsr().astype(np.float32)
    else:
        matrix = sparse.csr_matrix(np.asarray(transformed, dtype=np.float32))

    if matrix.shape[1] == 0 or matrix.nnz == 0:
        raise ValueError("The selected features contain no usable variation.")
    if not np.isfinite(matrix.data).all():
        raise ValueError("Feature preprocessing produced non-finite values.")
    return matrix


def _sample_indices(row_count: int, maximum: int) -> np.ndarray:
    sample_count = min(row_count, maximum)
    return np.linspace(0, row_count - 1, num=sample_count, dtype=int)


def _silhouette(
    matrix: sparse.csr_matrix,
    labels: np.ndarray,
) -> float | None:
    if len(labels) < 3:
        return None
    unique_labels = np.unique(labels)
    if len(unique_labels) < 2 or len(unique_labels) >= len(labels):
        return None
    try:
        sample_count = min(MAX_SILHOUETTE_SAMPLE, len(labels))
        return float(
            silhouette_score(
                matrix,
                labels,
                sample_size=sample_count,
                random_state=RANDOM_STATE,
            )
        )
    except (ValueError, MemoryError):
        return None



def _cluster_stability(
    matrix: sparse.csr_matrix, cluster_count: int
) -> dict[str, Any]:
    """Measure label repeatability using adjusted Rand scores across fixed-seed refits."""
    seeds = (RANDOM_STATE, RANDOM_STATE + 17, RANDOM_STATE + 37)
    label_runs = []
    for seed in seeds:
        estimator = MiniBatchKMeans(
            n_clusters=cluster_count,
            random_state=seed,
            n_init=3,
            max_iter=80,
            batch_size=min(1_024, matrix.shape[0]),
            reassignment_ratio=0.01,
        )
        label_runs.append(estimator.fit_predict(matrix))
    pairwise = [
        float(adjusted_rand_score(label_runs[left], label_runs[right]))
        for left in range(len(label_runs))
        for right in range(left + 1, len(label_runs))
    ]
    mean_score = float(np.mean(pairwise))
    if mean_score < 0.50:
        interpretation = "low repeatability; assignments are sensitive to initialization"
    elif mean_score < 0.75:
        interpretation = "moderate repeatability; review segments before interpretation"
    else:
        interpretation = "high repeatability across tested initializations"
    return {
        "method": "adjusted_rand_index",
        "refit_count": len(seeds),
        "pairwise_scores": [round(score, 4) for score in pairwise],
        "mean_score": round(mean_score, 4),
        "minimum_score": round(float(np.min(pairwise)), 4),
        "interpretation": interpretation,
        "note": (
            "Internal initialization-stability diagnostic on a deterministic sample; "
            "not evidence of temporal stability, population validity or business usefulness."
        ),
    }


def _robust_numeric_anomaly_baseline(
    frame: pd.DataFrame,
    numeric_columns: list[str],
    isolation_scores: np.ndarray,
    contamination: float,
) -> dict[str, Any]:
    """Compare Isolation Forest ranking with a robust numeric median/MAD baseline."""
    score_columns = []
    for column in numeric_columns[:20]:
        values = pd.to_numeric(frame[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
        median = float(values.median()) if values.notna().any() else 0.0
        deviations = (values - median).abs()
        mad = float(deviations.median()) if deviations.notna().any() else 0.0
        scale = 1.4826 * mad
        if not np.isfinite(scale) or scale <= 1e-12:
            std = float(values.std(ddof=0)) if values.notna().any() else 0.0
            scale = std if np.isfinite(std) and std > 1e-12 else 0.0
        if scale <= 1e-12:
            continue
        z_scores = ((values - median).abs() / scale).replace(
            [np.inf, -np.inf], np.nan
        ).fillna(0.0)
        score_columns.append(z_scores.to_numpy(dtype=float))
    if not score_columns:
        return {
            "available": False,
            "reason": (
                "No numeric features with measurable spread were available for the "
                "robust z-score baseline."
            ),
        }
    baseline_scores = np.max(np.column_stack(score_columns), axis=1)
    iso = np.asarray(isolation_scores, dtype=float)
    valid = np.isfinite(iso) & np.isfinite(baseline_scores)
    if (
        int(valid.sum()) < 3
        or np.unique(iso[valid]).size < 2
        or np.unique(baseline_scores[valid]).size < 2
    ):
        return {
            "available": False,
            "reason": "There was insufficient score variation for a rank comparison.",
        }
    top_count = max(1, int(np.ceil(float(contamination) * int(valid.sum()))))
    positions = np.flatnonzero(valid)
    isolation_top = set(positions[np.argsort(iso[valid])[-top_count:]].tolist())
    baseline_top = set(positions[np.argsort(baseline_scores[valid])[-top_count:]].tolist())
    correlation = pd.Series(iso[valid]).corr(
        pd.Series(baseline_scores[valid]), method="spearman"
    )
    return {
        "available": True,
        "method": "max_absolute_median_mad_robust_z_score",
        "numeric_features_compared": len(score_columns),
        "records_compared": int(valid.sum()),
        "spearman_rank_correlation": (
            round(float(correlation), 4) if pd.notna(correlation) else None
        ),
        "top_k_overlap_pct": round(
            100.0 * len(isolation_top & baseline_top) / top_count, 2
        ),
        "top_k_count": int(top_count),
        "note": (
            "A univariate numeric baseline cannot detect all multivariate or categorical "
            "anomalies. Agreement is descriptive, not ground truth or a fraud finding."
        ),
    }



def _compare_isolation_forest_with_lof(
    matrix: sparse.csr_matrix,
    isolation_scores: np.ndarray,
    contamination: float,
) -> dict[str, Any]:
    """Compare Isolation Forest and LOF rankings on one deterministic bounded sample."""
    sample_indices = _sample_indices(
        matrix.shape[0], MAX_ANOMALY_COMPARISON_SAMPLE
    )
    sample_matrix = matrix[sample_indices]
    if sample_matrix.shape[0] < 5:
        return {
            "available": False,
            "reason": "At least five sampled records are required for the LOF comparison.",
        }
    neighbors = min(35, sample_matrix.shape[0] - 1)
    try:
        model = LocalOutlierFactor(
            n_neighbors=neighbors,
            contamination=float(contamination),
            novelty=False,
            n_jobs=-1,
        )
        labels = model.fit_predict(sample_matrix)
        lof_scores = -np.asarray(model.negative_outlier_factor_, dtype=float)
        forest_scores = np.asarray(isolation_scores, dtype=float)[sample_indices]
        valid = np.isfinite(lof_scores) & np.isfinite(forest_scores)
        if int(valid.sum()) < 3:
            return {
                "available": False,
                "reason": "Insufficient finite scores were produced for the LOF comparison.",
            }
        forest_valid = forest_scores[valid]
        lof_valid = lof_scores[valid]
        top_count = max(1, int(np.ceil(float(contamination) * int(valid.sum()))))
        valid_positions = np.flatnonzero(valid)
        forest_top = set(
            valid_positions[np.argsort(forest_valid)[-top_count:]].tolist()
        )
        lof_top = set(
            valid_positions[np.argsort(lof_valid)[-top_count:]].tolist()
        )
        correlation = pd.Series(forest_valid).corr(
            pd.Series(lof_valid), method="spearman"
        )
        return {
            "available": True,
            "comparison_sample_rows": int(len(sample_indices)),
            "valid_score_rows": int(valid.sum()),
            "n_neighbors": int(neighbors),
            "top_k_count": int(top_count),
            "spearman_rank_correlation": (
                round(float(correlation), 4) if pd.notna(correlation) else None
            ),
            "top_k_overlap_pct": round(
                100.0 * len(forest_top & lof_top) / top_count, 2
            ),
            "lof_flagged_pct": round(100.0 * float(np.mean(labels == -1)), 2),
            "note": (
                "LOF and Isolation Forest are unsupervised rankings, not fraud labels. "
                "The comparison uses a deterministic sample capped at 2,000 rows; "
                "agreement is not ground truth."
            ),
        }
    except (ValueError, MemoryError) as exc:
        return {
            "available": False,
            "reason": (
                f"LOF comparison could not be computed safely: {type(exc).__name__}."
            ),
        }



def _compare_isolation_forest_with_elliptic_envelope(
    frame: pd.DataFrame,
    numeric_columns: list[str],
    isolation_scores: np.ndarray,
    contamination: float,
) -> dict[str, Any]:
    """Compare Isolation Forest with robust covariance on a bounded numeric sample."""
    sample_indices = _sample_indices(
        len(frame), MAX_ANOMALY_COMPARISON_SAMPLE
    )
    selected_columns = [
        column
        for column in numeric_columns
        if column in frame.columns
        and pd.api.types.is_numeric_dtype(frame[column].dtype)
    ][:20]
    if len(selected_columns) < 2:
        return {
            "available": False,
            "reason": "At least two numeric features are required for robust covariance.",
        }
    values = frame.iloc[sample_indices][selected_columns].apply(
        pd.to_numeric, errors="coerce"
    ).replace([np.inf, -np.inf], np.nan)
    usable_columns = [
        column for column in values.columns
        if values[column].notna().any() and values[column].nunique(dropna=True) > 1
    ]
    values = values[usable_columns]
    if values.shape[1] < 2:
        return {
            "available": False,
            "reason": "Fewer than two numeric features had usable variation.",
        }
    if values.shape[0] < max(25, values.shape[1] + 2):
        return {
            "available": False,
            "reason": "The bounded sample is too small for robust covariance estimation.",
        }
    try:
        dense = SimpleImputer(strategy="median").fit_transform(values)
        dense = StandardScaler().fit_transform(dense)
        model = EllipticEnvelope(
            contamination=float(contamination),
            random_state=RANDOM_STATE,
            support_fraction=None,
        )
        labels = model.fit_predict(dense)
        covariance_scores = -np.asarray(model.decision_function(dense), dtype=float)
        forest_scores = np.asarray(isolation_scores, dtype=float)[sample_indices]
        valid = np.isfinite(covariance_scores) & np.isfinite(forest_scores)
        if int(valid.sum()) < 3:
            return {
                "available": False,
                "reason": "Insufficient finite scores were produced for the covariance comparison.",
            }
        forest_valid = forest_scores[valid]
        covariance_valid = covariance_scores[valid]
        top_count = max(1, int(np.ceil(float(contamination) * int(valid.sum()))))
        positions = np.flatnonzero(valid)
        forest_top = set(positions[np.argsort(forest_valid)[-top_count:]].tolist())
        covariance_top = set(
            positions[np.argsort(covariance_valid)[-top_count:]].tolist()
        )
        correlation = pd.Series(forest_valid).corr(
            pd.Series(covariance_valid), method="spearman"
        )
        return {
            "available": True,
            "method": "elliptic_envelope_robust_covariance",
            "comparison_sample_rows": int(len(sample_indices)),
            "valid_score_rows": int(valid.sum()),
            "numeric_features_compared": int(values.shape[1]),
            "top_k_count": int(top_count),
            "spearman_rank_correlation": (
                round(float(correlation), 4) if pd.notna(correlation) else None
            ),
            "top_k_overlap_pct": round(
                100.0 * len(forest_top & covariance_top) / top_count, 2
            ),
            "covariance_flagged_pct": round(
                100.0 * float(np.mean(labels == -1)), 2
            ),
            "note": (
                "Elliptic Envelope assumes an approximately elliptical numeric feature "
                "distribution and may be unsuitable for multimodal or high-dimensional data. "
                "Its scores are not outcome labels or verified anomalies."
            ),
        }
    except (ValueError, MemoryError, FloatingPointError, np.linalg.LinAlgError) as exc:
        return {
            "available": False,
            "reason": (
                "Robust covariance comparison could not be computed safely: "
                f"{type(exc).__name__}."
            ),
        }



def _safe_excel_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, (dict, list, tuple, set)):
        value = json.dumps(value, ensure_ascii=False, default=str)
    if pd.isna(value):
        return None
    if isinstance(value, (float, np.floating)) and not isfinite(float(value)):
        return None
    if isinstance(value, str):
        # Remove XML 1.0 control characters before openpyxl serializes the cell.
        value = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", value)
        if value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
            return "'" + value
    if hasattr(value, "to_pydatetime"):
        return value.to_pydatetime()
    return value


def _append_frame(sheet: Any, frame: pd.DataFrame) -> None:
    sheet.append([_safe_excel_value(name) for name in frame.columns])
    for row in frame.itertuples(index=False, name=None):
        sheet.append([_safe_excel_value(value) for value in row])


def _workbook_bytes(
    summary: dict[str, Any],
    details: pd.DataFrame,
    scored: pd.DataFrame,
) -> bytes:
    workbook = Workbook(write_only=True)
    overview = workbook.create_sheet("Overview")
    overview_rows = [
        ("BankPropensity AI", "Unsupervised analysis"),
        ("Method", summary["method_label"]),
        ("Rows analyzed", summary["rows_analyzed"]),
        ("Features used", summary["feature_count"]),
        ("Feature columns", ", ".join(summary["features_used"])),
        ("Features excluded", summary["excluded_feature_count"]),
        (
            "Exclusion reasons",
            "; ".join(
                f"{item['column']}: {item['reason']}"
                for item in summary.get("features_excluded", [])
            )
            or "No fields were excluded.",
        ),
    ]
    for key, value in summary.items():
        if key not in {
            "method",
            "method_label",
            "rows_analyzed",
            "feature_count",
            "features_used",
            "excluded_feature_count",
            "features_excluded",
            "cluster_sizes",
        }:
            overview_rows.append((key.replace("_", " ").title(), value))
    if summary.get("cluster_sizes"):
        overview_rows.append(("Cluster sizes", str(summary["cluster_sizes"])))
    for row in overview_rows:
        overview.append([_safe_excel_value(value) for value in row])

    detail_name = "Cluster Summary" if summary["method"] == "kmeans" else "Anomaly Summary"
    _append_frame(workbook.create_sheet(detail_name), details)
    _append_frame(workbook.create_sheet("Scored Records"), scored)

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def run_unsupervised_analysis(
    frame: pd.DataFrame,
    *,
    method: str,
    cluster_count: int | None = None,
    contamination: float = 0.05,
    dataset_profile: dict[str, Any] | None = None,
    progress_callback: Callable[[int], None] | None = None,
) -> tuple[dict[str, Any], bytes]:
    """Run target-free clustering or anomaly detection and build an XLSX deliverable."""
    if frame.empty:
        raise ValueError("The dataset contains no records.")
    if frame.columns.duplicated().any():
        raise ValueError("Dataset columns must be unique before unsupervised analysis.")
    if method not in {"kmeans", "isolation_forest"}:
        raise ValueError("Choose clustering or anomaly detection.")

    if method == "kmeans":
        if len(frame) < MIN_CLUSTER_ROWS:
            raise ValueError(
                f"Clustering requires at least {MIN_CLUSTER_ROWS} records."
            )
        if cluster_count is not None and not 2 <= int(cluster_count) <= 12:
            raise ValueError("Choose automatic cluster selection or a cluster count from 2 to 12.")
        if cluster_count is not None and int(cluster_count) >= len(frame):
            raise ValueError("The number of clusters must be smaller than the row count.")
    else:
        if len(frame) < MIN_ANOMALY_ROWS:
            raise ValueError(
                f"Anomaly detection requires at least {MIN_ANOMALY_ROWS} records."
            )
        if not 0.01 <= float(contamination) <= 0.20:
            raise ValueError("Expected anomaly share must be between 1% and 20%.")

    _notify(progress_callback, 5)
    (
        selected,
        numeric_columns,
        categorical_columns,
        date_columns,
        excluded,
    ) = _feature_schema(frame, dataset_profile)
    boolean_columns = [
        name for name in numeric_columns if pd.api.types.is_bool_dtype(frame[name].dtype)
    ]
    matrix = _build_feature_matrix(
        frame,
        selected=selected,
        numeric_columns=numeric_columns,
        categorical_columns=categorical_columns,
        boolean_columns=boolean_columns,
        date_columns=date_columns,
    )
    _notify(progress_callback, 20)

    column_profiles = {
        str(item.get("name")): item
        for item in (dataset_profile or {}).get("columns") or []
        if isinstance(item, dict) and item.get("name")
    }
    output = frame.copy()
    summary: dict[str, Any] = {
        "method": method,
        "method_label": (
            "Mini-batch K-Means clustering"
            if method == "kmeans"
            else "Isolation Forest anomaly detection"
        ),
        "rows_analyzed": int(len(frame)),
        "feature_count": int(len(selected)),
        "features_used": selected,
        "sensitive_features_used": [
            name
            for name in selected
            if bool(column_profiles.get(name, {}).get("sensitive"))
        ],
        "excluded_feature_count": int(len(excluded)),
        "features_excluded": [
            {"column": name, "reason": reason}
            for name, reason in sorted(excluded.items())
        ],
    }

    if method == "kmeans":
        evaluation_indices = _sample_indices(matrix.shape[0], MAX_AUTO_CLUSTER_SAMPLE)
        evaluation_matrix = matrix[evaluation_indices]
        silhouette_by_k: dict[int, float] = {}
        chosen_k = int(cluster_count) if cluster_count is not None else None

        if chosen_k is None:
            upper_k = min(6, max(2, len(evaluation_indices) // 5))
            candidates = list(range(2, upper_k + 1))
            for position, candidate_k in enumerate(candidates):
                candidate_model = MiniBatchKMeans(
                    n_clusters=candidate_k,
                    random_state=RANDOM_STATE,
                    n_init=3,
                    max_iter=80,
                    batch_size=min(1_024, len(evaluation_indices)),
                    reassignment_ratio=0.01,
                )
                candidate_labels = candidate_model.fit_predict(evaluation_matrix)
                score = _silhouette(evaluation_matrix, candidate_labels)
                if score is not None:
                    silhouette_by_k[candidate_k] = score
                _notify(
                    progress_callback,
                    20 + int(40 * (position + 1) / len(candidates)),
                )
            if not silhouette_by_k:
                raise ValueError(
                    "The dataset does not contain enough distinct structure to form "
                    "two stable clusters. Review the selected feature columns."
                )
            chosen_k = max(silhouette_by_k, key=silhouette_by_k.get)

        model = MiniBatchKMeans(
            n_clusters=chosen_k,
            random_state=RANDOM_STATE,
            n_init=3,
            max_iter=100,
            batch_size=min(2_048, matrix.shape[0]),
            reassignment_ratio=0.01,
        )
        labels = model.fit_predict(matrix).astype(int)
        _notify(progress_callback, 85)
        actual_clusters = np.unique(labels)
        if len(actual_clusters) < 2:
            raise ValueError(
                "Clustering produced fewer than two distinct groups. "
                "Review the selected features or choose a different cluster count."
            )

        sample_labels = labels[evaluation_indices]
        final_silhouette = _silhouette(evaluation_matrix, sample_labels)
        if final_silhouette is None and chosen_k in silhouette_by_k:
            final_silhouette = silhouette_by_k[chosen_k]
        stability = _cluster_stability(evaluation_matrix, chosen_k)

        cluster_column = "bp_cluster_id"
        suffix = 2
        while cluster_column in output.columns:
            cluster_column = f"bp_cluster_id_{suffix}"
            suffix += 1
        output[cluster_column] = labels
        counts = pd.Series(labels).value_counts().sort_index()
        cluster_rows: list[dict[str, Any]] = []
        display_numeric = [
            name
            for name in numeric_columns
            if name not in date_columns and name not in boolean_columns
        ][:10]
        for cluster_id, count in counts.items():
            row: dict[str, Any] = {
                "cluster_id": int(cluster_id),
                "records": int(count),
                "share_pct": round(100.0 * int(count) / len(frame), 2),
            }
            mask = labels == int(cluster_id)
            for feature in display_numeric:
                values = pd.to_numeric(frame[feature], errors="coerce").replace(
                    [np.inf, -np.inf], np.nan
                )
                row[f"mean__{feature}"] = (
                    float(values.loc[mask].mean()) if values.loc[mask].notna().any() else None
                )
                row[f"median__{feature}"] = (
                    float(values.loc[mask].median())
                    if values.loc[mask].notna().any()
                    else None
                )
            cluster_rows.append(row)

        summary.update(
            {
                "cluster_count": int(len(actual_clusters)),
                "requested_cluster_count": cluster_count or "automatic",
                "silhouette_score": (
                    round(final_silhouette, 4) if final_silhouette is not None else None
                ),
                "cluster_stability": stability,
                "cluster_column": cluster_column,
                "cluster_sizes": {
                    str(int(key)): int(value) for key, value in counts.items()
                },
            }
        )
        details = pd.DataFrame(cluster_rows)
    else:
        model = IsolationForest(
            n_estimators=150,
            max_samples=min(256, matrix.shape[0]),
            contamination=float(contamination),
            random_state=RANDOM_STATE,
            n_jobs=-1,
        )
        labels = model.fit_predict(matrix)
        _notify(progress_callback, 70)
        anomaly_scores = -np.asarray(model.decision_function(matrix), dtype=float)
        baseline_comparison = _robust_numeric_anomaly_baseline(
            frame, numeric_columns, anomaly_scores, float(contamination)
        )
        lof_comparison = _compare_isolation_forest_with_lof(
            matrix, anomaly_scores, float(contamination)
        )
        elliptic_envelope_comparison = _compare_isolation_forest_with_elliptic_envelope(
            frame, numeric_columns, anomaly_scores, float(contamination)
        )
        anomaly_percentile = (
            pd.Series(anomaly_scores).rank(method="average", pct=True).to_numpy() * 100.0
        )
        anomaly_column = "bp_anomaly_flag"
        score_column = "bp_anomaly_score"
        percentile_column = "bp_anomaly_percentile"
        for base_name, current in (
            (anomaly_column, output.columns),
            (score_column, output.columns),
            (percentile_column, output.columns),
        ):
            candidate_name = base_name
            suffix = 2
            while candidate_name in current:
                candidate_name = f"{base_name}_{suffix}"
                suffix += 1
            if base_name == anomaly_column:
                anomaly_column = candidate_name
            elif base_name == score_column:
                score_column = candidate_name
            else:
                percentile_column = candidate_name

        output[anomaly_column] = np.where(labels == -1, "anomaly", "normal")
        output[score_column] = anomaly_scores
        output[percentile_column] = np.round(anomaly_percentile, 2)
        anomaly_count = int(np.sum(labels == -1))
        anomaly_pct = 100.0 * anomaly_count / len(frame)
        summary.update(
            {
                "contamination_target_pct": round(float(contamination) * 100.0, 2),
                "anomaly_count": anomaly_count,
                "anomaly_pct": round(anomaly_pct, 2),
                "normal_count": int(len(frame) - anomaly_count),
                "anomaly_score_median": round(float(np.median(anomaly_scores)), 6),
                "anomaly_score_p95": round(float(np.quantile(anomaly_scores, 0.95)), 6),
                "baseline_comparison": baseline_comparison,
                "lof_comparison": lof_comparison,
                "elliptic_envelope_comparison": elliptic_envelope_comparison,
                "anomaly_flag_column": anomaly_column,
                "anomaly_score_column": score_column,
                "anomaly_percentile_column": percentile_column,
            }
        )
        details = pd.DataFrame(
            [
                {
                    "status": "normal",
                    "records": int(len(frame) - anomaly_count),
                    "share_pct": round(100.0 - anomaly_pct, 2),
                },
                {
                    "status": "anomaly",
                    "records": anomaly_count,
                    "share_pct": round(anomaly_pct, 2),
                },
            ]
        )

    _notify(progress_callback, 94)
    workbook = _workbook_bytes(summary, details, output)
    _notify(progress_callback, 100)
    return summary, workbook
