"""Writing records: set, created, updated and deleted, one call each, and every way a repeat does no harm (issue #210).

Spec: http-connector, "A record is written by the calls the flow gives", "Sending a record twice
does no harm", "A route that doesn't say how it repeats is refused" and "The API's answer decides
between a refusal and another try"; design decision 6.
"""

import logging
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any

import pytest

from fcon_connector_http.repeats import Call as Sent
from fcon_connector_http.repeats import ExternalId, IdempotencyKey, SearchFirst, SetById
from fcon_connector_http.writing import RecordDestination
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Change, Fail, Outcome, Retry
from fcon_sdk.connectors import RepeatSafe

from .conftest import Call, FakeContext, MakeContext, answer_of, busy, delete, refused_as, upsert

SET, CREATE = Sent("PUT", "/orders/{key}"), Sent("POST", "/orders")
UPDATE, DELETE = Sent("PATCH", "/orders/{key}"), Sent("DELETE", "/orders/{key}")
FIND = SearchFirst("/orders?reference={key}")
ORDER: Mapping[str, object] = {"id": 1003, "total": Decimal("50.00")}


def orders(**options: Any) -> RecordDestination:
    """The destination of orders keyed by "id", with the test's options."""
    given: dict[str, Any] = {"key": "id", **options}
    return RecordDestination("records", **given)


def setting(**options: Any) -> RecordDestination:
    """One that sets an order by its id."""
    return orders(**{"set": SET, "repeat": SetById(), **options})


def creating(repeat: Any = None, **options: Any) -> RecordDestination:
    """One that creates an order, by the same idempotency key unless told otherwise."""
    return orders(create=CREATE, repeat=repeat or IdempotencyKey(), **options)


def by_method(**answers: WebAnswer) -> Callable[[Call], WebAnswer]:
    """An API answering each method with its answer."""
    return lambda call: answers[call.method]


def sent(ctx: FakeContext) -> list[tuple[str, str]]:
    """What the API was called with, as (method, address) pairs."""
    return [(call.method, call.target) for call in ctx.http.calls]


# -- the calls ---------------------------------------------------------------------------------------


def test_a_record_is_set_by_its_key(context: MakeContext):
    ctx = context(lambda _: answer_of({"id": 1003}))

    outcome = setting().write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome, sent(ctx)) == (Outcome("applied", dest_id="1003"), [("PUT", "/orders/1003")])
    assert ctx.http.calls[0].body == b'{"id":1003,"total":50.00}'


def test_a_key_is_escaped_whole_in_the_calls_path(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    setting().write_each(ctx.ctx, upsert("../admin", {"id": "../admin"}))

    assert sent(ctx) == [("PUT", "/orders/..%2Fadmin")]


def test_a_piece_of_a_split_record_is_written_under_its_own_key(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    setting().write_each(ctx.ctx, upsert("1003", {"id": "1003-1"}, piece=1))

    assert sent(ctx) == [("PUT", "/orders/1003-1")]


def test_a_record_without_the_key_field_is_written_under_the_hubs_key(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    setting().write_each(ctx.ctx, upsert("1003", {"total": 5}))

    assert sent(ctx) == [("PUT", "/orders/1003")]


@pytest.mark.parametrize(
    ("answer", "api_id"),
    [
        (answer_of({"data": {"id": "S-1"}}, 201), "S-1"),
        (answer_of("", 201, {"Location": "https://shop.example.test/api/orders/S%2F1"}), "S/1"),
        (answer_of("", 204), "1003"),
    ],
    ids=["in-the-answer", "in-the-location", "none"],
)
def test_a_new_record_is_created_and_the_apis_id_for_it_kept(context: MakeContext, answer: WebAnswer, api_id: str):
    ctx = context(lambda _: answer)

    outcome = creating().write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome, sent(ctx)) == (Outcome("applied", dest_id=api_id), [("POST", "/orders")])


def test_a_record_the_api_has_is_updated_by_the_apis_id(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    outcome = creating(update=UPDATE).write_each(ctx.ctx, upsert("1003", ORDER, dest_ids={"1003#0": "S-1"}))

    assert (outcome, sent(ctx)) == (Outcome("applied", dest_id="S-1"), [("PATCH", "/orders/S-1")])


def test_a_change_of_a_created_record_with_no_call_to_update_it_is_refused(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    outcome = creating().write_each(ctx.ctx, upsert("1003", ORDER, dest_ids={"1003#0": "S-1"}))

    assert (outcome.status, outcome.reason, sent(ctx)) == (
        "refused",
        "the API has it already, and the flow gives no call to update it: give update=",
        [],
    )


def test_a_change_of_a_record_named_by_an_external_id_is_sent_to_the_same_call(context: MakeContext):
    ctx = context(lambda _: answer_of({"id": "S-1"}))

    outcome = creating(ExternalId("ref")).write_each(ctx.ctx, upsert("1003", ORDER, dest_ids={"1003#0": "S-1"}))

    assert (outcome.status, sent(ctx)) == ("applied", [("POST", "/orders")])


def test_a_deleted_record_goes_to_the_flows_call_for_it(context: MakeContext):
    ctx = context(lambda _: answer_of("", 204))

    outcome = creating(delete=DELETE).write_each(ctx.ctx, delete("1003", dest_ids={"1003#0": "S-1"}))

    assert (outcome, sent(ctx), ctx.http.calls[0].body) == (Outcome("applied"), [("DELETE", "/orders/S-1")], None)


@pytest.mark.parametrize("status", [404, 410])
def test_a_deleted_record_the_api_does_not_have_is_already_gone(context: MakeContext, status: int):
    ctx = context(lambda _: answer_of({"message": "no such order"}, status))

    assert setting(delete=DELETE).write_each(ctx.ctx, delete("1003")) == Outcome("already_current")


def test_without_a_call_for_deletes_they_are_skipped(context: MakeContext):
    ctx = context(lambda _: answer_of({}))
    writer = setting()

    assert (writer.deletes, writer.write_each(ctx.ctx, delete("1003")), ctx.http.calls) == (
        "skip",
        Outcome("already_current"),
        [],
    )


def test_with_a_call_for_deletes_they_are_applied():
    assert setting(delete=DELETE).deletes == "apply"


# -- the API's answer --------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [400, 404, 409, 422])
def test_a_refusal_is_the_records_own_with_the_apis_message(context: MakeContext, status: int):
    ctx = context(lambda _: answer_of({"message": "price must be above 0"}, status))

    outcome = setting().write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome.status, outcome.reason) == ("refused", f"the API answered {status}: price must be above 0")


def test_a_refusal_without_a_message_says_nothing_of_the_answer(context: MakeContext):
    outcome = setting().write_each(context(lambda _: answer_of({"total": 50}, 422)).ctx, upsert("1003", ORDER))

    assert outcome.reason == "the API answered 422"


@pytest.mark.parametrize("status", [302, 401, 403, 405, 415])
def test_an_answer_about_the_call_itself_fails_the_block(context: MakeContext, status: int):
    with pytest.raises(Fail) as failed:
        setting().write_each(context(lambda _: answer_of({"message": "no"}, status)).ctx, upsert("1003", ORDER))

    assert failed.value.reason == f"PUT /orders/{{key}} answered {status}: no"


def test_a_path_with_no_key_that_is_not_found_fails_the_block(context: MakeContext):
    with pytest.raises(Fail, match=r"^POST /orders answered 404$"):
        creating().write_each(context(lambda _: answer_of("", 404)).ctx, upsert("1003", ORDER))


def test_a_busy_api_is_asked_again(context: MakeContext):
    def answer(call: Call) -> WebAnswer:
        raise busy(call, 429)

    with pytest.raises(Retry):
        setting().write_each(context(answer).ctx, upsert("1003", ORDER))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (upsert("..", {"id": ".."}), "its key can't be put in a path: it is empty, only dots, or not text"),
        (upsert("1", {"id": 1, "tags": {1, 2}}), "it holds a value that can't be written as JSON"),
        (
            upsert("1003", ORDER, piece=1),
            'it is a piece of a split record with the key of another: give each piece an "id" of its own',
        ),
    ],
    ids=["a-key-of-dots", "not-json", "a-piece-without-its-own-key"],
)
def test_a_record_that_can_not_be_sent_is_set_aside_unsent(context: MakeContext, change: Change, reason: str):
    ctx = context(lambda _: answer_of({}))

    outcome = setting().write_each(ctx.ctx, change)

    assert (outcome.status, outcome.reason, ctx.http.calls) == ("refused", reason, [])


# -- a repeat --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("destination", "way"),
    [
        (setting(), "update_by_key"),
        (creating(IdempotencyKey()), "idempotency_key"),
        (creating(ExternalId("ref")), "external_id"),
        (creating(FIND), "search_first"),
    ],
    ids=["set-by-id", "idempotency-key", "external-id", "search-first"],
)
def test_the_destination_says_how_a_repeat_does_no_harm(destination: RecordDestination, way: RepeatSafe):
    assert destination.repeat_safe == way


def test_every_try_sends_the_changes_idempotency_key(context: MakeContext):
    ctx = context(lambda _: answer_of({}))
    writer = creating(IdempotencyKey("X-Request-Id"))

    writer.write_each(ctx.ctx, upsert("1003", ORDER))
    writer.write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=True))

    assert [call.headers["X-Request-Id"] for call in ctx.http.calls] == ["idem-1003-0"] * 2


def test_a_repeat_the_api_still_works_on_is_asked_again(context: MakeContext):
    ctx = context(lambda _: answer_of({"message": "in progress"}, 409))

    with pytest.raises(Retry, match="the API still works on an earlier try"):
        creating().write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=True))


@pytest.mark.parametrize(
    ("change", "external_id"),
    [
        (upsert("1003", ORDER), "1003"),
        (upsert("1003", ORDER, piece=1), "1003#1"),
        (upsert("1003", {**ORDER, "ref": 77}), 77),
    ],
    ids=["its-key", "a-piece", "its-own"],
)
def test_a_record_is_named_by_an_external_id(context: MakeContext, change: Change, external_id: object):
    ctx = context(lambda _: answer_of({}))

    creating(ExternalId("ref")).write_each(ctx.ctx, change)

    assert ctx.http.calls[0].json["ref"] == external_id


def test_an_external_id_the_api_has_already_is_the_lost_answers(context: MakeContext):
    ctx = context(lambda _: answer_of({"message": "exists"}, 409))

    outcome = creating(ExternalId("ref")).write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=True))

    assert outcome == Outcome("already_current", dest_id="1003")


def test_an_external_id_another_record_has_is_refused(context: MakeContext):
    ctx = context(lambda _: answer_of({"message": "exists"}, 409))

    assert creating(ExternalId("ref")).write_each(ctx.ctx, upsert("1003", ORDER)).status == "refused"


def test_a_record_not_found_is_created(context: MakeContext):
    ctx = context(by_method(GET=answer_of({"orders": []}), POST=answer_of({"id": "S-1"}, 201)))

    outcome = creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome.dest_id, sent(ctx)) == ("S-1", [("GET", "/orders?reference=1003"), ("POST", "/orders")])


def test_a_record_found_is_updated_by_the_apis_id(context: MakeContext):
    found = {"orders": [{"id": "S-1", "reference": "1003", "lines": [{"id": 1003}]}]}
    ctx = context(by_method(GET=answer_of(found), PATCH=answer_of({})))

    outcome = creating(FIND, update=UPDATE).write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome.dest_id, sent(ctx)[-1]) == ("S-1", ("PATCH", "/orders/S-1"))


def test_a_record_found_that_the_hub_never_sent_is_refused_without_a_call_to_update_it(context: MakeContext):
    ctx = context(by_method(GET=answer_of({"id": "S-1", "reference": 1003})))

    assert creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER)).status == "refused"


def test_a_change_an_earlier_try_sent_is_found(context: MakeContext):
    ctx = context(by_method(GET=answer_of({"id": "S-1", "reference": 1003})))

    assert creating(FIND).find(ctx.ctx, upsert("1003", ORDER, maybe_sent=True)) == Outcome("applied", dest_id="S-1")


def test_another_addresss_not_found_never_leads_to_a_second_record(context: MakeContext):
    ctx = context(by_method(GET=answer_of("", 404, is_redirected=True)))

    with pytest.raises(Fail, match=r"^GET /orders\?reference=\{key\} was redirected to an address that answered 404$"):
        creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER))


@pytest.mark.parametrize("status", [404, 410])
def test_a_change_not_found_was_not_sent(context: MakeContext, status: int):
    ctx = context(lambda _: answer_of({"message": "no such order"}, status))

    assert creating(FIND).find(ctx.ctx, upsert("1003", ORDER)) is None


@pytest.mark.parametrize(
    "change",
    [delete("1003"), upsert("1003", ORDER, dest_ids={"1003#0": "S-1"})],
    ids=["a-delete", "an-update"],
)
def test_a_change_that_creates_nothing_is_not_searched_for(context: MakeContext, change: Change):
    ctx = context(lambda _: answer_of({}))

    assert (creating(FIND, update=UPDATE, delete=DELETE).find(ctx.ctx, change), ctx.http.calls) == (None, [])


def test_a_change_whose_key_can_not_be_searched_for_was_not_sent(context: MakeContext):
    assert creating(FIND).find(context(lambda _: answer_of({})).ctx, upsert("..", {"id": ".."})) is None


def test_a_conflict_after_a_search_is_the_records_own_refusal(context: MakeContext):
    ctx = context(by_method(GET=answer_of("", 404), POST=answer_of({"message": "exists"}, 409)))

    assert creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=True)).status == "refused"


def test_a_record_that_may_be_updated_is_left_to_the_write_to_search_for(context: MakeContext):
    ctx = context(lambda _: answer_of({"id": "S-1", "reference": 1003}))

    assert creating(FIND, update=UPDATE).find(ctx.ctx, upsert("1003", ORDER)) is None


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (answer_of({"message": "no"}, 400), "GET /orders?reference={key} answered 400: no"),
        (answer_of({"ok": True}), "the answer of /orders?reference={key} doesn't say whether the record is there"),
        (
            answer_of({"orders": [{"id": 1}], "has_more": True}),
            "the answer of /orders?reference={key} has more pages: give a search that finds one record",
        ),
        (
            answer_of([{"id": 1, "reference": 1003}, {"id": 2, "reference": 1003}]),
            "the answer of /orders?reference={key} holds 2 records for one key",
        ),
    ],
    ids=["refused", "not-clear", "more-pages", "two-records"],
)
def test_a_search_that_does_not_say_never_leads_to_a_second_record(
    context: MakeContext, answer: WebAnswer, reason: str
):
    ctx = context(lambda _: answer)

    with pytest.raises(Fail) as failed:
        creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER))

    assert (failed.value.reason, len(ctx.http.calls)) == (reason, 1)


# -- what a flow may not say, and what is logged ------------------------------------------------------------


def test_setting_by_id_does_not_make_a_create_safe():
    with refused_as("repeat-not-safe-for-create"):
        orders(create=CREATE, repeat=SetById())


def test_a_post_with_no_key_in_its_path_is_a_create():
    with refused_as("repeat-not-safe-for-create"):
        orders(set=CREATE, repeat=SetById())


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({}, "no-write-call"),
        ({"set": SET, "create": CREATE}, "no-write-call"),
        ({"set": SET, "update": UPDATE}, "update-without-create"),
        ({"set": "PUT /orders"}, "bad-call"),
        ({"set": SET, "delete": Sent("DELETE", "/orders")}, "path-without-key"),
        ({"set": SET, "repeat": "by id"}, "bad-repeat"),
        ({"set": SET, "key": ""}, "bad-key"),
        ({"set": SET, "repeat": SearchFirst("/orders/{key}")}, "search-without-create"),
    ],
    ids=[
        "no-call",
        "two-calls",
        "update-alone",
        "not-a-call",
        "delete-of-all",
        "no-way",
        "no-key",
        "a-search-for-a-set",
    ],
)
def test_a_mistake_in_the_flow_is_refused_at_load(options: dict[str, object], code: str):
    with refused_as(code):
        orders(**{"repeat": IdempotencyKey(), **options})


@pytest.mark.parametrize("method", ["GET", "put", "PUT /", 5])
def test_a_call_that_writes_nothing_is_refused_at_load(method: object):
    with refused_as("bad-method"):
        Sent(method, "/orders")  # pyright: ignore[reportArgumentType]  # what the test gives it


@pytest.mark.parametrize("header", ["", "Two Words", "A\r\nB", "Authorization", "content-length"])
def test_a_header_that_can_not_carry_an_idempotency_key_is_refused_at_load(header: str):
    with refused_as("bad-idempotency-header"):
        IdempotencyKey(header)


@pytest.mark.parametrize("field", ["", 5])
def test_an_external_id_needs_a_field(field: object):
    with refused_as("bad-external-id"):
        ExternalId(field)  # pyright: ignore[reportArgumentType]  # what the test gives it


def test_a_search_needs_the_records_key():
    with refused_as("path-without-key"):
        SearchFirst("/orders")


def test_a_write_logs_no_record_or_key(context: MakeContext, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)

    setting().write_each(context(lambda _: answer_of({}, 422)).ctx, upsert("4711", {"id": "4711", "name": "Meera"}))

    assert not [message for message in caplog.messages if "4711" in message or "Meera" in message]
