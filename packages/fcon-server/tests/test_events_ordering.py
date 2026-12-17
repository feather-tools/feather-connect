"""Which of a record's events counts (events-and-readiness, design decision 4, "A record's newest event kept").

The owner's choice A, 17-Dec-2026: an event older than the one kept for its key is never sealed.
"Older" compares the source's numbers when both events have one, else their own times when both
have one; an event with neither is never older; an equal one is older, since it adds nothing.
"""

from datetime import UTC, datetime

from fcon_server.events.ordering import EventMark, is_older, newest

TEN = datetime(2026, 10, 18, 10, 0, tzinfo=UTC)
TEN_FIVE = datetime(2026, 10, 18, 10, 5, tzinfo=UTC)


def test_an_event_with_a_lower_number_is_older():
    assert is_older(EventMark(sequence=1), EventMark(sequence=2))


def test_an_event_with_a_higher_number_is_not_older_whatever_its_time():
    assert not is_older(EventMark(sequence=3, time=TEN), EventMark(sequence=2, time=TEN_FIVE))


def test_an_event_with_an_earlier_time_is_older_when_neither_has_a_number():
    assert is_older(EventMark(time=TEN), EventMark(time=TEN_FIVE))


def test_times_decide_when_only_one_has_a_number():
    assert is_older(EventMark(sequence=7, time=TEN), EventMark(time=TEN_FIVE))


def test_an_event_with_neither_a_number_nor_a_time_is_never_older():
    assert not is_older(EventMark(), EventMark(sequence=2, time=TEN_FIVE))


def test_an_event_is_never_older_than_one_kept_with_neither():
    assert not is_older(EventMark(sequence=1, time=TEN), EventMark())


def test_an_event_equal_to_the_one_kept_is_older():
    assert is_older(EventMark(sequence=2), EventMark(sequence=2))


def test_the_newest_of_a_keys_events_counts_whatever_order_they_came_in():
    marks = [EventMark(sequence=2), EventMark(sequence=1)]

    assert newest(marks) == 0


def test_a_later_event_with_no_mark_counts_over_an_earlier_one():
    marks = [EventMark(sequence=2), EventMark()]

    assert newest(marks) == 1
