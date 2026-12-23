"""What each approval rule matches, and the reason it gives (`fcon_sdk.core.gate`; spec: approvals)."""

import random
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from fcon_sdk.changes import Record
from fcon_sdk.core.gate import NoRecord, Piece, read_rule, why_held

NOT_THERE, NOT_KNOWN = NoRecord.NOT_THERE, NoRecord.NOT_KNOWN
AT_100: Record = {"price": Decimal("100.00"), "unit": "pc"}


def an_upsert(record: Record, current: Record | NoRecord = AT_100) -> Piece:
    return Piece("upsert", record, current)


def a_delete(current: Record | NoRecord = AT_100) -> Piece:
    return Piece("delete", {"price": Decimal("0.00"), "unit": "kg"}, current)


def reason(rule: str, piece: Piece) -> str | None:
    return why_held("the-rule", read_rule(rule), piece)


def moved(new: object, earlier: object = Decimal("100.00"), rule: str = "price moves over 30%") -> str | None:
    """The reason a price going from `earlier` to `new` is held under the rule."""
    return reason(rule, an_upsert({"price": new}, {"price": earlier}))


@pytest.mark.parametrize(
    ("rule", "piece", "expected"),
    [
        (
            "price moves over 30%",
            an_upsert({"price": Decimal("200.00")}),
            "price moves from 100.00 to 200.00, more than 30%",
        ),
        (
            "price moves over 5.00",
            an_upsert({"price": Decimal("94.99")}),
            "price moves from 100.00 to 94.99, more than 5.00",
        ),
        ("price below 1.00", an_upsert({"price": Decimal("0.00")}), "price is 0.00, below 1.00"),
        ("price above 9999", an_upsert({"price": Decimal("10000.50")}), "price is 10000.50, above 9999"),
        ("unit changes", an_upsert({"unit": "kg"}), "unit changes from pc to kg"),
        ("any delete", a_delete(), "would be deleted"),
        ("any new", an_upsert({"price": Decimal("45.00")}, NOT_THERE), "is new at the destination"),
        ("any update", an_upsert({"price": Decimal("101.00")}), "would be updated"),
        ("any update", an_upsert({"price": Decimal("101.00")}, NOT_KNOWN), "would be updated"),
    ],
)
def test_a_rule_says_why_it_holds_a_change(rule: str, piece: Piece, expected: str):
    assert reason(rule, piece) == expected


@pytest.mark.parametrize(
    ("rule", "piece"),
    [
        ("price moves over 30%", an_upsert({"price": Decimal("130.00")})),
        ("price moves over 30%", an_upsert({"price": Decimal("70.00")})),
        ("price moves over 5.00", an_upsert({"price": Decimal("105.00")})),
        ("price below 1.00", an_upsert({"price": Decimal("1.00")})),
        ("price above 9999", an_upsert({"price": Decimal("9999.00")})),
        ("unit changes", an_upsert({"unit": "pc"})),
        ("any delete", an_upsert({"unit": "pc"})),
        ("any new", an_upsert({"unit": "pc"})),
        ("any new", an_upsert({"unit": "pc"}, NOT_KNOWN)),
        ("any new", a_delete(NOT_THERE)),
        ("any update", an_upsert({"unit": "pc"}, NOT_THERE)),
        ("any update", a_delete()),
        ("off", a_delete()),
        # Nothing to compare, by the owner's decision of 23-Dec-2026: `any new` is the rule for new records.
        ("price moves over 30%", an_upsert({"price": Decimal("45.00")}, NOT_THERE)),
        ("price moves over 30%", an_upsert({"price": "on request"}, NOT_THERE)),
        ("unit changes", an_upsert({"unit": "kg"}, NOT_THERE)),
        ("price moves over 30%", an_upsert({"unit": "pc"})),
        ("price moves over 30%", an_upsert({"unit": "pc"}, NOT_KNOWN)),
        ("price below 1.00", an_upsert({"unit": "pc"})),
        ("price above 9999", an_upsert({"unit": "pc"}, NOT_THERE)),
    ],
)
def test_a_rule_lets_go_what_it_does_not_match(rule: str, piece: Piece):
    assert reason(rule, piece) is None


@pytest.mark.parametrize("rule", ["price moves over 0", "price below 1.00", "price above -1", "unit changes"])
def test_a_rule_about_a_field_never_holds_a_delete(rule: str):
    assert reason(rule, a_delete()) is None


@pytest.mark.parametrize("new", [Decimal("131.00"), "131.00", " 131.00 ", 131, 131.0, "1.31e2"])
@pytest.mark.parametrize("earlier", [Decimal("100.00"), "100.00", 100, 100.0])
def test_a_number_is_compared_whatever_type_it_arrives_as(new: object, earlier: object):
    assert moved(new, earlier) is not None


@pytest.mark.parametrize("new", [Decimal("130.00"), "130.00", 130, 130.0])
@pytest.mark.parametrize("earlier", [Decimal("100.00"), "100.00", 100, 100.0])
def test_a_number_at_its_limit_goes_whatever_type_it_arrives_as(new: object, earlier: object):
    assert moved(new, earlier) is None


def test_a_float_counts_as_the_number_it_shows():
    assert moved(0.13, 0.1) is None  # in binary, 0.13 is over 130% of 0.1


def test_a_move_past_its_limit_by_the_last_of_31_digits_is_held():
    assert moved(Decimal(13 * 10**29 + 1), Decimal(10**30)) is not None


def test_any_move_from_zero_is_over_every_percentage():
    assert moved(Decimal("0.01"), Decimal("0.00"), "price moves over 900%") == (
        "price moves from 0.00 to 0.01, more than 900%"
    )


def test_zero_staying_zero_is_no_move():
    assert moved(Decimal(0), Decimal("0.00")) is None


def test_a_move_from_a_negative_number_is_a_share_of_its_size():
    assert (moved(Decimal(-130), Decimal(-100)), moved(Decimal(-131), Decimal(-100))) == (
        None,
        "price moves from -100 to -131, more than 30%",
    )


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("on request", "on request"),
        ("1,234.50", "1,234.50"),
        ("1_000", "1_000"),
        ("", "an empty text"),
        (True, "true"),
        (float("nan"), "nan"),
        (float("inf"), "inf"),
        (Decimal("NaN"), "NaN"),
        (Decimal("sNaN"), "sNaN"),
        ("NaN", "NaN"),
        ("Infinity", "Infinity"),
        ([1, 2], "[1, 2]"),
        (date(2026, 12, 23), "2026-12-23"),
        ("1e999999999999", "1e999999999999"),
        (Decimal("1e-999999999999"), "1E-999999999999"),
        (Decimal("0e999999999999"), "0E+999999999999"),
        pytest.param(10**5000, "a whole number too long to show", id="5001 digits"),
    ],
)
@pytest.mark.parametrize("rule", ["price moves over 30%", "price below 1.00", "price above 9999"])
def test_a_value_that_is_no_number_is_held_under_a_rule_about_numbers(rule: str, value: object, shown: str):
    assert reason(rule, an_upsert({"price": value})) == f"price is {shown}, not a number"


@pytest.mark.parametrize("rule", ["price moves over 30%", "price below 1.00", "price above 9999"])
def test_a_change_that_empties_the_number_is_held_under_a_rule_about_it(rule: str):
    assert reason(rule, an_upsert({"price": None})) == "price has no value to compare"


def test_a_new_record_is_still_held_by_a_limit_its_number_passes():
    assert reason("price below 1.00", an_upsert({"price": Decimal("0.00")}, NOT_THERE)) == "price is 0.00, below 1.00"


@pytest.mark.parametrize("current", [NOT_KNOWN, {"unit": "pc"}, {"price": None}])
def test_a_number_whose_value_at_the_destination_is_not_known_is_held(current: Record | NoRecord):
    assert reason("price moves over 30%", an_upsert({"price": Decimal(45)}, current)) == (
        "price has no earlier value to compare with"
    )


def test_a_number_whose_earlier_value_was_none_is_held():
    assert moved(Decimal(45), "on request") == "price was on request, not a number"


@pytest.mark.parametrize("current", [NOT_KNOWN, {"price": Decimal(1)}])
def test_a_field_whose_value_at_the_destination_is_not_known_is_held(current: Record | NoRecord):
    assert reason("unit changes", an_upsert({"unit": "kg"}, current)) == "unit has no earlier value to compare with"


def test_a_field_the_change_does_not_send_does_not_change():
    assert reason("unit changes", an_upsert({"price": Decimal(1)})) is None


@pytest.mark.parametrize(
    ("earlier", "new", "expected"),
    [
        (None, "kg", "unit changes from nothing to kg"),
        ("pc", None, "unit changes from pc to nothing"),
        ("", "kg", "unit changes from an empty text to kg"),
        ("007", "7", "unit changes from 007 to 7"),
        (1.5, Decimal("1.51"), "unit changes from 1.5 to 1.51"),
        (False, True, "unit changes from false to true"),
        (Decimal("1E+2"), 5, "unit changes from 100 to 5"),
        (None, None, None),
        (Decimal("0.10"), 0.1, None),
        ("100.00", Decimal(100), None),
        (Decimal("NaN"), "pc", "unit changes from NaN to pc"),
    ],
)
def test_a_field_changes_when_its_value_does_not_only_its_spelling(earlier: object, new: object, expected: str | None):
    assert reason("unit changes", an_upsert({"unit": new}, {"unit": earlier})) == expected


def test_the_flows_code_holds_what_the_precondition_of_the_rules_name_asked_for():
    piece = Piece("upsert", {"category": "clearance"}, NOT_THERE, preconditions=frozenset({"clearance"}))

    assert (why_held("clearance", read_rule("flow code"), piece), why_held("other", read_rule("flow code"), piece)) == (
        "the flow's code says a person must approve it",
        None,
    )


def test_a_move_is_held_exactly_when_it_is_over_its_percentage():
    """The property over 5,000 moves made up from a fixed seed, against the same sum in whole cents."""
    pick = random.Random(171)  # noqa: S311  # made-up cases, no secret
    for _ in range(5000):
        earlier, percent = pick.randint(-20_000, 20_000), pick.randint(0, 200)
        at_the_limit = earlier + earlier * percent // 100
        new = pick.choice([at_the_limit + pick.randint(-2, 2), pick.randint(-50_000, 50_000)])

        held = moved(Decimal(new) / 100, Decimal(earlier) / 100, f"price moves over {percent}%")

        assert (held is not None) == (abs(new - earlier) * 100 > percent * abs(earlier)), (earlier, new, percent)


NINE = datetime(2026, 10, 18, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("earlier", "new"),
    [
        ("2026-10-18", date(2026, 10, 18)),
        (date(2026, 10, 18), "2026-10-18"),
        ("2026-10-18 09:00:00+00:00", NINE),
        ("2026-10-18T11:00:00+02:00", NINE),
        (NINE, datetime(2026, 10, 18, 9, 0)),  # a time without its zone means UTC
        (NINE.replace(hour=0), date(2026, 10, 18)),
        ({"net": "1.50", "tax": [2]}, {"net": Decimal("1.5"), "tax": [Decimal("2.0")]}),
    ],
    ids=["date-as-text", "text-as-date", "time-as-text", "another-zone", "no-zone", "midnight", "nested"],
)
def test_a_value_the_destination_or_the_ledger_keeps_in_another_type_is_no_change(earlier: object, new: object):
    assert reason("unit changes", an_upsert({"unit": new}, {"unit": earlier})) is None


@pytest.mark.parametrize(
    ("earlier", "new"),
    [
        ("2026-10-17", date(2026, 10, 18)),
        ("soon", date(2026, 10, 18)),
        (20261018, date(2026, 10, 18)),
        ({"net": 1}, {"net": 2}),
        ({"net": 1}, {"gross": 1}),
        ([1], [1, 1]),
        ({"net": 1}, [1]),
    ],
    ids=["another-day", "not-a-date", "a-number", "nested", "another-name", "longer", "another-kind"],
)
def test_another_date_or_nested_value_is_a_change(earlier: object, new: object):
    assert reason("unit changes", an_upsert({"unit": new}, {"unit": earlier})) is not None
