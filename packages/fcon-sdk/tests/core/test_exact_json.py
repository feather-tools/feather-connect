"""JSON with exact decimals (owner, 18-Dec-2026, issue 37): written and read back with no float on the way."""

from decimal import Decimal

import pytest

from fcon_sdk.core.exact_json import exact_json, read_exact_json


def test_a_decimal_is_written_as_the_number_it_spells():
    assert exact_json({"price": Decimal("12.10")}) == '{"price":12.10}'


def test_a_decimal_float_arithmetic_would_round_is_written_exactly():
    assert exact_json(Decimal("0.30000000000000004")) == "0.30000000000000004"


def test_a_number_with_a_point_is_read_back_as_the_decimal_it_spells():
    assert read_exact_json('{"price":12.10}') == {"price": Decimal("12.10")}


def test_a_whole_number_is_read_back_as_a_whole_number():
    assert read_exact_json("[1001]") == [1001]


def test_nested_values_round_trip_unchanged():
    value = {"order_id": 1001, "lines": [{"sku": "A", "price": Decimal("0.10")}], "paid": True, "note": None}

    assert read_exact_json(exact_json(value)) == value


def test_a_float_is_written_as_python_spells_it():
    assert exact_json(0.5) == "0.5"


@pytest.mark.parametrize("value", [Decimal("NaN"), float("inf")], ids=["decimal", "float"])
def test_a_number_that_is_not_finite_is_refused(value: object):
    with pytest.raises(ValueError, match="not a finite number"):
        exact_json(value)


def test_a_value_with_no_json_form_is_refused():
    with pytest.raises(TypeError, match="a set has no JSON form"):
        exact_json({1, 2})
