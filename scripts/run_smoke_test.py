"""Run the bundled bank-campaign data through the complete model-training workflow."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from bankpropensity.modeling.trainer import train_models

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "data" / "sample_bank_campaign.csv"


def main() -> None:
    if not DATASET.is_file():
        raise SystemExit(f"Sample dataset not found: {DATASET}")

    frame = pd.read_csv(DATASET)
    if "subscribed" not in frame.columns:
        raise SystemExit("The sample dataset is missing the expected 'subscribed' target column.")
    labels = set(frame["subscribed"].dropna().astype(str).unique())
    if labels != {"no", "yes"}:
        raise SystemExit(f"Expected subscribed labels {{'no', 'yes'}}, found {sorted(labels)}")

    print(f"Dataset: {DATASET.name}")
    print(f"Rows: {len(frame):,} | Columns: {len(frame.columns)}")
    print("Target: subscribed | Positive class: yes")
    print("Training three models...")
    bundle = train_models(
        frame,
        target_column="subscribed",
        positive_label="yes",
        test_size=0.2,
        random_state=42,
        scratch_epochs=1600,
        rf_estimators=120,
    )

    if "subscribed" in bundle["input_columns"]:
        raise SystemExit("Leakage guard failed: target column is present among model predictors.")
    if len(bundle["estimators"]) != 3:
        raise SystemExit("Expected all three model estimators to be trained.")

    print(
        f"Split: train={bundle['split']['train_rows']}, "
        f"validation={bundle['split']['validation_rows']}, "
        f"test={bundle['split']['test_rows']}"
    )
    print(f"Champion (validation ROC-AUC): {bundle['champion_name']}")
    print("Held-out test metrics:")
    for model_name, metrics in bundle["test_metrics"].items():
        print(
            f"  {model_name}: accuracy={metrics['accuracy']:.3f}, "
            f"precision={metrics['precision']:.3f}, recall={metrics['recall']:.3f}, "
            f"F1={metrics['f1']:.3f}, ROC-AUC={metrics['roc_auc']:.3f}, "
            f"PR-AUC={metrics['pr_auc']:.3f}"
        )
    print("Smoke test passed: subscription target was used and excluded from predictors.")


if __name__ == "__main__":
    main()
