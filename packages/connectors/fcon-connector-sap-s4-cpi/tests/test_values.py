"""OData V2 values as the connector reads and writes them: dates, change times, decimals and literals (design 2, 3, 6).

Spec: sap-s4-cpi-connector, "Prices are the selling prices of one condition type"; design.md,
Threats (a forged key: quotes doubled).
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from fcon_connector_sap_s4_cpi.values import day_of, decimal_of, literal, time_literal, time_of
from fcon_sdk.changes import Fail


def test_an_odata_date_is_its_day():
    assert day_of("/Date(1893456000000)/", "ConditionValidityStartDate") == date(2030, 1, 1)


def test_sap_s_last_day_is_read():
    assert day_of("/Date(253402214400000)/", "ConditionValidityEndDate") == date(9999, 12, 31)


def test_an_odata_change_time_is_an_aware_time_in_utc():
    assert time_of("/Date(1766221800123+0000)/", "LastChangeDateTime") == datetime(
        2025, 12, 20, 9, 10, 0, 123000, tzinfo=UTC
    )


def test_a_change_time_with_an_offset_is_the_same_moment_in_utc():
    assert time_of("/Date(1766221800000+0060)/", "LastChangeDateTime") == datetime(2025, 12, 20, 9, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    "given",
    ["2030-01-01", "/Date(abc)/", None, 1893456000000, "/Date(999999999999999)/"],
    ids=["iso-text", "not-a-number", "null", "a-number", "past-the-year-9999"],
)
def test_a_value_that_is_no_odata_date_fails_naming_its_field(given: object):
    with pytest.raises(Fail, match="SAP gave a ConditionValidityStartDate that is not an OData date"):
        day_of(given, "ConditionValidityStartDate")


def test_a_value_that_is_no_odata_time_fails_naming_its_field():
    with pytest.raises(Fail, match="SAP gave a LastChangeDateTime that is not an OData time"):
        time_of("2026-12-20T09:00:00Z", "LastChangeDateTime")


def test_a_decimal_text_is_a_decimal():
    assert decimal_of("349.00", "ConditionRateValue") == Decimal("349.00")


@pytest.mark.parametrize("given", ["12,5", "NaN", None], ids=["a-comma", "not-a-number", "null"])
def test_a_value_that_is_no_decimal_fails_naming_its_field(given: object):
    with pytest.raises(Fail, match="SAP gave a ConditionRateValue that is not a decimal"):
        decimal_of(given, "ConditionRateValue")


def test_a_text_literal_doubles_its_quotes():
    assert literal("O'Brien") == "'O''Brien'"


def test_a_time_literal_is_in_utc_to_the_millisecond():
    assert (
        time_literal(datetime(2026, 12, 20, 8, 50, 0, 123456, tzinfo=UTC)) == "datetimeoffset'2026-12-20T08:50:00.123Z'"
    )
