"""Where a changes-only read starts: the slice's position, less the dataset's look-back (stored-data, HC-04).

Spec: stored-data, "A row read again inside the look-back is taken once". The settings in force and
a whole read are tested in test_worker_reads.py.
"""

from datetime import timedelta

import pytest

from fcon_sdk.values import JsonValue
from fcon_server.worker.look_back import less_look_back

HOUR = timedelta(hours=1)


@pytest.mark.parametrize(
    ("position", "start"),
    [
        ("2026-12-22T10:00:00+00:00", "2026-12-22T09:00:00+00:00"),
        ("2026-12-22T10:00:00", "2026-12-22T09:00:00"),
        ("2026-12-22T00:30:00Z", "2026-12-21T23:30:00+00:00"),
        ("2026-12-22", "2026-12-21"),
        ({"at": "2026-12-22T10:00:00+00:00", "of": "EN"}, {"at": "2026-12-22T09:00:00+00:00", "of": "EN"}),
    ],
    ids=["a-time", "a-time-without-a-zone", "over-midnight", "a-day-is-read-whole", "an-object-with-the-time"],
)
def test_a_position_that_is_a_time_starts_the_look_back_earlier(position: JsonValue, start: JsonValue):
    assert less_look_back(position, HOUR) == start


@pytest.mark.parametrize(
    "position",
    [None, 1002, "b-17", "20261222", "2026-12-32", {"offset": 2}, {"at": 7}, "0001-01-01T00:30:00"],
    ids=[
        "none",
        "a-number",
        "a-text",
        "a-number-as-text",
        "no-such-day",
        "an-offset",
        "at-not-a-time",
        "the-first-hour",
    ],
)
def test_any_other_position_is_left_as_it_is(position: JsonValue):
    assert less_look_back(position, HOUR) == position


def test_without_a_look_back_a_read_starts_where_the_last_one_stopped():
    assert less_look_back("2026-12-22T10:00:00Z", timedelta(0)) == "2026-12-22T10:00:00Z"
