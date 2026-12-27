from __future__ import annotations

import json

import pytest

from bankpropensity.data.request_validation import parse_prediction_record

BUNDLE = {
    "input_columns": ["age", "is_active", "segment"],
    "numeric_columns": ["age", "is_active"],
    "boolean_columns": ["is_active"],
    "categorical_columns": ["segment"],
}


def test_prediction_json_accepts_typed_scalar_record():
    assert parse_prediction_record(
        '{"age": 42, "is_active": true, "segment": "retail"}', BUNDLE
    ) == {"age": 42, "is_active": True, "segment": "retail"}


def test_prediction_json_rejects_nested_values():
    with pytest.raises(ValueError, match="scalar value"):
        parse_prediction_record('{"age": {"nested": 42}}', BUNDLE)


def test_prediction_json_rejects_numeric_strings_and_non_finite_values():
    with pytest.raises(ValueError, match="JSON number"):
        parse_prediction_record('{"age": "42"}', BUNDLE)
    with pytest.raises(ValueError, match="Non-finite"):
        parse_prediction_record('{"age": NaN}', BUNDLE)


def test_prediction_json_rejects_duplicate_keys():
    with pytest.raises(ValueError, match="Duplicate JSON key"):
        parse_prediction_record('{"age": 42, "age": 43}', BUNDLE)


def test_prediction_json_rejects_excessive_nesting():
    payload = '{"segment": ' + '[' * 30 + '"x"' + ']' * 30 + '}'
    with pytest.raises(ValueError, match="nesting depth"):
        parse_prediction_record(payload, BUNDLE)


def test_prediction_json_rejects_oversized_payload():
    with pytest.raises(ValueError, match="64 KiB"):
        parse_prediction_record(json.dumps({"segment": "x" * 70_000}), BUNDLE)


def test_prediction_json_rejects_invalid_unicode_surrogates():
    with pytest.raises(ValueError, match="invalid Unicode"):
        parse_prediction_record('{"segment": "\\ud800"}', BUNDLE)


def test_prediction_json_rejects_extreme_feature_name_length():
    key = "x" * 257
    with pytest.raises(ValueError, match="Feature names"):
        parse_prediction_record(json.dumps({key: "value"}), BUNDLE)


def test_numeric_feature_rejects_integer_outside_float_range():
    bundle = dict(BUNDLE)
    with pytest.raises(ValueError, match="supported numeric range"):
        parse_prediction_record('{"age":' + ("9" * 500) + '}', bundle)


def test_boolean_feature_accepts_only_boolean_or_zero_one():
    bundle = dict(BUNDLE)
    bundle["input_columns"] = ["consent"]
    bundle["numeric_columns"] = ["consent"]
    bundle["boolean_columns"] = ["consent"]
    assert parse_prediction_record('{"consent":true}', bundle) == {"consent": True}
    assert parse_prediction_record('{"consent":0}', bundle) == {"consent": 0}
    with pytest.raises(ValueError, match="true, false, 0, or 1"):
        parse_prediction_record('{"consent":2}', bundle)
