"""When a record changed, how a read asks for what changed since, and the mark of a deleted one (design decisions 4, 7).

Spec: http-connector, "Only what changed is asked for", "A record marked as deleted is deleted".
"""

from datetime import UTC, date, datetime

import pytest

from fcon_connector_http.changed import ChangedSince, Marked, asked_since, position_at, spelled
from fcon_sdk.changes import Fail

SINCE = ChangedSince("updated_since", field="updated_at")
BEGAN = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("given", "moment"),
    [
        ("2026-12-26T10:00:00Z", datetime(2026, 12, 26, 10, tzinfo=UTC)),
        ("2026-12-26T15:30:00+05:30", datetime(2026, 12, 26, 10, tzinfo=UTC)),
        ("2026-12-26 10:00:00", datetime(2026, 12, 26, 10, tzinfo=UTC)),
        ("2026-12-26", date(2026, 12, 26)),
        (None, None),
        ("", None),
    ],
    ids=["utc", "offset", "no-offset", "a-day", "null", "empty"],
)
def test_a_record_says_when_it_changed(given: object, moment: object):
    assert SINCE.moment_of({"updated_at": given}) == moment


@pytest.mark.parametrize("given", ["yesterday", 1766700000, "0001-01-01T00:00:00+05:00"])
def test_a_change_time_that_is_no_time_fails_naming_its_field_only(given: object):
    with pytest.raises(Fail) as failed:
        SINCE.moment_of({"updated_at": given})

    assert (
        failed.value.reason == "a record's \"updated_at\" is not a time in ISO 8601, so its changes can't be asked for"
    )


def test_a_record_without_the_field_does_not_say_when_it_changed():
    assert SINCE.moment_of({"id": 1}) is None


def test_the_position_is_the_latest_change():
    assert position_at(datetime(2026, 12, 26, 10, tzinfo=UTC), BEGAN, "/orders") == {
        "at": "2026-12-26T10:00:00+00:00",
        "of": "/orders",
    }


def test_the_position_is_never_beyond_the_start_of_the_read():
    assert position_at(datetime(2026, 12, 26, 13, tzinfo=UTC), BEGAN, "/orders") == {
        "at": "2026-12-26T12:00:00+00:00",
        "of": "/orders",
    }


def test_a_days_position_is_never_beyond_the_day_of_the_read():
    assert position_at(date(2026, 12, 27), BEGAN, "/orders") == {"at": "2026-12-26", "of": "/orders"}


@pytest.mark.parametrize(
    ("at", "asked"),
    [("2026-12-26T09:50:00+00:00", "2026-12-26T09:50:00Z"), ("2026-12-25", "2026-12-25")],
    ids=["a-time", "a-day"],
)
def test_a_read_asks_for_what_changed_since_its_position(at: str, asked: str):
    since = asked_since({"at": at, "of": "/orders"}, "/orders")

    assert since is not None and spelled(since) == asked


@pytest.mark.parametrize(
    "position",
    [None, "2026-12-26", {"at": "2026-12-26", "of": "/prices"}],
    ids=["none", "another-source", "another-list"],
)
def test_a_position_of_something_else_asks_for_everything(position: str | dict[str, str] | None):
    assert asked_since(position, "/orders") is None  # pyright: ignore[reportArgumentType]  # a position is JSON


@pytest.mark.parametrize(
    ("record", "is_deleted"),
    [
        ({"status": "archived"}, True),
        ({"status": "open"}, False),
        ({}, False),
        ({"state": {"gone": True}}, False),
    ],
    ids=["marked", "another-value", "no-field", "another-field"],
)
def test_a_record_is_deleted_only_by_the_mark(record: dict[str, object], is_deleted: bool):
    assert Marked("status", "archived").is_on(record) is is_deleted


def test_a_mark_may_be_inside_the_record():
    assert Marked("state.gone", True).is_on({"state": {"gone": True}})


@pytest.mark.parametrize(
    ("mark", "value", "is_deleted"),
    [(True, 1, False), (False, 0, False), (1, True, False), (0, False, False), (True, True, True), (1, 1.0, True)],
    ids=["true-not-1", "false-not-0", "1-not-true", "0-not-false", "true", "a-number-as-another"],
)
def test_a_mark_of_true_or_false_is_never_a_number(mark: object, value: object, is_deleted: bool):
    assert Marked("status", mark).is_on({"status": value}) is is_deleted
