from bankpropensity.reporting import build_dataset_intelligence_report


def test_consolidated_dataset_report_combines_profile_models_and_jobs():
    dataset = {
        "id": "dataset-1234",
        "filename": "retail-data.csv",
        "created_at": "2026-12-29T10:00:00+00:00",
        "metadata": {
            "filename": "retail-data.csv",
            "created_at": "2026-12-29T10:00:00+00:00",
            "profile": {
                "rows": 500,
                "columns_count": 5,
                "missing_cells": 12,
                "duplicate_rows": 2,
                "columns": [
                    {
                        "name": "customer_age",
                        "detected_type": "numeric",
                        "feature_role": "sensitive",
                        "missing_pct": 0.0,
                        "training_action": "included",
                    },
                    {
                        "name": "spend",
                        "detected_type": "numeric",
                        "feature_role": "feature",
                        "missing_pct": 2.4,
                        "training_action": "included",
                    },
                ],
                "observations": [
                    {
                        "title": "Missing values require review",
                        "severity": "warning",
                        "detail": "The spend field contains missing records.",
                    }
                ],
                "insights": [
                    {
                        "title": "Spend is right-skewed",
                        "category": "Distribution",
                        "severity": "info",
                        "detail": "The sampled spend values are strongly right-skewed.",
                        "recommendation": "Review medians and upper percentiles.",
                    }
                ],
                "association_rules": [
                    {
                        "antecedent": "region = category_level_1",
                        "consequent": "channel = category_level_2",
                        "support_pct": 24.5,
                        "confidence_pct": 82.3,
                        "lift": 1.64,
                    }
                ],
                "text_analysis": [
                    {
                        "column": "customer_note",
                        "median_characters": 64.0,
                        "p90_characters": 125.0,
                        "median_tokens": 11.0,
                        "distinct_text_pct": 84.0,
                        "placeholder_pct": 1.0,
                        "email_like_pct": 0.2,
                        "url_like_pct": 0.0,
                    }
                ],
                "analysis_plan": {
                    "workflows": [
                        {
                            "key": "supervised",
                            "title": "Classification",
                            "status": "recommended",
                            "reason": "A supported binary target is available.",
                        }
                    ]
                },
            },
        },
    }
    models = [
        {
            "id": "model-run-123456",
            "champion_name": "Logistic Regression",
            "target_column": "subscribed",
            "status": "succeeded",
            "metadata": {
                "task_type": "binary_classification",
                "test_metrics": {"accuracy": 0.81, "f1": 0.72, "roc_auc": 0.88},
            },
        }
    ]
    jobs = [
        {
            "id": "job-12345678",
            "kind": "train",
            "status": "succeeded",
            "progress": 100,
            "created_at": "2026-12-29T10:01:00+00:00",
            "completed_at": "2026-12-29T10:02:00+00:00",
        }
    ]

    payload = build_dataset_intelligence_report(dataset, model_runs=models, jobs=jobs)

    assert payload.startswith(b"%PDF-")
    assert len(payload) > 2_000


def test_consolidated_report_safely_escapes_untrusted_field_names_and_text():
    dataset = {
        "metadata": {
            "filename": "<script>alert(1)</script>.csv",
            "profile": {
                "rows": 2,
                "columns_count": 1,
                "missing_cells": 0,
                "duplicate_rows": 0,
                "columns": [
                    {
                        "name": "<b>unsafe field</b>",
                        "detected_type": "text",
                        "feature_role": "feature",
                        "missing_pct": 0.0,
                        "training_action": "included",
                    }
                ],
                "insights": [
                    {
                        "title": "<img src=x>",
                        "detail": "An untrusted value contains <unsafe markup> & symbols.",
                        "recommendation": "Review this field <carefully>.",
                    }
                ],
                "association_rules": [],
                "text_analysis": [],
                "analysis_plan": {"workflows": []},
            },
        }
    }

    payload = build_dataset_intelligence_report(dataset)

    assert payload.startswith(b"%PDF-")
    assert len(payload) > 1_000
