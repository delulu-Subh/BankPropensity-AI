"""Generate a deterministic synthetic customer campaign dataset for demonstration."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd


def make_sample(rows: int = 2500, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    age = rng.integers(21, 71, size=rows)
    jobs = np.array(
        ["admin", "technician", "services", "management", "retired", "blue-collar", "self-employed"]
    )
    marital = np.array(["single", "married", "divorced"])
    education = np.array(["secondary", "tertiary", "primary", "unknown"])
    contact = np.array(["cellular", "telephone", "unknown"])
    job = rng.choice(jobs, rows, p=[0.14, 0.18, 0.13, 0.16, 0.10, 0.20, 0.09])
    marital_status = rng.choice(marital, rows, p=[0.32, 0.57, 0.11])
    education_level = rng.choice(education, rows, p=[0.50, 0.30, 0.16, 0.04])
    channel = rng.choice(contact, rows, p=[0.68, 0.18, 0.14])
    balance = np.maximum(rng.normal(1800, 2600, rows), -2500).round(2)
    housing = rng.choice(["yes", "no"], rows, p=[0.55, 0.45])
    personal_loan = rng.choice(["yes", "no"], rows, p=[0.16, 0.84])
    previous_contacts = rng.poisson(1.1, rows)
    campaign_contacts = np.clip(rng.poisson(2.1, rows) + 1, 1, 12)
    days_since_previous = rng.choice(
        [999, 12, 25, 45, 90, 180], rows, p=[0.55, 0.08, 0.10, 0.10, 0.10, 0.07]
    )

    logit = (
        -2.1
        + 0.018 * (age - 40)
        + 0.00013 * balance
        + 0.42 * (job == "retired")
        + 0.28 * (job == "management")
        + 0.36 * (education_level == "tertiary")
        + 0.30 * (marital_status == "single")
        - 0.33 * (housing == "yes")
        - 0.48 * (personal_loan == "yes")
        - 0.13 * (campaign_contacts - 1)
        + 0.20 * (previous_contacts > 0)
        + 0.35 * (channel == "cellular")
        + rng.normal(0, 0.55, rows)
    )
    probability = 1 / (1 + np.exp(-logit))
    subscribed = np.where(rng.random(rows) < probability, "yes", "no")
    frame = pd.DataFrame(
        {
            "age": age,
            "job": job,
            "marital": marital_status,
            "education": education_level,
            "account_balance": balance,
            "housing_loan": housing,
            "personal_loan": personal_loan,
            "contact_channel": channel,
            "previous_contacts": previous_contacts,
            "campaign_contacts": campaign_contacts,
            "days_since_previous": days_since_previous,
            "subscribed": subscribed,
        }
    )
    # Insert realistic missing data in predictors, never in the target.
    for column in ["education", "account_balance", "contact_channel"]:
        mask = rng.random(rows) < 0.025
        frame.loc[mask, column] = np.nan
    return frame


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=2500)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", default="data/sample_bank_campaign.csv")
    args = parser.parse_args()
    if not 100 <= args.rows <= 50_000:
        parser.error("--rows must be between 100 and 50,000")
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    make_sample(args.rows, args.seed).to_csv(path, index=False)
    print(f"Wrote {args.rows:,} synthetic rows to {path}")
    print("Synthetic data only: do not present it as real customer or bank data.")


if __name__ == "__main__":
    main()
