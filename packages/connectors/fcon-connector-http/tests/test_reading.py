"""Reading a list: its records, every page, only what changed, the mark of a deleted one (issue #210).

Spec: http-connector, from "The flow says where the records are" to "A record missing from a list
is kept"; design decisions 4, 5 and 7.
"""

import io
import json
import logging
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from fcon_connector_http.answers import Answer
from fcon_connector_http.calls import Request
from fcon_connector_http.changed import ChangedSince, Marked
from fcon_connector_http.pages import CursorIn, NextLink, Offset, PageNumber
from fcon_connector_http.reading import RecordSource
from fcon_sdk.boundary.frames import DELETED_KEYS_CAP, write_frame
from fcon_sdk.boundary.signing_in import SignInFail
from fcon_sdk.boundary.web import PassingAnswer, WebAnswer
from fcon_sdk.changes import Block, Fail, Retry
from fcon_sdk.connectors import implements
from fcon_sdk.values import Deleted, JsonValue

from .conftest import BASE_URL, Call, MakeContext, answer_of, blocks_of, busy, ids_of, refused_as

SINCE = ChangedSince("updated_since", field="updated_at")


def orders(**options: Any) -> RecordSource:
    """The list "/orders", its records keyed by "id", with the test's options."""
    given: dict[str, Any] = {"path": "/orders", "key": "id", **options}
    return RecordSource(**given)


def under_their_numbers(answer: Answer) -> list[dict[str, object]]:
    """A flow's own function: the orders an answer holds each under its number."""
    return list(answer.body["orders"].values())


def one_page(request: Request, answer: Answer) -> None:
    """A flow's own function: no page follows."""


def the_same_page(request: Request, answer: Answer) -> Request:
    """A flow's own function with a mistake: the page just read follows."""
    return request


def changed(number: int, at: str | None, **given: object) -> dict[str, object]:
    """An order changed at a time of 26-Dec-2026."""
    return {"id": number, "updated_at": None if at is None else f"2026-12-26T{at}:00Z", **given}


def pages(*answers: list[dict[str, object]], size: int = 2):
    """An API answering each page number with one of the answers, and nothing after them."""

    def answer(call: Call) -> WebAnswer:
        number = int(call.query["page"])
        return answer_of(answers[number - 1] if number <= len(answers) else [])

    return PageNumber("page", size=size), answer


# -- where the records are ---------------------------------------------------------------------------


def test_the_records_are_read_from_their_place_in_the_answer(context: MakeContext):
    ctx = context(lambda _: answer_of('{"data": {"orders": [{"id": 1001, "total": 12.10}, {"id": 1002}]}}'))

    [block] = blocks_of(orders(records="data.orders"), ctx)

    assert (block.records, block.last) == (({"id": 1001, "total": Decimal("12.10")}, {"id": 1002}), True)


def test_an_answer_that_is_the_list_needs_no_place(context: MakeContext):
    assert ids_of(blocks_of(orders(), context(lambda _: answer_of([{"id": 1001}])))) == [1001]


def test_the_lists_parameters_are_sent(context: MakeContext):
    ctx = context(lambda _: answer_of([]))

    blocks_of(orders(params={"status": "paid"}), ctx)

    assert ctx.http.calls[0].target == "/orders?status=paid"


def test_the_flows_own_function_finds_the_records(context: MakeContext):
    ctx = context(lambda _: answer_of({"orders": {"1001": {"id": 1001}, "1002": {"id": 1002}}}))

    blocks = blocks_of(orders(records=under_their_numbers), ctx)

    assert ids_of(blocks) == [1001, 1002]


@pytest.mark.parametrize("given", [None, "orders", {"id": 1}], ids=["nothing", "a-text", "an-object"])
def test_a_function_that_gives_no_list_fails_the_read(context: MakeContext, given: object):
    def finds_none(_: Answer) -> object:
        return given

    with pytest.raises(Fail, match=r"^the flow's function gave no list of records for the answer of /orders$"):
        blocks_of(orders(records=finds_none), context(lambda _: answer_of([])))


@pytest.mark.parametrize("body", [{"data": {"orders": []}}, {"data": {"items": {"id": 1}}}], ids=["none", "no-list"])
def test_a_wrong_place_fails_saying_where_it_looked(context: MakeContext, body: object):
    with pytest.raises(Fail, match=r'^the answer of /orders has no list at "data.items"$'):
        blocks_of(orders(records="data.items"), context(lambda _: answer_of(body)))


def test_an_answer_that_should_be_a_list_and_is_not_fails(context: MakeContext):
    with pytest.raises(Fail, match=r"^the answer of /orders is not a list: say where in it the records are$"):
        blocks_of(orders(), context(lambda _: answer_of({"orders": []})))


@pytest.mark.parametrize(
    ("place", "answer"),
    [
        ("orders", answer_of({"orders": None})),
        (None, answer_of(None)),
        ("orders", answer_of("", 204)),
        (under_their_numbers, answer_of("", 204)),
    ],
    ids=["null-at-the-place", "null", "no-content", "no-content-for-a-function"],
)
def test_nothing_where_the_records_are_is_an_empty_list(context: MakeContext, place: Any, answer: WebAnswer):
    [block] = blocks_of(orders(records=place), context(lambda _: answer))

    assert (block.records, block.last) == ((), True)


def test_a_key_no_record_has_fails_the_read(context: MakeContext):
    with pytest.raises(Fail, match=r'^no record on page 1 of /orders has the field "ID": check key=$'):
        blocks_of(orders(key="ID"), context(lambda _: answer_of([{"id": 1001}, {"id": 1002}])))


def test_a_record_that_is_no_object_fails_the_read(context: MakeContext):
    with pytest.raises(Fail, match=r"^the answer of /orders holds a record that is not an object$"):
        blocks_of(orders(), context(lambda _: answer_of(["1001"])))


def test_a_long_list_is_given_in_blocks(context: MakeContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_connector_http.reading.BLOCK_RECORDS", 2)
    ctx = context(lambda _: answer_of([{"id": number} for number in range(5)]))

    blocks = blocks_of(orders(), ctx)

    assert [(len(block.records), block.last) for block in blocks] == [(2, False), (2, False), (1, True)]


# -- pages ---------------------------------------------------------------------------------------------


def test_every_page_is_read(context: MakeContext):
    way, answer = pages([{"id": 1}, {"id": 2}], [{"id": 3}, {"id": 4}], [{"id": 5}])

    assert ids_of(blocks_of(orders(pages=way), context(answer))) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("way", [PageNumber("page", size=100), Offset("offset", size=100)], ids=["number", "offset"])
def test_an_api_that_gives_fewer_than_it_is_asked_for_is_read_to_its_end(context: MakeContext, way: Any):
    everything = [{"id": number} for number in range(250)]

    def answer(call: Call) -> WebAnswer:
        """At most 50 orders, whatever is asked for."""
        at = int(call.query.get("offset", 50 * (int(call.query.get("page", 1)) - 1)))
        return answer_of(everything[at : at + 50])

    assert ids_of(blocks_of(orders(pages=way), context(answer))) == list(range(250))


def by_page(*answers: WebAnswer) -> Any:
    """An API answering each page number with one of the answers, the last one again for any later page."""

    def answer(call: Call) -> WebAnswer:
        return answers[min(int(call.query["page"]), len(answers)) - 1]

    return answer


NUMBERED = PageNumber("page", size=2)
MORE_NOT_FOUND = (
    "the answer of /orders has more pages, and the way the flow names did not find the next: check its pages="
)


def test_a_page_shorter_than_the_one_before_it_is_not_the_end(context: MakeContext):
    way, answer = pages([{"id": 1}, {"id": 2}], [{"id": 3}], [{"id": 4}, {"id": 5}])

    assert ids_of(blocks_of(orders(pages=way), context(answer))) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("status", [404, 410])
@pytest.mark.parametrize("body", ["", {"message": "no such page"}], ids=["empty", "json"])
@pytest.mark.parametrize("before", [1, 2], ids=["second-page", "third-page"])
def test_a_page_not_found_after_the_first_is_the_end(context: MakeContext, status: int, body: object, before: int):
    given = [answer_of([{"id": number}]) for number in range(before)]
    ctx = context(by_page(*given, answer_of(body, status)))

    assert ids_of(blocks_of(orders(pages=NUMBERED), ctx)) == list(range(before))


@pytest.mark.parametrize(
    ("missing", "reason"),
    [
        (
            answer_of("<html>", 404),
            "page 2 of /orders answered 404 with something other than JSON: check that the API has that path",
        ),
        (answer_of("", 404, is_redirected=True), "page 2 of /orders was redirected to an address that answered 404"),
        (answer_of("", 400), "page 2 of /orders answered 400"),
    ],
    ids=["a-web-page", "redirected", "refused"],
)
def test_another_answer_than_the_apis_not_found_is_never_the_end(context: MakeContext, missing: WebAnswer, reason: str):
    with pytest.raises(Fail) as failed:
        blocks_of(orders(pages=NUMBERED), context(by_page(answer_of([{"id": 1}]), missing)))

    assert failed.value.reason == reason


def test_a_page_a_cursor_names_is_never_missing_at_the_end(context: MakeContext):
    ctx = context(lambda call: answer_of("", 404) if "cursor" in call.query else answer_of({"orders": [], "next": 2}))

    with pytest.raises(Fail, match=r"^page 2 of /orders answered 404$"):
        blocks_of(orders(records="orders", pages=CursorIn("next", "cursor")), ctx)


def test_a_page_not_found_ends_no_list_whose_page_before_said_there_is_more(context: MakeContext):
    ctx = context(by_page(answer_of({"orders": [{"id": 1}], "has_more": True}), answer_of("", 404)))

    with pytest.raises(Fail) as failed:
        blocks_of(orders(records="orders", pages=PageNumber("page", size=100)), ctx)

    assert failed.value.reason == MORE_NOT_FOUND


def test_an_empty_page_ends_a_list_whose_full_pages_all_say_there_is_more(context: MakeContext):
    full = answer_of({"orders": [{"id": 1}], "has_more": True})
    ctx = context(by_page(full, answer_of({"orders": [], "has_more": False})))

    blocks = blocks_of(orders(records="orders", pages=PageNumber("page", size=1)), ctx)

    assert [record["id"] for block in blocks for record in block.records] == [1]


def test_more_pages_than_the_flow_names_fail_the_read(context: MakeContext):
    link = {"Link": f'<{BASE_URL}/orders?page=2>; rel="next"'}

    with pytest.raises(Fail) as failed:
        blocks_of(orders(), context(lambda _: answer_of([{"id": 1}], headers=link)))

    assert failed.value.reason == "the answer of /orders has more pages, and the flow names no way they follow"


def test_more_pages_than_the_named_way_finds_fail_the_read(context: MakeContext):
    def answer(call: Call) -> WebAnswer:
        """Two orders, then one, still saying there are more."""
        given = [{"id": 1}, {"id": 2}] if call.query["offset"] == "0" else [{"id": 3}]
        return answer_of({"orders": given, "has_more": True})

    with pytest.raises(Fail) as failed:
        blocks_of(orders(records="orders", pages=Offset("offset", size=100)), context(answer))

    assert failed.value.reason == MORE_NOT_FOUND


def test_the_flows_own_function_decides_which_page_is_the_last(context: MakeContext):
    ctx = context(lambda _: answer_of({"orders": [{"id": 1}], "has_more": True}))

    assert ids_of(blocks_of(orders(records="orders", pages=one_page), ctx)) == [1]


@pytest.mark.parametrize(
    ("way", "body", "headers", "again"),
    [
        (CursorIn("next", "cursor"), {"orders": [], "next": "c-1"}, {}, "the cursor"),
        (NextLink("next"), {"orders": [], "next": "?page=2"}, {}, "the link"),
        (NextLink(), {"orders": []}, {"Link": "</api/orders?page=2>; rel=next"}, "the link"),
        (the_same_page, {"orders": []}, {}, "the same page"),
    ],
    ids=["cursor", "link", "link-header", "function"],
)
def test_a_page_seen_before_stops_the_read(
    context: MakeContext, way: Any, body: object, headers: dict[str, str], again: str
):
    ctx = context(lambda _: answer_of(body, headers=headers))

    with pytest.raises(Fail, match=f"{again} came back a second time"):
        blocks_of(orders(records="orders", pages=way), ctx)

    assert len(ctx.http.calls) <= 2


def test_an_api_that_ignores_the_page_asked_for_stops_the_read(context: MakeContext):
    ctx = context(lambda _: answer_of([{"id": 1}, {"id": 2}]))

    with pytest.raises(Fail, match=r"^page 2 of /orders gave the same records as an earlier one$"):
        blocks_of(orders(pages=PageNumber("page", size=2)), ctx)


def test_a_first_page_given_again_with_no_cursor_is_not_the_end(context: MakeContext):
    first = {"orders": [{"id": 1}, {"id": 2}], "next": "c-2"}
    ctx = context(lambda call: answer_of(first if "cursor" not in call.query else {"orders": first["orders"]}))

    with pytest.raises(Fail, match=r"^page 2 of /orders gave the same records as an earlier one$"):
        blocks_of(orders(records="orders", pages=CursorIn("next", "cursor")), ctx)


def test_a_last_page_given_again_is_the_end(context: MakeContext):
    ctx = context(by_page(answer_of([{"id": 1}, {"id": 2}]), answer_of([{"id": 3}])))

    assert set(ids_of(blocks_of(orders(pages=NUMBERED), ctx))) == {1, 2, 3}
    assert len(ctx.http.calls) == 3


def test_a_page_before_the_last_given_again_stops_the_read(context: MakeContext):
    first, second = answer_of([{"id": 1}]), answer_of([{"id": 2}])

    with pytest.raises(Fail, match=r"^page 3 of /orders gave the same records as an earlier one$"):
        blocks_of(orders(pages=NUMBERED), context(by_page(first, second, first)))


def test_pages_that_mix_the_same_records_for_ever_stop_the_read(context: MakeContext):
    """Each page leaves out another of the same 30 orders."""
    ctx = context(lambda call: answer_of([{"id": n} for n in range(30) if n != int(call.query["page"])]))

    with pytest.raises(
        Fail, match=r"^20 pages of /orders in a row brought no record not read before, and the list goes on$"
    ):
        blocks_of(orders(pages=NUMBERED), ctx)


def empty_pages(count: int) -> Any:
    """An API that gives so many empty pages, each with a new cursor, then order 1."""

    def answer(call: Call) -> WebAnswer:
        at = int(call.query.get("cursor", 0))
        return answer_of({"orders": [] if at < count else [{"id": 1}], "next": at + 1 if at < count else None})

    return answer


def test_a_cursor_that_moves_on_for_ever_over_nothing_stops_the_read(context: MakeContext):
    ctx = context(empty_pages(1000))

    with pytest.raises(
        Fail, match=r"^20 pages of /orders in a row brought no record not read before, and the list goes on$"
    ):
        blocks_of(orders(records="orders", pages=CursorIn("next", "cursor")), ctx)

    assert len(ctx.http.calls) == 20


def test_some_empty_pages_do_not_stop_the_read(context: MakeContext):
    ctx = context(empty_pages(19))

    assert ids_of(blocks_of(orders(records="orders", pages=CursorIn("next", "cursor")), ctx)) == [1]


def test_a_record_moved_to_the_last_page_as_it_is_read_does_not_stop_the_read(context: MakeContext):
    way, answer = pages([{"id": 1}, {"id": 2}], [{"id": 2}])

    assert ids_of(blocks_of(orders(pages=way), context(answer))) == [1, 2, 2]


def test_a_page_that_may_pass_is_tried_again_naming_the_page_and_its_status(context: MakeContext):
    def answer(call: Call) -> WebAnswer:
        if call.query["page"] == "3":
            raise PassingAnswer(503, timedelta(seconds=7), busy(call).reason)
        return answer_of([{"id": f"{call.query['page']}-{number}"} for number in range(2)])

    with pytest.raises(Retry) as raised:
        blocks_of(orders(pages=PageNumber("page", size=2)), context(answer))

    assert (raised.value.reason, raised.value.after) == ("page 3 of /orders answered 503", timedelta(seconds=7))


def test_a_page_that_can_not_be_reached_is_tried_again_saying_so(context: MakeContext):
    def answer(_: Call) -> WebAnswer:
        raise Retry(reason="GET shop.example.test could not be reached: refused")

    with pytest.raises(Retry) as raised:
        blocks_of(orders(), context(answer))

    assert raised.value.reason == "page 1 of /orders: GET shop.example.test could not be reached: refused"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"message": "no such view"}, "page 1 of /orders answered 404: no such view"),
        ("<html>", "page 1 of /orders answered 404"),
    ],
    ids=["with-its-message", "without"],
)
def test_a_page_refused_fails_the_read_with_its_status(context: MakeContext, body: object, reason: str):
    with pytest.raises(Fail) as failed:
        blocks_of(orders(), context(lambda _: answer_of(body, 404)))

    assert failed.value.reason == reason


# -- only what changed ---------------------------------------------------------------------------------


def test_the_first_read_asks_for_everything(context: MakeContext):
    ctx = context(lambda _: answer_of([changed(1001, "10:00")]))

    blocks = blocks_of(orders(changed=SINCE), ctx)

    assert ctx.http.calls[0].target == "/orders"
    assert blocks[-1].cursor == {"at": "2026-12-26T10:00:00+00:00", "of": "/orders"}


def test_the_next_read_asks_for_what_changed_since(context: MakeContext):
    ctx = context(lambda _: answer_of([]))

    blocks_of(orders(changed=SINCE), ctx, {"at": "2026-12-26T09:50:00+00:00", "of": "/orders"})

    assert ctx.http.calls[0].query == {"updated_since": "2026-12-26T09:50:00Z"}


def test_other_parameters_than_the_last_read_had_ask_for_everything(context: MakeContext):
    ctx = context(lambda _: answer_of([]))

    blocks_of(
        orders(changed=SINCE, params={"status": "paid"}), ctx, {"at": "2026-12-26T09:50:00+00:00", "of": "/orders"}
    )

    assert ctx.http.calls[0].query == {"status": "paid"}


def test_no_position_is_given_before_the_last_block(context: MakeContext):
    way, answer = pages([changed(1, "11:00"), changed(2, "08:00")], [changed(3, "09:00")])

    blocks = blocks_of(orders(changed=SINCE, pages=way), context(answer))

    assert [block.cursor for block in blocks] == [None, {"at": "2026-12-26T11:00:00+00:00", "of": "/orders"}]


def test_a_read_that_finds_nothing_leaves_the_position(context: MakeContext):
    pos: JsonValue = {"at": "2026-12-26T09:50:00+00:00", "of": "/orders"}

    [block] = blocks_of(orders(changed=SINCE), context(lambda _: answer_of([])), pos)

    assert (block.cursor, block.last) == (None, True)


def test_records_older_than_asked_for_do_not_move_the_position_back(context: MakeContext):
    pos: JsonValue = {"at": "2026-12-26T09:50:00+00:00", "of": "/orders"}

    [block] = blocks_of(orders(changed=SINCE), context(lambda _: answer_of([changed(1001, "08:00")])), pos)

    assert block.cursor is None


def test_records_never_changed_are_read(context: MakeContext):
    [block] = blocks_of(orders(changed=SINCE), context(lambda _: answer_of([changed(1001, None)])))

    assert (ids_of([block]), block.cursor) == ([1001], None)


def test_a_change_field_no_record_has_fails_the_read(context: MakeContext):
    with pytest.raises(Fail, match=r'^no record of /orders has the field "updated_at", by which its changes are asked'):
        blocks_of(orders(changed=SINCE), context(lambda _: answer_of([{"id": 1001}])))


def test_an_older_copy_of_a_record_never_follows_a_newer_one(context: MakeContext):
    way, answer = pages([changed(1, "11:00"), changed(2, "10:00")], [changed(1, "09:00")])

    assert ids_of(blocks_of(orders(changed=SINCE, pages=way), context(answer))) == [1, 2]


def test_a_copy_that_says_no_time_lets_no_older_one_follow(context: MakeContext):
    way, answer = pages([changed(1, "12:00"), changed(2, "10:00")], [changed(1, None)], [changed(1, "11:00")])

    blocks = blocks_of(orders(changed=SINCE, pages=way), context(answer))

    assert [record["updated_at"] for block in blocks for record in block.records if record["id"] == 1] == [
        "2026-12-26T12:00:00Z",
        None,
    ]


def test_a_list_not_asked_by_change_is_read_whole_with_no_position(context: MakeContext):
    [block] = blocks_of(orders(), context(lambda _: answer_of([changed(1001, "10:00")])))

    assert block.cursor is None


# -- deleted ones ----------------------------------------------------------------------------------------


def test_a_record_with_the_mark_is_deleted(context: MakeContext):
    ctx = context(lambda _: answer_of([{"id": 1001, "status": "paid"}, {"id": 1002, "status": "archived"}]))

    blocks = blocks_of(orders(deleted=Marked("status", "archived")), ctx)

    assert (ids_of(blocks), [d for block in blocks for d in block.deletes]) == ([1001], [Deleted("1002")])


def test_deletes_come_in_blocks_of_their_own_before_the_last_block(context: MakeContext):
    """Review 4, level 2.3: the last block's records may all be skipped, their keys in its header beside no deletes."""
    way, answer = pages([{"id": 1, "gone": True}, {"id": 2}], [{"id": 3}])

    blocks = blocks_of(orders(deleted=Marked("gone", True), pages=way), context(answer))

    assert [(ids_of([block]), block.deletes) for block in blocks] == [([2], ()), ([], (Deleted("1"),)), ([3], ())]


def test_a_record_back_after_its_mark_is_not_deleted(context: MakeContext):
    way, answer = pages([changed(1, "10:00", gone=True), changed(2, "10:00")], [changed(1, "11:00")])

    blocks = blocks_of(orders(changed=SINCE, deleted=Marked("gone", True), pages=way), context(answer))

    assert (ids_of(blocks), blocks[-1].deletes) == ([2, 1], ())


def test_a_record_marked_after_it_was_given_is_only_deleted_in_its_block(context: MakeContext):
    way, answer = pages(
        [changed(1, "10:00"), changed(2, "10:00")], [changed(1, "11:00", gone=True), changed(3, "11:00")]
    )

    blocks = blocks_of(orders(changed=SINCE, deleted=Marked("gone", True), pages=way), context(answer))

    assert [(ids_of([block]), block.deletes) for block in blocks] == [([1, 2], ()), ([], (Deleted("1"),)), ([3], ())]


def test_a_record_marked_on_the_page_that_gave_it_is_not_given(context: MakeContext):
    ctx = context(lambda _: answer_of([changed(1, "10:00"), changed(2, "10:00"), changed(1, "11:00", gone=True)]))

    blocks = blocks_of(orders(changed=SINCE, deleted=Marked("gone", True)), ctx)

    assert (ids_of(blocks), [d for block in blocks for d in block.deletes]) == ([2], [Deleted("1")])


def test_a_record_marked_after_it_was_given_moves_the_position_as_any_change(context: MakeContext):
    """Review 4, rule 1: the hub deletes a record the read gave before its mark (review 3, level 1.1); none waits."""
    way, answer = pages(
        [changed(1, "08:00"), changed(2, "08:00")],
        [changed(1, "10:00", gone=True), changed(2, "09:00", gone=True), changed(3, "11:00")],
    )

    blocks = blocks_of(orders(changed=SINCE, deleted=Marked("gone", True), pages=way), context(answer))

    assert blocks[-1].cursor == {"at": "2026-12-26T11:00:00+00:00", "of": "/orders"}


def test_deletes_come_in_blocks_whose_keys_the_hub_takes_at_once(context: MakeContext):
    """Review 3, level 2.3: a hundred long keys of letters JSON escapes are more than one block's header takes."""
    keys = [f"{n:03}" + "é" * 100 for n in range(100)]
    ctx = context(lambda _: answer_of([{"id": key, "gone": True} for key in keys]))

    blocks = blocks_of(orders(deleted=Marked("gone", True)), ctx)

    sizes = [len(json.dumps([each.key for each in block.deletes])) for block in blocks]
    assert (len(blocks) > 1, max(sizes) <= DELETED_KEYS_CAP, [d.key for b in blocks for d in b.deletes]) == (
        True,
        True,
        keys,
    )


def block_frame(block: Block) -> bytes:
    """The block's frame as the host spells it at most: its deletes' keys, and each record's key as if a transform skipped it."""
    header = {
        "type": "block",
        "cursor": block.cursor,
        "deletes": len(block.deletes),
        "last": block.last,
        "read": len(block.records),
        "deleted_keys": [each.key for each in block.deletes],
        "skipped": [str(record["id"]) for record in block.records],
    }
    frame = io.BytesIO()
    write_frame(frame, header)
    return frame.getvalue()


def test_deletes_and_skipped_records_each_fit_a_blocks_frame(context: MakeContext):
    """Review 4, level 2.3 and test weakness 5: 250 long deleted keys beside 500 skipped ones are more than one header takes."""
    gone = [{"id": f"{n:03}" + "d" * 117, "gone": True} for n in range(250)]
    kept = [{"id": f"{n:03}" + "k" * 67} for n in range(500)]
    ctx = context(lambda _: answer_of(gone + kept))

    blocks = blocks_of(orders(deleted=Marked("gone", True)), ctx)

    assert all(block_frame(block) for block in blocks)  # write_frame raises for a header over its cap


def test_only_the_last_of_several_delete_blocks_is_last(context: MakeContext):
    ctx = context(lambda _: answer_of([{"id": f"{n:04}" + "é" * 100, "gone": True} for n in range(200)]))

    blocks = blocks_of(orders(deleted=Marked("gone", True)), ctx)

    assert [block.last for block in blocks] == [False] * (len(blocks) - 1) + [True]


def test_a_marked_record_without_its_key_is_given_to_be_set_aside(context: MakeContext):
    [block] = blocks_of(orders(deleted=Marked("gone", True)), context(lambda _: answer_of([{"gone": True}, {"id": 1}])))

    assert (block.records, block.deletes) == (({"gone": True}, {"id": 1}), ())


# -- one by its key ------------------------------------------------------------------------------------------


def fetched(ctx: Any, *keys: str, **options: Any):
    """The one block of a fetch of these keys, each at "/orders/{key}"."""
    [block] = orders(one="/orders/{key}", **options).fetch(ctx.ctx, keys)
    assert block.last
    return block


def test_a_record_is_fetched_by_its_key_escaped_whole(context: MakeContext):
    ctx = context(lambda _: answer_of({"id": "../admin"}))

    block = fetched(ctx, "../admin")

    assert (ctx.http.calls[0].target, ids_of([block])) == ("/orders/..%2Fadmin", ["../admin"])


def test_a_record_is_found_inside_the_answer(context: MakeContext):
    ctx = context(lambda _: answer_of({"id": "request-7", "data": {"id": 1002, "total": 5}}))

    assert fetched(ctx, "1002").records == ({"id": 1002, "total": 5},)


def shop(listed: list[dict[str, object]], *found: str, missing: WebAnswer | None = None):
    """An API whose list gives `listed`, and which finds the orders `found` by their path; any other is `missing`."""

    def answer(call: Call) -> WebAnswer:
        if call.path == "/orders":
            return answer_of(listed)
        key = call.path.rpartition("/")[2]
        if key in found:
            return answer_of(next(each for each in listed if str(each["id"]) == key))
        return missing or answer_of({"message": "no such order"}, 404)

    return answer


@pytest.mark.parametrize(
    "missing",
    [answer_of({"message": "no such order"}, 404), answer_of("", 404), answer_of("", 410)],
    ids=["not-found", "without-a-body", "gone"],
)
def test_only_the_apis_not_found_deletes_a_record(context: MakeContext, missing: WebAnswer):
    ctx = context(shop([{"id": 1001}], "1001", missing=missing))

    block = fetched(ctx, "1002")

    assert (block.records, block.deletes) == ((), (Deleted("1002"),))
    assert [call.target for call in ctx.http.calls] == ["/orders/1002", "/orders", "/orders/1001"]


def test_a_not_found_that_is_no_json_is_never_a_delete(context: MakeContext):
    ctx = context(shop([{"id": 1001}], "1001", missing=answer_of("<html>no backend</html>", 404)))

    with pytest.raises(Fail) as failed:
        fetched(ctx, "1002")

    assert failed.value.reason == (
        "/orders/{key} answered 404 with something other than JSON: check that the API has that path"
    )


def test_a_path_that_finds_not_even_a_listed_record_deletes_nothing(context: MakeContext):
    with pytest.raises(Fail) as failed:
        fetched(context(shop([{"id": 1001}, {"id": 1003}])), "1002")

    assert failed.value.reason == (
        "the path for one record, /orders/{key}, finds none, not even one that /orders gives: check one="
    )


def test_a_record_the_list_still_gives_does_not_show_its_own_path_right(context: MakeContext):
    with pytest.raises(Fail, match="finds none, not even one that /orders gives"):
        fetched(context(shop([{"id": 1002}])), "1002")


def test_the_path_is_shown_right_by_a_record_not_marked_as_deleted(context: MakeContext):
    ctx = context(shop([{"id": 1001, "gone": True}, {"id": 1003}], "1003"))

    assert fetched(ctx, "1002", deleted=Marked("gone", True)).deletes == (Deleted("1002"),)


def test_a_list_that_can_not_be_read_deletes_nothing(context: MakeContext):
    with pytest.raises(Fail) as failed:
        fetched(context(lambda _: answer_of({"message": "no such thing"}, 404)), "1002")

    assert failed.value.reason == (
        "the path for one record, /orders/{key}, finds none, and its list can't show that the path is right: "
        "page 1 of /orders answered 404: no such thing"
    )


def test_a_list_that_wants_a_sign_in_the_side_does_not_have_fails_the_whole_task(context: MakeContext):
    ctx = context(lambda call: answer_of("", 401 if call.path == "/orders" else 404))

    with pytest.raises(SignInFail):
        fetched(ctx, "1002")


def test_the_last_record_of_an_empty_list_is_deleted(context: MakeContext):
    assert fetched(context(shop([])), "1002").deletes == (Deleted("1002"),)


def test_an_empty_first_page_that_says_there_is_more_deletes_nothing(context: MakeContext):
    ctx = context(lambda call: answer_of("", 404) if call.path != "/orders" else empty_pages(1)(call))

    with pytest.raises(Fail) as failed:
        fetched(ctx, "1002", records="orders", pages=CursorIn("next", "cursor"))

    assert failed.value.reason == (
        "the path for one record, /orders/{key}, finds none, and its list can't show that the path is right: "
        "page 1 of /orders is empty, and more pages follow"
    )


def test_a_record_found_by_the_same_fetch_shows_the_path_right(context: MakeContext):
    ctx = context(shop([{"id": 1001}], "1001"))

    block = fetched(ctx, "1002", "1001")

    assert (ids_of([block]), block.deletes, len(ctx.http.calls)) == ([1001], (Deleted("1002"),), 2)


def test_several_missing_ask_the_list_once(context: MakeContext):
    ctx = context(shop([{"id": 1001}], "1001"))

    assert len(fetched(ctx, "1002", "1003", "1004").deletes) == 3
    assert [call.target for call in ctx.http.calls].count("/orders") == 1


@pytest.mark.parametrize("status", [404, 410])
def test_another_addresss_not_found_is_never_a_delete(context: MakeContext, status: int):
    ctx = context(lambda _: answer_of({"message": "no such page"}, status, is_redirected=True))

    with pytest.raises(Fail) as failed:
        fetched(ctx, "1002")

    assert failed.value.reason == f"/orders/{{key}} was redirected to an address that answered {status}: no such page"


def test_a_fetched_record_with_the_mark_is_deleted(context: MakeContext):
    ctx = context(lambda _: answer_of({"id": 1002, "status": "archived"}))

    assert fetched(ctx, "1002", deleted=Marked("status", "archived")).deletes == (Deleted("1002"),)


@pytest.mark.parametrize("body", [{"message": "try later"}, {"id": 1003}, [], None])
def test_an_answer_without_the_record_asked_for_is_never_a_delete(context: MakeContext, body: object):
    with pytest.raises(Fail) as failed:
        fetched(context(lambda _: answer_of(body)), "1002")

    assert failed.value.reason == 'the answer of /orders/{key} holds no record with the "id" asked for'


def test_an_answer_with_two_objects_of_the_key_asked_for_fails(context: MakeContext):
    body = {"customer": {"id": 1002, "status": "archived"}, "order": {"id": 1002, "total": 60}}

    with pytest.raises(Fail) as failed:
        fetched(context(lambda _: answer_of(body)), "1002", deleted=Marked("status", "archived"))

    assert failed.value.reason == (
        'the answer of /orders/{key} holds 2 objects with the "id" asked for, so it is not known which is the record'
    )


def test_a_refusal_is_never_a_delete(context: MakeContext):
    with pytest.raises(Fail, match=r"^/orders/\{key\} answered 403: not yours$"):
        fetched(context(lambda _: answer_of({"message": "not yours"}, 403)), "1002")


def test_an_api_that_wants_a_sign_in_the_side_does_not_have_fails_the_whole_task(context: MakeContext):
    with pytest.raises(SignInFail):
        fetched(context(lambda _: answer_of("", 401)), "1002")


def test_an_error_that_may_pass_is_never_a_delete(context: MakeContext):
    def answer(call: Call) -> WebAnswer:
        raise busy(call, 500)

    with pytest.raises(Retry, match=r"^/orders/\{key\} answered 500$"):
        fetched(context(answer), "1002")


def test_a_key_that_can_not_be_in_a_path_is_never_a_delete(context: MakeContext):
    ctx = context(lambda _: answer_of({}, 404))

    with pytest.raises(
        Fail, match=r"^a record's key can't be put in /orders/\{key\}: it is empty, only dots, or not text$"
    ):
        fetched(ctx, "..")

    assert ctx.http.calls == []


def test_a_key_named_twice_is_asked_for_once(context: MakeContext):
    ctx = context(lambda _: answer_of({"id": 1002}))

    assert (len(fetched(ctx, "1002", "1002").records), len(ctx.http.calls)) == (1, 1)


def test_only_a_list_with_a_path_for_one_record_can_fetch():
    assert implements(orders(one="/orders/{key}"), "fetch") and not implements(orders(), "fetch")


# -- the self-check: the path for one record proved --------------------------------------------------------


def by_path(listed: object, one: WebAnswer) -> Any:
    """An API answering the list with `listed`, and any record by its path with `one`."""

    def answer(call: Call) -> WebAnswer:
        return one if call.path != "/orders" else answer_of(listed)

    return answer


def test_a_path_that_finds_the_lists_first_record_passes_the_check(context: MakeContext):
    ctx = context(by_path([{"id": 1001}, {"id": 1002}], answer_of({"id": 1001})))

    assert orders(one="/orders/{key}").check_read(ctx.ctx) is None
    assert [call.path for call in ctx.http.calls] == ["/orders", "/orders/1001"]


def test_a_path_that_does_not_find_the_lists_first_record_fails_the_check(context: MakeContext):
    ctx = context(by_path([{"id": 1001}], answer_of({"message": "no such order"}, 404)))

    with pytest.raises(Fail) as failed:
        orders(one="/ordres/{key}").check_read(ctx.ctx)

    assert failed.value.reason == "fetching record 1001 by its path answered not found: check the one= path"


def test_a_record_with_the_deleted_mark_is_not_the_one_checked_by(context: MakeContext):
    listed = [{"id": 1001, "status": "archived"}, {"id": 1002, "status": "paid"}]
    ctx = context(by_path(listed, answer_of({"id": 1002, "status": "paid"})))

    orders(one="/orders/{key}", deleted=Marked("status", "archived")).check_read(ctx.ctx)

    assert ctx.http.calls[-1].path == "/orders/1002"


def test_an_empty_list_is_a_warning_that_the_path_is_not_proved(context: MakeContext):
    ctx = context(by_path([], answer_of({}, 404)))

    warning = orders(one="/orders/{key}").check_read(ctx.ctx)

    assert warning == (
        "the list /orders is empty, so the path for one record, /orders/{key}, can't be shown to work: "
        "test again once it has a record"
    )
    assert len(ctx.http.calls) == 1


def test_only_a_list_with_a_path_for_one_record_checks_its_reads():
    assert implements(orders(one="/orders/{key}"), "check_read") and not implements(orders(), "check_read")


def test_no_list_offers_a_full_comparison():
    assert not implements(orders(one="/orders/{key}"), "list_all")


# -- what a flow may not say, and what is logged ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({"path": "orders"}, "bad-path"),
        ({"one": "/orders"}, "path-without-key"),
        ({"key": ""}, "bad-key"),
        ({"records": 5}, "bad-records"),
        ({"changed": "updated_since"}, "bad-changed"),
        ({"deleted": "archived"}, "bad-deleted"),
        ({"overlap": timedelta(minutes=10)}, "overlap-without-changed"),
    ],
    ids=["path", "one", "key", "records", "changed", "deleted", "overlap"],
)
def test_a_mistake_in_the_flow_is_refused_at_load(options: dict[str, object], code: str):
    with refused_as(code):
        orders(**options)


def test_a_read_logs_no_record_key_or_parameter(context: MakeContext, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    ctx = context(lambda _: answer_of([{"id": "4711", "name": "Meera"}]))

    blocks_of(orders(params={"shop": "north"}), ctx)

    assert caplog.messages == ["read 1 records of /orders in 1 pages"]
