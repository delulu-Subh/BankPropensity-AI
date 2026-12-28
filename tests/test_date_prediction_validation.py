import pytest

from bankpropensity.data.request_validation import parse_prediction_record


def _date_bundle():
    return {
        "input_columns": ["event_date", "balance"],
        "numeric_columns": ["event_date", "balance"],
        "boolean_columns": [],
        "date_columns": ["event_date"],
    }


@pytest.mark.parametrize(
    "date_value",
    [
        "2024-01-31",
        "2024-01-31T12:30:00+05:30",
        "20240131",
        20240131,
        45200,
        1_700_000_000,
    ],
)
def test_single_record_validation_accepts_supported_date_representations(date_value):
    record = parse_prediction_record(
        __import__("json").dumps({"event_date": date_value, "balance": 1200}),
        _date_bundle(),
    )

    assert record["event_date"] == date_value


@pytest.mark.parametrize("date_value", ["not a date", "2024-02-30", 42, 1e30])
def test_single_record_validation_rejects_invalid_or_ambiguous_dates(date_value):
    import json

    with pytest.raises(ValueError, match="event_date.*supported date"):
        parse_prediction_record(
            json.dumps({"event_date": date_value, "balance": 1200}),
            _date_bundle(),
        )


def test_single_record_validation_still_requires_numbers_for_numeric_fields():
    import json

    with pytest.raises(ValueError, match="balance.*JSON number"):
        parse_prediction_record(
            json.dumps({"event_date": "2024-01-31", "balance": "1200"}),
            _date_bundle(),
        )


def test_single_record_validation_allows_missing_date_values():
    import json

    record = parse_prediction_record(
        json.dumps({"event_date": None, "balance": 1200}),
        _date_bundle(),
    )

    assert record["event_date"] is None
