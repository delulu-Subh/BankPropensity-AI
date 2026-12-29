import numpy as np
import pandas as pd


def test_association_rules_report_support_confidence_and_lift_without_raw_labels():
    from bankpropensity.data.profiling import profile_dataset

    rng = np.random.default_rng(811)
    rows = 600
    program = np.repeat(["science", "arts", "business"], rows // 3)
    mode = np.where(
        program == "science",
        rng.choice(["lab", "online"], rows, p=[0.95, 0.05]),
        np.where(
            program == "arts",
            rng.choice(["studio", "online"], rows, p=[0.95, 0.05]),
            rng.choice(["online", "studio"], rows, p=[0.95, 0.05]),
        ),
    )
    frame = pd.DataFrame(
        {
            "study_program": program,
            "delivery_mode": mode,
            "random_group": rng.choice(["alpha", "beta", "gamma"], rows),
            "age": rng.integers(18, 70, rows),
            "subscribed": np.where(np.arange(rows) % 3 == 0, "yes", "no"),
        }
    )

    profile = profile_dataset(frame)
    rules = profile["association_rules"]

    assert rules
    assert any(
        "study_program" in rule["antecedent"] + rule["consequent"]
        and "delivery_mode" in rule["antecedent"] + rule["consequent"]
        for rule in rules
    )
    assert all(rule["support_pct"] > 0 for rule in rules)
    assert all(rule["confidence_pct"] >= 60.0 for rule in rules)
    assert all(rule["lift"] >= 1.15 for rule in rules)
    assert all("category_level_" in rule["antecedent"] for rule in rules)
    assert all("category_level_" in rule["consequent"] for rule in rules)
    assert "science" not in str(rules)
    assert "lab" not in str(rules)
    assert "subscribed" not in str(rules)
    assert "age" not in str(rules)


def test_free_text_diagnostics_are_aggregate_only_and_never_store_tokens():
    from bankpropensity.data.profiling import profile_dataset

    repeated_note = (
        "CONFIDENTIAL_CUSTOMER_PHRASE requested an invoice correction and "
        "asked for a follow-up appointment next week."
    )
    notes = [repeated_note for _ in range(150)]
    notes.extend(
        [
            "Please contact customer@example.test after the next billing cycle.",
            "Review https://example.test/case/123 before the support call.",
            "N/A",
            "",
        ]
    )
    frame = pd.DataFrame(
        {
            "customer_note": notes,
            "account_balance": np.linspace(100.0, 10_000.0, len(notes)),
        }
    )

    profile = profile_dataset(frame)
    summaries = profile["text_analysis"]

    assert len(summaries) == 1
    summary = summaries[0]
    assert summary["column"] == "customer_note"
    assert summary["median_characters"] > 40
    assert summary["median_tokens"] >= 5
    assert summary["distinct_text_pct"] > 0
    assert summary["placeholder_pct"] > 0
    assert summary["email_like_pct"] > 0
    assert summary["url_like_pct"] > 0
    assert summary["token_diversity_pct"] > 0
    assert "CONFIDENTIAL_CUSTOMER_PHRASE" not in str(profile)
    assert "customer@example.test" not in str(profile)
    assert "example.test/case/123" not in str(profile)


def test_association_rules_exclude_free_text_and_sensitive_or_outcome_fields():
    from bankpropensity.data.profiling import profile_dataset

    rows = 180
    frame = pd.DataFrame(
        {
            "department": ["A", "B"] * (rows // 2),
            "channel": ["online", "branch"] * (rows // 2),
            "age": np.arange(rows) + 18,
            "customer_note": [
                f"Private free text note with a unique token {index} and more words."
                for index in range(rows)
            ],
            "churn": np.where(np.arange(rows) % 4 == 0, "yes", "no"),
        }
    )

    profile = profile_dataset(frame)
    rendered_rules = str(profile["association_rules"])

    assert "age" not in rendered_rules
    assert "customer_note" not in rendered_rules
    assert "churn" not in rendered_rules
