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


def test_sensitive_name_detection_handles_spaces_and_punctuation():
    from bankpropensity.data.column_detection import is_sensitive_column_name

    assert is_sensitive_column_name("customer age")
    assert is_sensitive_column_name("birth-date")
    assert is_sensitive_column_name("marital status")
    assert is_sensitive_column_name("nationality/code")
    assert not is_sensitive_column_name("average_order_value")


def test_string_boolean_columns_report_normalized_true_and_false_counts():
    from bankpropensity.data.profiling import profile_dataset

    frame = pd.DataFrame(
        {
            "active_yes_no": ["yes", "no", "YES", "No", None, "yes"],
            "verified_true_false": ["true", "false", "TRUE", "False", "true", None],
            "enabled_zero_one": [1, 0, 1, 0, 1, 0],
            "account_balance": [100, 200, 300, 400, 500, 600],
        }
    )
    profile = profile_dataset(frame)
    by_name = {item["name"]: item for item in profile["columns"]}

    assert set(profile["boolean_columns"]) >= {
        "active_yes_no",
        "verified_true_false",
        "enabled_zero_one",
    }
    assert by_name["active_yes_no"]["summary"] == {
        "true_count": 3,
        "false_count": 2,
    }
    assert by_name["verified_true_false"]["summary"] == {
        "true_count": 3,
        "false_count": 2,
    }
    assert by_name["enabled_zero_one"]["summary"] == {
        "true_count": 3,
        "false_count": 3,
    }
