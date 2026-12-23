"""Which approval policy is stricter, the mass-delete limits and the modes (`fcon_sdk.core.gate`; spec: approvals)."""

import itertools
from decimal import Decimal

import pytest

from fcon_sdk.core.gate import (
    MODES,
    MassDelete,
    ModeError,
    is_as_strict,
    limits_are_as_strict,
    read_mode,
    read_rule,
    stricter_limits,
    stricter_rule,
    why_mass_delete,
)


@pytest.mark.parametrize(
    ("rule", "required"),
    [
        ("price moves over 20%", "price moves over 30%"),
        ("price moves over 30%", "price moves over 30.0%"),
        ("price moves over 1.00", "price moves over 5.00"),
        ("price below 2.00", "price below 1.00"),
        ("price above 500", "price above 9999"),
        ("unit changes, hold group", "unit changes"),
        ("any delete, hold delivery", "any delete, hold group"),
        ("price below 2.00, hold delivery", "price below 1.00, hold group"),
        ("flow code", "flow code"),
        ("any new", "off"),
        ("off", "off"),
    ],
)
def test_a_rule_that_holds_all_the_required_one_does_is_as_strict(rule: str, required: str):
    assert is_as_strict(read_rule(rule), read_rule(required))


@pytest.mark.parametrize(
    ("rule", "required"),
    [
        ("price moves over 40%", "price moves over 30%"),
        ("price moves over 1.00", "price moves over 30%"),
        ("price moves over 1%", "price moves over 5.00"),
        ("price below 0.50", "price below 1.00"),
        ("price above 10000", "price above 9999"),
        ("price above 0", "price below 1.00"),
        ("cost below 2.00", "price below 1.00"),
        ("cost moves over 1%", "price moves over 30%"),
        ("unit changes", "size changes"),
        ("any update", "any delete"),
        ("any update", "price moves over 30%"),
        ("price below 2.00", "price below 1.00, hold group"),
        ("any delete, hold group", "any delete, hold delivery"),
        ("off", "any delete"),
        ("off", "flow code"),
    ],
)
def test_a_rule_that_lets_go_what_the_required_one_holds_is_not_as_strict(rule: str, required: str):
    assert not is_as_strict(read_rule(rule), read_rule(required))


@pytest.mark.parametrize(
    ("flows", "operators", "applied"),
    [
        ("price below 1.00", "price below 2.00", "price below 2.00"),
        ("price below 5.00", "price below 2.00", "price below 5.00"),
        ("price below 1.00, hold delivery", "price below 2.00", "price below 2.00, hold delivery"),
        ("price below 5.00", "price below 2.00, hold group", "price below 5.00, hold group"),
        ("any delete", "off", "any delete"),
        ("off", "any delete, hold group", "any delete, hold group"),
        ("price moves over 5.00", "price moves over 20%, hold group", "price moves over 5.00"),
        ("price below 1.00", "price above 0", "price below 1.00"),
    ],
)
def test_the_stricter_of_the_flows_rule_and_the_operators_applies(flows: str, operators: str, applied: str):
    assert str(stricter_rule(read_rule(flows), read_rule(operators))) == applied


@pytest.mark.parametrize(
    ("deletes", "held", "waits"),
    [
        (1, 5, False),  # the owner's examples of 23-Dec-2026, issue 171 decision 3
        (90, 500, True),
        (340, 2000, True),
        (9, 20, False),
        (10, 20, True),
        (20, 200, False),  # at 10%, not over it
        (21, 200, True),
        (100, 2000, False),  # at 100, not over it
        (101, 2000, True),
        (0, 0, False),
    ],
)
def test_the_default_limits_say_what_a_mass_delete_is(deletes: int, held: int, waits: bool):
    assert (why_mass_delete(MassDelete(), deletes, held) is not None) == waits


def test_a_mass_delete_says_how_many_records_it_would_delete():
    assert why_mass_delete(MassDelete(), 40, 200) == "would delete 40 of 200 records"


@pytest.mark.parametrize(
    ("limits", "deletes", "held", "waits"),
    [
        (MassDelete(number=50, when="both"), 40, 200, False),
        (MassDelete(number=50, when="both"), 51, 510, False),
        (MassDelete(number=50, when="both"), 51, 509, True),
        (MassDelete(number=None), 1000, 10_000, False),
        (MassDelete(number=None), 1001, 10_000, True),
        (MassDelete(percent=None), 100, 100, False),
        (MassDelete(percent=None), 101, 1_000_000, True),
        (MassDelete(number=None, when="both"), 21, 200, True),
        (MassDelete(percent=None, when="both"), 101, 1_000_000, True),
        (MassDelete(number=None, percent=None), 1000, 1000, False),
        (MassDelete(number=None, percent=None, when="both"), 1000, 1000, False),
        (MassDelete(number=0, percent=Decimal(0), least=0), 0, 10, False),
        (MassDelete(number=0, least=0), 1, 1000, True),
        (MassDelete(number=5, least=20), 19, 20, False),
        (MassDelete(number=None, percent=Decimal("33.3333333333")), 10**15 + 1, 3 * 10**15, True),
        (MassDelete(number=None, percent=Decimal(100)), 200, 200, False),
    ],
)
def test_the_operators_limits_say_what_a_mass_delete_is(limits: MassDelete, deletes: int, held: int, waits: bool):
    assert (why_mass_delete(limits, deletes, held) is not None) == waits


NUMBERS = (None, 0, 5, 12)
PERCENTS = (None, Decimal(0), Decimal(20), Decimal(50), Decimal(100))
EVERY_LIMITS = [
    MassDelete(number, percent, when, least)
    for number, percent, when, least in itertools.product(NUMBERS, PERCENTS, ("either", "both"), (0, 3, 8))
]
# Every delivery of up to 30 deletes from a slice, at the sizes that tell the shares above apart.
DELIVERIES = [
    (deletes, held)
    for deletes in range(31)
    for held in {deletes, deletes + 1, deletes * 2 - 1, deletes * 2, deletes * 5 - 1, deletes * 5, deletes * 9, 10**6}
    if held >= deletes
]
HELD_BY = {
    limits: frozenset(each for each in DELIVERIES if why_mass_delete(limits, *each) is not None)
    for limits in EVERY_LIMITS
}


def test_limits_are_as_strict_exactly_when_they_hold_every_delivery_the_others_do():
    """The property over every pair of limits made from the values above, against what each holds."""
    for one, other in itertools.product(EVERY_LIMITS, repeat=2):
        assert limits_are_as_strict(one, other) == (HELD_BY[one] >= HELD_BY[other]), (one, other)


def test_the_stricter_of_two_limits_hold_every_delivery_either_does():
    """The property over every pair of limits made from the values above."""
    for one, other in itertools.product(EVERY_LIMITS, repeat=2):
        assert HELD_BY[stricter_limits(one, other)] >= HELD_BY[one] | HELD_BY[other], (one, other)


def test_the_stricter_of_two_limits_is_the_one_that_holds_more():
    looser, stricter = MassDelete(number=50, when="both"), MassDelete(number=50)

    assert (stricter_limits(looser, stricter), stricter_limits(stricter, looser)) == (stricter, stricter)


@pytest.mark.parametrize(
    ("flows", "operators", "applied"),
    [
        (MassDelete(40), MassDelete(50, Decimal(5)), MassDelete(40, Decimal(5))),
        (
            MassDelete(40, when="both", least=20),
            MassDelete(50, Decimal(5), when="both"),
            MassDelete(40, Decimal(5), when="both"),
        ),
        (MassDelete(40, None), MassDelete(None, Decimal(5)), MassDelete(40, Decimal(5))),
        (MassDelete(40, None, when="both"), MassDelete(30, Decimal(5), when="both"), MassDelete(30, Decimal(5))),
    ],
)
def test_two_limits_each_stricter_in_part_apply_together(flows: MassDelete, operators: MassDelete, applied: MassDelete):
    assert stricter_limits(flows, operators) == applied


@pytest.mark.parametrize("mode", ["exceptions", "every-record", "every-delivery", "by-group", "never", "watch"])
def test_a_mode_is_read_as_itself(mode: str):
    assert read_mode(mode) == mode


@pytest.mark.parametrize(("old", "mode"), [("always", "every-delivery"), ("per-record", "every-record")])
def test_a_mode_of_an_earlier_version_is_read_as_todays(old: str, mode: str):
    assert read_mode(old) == mode


def test_a_word_that_is_no_mode_is_refused():
    with pytest.raises(ModeError) as refused:
        read_mode("sometimes")

    assert str(refused.value) == (
        "'sometimes' is not an approval mode: it is one of exceptions, every-record, every-delivery, by-group,"
        " never or watch"
    )


def test_the_modes_start_with_the_default():
    assert MODES[0] == "exceptions"
