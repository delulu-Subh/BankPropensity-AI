import numpy as np
import pandas as pd


def test_automatic_forecast_requires_review_for_mixed_sum_and_mean_semantics():
    from bankpropensity.web import _automatic_forecast_measures

    values = np.arange(40, dtype=float) + 1.0
    names = [
        "average_revenue",
        "revenue",
        "average_balance",
        "revenue_score",
    ]
    frame = pd.DataFrame({name: values for name in names})
    profile = {
        "numeric_columns": names,
        "identifier_columns": [],
        "columns": [{"name": name} for name in names],
    }

    measures = dict(_automatic_forecast_measures(frame, profile))

    assert measures == {
        "average_revenue": "review",
        "revenue": "sum",
        "average_balance": "mean",
        "revenue_score": "review",
    }


def test_automatic_forecast_ignores_measures_without_semantic_aggregation_cues():
    from bankpropensity.web import _automatic_forecast_measures

    frame = pd.DataFrame({"metric_1": np.arange(40, dtype=float) + 1.0})
    profile = {
        "numeric_columns": ["metric_1"],
        "identifier_columns": [],
        "columns": [{"name": "metric_1"}],
    }

    assert _automatic_forecast_measures(frame, profile) == []
