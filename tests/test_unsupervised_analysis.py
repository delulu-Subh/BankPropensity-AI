from io import BytesIO

import numpy as np
import pandas as pd
import pytest
from openpyxl import load_workbook


def _profile(
    frame: pd.DataFrame,
    *,
    sensitive: tuple[str, ...] = ("gender",),
    identifiers: tuple[str, ...] = ("customer_id",),
    targets: tuple[str, ...] = ("outcome",),
) -> dict:
    return {
        "columns": [
            {
                "name": str(column),
                "sensitive": str(column) in sensitive,
                "identifier_like": str(column) in identifiers,
            }
            for column in frame.columns
        ],
        "identifier_columns": list(identifiers),
        "date_columns": [],
        "binary_targets": [{"name": name} for name in targets],
        "automl": {
            "target_candidates": [{"name": name} for name in targets],
        },
    }


def _segmented_frame(rows_per_segment: int = 100) -> pd.DataFrame:
    rng = np.random.default_rng(17)
    segment = np.repeat([0, 1], rows_per_segment)
    balance = np.where(
        segment == 0,
        rng.normal(500, 70, len(segment)),
        rng.normal(8_000, 600, len(segment)),
    )
    tenure = np.where(
        segment == 0,
        rng.normal(2, 0.5, len(segment)),
        rng.normal(12, 1.5, len(segment)),
    )
    region = np.where(segment == 0, "north", "south").astype(object)
    region[0] = "=HYPERLINK(\"https://invalid.example\",\"click\")"
    return pd.DataFrame(
        {
            "customer_id": [f"CUST-{index:04d}" for index in range(len(segment))],
            "balance": balance,
            "tenure": tenure,
            "region": region,
            "gender": rng.choice(["female", "male"], len(segment)),
            "outcome": np.where(segment == 0, "no", "yes"),
        }
    )


def test_kmeans_clustering_creates_profiles_and_row_level_labels():
    from bankpropensity.modeling.unsupervised import run_unsupervised_analysis

    frame = _segmented_frame()
    progress: list[int] = []
    summary, workbook_bytes = run_unsupervised_analysis(
        frame,
        method="kmeans",
        cluster_count=2,
        dataset_profile=_profile(frame),
        progress_callback=progress.append,
    )

    assert summary["method"] == "kmeans"
    assert summary["cluster_count"] == 2
    assert summary["rows_analyzed"] == len(frame)
    assert summary["feature_count"] == 3
    assert set(summary["features_used"]) == {"balance", "tenure", "region"}
    assert summary["excluded_feature_count"] >= 3
    assert summary["silhouette_score"] is not None
    assert sum(summary["cluster_sizes"].values()) == len(frame)
    assert progress == sorted(progress)
    assert progress[-1] == 100

    workbook = load_workbook(BytesIO(workbook_bytes), read_only=True, data_only=True)
    assert workbook.sheetnames == ["Overview", "Cluster Summary", "Scored Records"]
    records = workbook["Scored Records"]
    header = next(records.iter_rows(min_row=1, max_row=1, values_only=True))
    assert "bp_cluster_id" in header
    assert "customer_id" in header
    assert "gender" in header
    region_index = header.index("region")
    first_data_row = next(records.iter_rows(min_row=2, max_row=2, values_only=True))
    assert str(first_data_row[region_index]).startswith("'=")
    assert sum(1 for _ in records.iter_rows(values_only=True)) == len(frame) + 1


def test_automatic_kmeans_selection_is_bounded_and_deterministic():
    from bankpropensity.modeling.unsupervised import run_unsupervised_analysis

    frame = _segmented_frame(rows_per_segment=70)
    first, _ = run_unsupervised_analysis(
        frame,
        method="kmeans",
        dataset_profile=_profile(frame),
    )
    second, _ = run_unsupervised_analysis(
        frame,
        method="kmeans",
        dataset_profile=_profile(frame),
    )

    assert 2 <= first["cluster_count"] <= 6
    assert first["cluster_count"] == second["cluster_count"]
    assert first["silhouette_score"] == pytest.approx(second["silhouette_score"])


def test_isolation_forest_marks_outliers_and_exports_scores():
    from bankpropensity.modeling.unsupervised import run_unsupervised_analysis

    rng = np.random.default_rng(29)
    frame = pd.DataFrame(
        {
            "customer_id": [f"ID-{index}" for index in range(120)],
            "balance": np.concatenate(
                [rng.normal(1_000, 120, 115), np.array([9_000, 10_000, 11_000, 12_000, 13_000])]
            ),
            "transactions": np.concatenate(
                [rng.normal(25, 4, 115), np.array([200, 230, 260, 290, 320])]
            ),
            "gender": rng.choice(["female", "male"], 120),
            "outcome": rng.choice(["no", "yes"], 120),
        }
    )
    summary, workbook_bytes = run_unsupervised_analysis(
        frame,
        method="isolation_forest",
        contamination=0.05,
        dataset_profile=_profile(frame),
    )

    assert summary["method"] == "isolation_forest"
    assert summary["rows_analyzed"] == 120
    assert 1 <= summary["anomaly_count"] <= 20
    assert 0 < summary["anomaly_pct"] <= 20
    workbook = load_workbook(BytesIO(workbook_bytes), read_only=True, data_only=True)
    assert workbook.sheetnames == ["Overview", "Anomaly Summary", "Scored Records"]
    records = workbook["Scored Records"]
    header = next(records.iter_rows(min_row=1, max_row=1, values_only=True))
    assert "bp_anomaly_flag" in header
    assert "bp_anomaly_score" in header
    assert "bp_anomaly_percentile" in header
    assert sum(1 for _ in records.iter_rows(values_only=True)) == len(frame) + 1


def test_analysis_excludes_sensitive_identifier_and_target_columns():
    from bankpropensity.modeling.unsupervised import run_unsupervised_analysis

    frame = _segmented_frame(rows_per_segment=30)
    summary, _ = run_unsupervised_analysis(
        frame,
        method="kmeans",
        cluster_count=2,
        dataset_profile=_profile(frame),
    )

    assert "customer_id" not in summary["features_used"]
    assert "gender" not in summary["features_used"]
    assert "outcome" not in summary["features_used"]


def test_post_outcome_columns_are_excluded_and_reasons_are_reported():
    from bankpropensity.modeling.unsupervised import run_unsupervised_analysis

    frame = _segmented_frame(rows_per_segment=30)
    frame["call_duration"] = np.arange(len(frame), dtype=float)
    summary, workbook_bytes = run_unsupervised_analysis(
        frame,
        method="kmeans",
        cluster_count=2,
        dataset_profile=_profile(frame),
    )

    assert "call_duration" not in summary["features_used"]
    excluded = {
        item["column"]: item["reason"]
        for item in summary["features_excluded"]
    }
    assert excluded["call_duration"] == "post-outcome or campaign-interaction field"
    workbook = load_workbook(BytesIO(workbook_bytes), read_only=True, data_only=True)
    overview = list(workbook["Overview"].iter_rows(values_only=True))
    reason_row = next(row for row in overview if row[0] == "Exclusion reasons")
    assert "call_duration: post-outcome or campaign-interaction field" in reason_row[1]


def test_xlsx_sanitizer_removes_xml_controls_and_blocks_whitespace_prefixed_formulas():
    from bankpropensity.modeling.unsupervised import _safe_excel_value

    assert _safe_excel_value("safe\x01text") == "safetext"
    assert _safe_excel_value(" \t=1+1") == "' \t=1+1"


def test_analysis_rejects_data_with_no_eligible_features():
    from bankpropensity.modeling.unsupervised import run_unsupervised_analysis

    frame = pd.DataFrame(
        {
            "customer_id": [f"ID-{index}" for index in range(30)],
            "gender": ["female", "male"] * 15,
            "outcome": ["yes", "no"] * 15,
            "constant": [1] * 30,
        }
    )
    profile = _profile(frame)
    with pytest.raises(ValueError, match="No suitable unsupervised features"):
        run_unsupervised_analysis(
            frame,
            method="kmeans",
            cluster_count=2,
            dataset_profile=profile,
        )


@pytest.mark.parametrize(
    ("method", "rows", "options", "message"),
    [
        ("kmeans", 9, {"cluster_count": 2}, "at least 10 records"),
        ("isolation_forest", 19, {"contamination": 0.05}, "at least 20 records"),
        ("kmeans", 30, {"cluster_count": 1}, "cluster count from 2 to 12"),
        ("isolation_forest", 30, {"contamination": 0.5}, "between 1% and 20%"),
        ("unsupported", 30, {}, "Choose clustering or anomaly detection"),
    ],
)
def test_analysis_rejects_invalid_task_parameters(method, rows, options, message):
    from bankpropensity.modeling.unsupervised import run_unsupervised_analysis

    frame = pd.DataFrame(
        {
            "balance": np.arange(rows, dtype=float),
            "tenure": np.arange(rows, dtype=float) * 2,
        }
    )
    with pytest.raises(ValueError, match=message):
        run_unsupervised_analysis(
            frame,
            method=method,
            dataset_profile=_profile(
                frame,
                sensitive=(),
                identifiers=(),
                targets=(),
            ),
            **options,
        )



def test_profile_outcome_candidates_are_excluded_from_target_free_features():
    from bankpropensity.data.profiling import profile_dataset
    from bankpropensity.modeling.unsupervised import _feature_schema

    frame = _segmented_frame(rows_per_segment=40)
    frame["churn"] = np.where(np.arange(len(frame)) % 4 == 0, "yes", "no")
    frame["subscribed"] = np.where(np.arange(len(frame)) % 5 == 0, "yes", "no")

    profile = profile_dataset(frame)
    by_name = {item["name"]: item for item in profile["columns"]}
    selected, _numeric, _categorical, _dates, excluded = _feature_schema(frame, profile)

    assert by_name["outcome"]["feature_role"] == "outcome_candidate"
    assert by_name["churn"]["feature_role"] == "outcome_candidate"
    assert by_name["subscribed"]["feature_role"] == "outcome_candidate"
    assert not {"outcome", "churn", "subscribed"}.intersection(selected)
    assert all(name in excluded for name in ("outcome", "churn", "subscribed"))


def test_profile_candidate_inventory_does_not_exclude_all_numeric_unsupervised_features():
    from bankpropensity.data.profiling import profile_dataset
    from bankpropensity.modeling.unsupervised import _feature_schema

    frame = _segmented_frame(rows_per_segment=40)
    profile = profile_dataset(frame)
    selected, numeric, categorical, dates, excluded = _feature_schema(frame, profile)

    assert {"balance", "tenure"}.issubset(selected)
    assert {"balance", "tenure"}.issubset(numeric)
    assert "region" in categorical
    assert "customer_id" not in selected
    assert "gender" not in selected
    assert "outcome" not in selected
