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
    if frame.columns.duplicated().any():
        raise ValueError("Dataset column names must be unique.")

    target = frame[target_column]
    labels = target.astype("string").str.strip()
    valid_target = target.notna() & labels.notna() & labels.ne("")
    dropped_target_rows = int((~valid_target).sum())
    labelled_rows = int(valid_target.sum())
    if labelled_rows < 20:
        raise ValueError(
            "The target has fewer than 20 non-empty labelled rows after removing missing "
            "or blank outcomes. Add more labelled examples before training."
        )

    labels = labels.loc[valid_target]
    classes = sorted(str(label) for label in labels.unique().tolist())
    if len(classes) != 2:
        raise ValueError(
            f"The selected target must contain exactly two classes after removing "
            f"{dropped_target_rows:,} missing/blank target rows; found {len(classes)}."
        )
    selected_positive = str(positive_label).strip()
    if selected_positive not in classes:
        raise ValueError("The selected positive class is not present in the target column.")

    features = frame.loc[valid_target].drop(columns=[target_column]).copy()
    if features.shape[1] == 0:
        raise ValueError("At least one predictor column is required in addition to the target.")
    if features.columns.duplicated().any():
        raise ValueError("Predictor column names must be unique.")
    y = (labels == selected_positive).astype("int64")
    counts = y.value_counts()
    if counts.min() < 10:
        raise ValueError(
            "Each target class must contain at least 10 labelled rows for "
            "train/validation/test splitting."
        )
    features.attrs["target_rows_dropped"] = dropped_target_rows
    features.attrs["target_rows_used"] = labelled_rows
    return features, y, next(label for label in classes if label != selected_positive)
