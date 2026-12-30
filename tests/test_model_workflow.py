from io import BytesIO
from typing import Any

import numpy as np
import pandas as pd
from openpyxl import load_workbook

from bankpropensity.modeling.explain import explain_record
from bankpropensity.modeling.exports import csv_bytes, metrics_xlsx_bytes
from bankpropensity.modeling.metrics import (
    classification_metrics,
    select_cost_threshold,
    select_f1_threshold,
)
from bankpropensity.modeling.preprocessing import _date_to_days
from bankpropensity.modeling.trainer import score_frame, train_models
from bankpropensity.reporting import build_decision_report
from bankpropensity.storage import Storage, new_id


def make_frame(rows=420, seed=42):
    rng = np.random.default_rng(seed)
    age = rng.integers(20, 70, rows)
    balance = rng.normal(1800, 1200, rows)
    job = rng.choice(["admin", "services", "retired", "technician"], rows)
    contact = rng.choice(["cellular", "telephone"], rows)

    logit = (
        -1.8
        + 0.025 * (age - 40)
        + 0.0005 * balance
        + 0.65 * (job == "retired")
        + 0.25 * (contact == "cellular")
    )

    probability = 1 / (1 + np.exp(-logit))
    target = np.where(rng.random(rows) < probability, "yes", "no")

    frame = pd.DataFrame(
        {
            "age": age,
            "balance": balance.round(2),
            "job": job,
            "contact": contact,
            "subscribed": target,
        }
    )

    frame.loc[rng.random(rows) < 0.03, "balance"] = np.nan
    return frame


def test_tree_explanation_accepts_numeric_strings_from_browser_form():
    from sklearn.ensemble import RandomForestClassifier

    from bankpropensity.modeling.preprocessing import build_preprocessor, reference_values

    frame = make_frame(rows=180, seed=2026)
    features = frame.drop(columns=["subscribed"])
    labels = (frame["subscribed"] == "yes").astype(int).to_numpy()
    preprocessor, numeric, categorical = build_preprocessor(features)
    transformed = preprocessor.fit_transform(features)
    estimator = RandomForestClassifier(n_estimators=25, random_state=42)
    estimator.fit(transformed, labels)

    reference = features.dropna().iloc[0]
    record = {
        str(column): str(value)
        for column, value in reference.items()
    }
    bundle = {
        "task_type": "binary_classification",
        "input_columns": [str(column) for column in features.columns],
        "numeric_columns": numeric,
        "categorical_columns": categorical,
        "boolean_columns": [],
        "date_columns": [],
        "preprocessor": preprocessor,
        "estimators": {"Random Forest": estimator},
        "champion_name": "Random Forest",
        "thresholds": {"Random Forest": 0.5},
        "positive_label": "yes",
        "negative_label": "no",
        "reference_values": reference_values(features),
    }

    # HTML form submissions provide numeric inputs as strings. The nonlinear
    # explanation path must still replace them with numeric reference medians.
    explanation = explain_record(bundle, record)

    assert np.isfinite(explanation["probability"])
    assert 0.0 <= explanation["probability"] <= 1.0
    assert explanation["impacts"]
    assert explanation["explanation_type"].startswith(
        "One-feature-at-a-time sensitivity"
    )


def test_threshold_selection_returns_valid_cutoff():
    y = np.array([0, 0, 1, 1, 1, 0])
    probabilities = np.array([0.1, 0.2, 0.65, 0.8, 0.9, 0.3])

    threshold = select_f1_threshold(y, probabilities)

    assert 0.05 <= threshold <= 0.95

    metrics = classification_metrics(y, probabilities, threshold)

    assert 0 <= metrics["f1"] <= 1
    assert set(metrics["confusion_matrix"]) == {"tn", "fp", "fn", "tp"}


def test_train_compare_and_score_full_workflow():
    frame = make_frame()

    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        test_size=0.2,
        scratch_epochs=300,
        rf_estimators=25,
    )

    assert len(bundle["estimators"]) == 5
    assert "Logistic Regression (balanced)" in bundle["estimators"]
    assert "Logistic Regression (random oversampled)" in bundle["estimators"]
    assert bundle["imbalance_handling"]["applied"] is True
    assert bundle["imbalance_handling"]["validation_test_resampled"] is False
    assert bundle["champion_name"] in bundle["estimators"]
    assert bundle["champion_test_metrics"]["roc_auc"] is not None
    assert len(bundle["dataset_fingerprint"]["sha256"]) == 64
    assert len(bundle["dataset_fingerprint"]["schema_sha256"]) == 64
    assert len(bundle["reproducibility"]["run_fingerprint_sha256"]) == 64
    assert bundle["model_card"]["model"]["task_type"] == "binary_classification"
    assert bundle["model_card"]["data"]["labelled_rows_used"] == len(frame)
    assert bundle["model_card"]["review_status"] == "not_independently_reviewed"
    assert (
        bundle["model_card"]["methodology"]["class_imbalance_handling"]["method"]
        == bundle["imbalance_handling"]["method"]
    )

    assert bundle["split"]["train_rows"] + bundle["split"]["validation_rows"] + bundle["split"][
        "test_rows"
    ] == len(frame)

    new_customers = frame.drop(columns=["subscribed"]).head(7).copy()

    scored = score_frame(bundle, new_customers)

    assert len(scored) == 7
    assert scored["propensity_probability"].between(0, 1).all()
    assert "predicted_class" in scored.columns

    # Explicitly construct string-keyed features for explain_record().
    record: dict[str, Any] = {str(column): value for column, value in new_customers.iloc[0].items()}

    explanation = explain_record(bundle, record)

    assert 0 <= explanation["probability"] <= 1
    assert explanation["impacts"]
    assert explanation["caveat"]


def test_training_rejects_invalid_target_and_small_class():
    frame = make_frame(100)
    frame["subscribed"] = "yes"

    try:
        train_models(
            frame,
            "subscribed",
            "yes",
            scratch_epochs=200,
            rf_estimators=25,
        )
    except ValueError as exc:
        assert "exactly two classes" in str(exc) or "both classes" in str(exc)
    else:
        raise AssertionError("Expected invalid target to be rejected")


def test_csv_export_neutralises_formula_injection_strings():
    frame = pd.DataFrame(
        {
            "customer_note": [
                "=HYPERLINK('x')",
                "normal",
                "+CMD()",
            ]
        }
    )

    text = csv_bytes(frame).decode("utf-8-sig")

    assert "'=HYPERLINK" in text
    assert "'+CMD()" in text


def test_model_bundle_survives_persistence_round_trip(tmp_path):
    frame = make_frame()

    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        scratch_epochs=250,
        rf_estimators=25,
    )

    signing_key = "test-artifact-signing-key-with-at-least-32-chars"
    store = Storage(tmp_path, signing_key=signing_key)
    run_id = new_id()

    store.save_model(
        run_id,
        bundle,
        {
            "champion_name": bundle["champion_name"],
            "created_at": bundle["created_at"],
        },
        organization_id="org-test-1",
    )

    restored = store.load_model(run_id, organization_id="org-test-1", require_signature=True)

    scored = score_frame(
        restored,
        frame.drop(columns=["subscribed"]).head(2),
    )

    assert scored["propensity_probability"].between(0, 1).all()


def test_xlsx_and_pdf_reports_are_generated():
    frame = make_frame()

    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        scratch_epochs=250,
        rf_estimators=25,
    )

    bundle["importance_by_model"] = bundle["importance_by_model"]

    workbook = metrics_xlsx_bytes(bundle)

    report = build_decision_report(
        {
            "filename": "synthetic.csv",
            "created_at": bundle["created_at"],
        },
        bundle,
    )

    assert workbook[:2] == b"PK"
    assert report.startswith(b"%PDF-")




def test_grouped_categorical_importance_has_no_single_signed_direction():
    bundle = train_models(
        make_frame(),
        "subscribed",
        "yes",
        scratch_epochs=250,
        rf_estimators=25,
    )

    for model_name in (
        "Logistic Regression (from scratch)",
        "Logistic Regression (reference)",
    ):
        items = bundle["importance_by_model"][model_name]
        categorical = [item for item in items if item["feature_kind"] == "categorical"]
        numeric = [item for item in items if item["feature_kind"] == "numeric"]

        assert categorical
        assert numeric
        assert all(item["signed_weight"] is None for item in categorical)
        assert all(item["direction"] == "not_applicable" for item in categorical)
        assert all(item["signed_weight"] is not None for item in numeric)
        assert all(item["direction"] in {"positive", "negative", "neutral"} for item in numeric)


def test_metrics_workbook_has_readable_tables_and_correct_feature_direction_labels():
    bundle = train_models(
        make_frame(),
        "subscribed",
        "yes",
        scratch_epochs=250,
        rf_estimators=25,
    )
    payload = metrics_xlsx_bytes(bundle, {"filename": "synthetic-campaign.csv"})
    workbook = load_workbook(BytesIO(payload), data_only=False)

    assert workbook.sheetnames == ["Test metrics", "Feature importance", "Data split"]

    metrics = workbook["Test metrics"]
    assert metrics["A1"].value == "BankPropensity AI — Model validation workbook"
    assert metrics["B5"].value == "subscribed"
    assert metrics["B4"].value == "synthetic-campaign.csv"
    assert metrics["D14"].value == "Balanced accuracy"
    assert metrics.freeze_panes == "B15"
    assert metrics["C15"].number_format == "0.000"
    assert metrics["B15"].number_format == "0.0000"
    assert "TestMetricsTable" in metrics.tables

    features = workbook["Feature importance"]
    assert features["A1"].value == "Grouped feature importance"
    assert features.freeze_panes == "B8"
    assert "FeatureImportanceTable" in features.tables
    header = {features.cell(7, col).value: col for col in range(1, 7)}
    assert header["Signed coefficient (standardized)"] == 5
    assert header["Direction / interpretation"] == 6

    target_model = "Logistic Regression (reference)"
    feature_rows = {
        (
            features.cell(row, header["Model"]).value,
            features.cell(row, header["Feature"]).value,
        ): row
        for row in range(8, features.max_row + 1)
    }
    job_row = feature_rows[(target_model, "job")]
    age_row = feature_rows[(target_model, "age")]
    assert features.cell(job_row, header["Signed coefficient (standardized)"]).value is None
    assert features.cell(job_row, header["Direction / interpretation"]).value.startswith(
        "Not applicable"
    )
    assert features.cell(age_row, header["Signed coefficient (standardized)"]).value is not None
    assert "standardized value" in features.cell(
        age_row, header["Direction / interpretation"]
    ).value
    assert features.cell(8, header["Share of model importance (%)"]).number_format == '0.0"%"'

    # Older persisted bundles may contain a misleading summed sign for one-hot
    # categorical predictors. The exporter must derive the safe display from the
    # stored original feature schema rather than trusting that legacy field.
    legacy_bundle = dict(bundle)
    legacy_importance = {
        model_name: [dict(item) for item in items]
        for model_name, items in bundle["importance_by_model"].items()
    }
    for item in legacy_importance[target_model]:
        if item["feature"] == "job":
            item.pop("feature_kind", None)
            item["signed_weight"] = -0.42
            item["direction"] = "negative"
    legacy_bundle["importance_by_model"] = legacy_importance
    legacy_workbook = load_workbook(
        BytesIO(metrics_xlsx_bytes(legacy_bundle)), data_only=False
    )
    legacy_features = legacy_workbook["Feature importance"]
    legacy_job_row = next(
        row
        for row in range(8, legacy_features.max_row + 1)
        if legacy_features.cell(row, 1).value == target_model
        and legacy_features.cell(row, 2).value == "job"
    )
    assert legacy_features.cell(legacy_job_row, 5).value is None
    assert legacy_features.cell(legacy_job_row, 6).value.startswith("Not applicable")
    legacy_workbook.close()

    split = workbook["Data split"]
    assert split["A1"].value == "Dataset split and class prevalence"
    assert split.freeze_panes == "B12"
    assert "DataSplitTable" in split.tables
    assert split["E12"].number_format == "0.0%"

    workbook.close()


def test_secondary_outcome_fields_are_excluded_by_default_but_can_be_explicitly_included():
    frame = make_frame(520)
    rng = np.random.default_rng(9)
    frame["housing_loan"] = np.where(rng.random(len(frame)) < 0.5, "yes", "no")

    default_bundle = train_models(
        frame,
        "housing_loan",
        "yes",
        test_size=0.2,
        scratch_epochs=250,
        rf_estimators=25,
    )
    assert "subscribed" not in default_bundle["input_columns"]
    assert "subscribed" in default_bundle["excluded_secondary_outcome_columns"]

    # The UI exposes the field unchecked by default; an explicit user selection is
    # respected after the user verifies that it is available at scoring time.
    selected_bundle = train_models(
        frame,
        "housing_loan",
        "yes",
        test_size=0.2,
        scratch_epochs=250,
        rf_estimators=25,
        include_columns=["age", "balance", "job", "contact", "subscribed"],
    )
    assert "subscribed" in selected_bundle["input_columns"]
    assert "subscribed" in selected_bundle["explicitly_included_secondary_outcome_columns"]

    scored = score_frame(
        selected_bundle,
        frame.drop(columns=["housing_loan"]).head(3),
    )
    assert scored["propensity_probability"].between(0, 1).all()


def test_post_contact_fields_are_excluded_from_precontact_predictors():
    frame = make_frame(520)
    frame['duration'] = np.arange(len(frame), dtype=float) + 1
    frame['call_duration'] = frame['duration'] * 2
    frame['result_after_call'] = np.where(
        frame['subscribed'] == 'yes', 'positive', 'negative'
    )
    bundle = train_models(
        frame, 'subscribed', 'yes', scratch_epochs=250, rf_estimators=25
    )
    assert 'duration' not in bundle['input_columns']
    assert 'call_duration' not in bundle['input_columns']
    assert 'result_after_call' not in bundle['input_columns']
    assert set(bundle['excluded_post_outcome_columns']) == {
        'duration', 'call_duration', 'result_after_call'
    }


def test_subscription_target_is_not_excluded_as_a_predictor_label():
    frame = make_frame(420)

    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        test_size=0.2,
        scratch_epochs=250,
        rf_estimators=25,
    )

    assert bundle["excluded_outcome_columns"] == []
    assert "subscribed" not in bundle["input_columns"]


def test_training_excludes_identifier_fields_and_parses_date_fields():
    frame = make_frame(520)
    frame["customer_id"] = [f"C-{index:05d}" for index in range(len(frame))]
    frame["signup_date"] = (
        pd.date_range("2022-01-01", periods=len(frame), freq="D").astype(str)
    )

    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        scratch_epochs=250,
        rf_estimators=25,
    )

    assert "customer_id" not in bundle["input_columns"]
    assert "customer_id" in bundle["excluded_identifier_columns"]
    assert "signup_date" in bundle["input_columns"]
    assert bundle["date_columns"] == ["signup_date"]
    assert "signup_date" in bundle["numeric_columns"]
    assert "signup_date" not in bundle["categorical_columns"]
    assert next(
        field for field in bundle["feature_schema"] if field["name"] == "signup_date"
    )["kind"] == "date"

    scoring_frame = frame.drop(columns=["subscribed"]).head(8)
    scored = score_frame(bundle, scoring_frame)
    assert len(scored) == 8
    assert scored["propensity_probability"].between(0, 1).all()

    record = {str(column): value for column, value in scoring_frame.iloc[0].items()}
    explanation = explain_record(bundle, record)
    assert all(item["feature"] != "customer_id" for item in explanation["impacts"])

def test_cost_threshold_uses_explicit_validation_error_costs():
    y = np.array([0, 0, 0, 1, 1, 1])
    probabilities = np.array([0.2, 0.4, 0.7, 0.3, 0.6, 0.9])
    low_false_positive_cost = select_cost_threshold(
        y, probabilities, false_positive_cost=1, false_negative_cost=20
    )
    high_false_positive_cost = select_cost_threshold(
        y, probabilities, false_positive_cost=20, false_negative_cost=1
    )
    assert 0.01 <= low_false_positive_cost <= 1.0
    assert 0.01 <= high_false_positive_cost <= 1.0
    assert low_false_positive_cost <= high_false_positive_cost


def test_expected_cost_threshold_can_choose_all_negative_for_exact_one_scores():
    y = np.array([0, 1, 1])
    probabilities = np.array([1.0, 1.0, 1.0])
    threshold = select_cost_threshold(
        y,
        probabilities,
        false_positive_cost=1.0,
        false_negative_cost=0.0,
    )
    assert threshold > 1.0
    assert not np.any(probabilities >= threshold)


def test_date_parser_handles_mixed_formats_and_numeric_timestamp_units():
    values = pd.Series(
        [
            "2024-01-01",
            "01/02/2024",
            "20240103",
            "1704326400",
            "1704412800000",
            None,
        ]
    )
    parsed = _date_to_days(values)
    assert parsed.iloc[:5].notna().all()
    assert pd.isna(parsed.iloc[5])
    assert parsed.iloc[0] < parsed.iloc[2] < parsed.iloc[3]


def test_chronological_split_uses_non_overlapping_time_windows():
    frame = make_frame(600)
    frame["signup_date"] = pd.date_range("2020-01-01", periods=len(frame), freq="D").astype(str)
    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        scratch_epochs=250,
        rf_estimators=25,
        split_strategy="time",
        time_column="signup_date",
    )
    assert bundle["split"]["method"] == "time"
    assert "signup_date" in bundle["input_columns"]
    assert "Chronological split" in bundle["validation_assumptions"]


def test_group_split_keeps_customer_records_in_one_partition():
    frame = make_frame(600)
    frame["customer_id"] = [f"customer-{index // 2:04d}" for index in range(len(frame))]
    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        scratch_epochs=250,
        rf_estimators=25,
        split_strategy="group",
        group_column="customer_id",
    )
    assert bundle["split"]["method"] == "group"
    assert "customer_id" not in bundle["input_columns"]
    assert "customer_id" in bundle["excluded_group_columns"]


def test_subgroup_diagnostics_exclude_subgroup_from_predictors():
    frame = make_frame(600)
    rng = np.random.default_rng(33)
    frame["region"] = rng.choice(["north", "south", "west"], size=len(frame))
    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        scratch_epochs=250,
        rf_estimators=25,
        threshold_objective="expected_cost",
        false_positive_cost=1,
        false_negative_cost=4,
        subgroup_column="region",
    )
    assert "region" not in bundle["input_columns"]
    assert bundle["threshold_objective"] == "expected_cost"
    assert bundle["subgroup_column"] == "region"
    assert len(bundle["subgroup_metrics"]) == 3
    assert all(item["rows"] >= 20 for item in bundle["subgroup_metrics"])


def test_classification_metrics_include_reliability_diagnostics():
    y = np.array([0, 0, 1, 1, 1, 0, 1, 0])
    probabilities = np.array([0.1, 0.2, 0.75, 0.8, 0.6, 0.3, 0.9, 0.4])
    result = classification_metrics(y, probabilities, threshold=0.5)
    assert 0 <= result["expected_calibration_error"] <= 1
    assert result["calibration_bin_count"] == 10
    assert result["calibration_bins"]
    assert sum(item["count"] for item in result["calibration_bins"]) == len(y)



def test_large_training_uses_stratified_fit_sample_and_keeps_holdouts_complete():
    frame = make_frame(420, seed=17)
    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        test_size=0.2,
        scratch_epochs=200,
        rf_estimators=25,
        max_fit_rows=200,
    )

    sample = bundle["training_sample"]
    assert sample["sampled"] is True
    assert sample["fit_rows"] == 200
    assert sample["available_train_rows"] == bundle["split"]["train_rows"]
    assert sample["fit_fraction"] < 1.0
    total_partition_rows = sum(
        bundle["split"][key] for key in ("train_rows", "validation_rows", "test_rows")
    )
    assert total_partition_rows == len(frame)
    assert bundle["champion_test_metrics"]["roc_auc"] is not None


def test_binary_training_omits_missing_or_blank_target_rows_and_reports_coverage():
    frame = make_frame(520, seed=67)
    frame.loc[[0, 5, 10, 15, 20, 25, 30, 35], "subscribed"] = None
    frame.loc[[40, 45, 50], "subscribed"] = "   "

    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        scratch_epochs=200,
        rf_estimators=25,
    )

    assert bundle["row_count"] == 520
    assert bundle["target_rows_used"] == 509
    assert bundle["target_rows_dropped"] == 11
    assert (
        bundle["split"]["train_rows"]
        + bundle["split"]["validation_rows"]
        + bundle["split"]["test_rows"]
        == 509
    )
    assert bundle["target_counts"]["yes"] + bundle["target_counts"]["no"] == 509


def test_dataset_fingerprint_is_stable_and_changes_when_data_changes():
    from bankpropensity.modeling.governance import dataset_fingerprint

    frame = make_frame(rows=120, seed=113)
    first = dataset_fingerprint(frame)
    second = dataset_fingerprint(frame.copy(deep=True))
    changed = frame.copy(deep=True)
    changed.loc[0, "balance"] = 123456.0
    third = dataset_fingerprint(changed)

    assert first["sha256"] == second["sha256"]
    assert first["schema_sha256"] == second["schema_sha256"]
    assert first["sha256"] != third["sha256"]


def test_model_card_discloses_validation_design_and_non_causal_limitations():
    frame = make_frame(rows=180, seed=211)
    bundle = train_models(frame, "subscribed", "yes", scratch_epochs=200, rf_estimators=25)
    card = bundle["model_card"]
    assert card["methodology"]["validation_strategy"] == "random"
    assert card["methodology"]["test_rows"] == bundle["split"]["test_rows"]
    assert (
        card["reproducibility"]["dataset_fingerprint_sha256"]
        == bundle["dataset_fingerprint"]["sha256"]
    )
    assert any("causal" in item.lower() for item in card["limitations"])
    assert card["lineage"]["parent_model_run_id"] is None



def test_training_bundle_contains_drift_reference_and_detects_feature_shift():
    from bankpropensity.modeling.monitoring import analyze_model_drift

    frame = make_frame(rows=360, seed=602)
    bundle = train_models(
        frame, "subscribed", "yes", scratch_epochs=200, rf_estimators=25
    )
    assert bundle["drift_reference"]["version"] == 1
    assert bundle["drift_reference"]["reference_rows"] == bundle["split"]["train_rows"]

    comparison = frame.drop(columns=["subscribed"]).copy()
    comparison["balance"] = comparison["balance"].fillna(0.0) + 20_000.0
    report = analyze_model_drift(bundle, comparison)

    assert report["drift"]["summary"]["features_compared"] > 0
    assert report["performance"]["labels_available"] is False
    assert "cannot be measured" in report["performance_note"].lower()


def test_drift_check_evaluates_performance_only_when_valid_target_labels_are_present():
    from bankpropensity.modeling.monitoring import analyze_model_drift

    frame = make_frame(rows=360, seed=603)
    bundle = train_models(
        frame, "subscribed", "yes", scratch_epochs=200, rf_estimators=25
    )
    report = analyze_model_drift(bundle, frame)

    assert report["performance"]["labels_available"] is True
    assert report["performance"]["evaluation_available"] is True
    assert report["performance"]["rows_used"] == len(frame)
    assert "roc_auc" in report["performance"]["current_metrics"]


def test_binary_training_compares_unweighted_and_balanced_logistic_regression():
    frame = make_frame(rows=500, seed=712)
    bundle = train_models(
        frame, "subscribed", "yes", scratch_epochs=200, rf_estimators=25
    )
    assert "Logistic Regression (reference)" in bundle["validation_metrics"]
    assert "Logistic Regression (balanced)" in bundle["validation_metrics"]
    assert "Logistic Regression (random oversampled)" in bundle["validation_metrics"]
    assert bundle["validation_metrics"]["Logistic Regression (balanced)"]["roc_auc"] is not None
    assert bundle["test_metrics"]["Logistic Regression (balanced)"]["recall"] is not None



def test_categorical_drift_reports_levels_outside_top_fifty_as_a_pooled_signal():
    from bankpropensity.modeling.monitoring import (
        build_feature_drift_reference,
        compare_feature_drift,
    )

    training = pd.DataFrame({
        "segment": (
            [f"group-{index:02d}" for index in range(50) for _ in range(10)]
            + [f"group-{index:02d}" for index in range(50, 60)]
        )
    })
    reference = build_feature_drift_reference(training)
    comparison = pd.DataFrame(
        {"segment": ["group-59", "new-group", "group-01", "new-group"]}
    )
    result = compare_feature_drift(reference, comparison)
    item = result["features"][0]

    assert "outside_top50_training_levels_pct" in item
    assert item["outside_top50_training_levels_pct"] == 75.0
    assert "unseen_category_pct" not in item


def test_random_oversampling_is_confined_to_training_fit_partition():
    frame = make_frame(rows=900, seed=2041)
    rng = np.random.default_rng(2041)
    labels = np.where(rng.random(len(frame)) < 0.05, "yes", "no")
    frame["subscribed"] = labels

    bundle = train_models(
        frame,
        "subscribed",
        "yes",
        test_size=0.2,
        scratch_epochs=200,
        rf_estimators=25,
        random_state=2041,
    )
    handling = bundle["imbalance_handling"]

    assert handling["method"] == "random_oversampling_with_replacement"
    assert handling["applied"] is True
    assert handling["scope"] == "training_fit_partition_only"
    assert handling["validation_test_resampled"] is False
    assert handling["training_fit_rows_after"] > handling["training_fit_rows_before"]
    assert (
        handling["training_fit_class_counts_after"]["yes"]
        == handling["training_fit_class_counts_after"]["no"]
    )
    assert bundle["split"]["validation_rows"] > 0
    assert bundle["split"]["test_rows"] > 0
    assert "Logistic Regression (random oversampled)" in bundle["validation_metrics"]
    assert "Logistic Regression (random oversampled)" in bundle["test_metrics"]

