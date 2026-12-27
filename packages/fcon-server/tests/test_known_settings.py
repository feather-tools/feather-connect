"""The settings an operator owns, per kind, each with its type and default (design decision 5).

One parser per type gives a value's canonical spelling, or says what is expected.
"""

import pytest

from fcon_sdk.core.gate import WHAT_A_RULE_IS
from fcon_sdk.core.gate_policy import WHAT_A_GROUP_IS
from fcon_server.catalog.known_settings import (
    BadValueError,
    DecidedByCodeError,
    Kind,
    UnknownSettingError,
    check,
    setting_named,
    settings_of,
)


def names(kind: Kind) -> list[str]:
    return [setting.name for setting in settings_of(kind)]


def test_a_datasets_settings_are_listed_in_order():
    assert names(Kind.DATASET) == [
        "look-back",
        "full-comparison-schedule",
        "batch-size",
        "tries",
        "time-limit",
        "readiness-interval",
        "late-data",
        "schema-changes",
        "alert-when-stale-after",
        "keep-records",
        "keep-versions",
        "fetch-batch-size",
        "fetch-tries",
        "fetch-time-limit",
        "retry-for",
        "keep-events",
    ]


def test_a_flows_settings_are_listed_in_order():
    assert names(Kind.FLOW) == [
        "on",
        "schedule",
        "time-zone",
        "paused-until",
        "tries",
        "time-limit",
        "parallel-work",
        "overlap",
        "catch-up",
        "alert-after-failures",
        "keep-logs",
        "call-priority",
    ]


def test_a_routes_settings_are_listed_in_order():
    assert names(Kind.ROUTE) == [
        "on",
        "paused-until",
        "tries",
        "time-limit",
        "batch-size",
        "parallel-partitions",
        "approval",
        "approval-group",
        "mass-delete-number",
        "mass-delete-share",
        "mass-delete-when",
        "mass-delete-least",
        "hold-alert-after",
        "supersede-automatically",
        "parent-wait-limit",
        "alert-after-failures",
        "keep-deliveries",
        "keep-answers",
        "call-priority",
    ]


@pytest.mark.parametrize(
    ("kind", "setting", "default"),
    [
        (Kind.FLOW, "on", "off"),
        (Kind.ROUTE, "on", "on"),
        (Kind.DATASET, "tries", "6"),
        (Kind.DATASET, "look-back", "0s"),
        (Kind.DATASET, "retry-for", "7d"),  # temporary failures retry for a week (owner, 18-Dec-2026)
        (Kind.FLOW, "schedule", "none"),
        (Kind.FLOW, "time-zone", "UTC"),
        # Every keep time is 180 days until retention (#126) acts on them (owner, 18-Dec-2026).
        (Kind.DATASET, "keep-records", "180d"),
        (Kind.DATASET, "keep-versions", "180d"),
        (Kind.DATASET, "keep-events", "180d"),
        (Kind.FLOW, "keep-logs", "180d"),
        (Kind.ROUTE, "keep-answers", "180d"),
        (Kind.ROUTE, "keep-deliveries", "180d"),
    ],
)
def test_a_setting_has_the_products_default(kind: Kind, setting: str, default: str):
    assert {each.name: each.default for each in settings_of(kind)}[setting] == default


@pytest.mark.parametrize("kind", list(Kind))
def test_every_default_is_a_value_of_its_settings_type(kind: Kind):
    for setting in settings_of(kind):
        assert check(kind, setting.name, setting.default) == setting.default


@pytest.mark.parametrize(
    ("setting", "typed", "canonical"),
    [
        ("look-back", "3d", "3d"),
        ("look-back", "12h", "12h"),
        ("look-back", "15m", "15m"),
        ("look-back", "90s", "90s"),
        ("look-back", "007d", "7d"),
        ("look-back", " 3d ", "3d"),
    ],
)
def test_a_length_of_time_is_spelled_canonically(setting: str, typed: str, canonical: str):
    assert check(Kind.DATASET, setting, typed) == canonical


@pytest.mark.parametrize("typed", ["three days", "3", "3 d", "3D", "-1d", "1w", "", "1.5h"])
def test_a_length_of_time_in_another_form_is_refused(typed: str):
    with pytest.raises(BadValueError):
        check(Kind.DATASET, "look-back", typed)


def test_a_wrong_value_says_what_is_expected():
    with pytest.raises(BadValueError) as refused:
        check(Kind.DATASET, "look-back", "three days")

    assert (refused.value.value, refused.value.setting, refused.value.expected) == (
        "three days",
        "look-back",
        "A look-back is a length of time, such as 3d or 12h.",
    )


@pytest.mark.parametrize(("typed", "canonical"), [("5000", "5000"), ("1", "1"), ("0100", "100")])
def test_a_count_is_spelled_canonically(typed: str, canonical: str):
    assert check(Kind.DATASET, "batch-size", typed) == canonical


@pytest.mark.parametrize("typed", ["0", "-5", "many", "5e3", "1.0"])
def test_a_count_below_its_least_or_not_whole_is_refused(typed: str):
    with pytest.raises(BadValueError):
        check(Kind.DATASET, "batch-size", typed)


def test_a_count_may_start_from_nought():
    assert check(Kind.DATASET, "tries", "1") == "1"


def test_a_count_says_its_least_value():
    with pytest.raises(BadValueError) as refused:
        check(Kind.DATASET, "batch-size", "0")

    assert refused.value.expected == "A batch-size is a whole number from 1 up."


@pytest.mark.parametrize("typed", ["on", "off"])
def test_on_or_off_is_taken(typed: str):
    assert check(Kind.ROUTE, "supersede-automatically", typed) == typed


@pytest.mark.parametrize("typed", ["yes", "true", "ON", "1"])
def test_anything_but_on_or_off_is_refused_for_a_switch(typed: str):
    with pytest.raises(BadValueError):
        check(Kind.ROUTE, "supersede-automatically", typed)


def test_no_tries_at_all_is_refused():
    with pytest.raises(BadValueError):
        check(Kind.DATASET, "tries", "0")


def test_a_choice_from_its_set_is_taken():
    assert check(Kind.FLOW, "overlap", "queue") == "queue"


def test_a_choice_outside_its_set_says_the_set():
    with pytest.raises(BadValueError) as refused:
        check(Kind.FLOW, "overlap", "sometimes")

    assert refused.value.expected == "An overlap is one of queue, skip or cancel."


@pytest.mark.parametrize(
    ("kind", "setting", "expected"),
    [
        (Kind.DATASET, "late-data", "A late-data is one of run-again, warn or ignore."),
        (
            Kind.ROUTE,
            "approval",
            "An approval is one of exceptions, every-record, every-delivery, by-group, never or watch.",
        ),
        (Kind.ROUTE, "mass-delete-when", "A mass-delete-when is one of either or both."),
        (Kind.FLOW, "catch-up", "A catch-up is one of latest, each or none."),
        (Kind.FLOW, "call-priority", "A call-priority is one of high or normal."),  # call-budgets, design decision 4
        (Kind.ROUTE, "call-priority", "A call-priority is one of high or normal."),
    ],
)
def test_a_choices_set_is_the_designs(kind: Kind, setting: str, expected: str):
    with pytest.raises(BadValueError) as refused:
        check(kind, setting, "sometimes")

    assert refused.value.expected == expected


@pytest.mark.parametrize(
    ("kind", "setting", "default"),
    [
        (Kind.DATASET, "late-data", "warn"),
        (Kind.ROUTE, "approval", "exceptions"),
        (Kind.ROUTE, "approval-group", "slice"),
        (Kind.ROUTE, "mass-delete-number", "100"),
        (Kind.ROUTE, "mass-delete-share", "10%"),
        (Kind.ROUTE, "mass-delete-when", "either"),
        (Kind.ROUTE, "mass-delete-least", "10"),
        (Kind.ROUTE, "hold-alert-after", "1d"),
        (Kind.FLOW, "catch-up", "latest"),
        (Kind.FLOW, "overlap", "skip"),
        (Kind.FLOW, "call-priority", "normal"),
        (Kind.ROUTE, "call-priority", "normal"),
    ],
)
def test_a_choices_default_is_the_designs(kind: Kind, setting: str, default: str):
    assert {each.name: each.default for each in settings_of(kind)}[setting] == default


@pytest.mark.parametrize("typed", ["UTC", "Europe/Paris", "America/New_York"])
def test_a_time_zone_is_taken(typed: str):
    assert check(Kind.FLOW, "time-zone", typed) == typed


@pytest.mark.parametrize("typed", ["Mars/Olympus", "America", "../etc/passwd", "/etc/localtime", "utc ", "", "none"])
def test_anything_but_a_time_zone_is_refused(typed: str):
    with pytest.raises(BadValueError):
        check(Kind.FLOW, "time-zone", typed)


@pytest.mark.parametrize(
    ("typed", "canonical"),
    [("0 6 * * *", "0 6 * * *"), ("*/15  8-18 * * 1-5", "*/15 8-18 * * 1-5"), ("0,30 * * * *", "0,30 * * * *")],
)
def test_a_schedule_is_five_cron_fields_spelled_canonically(typed: str, canonical: str):
    assert check(Kind.FLOW, "schedule", typed) == canonical


@pytest.mark.parametrize(("typed", "canonical"), [("every 1m", "every 1m"), ("every  02h", "every 2h")])
def test_a_schedule_is_an_interval_of_a_minute_or_more_spelled_canonically(typed: str, canonical: str):
    assert check(Kind.FLOW, "schedule", typed) == canonical


def test_an_interval_under_a_minute_is_refused_saying_it_comes_later():
    with pytest.raises(BadValueError) as refused:
        check(Kind.FLOW, "schedule", "every 30s")

    assert (
        refused.value.expected == "A schedule is an interval of a minute or more: intervals under a minute come later."
    )


def test_an_interval_over_366_days_is_refused_saying_so():
    with pytest.raises(BadValueError) as refused:
        check(Kind.FLOW, "schedule", "every 9999999d")

    assert (
        refused.value.expected
        == "A schedule is an interval of at most 366 days: intervals over 366 days are not taken."
    )


@pytest.mark.parametrize("typed", ["0 6 * *", "0 6 * * * *", "daily", "0 6 * * MON", "", "60 * * * *", "every 15"])
def test_anything_but_five_cron_fields_or_an_interval_is_refused_for_a_schedule(typed: str):
    with pytest.raises(BadValueError):
        check(Kind.FLOW, "schedule", typed)


def test_none_is_taken_where_a_setting_may_have_no_value():
    assert check(Kind.FLOW, "schedule", "none") == "none"


def test_none_is_refused_where_a_setting_needs_a_value():
    with pytest.raises(BadValueError):
        check(Kind.DATASET, "look-back", "none")


def test_a_setting_that_may_have_no_value_says_so():
    with pytest.raises(BadValueError) as refused:
        check(Kind.FLOW, "schedule", "daily")

    assert refused.value.expected == (
        "A schedule is five cron fields, such as 0 6 * * *, or an interval of a minute or more, such as every 15m,"
        " or none."
    )


@pytest.mark.parametrize(
    ("typed", "canonical"),
    [
        ("2026-12-01T06:00+00:00", "2026-12-01T06:00:00+00:00"),
        ("2026-12-01T06:00:00+01:00", "2026-12-01T06:00:00+01:00"),
        ("2026-12-01T06:00Z", "2026-12-01T06:00:00+00:00"),
    ],
)
def test_a_time_with_its_offset_is_spelled_canonically(typed: str, canonical: str):
    assert check(Kind.FLOW, "paused-until", typed) == canonical


@pytest.mark.parametrize("typed", ["2026-12-01T06:00", "tomorrow", "2026-13-01T06:00+00:00"])
def test_a_time_without_its_offset_is_refused(typed: str):
    with pytest.raises(BadValueError):
        check(Kind.FLOW, "paused-until", typed)


@pytest.mark.parametrize("setting", ["key", "source", "write-mode", "write_mode", "partition-scheme"])
def test_a_name_the_code_decides_is_refused_as_decided_by_the_code(setting: str):
    with pytest.raises(DecidedByCodeError) as refused:
        check(Kind.DATASET, setting, "order_number")

    assert (refused.value.kind, refused.value.setting) == (Kind.DATASET, setting)


def test_a_setting_the_kind_does_not_have_is_unknown():
    with pytest.raises(UnknownSettingError) as refused:
        check(Kind.DATASET, "colour", "blue")

    assert (refused.value.kind, refused.value.setting) == (Kind.DATASET, "colour")


def test_a_setting_of_another_kind_is_unknown():
    with pytest.raises(UnknownSettingError):
        check(Kind.DATASET, "schedule", "0 6 * * *")


# -- what waits for a person (approval-gate, design decision 5) --------------


@pytest.mark.parametrize(
    ("setting", "typed", "canonical"),
    [
        ("approval", "watch", "watch"),
        ("approval", "always", "every-delivery"),
        ("approval", "per-record", "every-record"),
        ("approval-group", " department ", "department"),
        ("mass-delete-number", "0050", "50"),
        ("mass-delete-number", "none", "none"),
        ("mass-delete-share", "12.50 %", "12.5%"),
        ("mass-delete-share", "none", "none"),
        ("mass-delete-least", "0", "0"),
        ("hold-alert-after", "12h", "12h"),
        ("approval-rule.price-moves", " price  moves over 30 %", "price moves over 30%"),
        ("approval-rule.price-moves", "off", "off"),
    ],
)
def test_an_approval_setting_is_spelled_canonically(setting: str, typed: str, canonical: str):
    assert check(Kind.ROUTE, setting, typed) == canonical


@pytest.mark.parametrize(
    ("setting", "typed", "expected"),
    [
        ("approval-group", "", f"An approval-group is {WHAT_A_GROUP_IS}."),
        ("approval-group", "a\tb", f"An approval-group is {WHAT_A_GROUP_IS}."),
        ("approval-group", "d" * 101, f"An approval-group is {WHAT_A_GROUP_IS}."),
        (
            "mass-delete-share",
            "110%",
            "A mass-delete-share is a percentage from 0% to 100%, such as 10%, or none.",
        ),
        ("mass-delete-number", "-1", "A mass-delete-number is a whole number from 0 up, or none."),
        ("mass-delete-least", "none", "A mass-delete-least is a whole number from 0 up."),
        ("approval-rule.price-moves", "price jumps", f"An approval-rule.price-moves is {WHAT_A_RULE_IS}."),
    ],
)
def test_a_wrong_approval_value_says_what_is_expected(setting: str, typed: str, expected: str):
    with pytest.raises(BadValueError) as refused:
        check(Kind.ROUTE, setting, typed)

    assert refused.value.expected == expected


@pytest.mark.parametrize("setting", ["approval", "approval-group", "approval-rule.price", "tries"])
def test_a_value_longer_than_any_is_refused_without_being_repeated_whole(setting: str):
    with pytest.raises(BadValueError) as refused:
        check(Kind.ROUTE, setting, "a" + " " * 64_000)

    article = "An" if setting.startswith("a") else "A"
    assert refused.value.expected == f"{article} {setting} is at most 300 characters long."
    assert len(str(refused.value)) < 100


def test_a_rule_whose_spelling_is_longer_than_any_value_is_refused():
    typed = "p" * 278 + " changes,hold delivery"
    assert len(typed) == 300 and check(Kind.ROUTE, "approval-rule.price", typed[1:]) == typed[1:].replace(",", ", ")

    with pytest.raises(BadValueError) as refused:
        check(Kind.ROUTE, "approval-rule.price", typed)

    assert refused.value.expected == "An approval-rule.price is at most 300 characters long."


def test_a_rule_of_any_name_is_a_setting_that_is_off_until_it_is_set():
    assert setting_named(Kind.ROUTE, "approval-rule.price-moves").default == "off"


@pytest.mark.parametrize(
    "setting", ["approval-rule.", "approval-rule.Price", "approval-rule.no_free", "approval-rule", "approval-rule.1st"]
)
def test_a_rule_without_a_name_a_rule_can_have_is_unknown(setting: str):
    with pytest.raises(UnknownSettingError):
        check(Kind.ROUTE, setting, "any new")


def test_only_a_route_has_approval_rules():
    with pytest.raises(UnknownSettingError):
        check(Kind.FLOW, "approval-rule.price-moves", "any new")
