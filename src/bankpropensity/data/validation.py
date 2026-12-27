"""Training-target and feature validation."""

from __future__ import annotations

import pandas as pd


def validate_binary_target(
    frame: pd.DataFrame,
    target_column: str,
    positive_label: str,
) -> tuple[pd.DataFrame, pd.Series, str]:
    if target_column not in frame.columns:
        raise ValueError("Select a target column that exists in the dataset.")
    target = frame[target_column]
    if target.isna().any():
        raise ValueError("The target column contains missing values. Resolve them before training.")
    labels = target.astype(str)
    classes = sorted(labels.unique().tolist())
    if len(classes) != 2:
        raise ValueError(
            f"The selected target must contain exactly two classes; found {len(classes)}."
        )
    if positive_label not in classes:
        raise ValueError("The selected positive class is not present in the target column.")
    features = frame.drop(columns=[target_column]).copy()
    if features.shape[1] == 0:
        raise ValueError("At least one predictor column is required in addition to the target.")
    if features.columns.duplicated().any():
        raise ValueError("Predictor column names must be unique.")
    y = (labels == positive_label).astype("int64")
    counts = y.value_counts()
    if counts.min() < 10:
        raise ValueError(
            "Each target class must contain at least 10 rows for train/validation/test splitting."
        )
    return features, y, next(label for label in classes if label != positive_label)
