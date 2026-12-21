"""Reading pushed events from a body: one event object or a list of them, in `fcon data push`'s shape (webhooks decision 5)."""

from decimal import Decimal

import pytest

from fcon_server.events.envelope import BodyNotJsonError, events_in
from fcon_server.events.inbox import Event, EventRefusedError


def test_a_body_of_one_event_object_is_that_event():
    assert events_in(b'{"id": "evt-1", "record": {"order_id": 1001}}') == [
        Event("evt-1", record={"order_id": 1001}),
    ]


def test_a_body_of_a_list_is_its_events_in_order():
    body = b'[{"id": "evt-1", "key": "1001"}, {"id": "evt-2", "key": 1002}]'

    assert [event.event_id for event in events_in(body)] == ["evt-1", "evt-2"]


def test_an_events_numbers_stay_exact():
    [event] = events_in(b'{"id": "evt-1", "record": {"price": 19.99}}')

    assert event.record == {"price": Decimal("19.99")}


@pytest.mark.parametrize(
    "body", [b"not json", b'"evt-1"', b"\xff\xfe", b"[1, 2"], ids=["text", "string", "bytes", "cut"]
)
def test_a_body_that_is_not_an_event_object_or_a_list_is_refused(body: bytes):
    with pytest.raises(BodyNotJsonError):
        events_in(body)


def test_an_item_that_is_not_an_event_is_refused_by_its_place():
    with pytest.raises(EventRefusedError) as caught:
        events_in(b'[{"id": "evt-1", "key": "1001"}, {"key": "1002"}]')

    assert str(caught.value) == "event 2: an event needs its id, a text"


def test_an_item_that_is_not_an_object_is_refused_by_its_place():
    with pytest.raises(EventRefusedError) as caught:
        events_in(b'[{"id": "evt-1", "key": "1001"}, 7]')

    assert str(caught.value) == "event 2: an event is a JSON object"
