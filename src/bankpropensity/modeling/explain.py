"""Global and local model explanation helpers."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from bankpropensity.modeling.preprocessing import normalize_input_features


def explain_record(
    bundle: dict[str, Any],
    record: dict[str, Any],
    limit: int = 8,
) -> dict[str, Any]:
    """Explain an individual score without claiming causal uplift.

    Linear estimators return exact grouped log-odds contributions. Tree models
    return batched one-feature-at-a-time sensitivity relative to training-set
    medians/modes.
    """
    champion_name = bundle["champion_name"]
    estimator = bundle["estimators"][champion_name]
    input_cols = bundle["input_columns"]
    row = pd.DataFrame([{column: record.get(column, np.nan) for column in input_cols}])
    row = normalize_input_features(
        row,
        bundle["numeric_columns"],
        bundle["categorical_columns"],
        bundle.get("boolean_columns"),
        bundle.get("date_columns"),
    )
    transformed = np.asarray(bundle["preprocessor"].transform(row), dtype=float)
    probability = float(estimator.predict_proba(transformed)[0, 1])
    threshold = float(bundle["thresholds"][champion_name])

    if hasattr(estimator, "coef_"):
        coefficients = np.asarray(estimator.coef_).reshape(-1)
        encoded_contributions = transformed.reshape(-1) * coefficients
        grouped: dict[str, float] = {}
        for raw_feature, contribution in zip(
            bundle["feature_map"],
            encoded_contributions,
            strict=True,
        ):
            grouped[raw_feature] = grouped.get(raw_feature, 0.0) + float(contribution)
        explanation_type = "Exact additive contribution to model log-odds"
        explanation_unit = "log-odds"
        caveat = (
            "Contributions describe the fitted model association, not causal uplift or "
            "intervention effects. Correlated predictors can share or distort attribution."
        )
    else:
        grouped = {}
        reference = bundle["reference_values"]
        baseline = probability
        # Perturb the original raw inputs, then normalize once. This is important
        # for date columns because normalized timestamps are numeric day values.
        # Batch all single-feature perturbations into ONE transform + predict_proba call.
        raw_row = pd.DataFrame(
            [{column: record.get(column, np.nan) for column in input_cols}]
        )
        # Browser form values arrive as strings. Newer pandas versions may infer
        # dedicated string dtypes for those columns; a numeric reference value cannot
        # be assigned into that dtype. Use object columns for this mixed-type staging
        # frame, then normalize the complete frame against the learned feature schema.
        perturbed = pd.concat([raw_row] * len(input_cols), ignore_index=True).astype(object)
        for idx, column in enumerate(input_cols):
            perturbed.loc[idx, column] = reference.get(column)
        perturbed = normalize_input_features(
            perturbed,
            bundle["numeric_columns"],
            bundle["categorical_columns"],
            bundle.get("boolean_columns"),
            bundle.get("date_columns"),
        )
        perturbed_t = bundle["preprocessor"].transform(perturbed)
        ref_probs = estimator.predict_proba(perturbed_t)[:, 1]
        for column, ref_prob in zip(input_cols, ref_probs, strict=True):
            grouped[column] = float(baseline - float(ref_prob))
        explanation_type = "One-feature-at-a-time sensitivity vs a training-set reference row"
        explanation_unit = "probability delta"
        caveat = (
            "Sensitivity changes measure model response to replacing one field with a "
            "training reference value. They are not causal uplift and may be unrealistic "
            "when customer attributes are correlated."
        )

    ranked = sorted(grouped.items(), key=lambda pair: abs(pair[1]), reverse=True)[:limit]
    impacts = [
        {
            "feature": feature,
            "impact": value,
            "direction": (
                "raises score" if value > 0 else "lowers score" if value < 0 else "neutral"
            ),
        }
        for feature, value in ranked
    ]
    return {
        "probability": probability,
        "threshold": threshold,
        "predicted_positive": probability >= threshold,
        "model": champion_name,
        "explanation_type": explanation_type,
        "explanation_unit": explanation_unit,
        "impacts": impacts,
        "caveat": caveat,
    }
