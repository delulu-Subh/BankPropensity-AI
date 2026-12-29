from datetime import date, timedelta

import numpy as np
import pandas as pd


def test_numeric_profile_includes_robust_distribution_zero_and_sign_diagnostics():
    from bankpropensity.data.profiling import profile_dataset

    amount = [0.0] * 20 + [10.0 + index for index in range(70)] + [-25.0] * 10
    profile = profile_dataset(pd.DataFrame({"transaction_amount": amount}))
    item = next(
        column
        for column in profile["columns"]
        if column["name"] == "transaction_amount"
    )

    assert item["semantic_type"] == "amount_or_value"
    assert item["summary"]["zero_pct"] == 20.0
    assert item["summary"]["negative_pct"] == 10.0
    assert item["summary"]["p05"] is not None
    assert item["summary"]["q1"] is not None
    assert item["summary"]["q3"] is not None
    assert item["summary"]["p95"] is not None
    assert item["summary"]["iqr_outlier_pct"] >= 0
    assert item["summary"]["distribution_sample_rows"] == 100


def test_business_insights_flag_negative_zero_heavy_and_skewed_amount_metrics():
    from bankpropensity.data.profiling import profile_dataset

    amount = [0.0] * 30 + [12.0] * 55 + [80.0] * 5 + [1_000.0] * 5 + [-15.0] * 5
    frame = pd.DataFrame(
        {
            "transaction_amount": amount,
            "event_type": ["purchase"] * 80 + ["refund"] * 20,
            "record_number": np.arange(100),
        }
    )
    profile = profile_dataset(frame)
    titles = {item["title"] for item in profile["insights"]}

    assert "Negative values appear in transaction_amount" in titles
    assert "transaction_amount contains many zero values" in titles
    assert any(
        item["category"] == "Distribution"
        and "transaction_amount" in item["title"]
        for item in profile["insights"]
    )


def test_category_concentration_and_rare_category_tail_are_detected_without_labels():
    from bankpropensity.data.profiling import profile_dataset

    categories = ["main-group"] * 90 + [f"private-class-{index}" for index in range(10)]
    profile = profile_dataset(pd.DataFrame({"channel": categories}))
    item = next(column for column in profile["columns"] if column["name"] == "channel")
    titles = {finding["title"] for finding in profile["insights"]}

    assert item["category_summary"]["dominant_share_pct"] == 90.0
    assert item["category_summary"]["rare_category_count"] == 10
    assert item["category_summary"]["rare_record_pct"] == 10.0
    assert "channel is concentrated in one category" in titles
    assert "channel has a long tail of rare categories" in titles
    assert "main-group" not in str(profile)
    assert "private-class-0" not in str(profile)


def test_relationship_and_segment_insights_use_only_aggregate_comparisons():
    from bankpropensity.data.profiling import profile_dataset

    rng = np.random.default_rng(51)
    groups = np.repeat(["north", "central", "south"], 60)
    base = np.repeat([25.0, 150.0, 900.0], 60)
    amount = base + rng.normal(0.0, 2.0, len(base))
    frame = pd.DataFrame(
        {
            "region": groups,
            "monthly_spend": amount,
            "sales_value": amount * 2.5 + rng.normal(0.0, 1.0, len(base)),
            "customer_id": [f"C-{index:04d}" for index in range(len(base))],
        }
    )
    profile = profile_dataset(frame)

    relationship = [
        finding for finding in profile["insights"]
        if finding["category"] == "Relationships"
    ]
    segment = [
        finding for finding in profile["insights"]
        if finding["category"] == "Segment comparison"
    ]

    assert relationship
    assert any(
        "monthly_spend" in item["title"] or "sales_value" in item["title"]
        for item in relationship
    )
    assert segment
    assert all("north" not in str(item) and "south" not in str(item) for item in segment)



def test_categorical_associations_use_cramers_v_without_storing_category_labels():
    from bankpropensity.data.profiling import profile_dataset

    rng = np.random.default_rng(811)
    records = 600
    program = np.repeat(["science", "arts", "business"], records // 3)
    mode = np.where(
        program == "science",
        rng.choice(["lab", "online"], records, p=[0.95, 0.05]),
        np.where(
            program == "arts",
            rng.choice(["studio", "online"], records, p=[0.95, 0.05]),
            rng.choice(["online", "studio"], records, p=[0.95, 0.05]),
        ),
    )
    frame = pd.DataFrame(
        {
            "program": program,
            "study_mode": mode,
            "random_group": rng.choice(["alpha", "beta", "gamma"], records),
        }
    )
    profile = profile_dataset(frame)
    findings = [
        item for item in profile["insights"]
        if item["category"] == "Relationships"
        and "program" in item["title"]
        and "study_mode" in item["title"]
    ]

    assert findings
    assert "Cramer's V" in findings[0]["detail"]
    assert "science" not in str(findings[0])
    assert "lab" not in str(findings[0])
    assert "business" not in str(findings[0])



def test_date_insights_report_coverage_order_and_repeated_timestamps():
    from bankpropensity.data.profiling import profile_dataset

    days = [date(2024, 1, 1) + timedelta(days=index) for index in range(60)]
    rng = np.random.default_rng(33)
    days = [days[index] for index in rng.permutation(len(days))]
    days.extend(days[:10])
    frame = pd.DataFrame(
        {
            "event_date": [item.isoformat() for item in days],
            "orders_count": np.arange(len(days)),
        }
    )
    profile = profile_dataset(frame)
    item = next(column for column in profile["columns"] if column["name"] == "event_date")
    titles = {finding["title"] for finding in profile["insights"]}

    assert item["date_summary"]["start"] == "2024-01-01"
    assert item["date_summary"]["end"] == "2024-02-29"
    assert item["date_summary"]["span_days"] == 59.0
    assert item["date_summary"]["in_order_pct"] < 90.0
    assert item["date_summary"]["duplicate_date_pct"] > 10.0
    assert any("spans multiple time periods" in title for title in titles)
    assert any("not ordered by event_date" in title for title in titles)
    assert any("repeats across records" in title for title in titles)


def test_numeric_looking_text_is_identified_without_automatic_type_conversion():
    from bankpropensity.data.profiling import profile_dataset

    frame = pd.DataFrame(
        {
            "service_fee": [f"{index / 10:.1f}" for index in range(100)],
            "group_name": ["a", "b"] * 50,
        }
    )
    profile = profile_dataset(frame)

    assert "service_fee" in profile["numeric_columns"]
    assert "service_fee" not in profile["categorical_columns"]
    assert isinstance(frame["service_fee"].iloc[0], str)  # source values remain text
    assert any(
        item["category"] == "Schema interpretation"
        and "service_fee" in item["title"]
        for item in profile["insights"]
    )


def test_sensitive_and_identifier_statistics_are_suppressed_and_category_labels_are_not_saved():
    from bankpropensity.data.profiling import profile_dataset

    frame = pd.DataFrame(
        {
            "customer_id": [f"private-id-{index:03d}" for index in range(60)],
            "age": np.arange(20, 80),
            "segment": [f"private-segment-{index % 5}" for index in range(60)],
            "balance": np.arange(60, dtype=float),
        }
    )
    profile = profile_dataset(frame)
    by_name = {item["name"]: item for item in profile["columns"]}

    assert by_name["customer_id"].get("summary") is None
    assert by_name["age"].get("summary") is None
    assert by_name["age"]["semantic_type"] == "suppressed"
    descriptive_profile = {
        "columns": profile["columns"],
        "insights": profile["insights"],
    }
    assert "private-id-000" not in str(descriptive_profile)
    assert "private-segment-0" not in str(descriptive_profile)


def test_large_profile_uses_fixed_reproducible_sample_capped_at_five_thousand_rows():
    from bankpropensity.data.profiling import profile_dataset

    rng = np.random.default_rng(91)
    rows = 6_500
    amount = rng.lognormal(mean=3.0, sigma=0.7, size=rows)
    frame = pd.DataFrame(
        {
            "monthly_spend": amount,
            "sales_value": amount * 3.0 + rng.normal(0, 2, rows),
            "region": np.where(np.arange(rows) % 3 == 0, "north", "other"),
        }
    )

    first = profile_dataset(frame)
    second = profile_dataset(frame)

    assert first["statistical_context"] == {
        "analysis_sample_rows": 5_000,
        "sample_row_limit": 5_000,
        "sample_seed": 23,
        "sample_method": "fixed_seed_random_sample",
        "findings_are_descriptive": True,
    }
    assert first["insights"] == second["insights"]
    assert first["columns"] == second["columns"]


def test_profile_handles_all_missing_and_constant_numeric_fields_without_crashing():
    from bankpropensity.data.profiling import profile_dataset

    profile = profile_dataset(
        pd.DataFrame(
            {
                "empty_measure": pd.Series([np.nan] * 40, dtype="float64"),
                "constant_measure": [5.0] * 40,
                "status": ["open"] * 20 + ["closed"] * 20,
            }
        )
    )
    by_name = {item["name"]: item for item in profile["columns"]}

    assert by_name["empty_measure"]["summary"] is None
    assert by_name["constant_measure"]["summary"]["zero_pct"] == 0.0
    assert profile["statistical_context"]["sample_method"] == "full_dataset"


def test_analysis_plan_recommends_supervised_and_target_free_workflows_without_leaking_values():
    from bankpropensity.data.profiling import profile_dataset

    rows = 120
    frame = pd.DataFrame(
        {
            "customer_id": [f"private-id-{index}" for index in range(rows)],
            "age": np.arange(rows) + 18,
            "balance": np.linspace(100.0, 5_000.0, rows),
            "segment": ["private-a" if index % 2 else "private-b" for index in range(rows)],
            "duration": np.arange(rows) + 20,
            "subscribed": ["yes" if index % 5 == 0 else "no" for index in range(rows)],
        }
    )

    profile = profile_dataset(frame)
    workflows = {
        item["key"]: item
        for item in profile["analysis_plan"]["workflows"]
    }

    assert profile["analysis_plan"]["recommended_workflow"] == "supervised"
    assert workflows["supervised"]["status"] == "recommended"
    assert workflows["clustering"]["status"] == "recommended"
    assert workflows["anomaly"]["status"] == "recommended"
    assert workflows["forecast"]["status"] == "unavailable"
    assert "duration" not in str(profile["analysis_plan"])
    assert "private-id-0" not in str(profile["analysis_plan"])
    assert profile["analysis_plan"]["requires_user_confirmation"] is False
    assert profile["analysis_plan"]["execution_is_automatic"] is True


def test_analysis_plan_recommends_forecasting_for_sufficient_date_and_numeric_history():
    from datetime import date, timedelta

    from bankpropensity.data.profiling import profile_dataset

    start = date(2024, 1, 1)
    frame = pd.DataFrame(
        {
            "event_date": [
                (start + timedelta(days=index)).isoformat()
                for index in range(90)
            ],
            "sales_value": np.linspace(100.0, 1_000.0, 90),
            "region": ["north", "south", "west"] * 30,
        }
    )

    profile = profile_dataset(frame)
    workflows = {
        item["key"]: item
        for item in profile["analysis_plan"]["workflows"]
    }

    assert workflows["forecast"]["status"] == "recommended"
    assert "aggregated periods" in workflows["forecast"]["reason"]
    assert profile["analysis_plan"]["requires_user_confirmation"] is False
    assert profile["analysis_plan"]["execution_is_automatic"] is True


def test_analysis_plan_marks_small_constant_datasets_unavailable():
    from bankpropensity.data.profiling import profile_dataset

    profile = profile_dataset(
        pd.DataFrame(
            {
                "constant_a": [1.0] * 8,
                "constant_b": ["same"] * 8,
            }
        )
    )
    workflows = {
        item["key"]: item
        for item in profile["analysis_plan"]["workflows"]
    }

    assert workflows["clustering"]["status"] == "unavailable"
    assert workflows["anomaly"]["status"] == "unavailable"
    assert workflows["forecast"]["status"] == "unavailable"


def test_profile_excludes_plausible_secondary_outcomes_but_keeps_continuous_measures():
    from bankpropensity.data.profiling import profile_dataset

    rows = 120
    profile = profile_dataset(
        pd.DataFrame(
            {
                "account_age": np.arange(rows) + 18,
                "subscribed": np.where(np.arange(rows) % 5 == 0, "yes", "no"),
                "churn": np.where(np.arange(rows) % 3 == 0, "yes", "no"),
                "revenue": np.linspace(100.0, 12_000.0, rows),
            }
        )
    )
    by_name = {item["name"]: item for item in profile["columns"]}

    assert by_name["churn"]["feature_role"] == "outcome_candidate"
    assert by_name["churn"]["training_action"] == "excluded"
    assert "prediction-time availability" in by_name["churn"]["training_reason"]
    assert by_name["subscribed"]["training_action"] == "excluded"
    assert by_name["revenue"]["training_action"] == "included"
    assert profile["automl"]["recommended_target"] is None
