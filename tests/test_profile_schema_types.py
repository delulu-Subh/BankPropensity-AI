import pandas as pd


def test_native_boolean_columns_have_a_distinct_profile_schema():
    from bankpropensity.data.profiling import profile_dataset

    profile = profile_dataset(
        pd.DataFrame(
            {
                "customer_active": pd.Series(
                [True, False, True, None, False],
                dtype="boolean",
            ),
                "balance": [100, 200, 300, 400, 500],
                "segment": ["A", "B", "A", "B", "A"],
            }
        )
    )

    assert profile["boolean_columns"] == ["customer_active"]
    assert "customer_active" not in profile["numeric_columns"]
    assert "customer_active" not in profile["categorical_columns"]

    boolean_profile = next(
        item for item in profile["columns"] if item["name"] == "customer_active"
    )
    assert boolean_profile["dtype"] == "boolean"
    assert boolean_profile["summary"] == {"true_count": 2, "false_count": 2}
