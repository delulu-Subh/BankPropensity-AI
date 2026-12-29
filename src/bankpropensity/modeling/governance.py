"""Privacy-preserving run fingerprints and model-card generation."""
from __future__ import annotations

import hashlib
import json
import platform
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd
import sklearn

from bankpropensity import __version__ as APP_VERSION


def _native(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _native(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_native(v) for v in value]
    if isinstance(value, np.generic):
        return _native(value.item())
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, float) and not np.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def dataset_fingerprint(frame: pd.DataFrame) -> dict[str, Any]:
    """Hash ordered rows and schema without retaining or exposing raw values."""
    schema = [
        {"name": str(column), "dtype": str(frame[column].dtype)}
        for column in frame.columns
    ]
    schema_bytes = json.dumps(
        schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    try:
        hashes = pd.util.hash_pandas_object(
            frame, index=True, categorize=True
        ).to_numpy(dtype=np.uint64, copy=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "Dataset contains non-scalar values that cannot be fingerprinted."
        ) from exc
    digest = hashlib.sha256(b"bankpropensity-data-v1\0" + schema_bytes + hashes.tobytes())
    return {
        "algorithm": "sha256/pandas-hash-v1",
        "sha256": digest.hexdigest(),
        "schema_sha256": hashlib.sha256(schema_bytes).hexdigest(),
        "row_count": int(len(frame)),
        "column_count": int(len(frame.columns)),
        "columns": [str(c) for c in frame.columns],
    }


def build_model_card(
    bundle: dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a conservative, portable model card from recorded training evidence."""
    metadata = metadata or {}
    task = str(bundle.get("task_type") or "binary_classification")
    split = bundle.get("split") or {}
    fp = bundle.get("dataset_fingerprint") or {}
    repro = bundle.get("reproducibility") or {}
    included = list(bundle.get("input_columns") or [])
    exclusion_keys = (
        "excluded_outcome_columns", "excluded_user_columns", "excluded_time_columns",
        "excluded_identifier_columns", "excluded_constant_columns",
        "excluded_target_proxy_columns", "excluded_secondary_outcome_columns",
        "excluded_post_outcome_columns", "excluded_sensitive_columns",
        "excluded_group_columns",
    )
    excluded = sorted({str(v) for key in exclusion_keys for v in (bundle.get(key) or [])})
    limitations = [
        (
            "The model describes associations in historical data; it does not estimate "
            "causal effects or incremental uplift."
        ),
        "Held-out metrics come from one internal test partition and are not external validation.",
        "Performance can change under population, process, feature or outcome drift.",
        "Feature importance describes model reliance, not causal effects.",
        "This model is not certified for regulated or consequential automated decisions.",
    ]
    if split.get("method") == "random":
        limitations.append(
            "Random holdout assumes sufficiently independent rows; repeated entities or time "
            "dependence may need group or chronological validation."
        )
    if bundle.get("leakage_warning_columns"):
        limitations.append(
            "Potential post-outcome fields remain in predictors and require "
            "prediction-time availability review."
        )
    if bundle.get("included_sensitive_columns"):
        limitations.append(
            "Potentially sensitive predictors were included and require privacy, legal "
            "and fairness review."
        )
    return _native({
        "model_card_version": "1.0",
        "model": {
            "name": bundle.get("champion_name"),
            "task_type": task,
            "target_column": bundle.get("target_column"),
            "positive_class": (
                bundle.get("positive_label") if task == "binary_classification" else None
            ),
            "created_at": bundle.get("created_at"),
            "model_run_id": metadata.get("model_run_id"),
        },
        "intended_use": {
            "primary": (
                "Exploratory decision support for structured tabular data matching the "
                "training population and prediction-time feature contract."
            ),
            "not_intended_for": [
                "Autonomous decisions about individuals",
                "Creditworthiness, lending approval, fraud determination or causal uplift claims",
                "Populations or feature definitions not represented in training evidence",
            ],
        },
        "data": {
            "source_name": metadata.get("filename"),
            "row_count": int(bundle.get("row_count", fp.get("row_count", 0)) or 0),
            "labelled_rows_used": int(bundle.get("target_rows_used", 0) or 0),
            "target_rows_dropped": int(bundle.get("target_rows_dropped", 0) or 0),
            "schema_sha256": fp.get("schema_sha256"),
            "dataset_fingerprint_sha256": fp.get("sha256"),
            "feature_count": len(included),
            "included_predictors": included,
            "excluded_predictors": excluded,
        },
        "methodology": {
            "validation_strategy": split.get("method"),
            "validation_assumptions": bundle.get("validation_assumptions"),
            "train_rows": split.get("train_rows"),
            "validation_rows": split.get("validation_rows"),
            "test_rows": split.get("test_rows"),
            "training_sample": bundle.get("training_sample", {}),
            "class_imbalance_handling": bundle.get("imbalance_handling", {}),
            "model_selection_metrics": bundle.get("champion_validation_metrics", {}),
            "held_out_test_metrics": bundle.get("champion_test_metrics", {}),
            "subgroup_diagnostics": bundle.get("subgroup_metrics", []),
            "subgroup_note": bundle.get("subgroup_note"),
        },
        "reproducibility": {
            "dataset_fingerprint_sha256": repro.get("dataset_fingerprint_sha256"),
            "run_fingerprint_sha256": repro.get("run_fingerprint_sha256"),
            "configuration": repro.get("configuration", {}),
            "library_versions": repro.get("library_versions", {}),
        },
        "lineage": bundle.get("lineage") or {},
        "limitations": limitations,
        "review_status": "not_independently_reviewed",
    })


def attach_reproducibility_metadata(
    bundle: dict[str, Any], frame: pd.DataFrame, configuration: dict[str, Any]
) -> dict[str, Any]:
    """Attach data/run fingerprints, exact configuration and baseline model card."""
    fingerprint = dataset_fingerprint(frame)
    versions = {
        "bankpropensity_ai": APP_VERSION,
        "python": platform.python_version(),
        "pandas": pd.__version__,
        "numpy": np.__version__,
        "scikit_learn": sklearn.__version__,
    }
    clean_configuration = _native(configuration)
    run_payload = {
        "version": 1,
        "dataset_sha256": fingerprint["sha256"],
        "configuration": clean_configuration,
        "versions": versions,
    }
    run_hash = hashlib.sha256(json.dumps(
        run_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")).hexdigest()
    bundle["dataset_fingerprint"] = fingerprint
    bundle["reproducibility"] = {
        "fingerprint_version": 1,
        "run_fingerprint_sha256": run_hash,
        "dataset_fingerprint_sha256": fingerprint["sha256"],
        "configuration": clean_configuration,
        "library_versions": versions,
        "created_at": bundle.get("created_at"),
        "note": (
            "Fingerprint identifies ordered input rows, schema, configuration and library "
            "versions; cross-hardware numerical identity is not guaranteed."
        ),
    }
    bundle["lineage"] = {
        "parent_model_run_id": None,
        "dataset_fingerprint_sha256": fingerprint["sha256"],
    }
    bundle["model_card"] = build_model_card(bundle)
    return bundle
