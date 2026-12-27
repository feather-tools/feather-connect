"""Writing records: set, created, updated and deleted, one call each, and every way a repeat does no harm (issue #210).

Spec: http-connector, "A record is written by the calls the flow gives", "Sending a record twice
does no harm", "A route that doesn't say how it repeats is refused" and "The API's answer decides
between a refusal and another try"; design decision 6.
"""

import logging
from collections.abc import Callable, Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from fcon_connector_http.repeats import Call as Sent
from fcon_connector_http.repeats import ExternalId, IdempotencyKey, SearchFirst, SetById
from fcon_connector_http.writing import RecordDestination
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Change, Fail, Outcome, Retry
from fcon_sdk.connectors import RepeatSafe
from fcon_sdk.errors import FlowCodeError

from .conftest import Call, FakeContext, MakeContext, answer_of, busy, delete, refused_as, upsert

SET, CREATE = Sent("PUT", "/orders/{key}"), Sent("POST", "/orders")
UPDATE, DELETE = Sent("PATCH", "/orders/{id}"), Sent("DELETE", "/orders/{key}")
DELETE_ITS_ID = Sent("DELETE", "/orders/{id}")
FIND = SearchFirst("/orders?reference={key}", records="orders", key="reference")
ORDER: Mapping[str, object] = {"id": 1003, "total": Decimal("50.00")}
HAS_IT_ALREADY = (
    "the API has it already, perhaps an older version, and the flow gives no call to update it: give update="
)
NO_ID = (
    "the hub doesn't know the API's id for it, which %s needs: "
    'the create\'s answer gave none at "id" (created_id=), or was lost'
)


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


def test_a_record_set_by_the_external_id_it_holds_is_remembered_by_it(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    outcome = setting(repeat=ExternalId("ref")).write_each(ctx.ctx, upsert("1003", {**ORDER, "ref": "ABC"}))

    assert (sent(ctx), outcome.dest_id) == ([("PUT", "/orders/ABC")], "ABC")


def test_a_delete_goes_to_the_id_it_was_set_by_whatever_the_record_it_carries_holds(context: MakeContext):
    ctx = context(lambda _: answer_of({}))
    gone = delete("1003", record={**ORDER, "ref": "OTHER"}, dest_ids={"1003#0": "ABC"})

    setting(repeat=ExternalId("ref"), delete=Sent("DELETE", "/orders/{key}")).write_each(ctx.ctx, gone)

    assert sent(ctx) == [("DELETE", "/orders/ABC")]


def test_a_record_without_the_key_field_is_written_under_the_hubs_key(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    setting().write_each(ctx.ctx, upsert("1003", {"total": 5}))

    assert sent(ctx) == [("PUT", "/orders/1003")]


@pytest.mark.parametrize(
    ("place", "answer", "api_id"),
    [
        ("id", answer_of({"id": 5001}, 201), "5001"),
        ("data.id", answer_of({"meta": {"id": "req-77"}, "data": {"id": "S-1"}}, 201), "S-1"),
        ("id", answer_of({"meta": {"id": "req-77"}, "data": {"id": "S-1"}}, 201), None),
        ("id", answer_of("", 204), None),
        ("id", answer_of("<html>", 201), None),
    ],
    ids=["in-the-answer", "at-the-flows-place", "never-another-id", "no-content", "no-json"],
)
def test_a_new_record_is_created_and_the_apis_id_for_it_kept(
    context: MakeContext, place: str, answer: WebAnswer, api_id: str | None
):
    ctx = context(lambda _: answer)

    outcome = creating(created_id=place).write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome, sent(ctx)) == (Outcome("applied", dest_id=api_id), [("POST", "/orders")])


def test_a_record_the_api_has_is_updated_by_the_apis_id(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    outcome = creating(update=UPDATE).write_each(ctx.ctx, upsert("1003", ORDER, dest_ids={"1003#0": "S-1"}))

    assert (outcome, sent(ctx)) == (Outcome("applied", dest_id="S-1"), [("PATCH", "/orders/S-1")])


def test_a_created_record_can_be_updated_by_the_hubs_key(context: MakeContext):
    ctx = context(lambda _: answer_of({}))
    writer = creating(ExternalId("ref"), update=Sent("PATCH", "/orders/ref:{key}"))

    outcome = writer.write_each(ctx.ctx, upsert("1003", ORDER, dest_ids={"1003#0": "S-1"}))

    assert (outcome, sent(ctx)) == (Outcome("applied", dest_id="S-1"), [("PATCH", "/orders/ref:1003")])


@pytest.mark.parametrize(
    ("change", "call"),
    [
        (upsert("1003", ORDER, dest_ids={"1003#0": None}), "PATCH /orders/{id}"),
        (delete("1003", dest_ids={"1003#0": None}), "DELETE /orders/{id}"),
        (delete("1003"), "DELETE /orders/{id}"),
    ],
    ids=["an-update", "a-delete", "a-delete-of-one-never-created"],
)
def test_a_call_that_needs_an_id_nobody_knows_is_never_sent_under_the_hubs_key(
    context: MakeContext, change: Change, call: str
):
    ctx = context(lambda _: answer_of({}))

    outcome = creating(update=UPDATE, delete=DELETE_ITS_ID).write_each(ctx.ctx, change)

    assert (outcome.status, outcome.reason, sent(ctx)) == ("refused", NO_ID % call, [])


def test_a_change_of_a_created_record_with_no_call_to_update_it_is_refused(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    outcome = creating().write_each(ctx.ctx, upsert("1003", ORDER, dest_ids={"1003#0": "S-1"}))

    assert (outcome.status, outcome.reason, sent(ctx)) == (
        "refused",
        HAS_IT_ALREADY,
        [],
    )


def test_a_change_of_a_record_named_by_an_external_id_is_sent_to_the_same_call(context: MakeContext):
    ctx = context(lambda _: answer_of({"id": "S-1"}))

    outcome = creating(ExternalId("ref")).write_each(ctx.ctx, upsert("1003", ORDER, dest_ids={"1003#0": "S-1"}))

    assert (outcome.status, sent(ctx)) == ("applied", [("POST", "/orders")])


@pytest.mark.parametrize(
    ("call", "target"), [(DELETE, "/orders/1003"), (DELETE_ITS_ID, "/orders/S-1")], ids=["by-key", "by-id"]
)
def test_a_deleted_record_goes_to_the_flows_call_for_it(context: MakeContext, call: Sent, target: str):
    ctx = context(lambda _: answer_of("", 204))

    outcome = creating(delete=call).write_each(ctx.ctx, delete("1003", dest_ids={"1003#0": "S-1"}))

    assert (outcome, sent(ctx), ctx.http.calls[0].body) == (Outcome("applied"), [("DELETE", target)], None)


def test_a_deleted_piece_goes_to_the_key_it_was_set_under(context: MakeContext):
    ctx = context(lambda _: answer_of("", 204))
    gone = delete("1003", change_id="1003#1", dest_ids={"1003#1": "1003-1"}, record={"id": 1003})

    setting(delete=DELETE).write_each(ctx.ctx, gone)

    assert sent(ctx) == [("DELETE", "/orders/1003-1")]


def test_a_deleted_piece_whose_key_is_not_known_never_deletes_another(context: MakeContext):
    ctx = context(lambda _: answer_of("", 204))

    outcome = creating(delete=DELETE).write_each(
        ctx.ctx, delete("1003", change_id="1003#1", dest_ids={"1003#1": "S-2"})
    )

    assert (outcome.status, sent(ctx)) == ("refused", [])


@pytest.mark.parametrize(
    "answer",
    [answer_of({"message": "no such order"}, 404), answer_of("", 410)],
    ids=["not-found", "gone"],
)
def test_a_deleted_record_the_api_does_not_have_is_already_gone(context: MakeContext, answer: WebAnswer):
    ctx = context(lambda _: answer)

    assert setting(delete=DELETE).write_each(ctx.ctx, delete("1003")) == Outcome("already_current")


def test_a_delete_whose_path_the_api_does_not_have_fails_the_block(context: MakeContext):
    ctx = context(lambda _: answer_of("<html>no route</html>", 404))

    with pytest.raises(Fail, match=r"^DELETE /orders/\{key\} answered 404 with something other than JSON: check"):
        setting(delete=DELETE).write_each(ctx.ctx, delete("1003"))


def test_a_refused_delete_is_the_records_own(context: MakeContext):
    ctx = context(lambda _: answer_of({"message": "it is paid"}, 409))

    outcome = setting(delete=DELETE).write_each(ctx.ctx, delete("1003"))

    assert (outcome.status, outcome.reason) == ("refused", "the API answered 409: it is paid")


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


@pytest.mark.parametrize("maybe_sent", [False, True])
@pytest.mark.parametrize(
    ("said", "wait"), [("7", timedelta(seconds=7)), ("Sat, 26 Dec 2026 12:00:00 GMT", None)], ids=["seconds", "a-date"]
)
def test_a_conflict_that_says_when_to_ask_again_is_asked_again(
    context: MakeContext, said: str, wait: timedelta | None, maybe_sent: bool
):
    ctx = context(lambda _: answer_of({"message": "in progress"}, 409, {"Retry-After": said}))

    with pytest.raises(Retry, match="the API may still work on an earlier try") as raised:
        creating().write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=maybe_sent))

    assert raised.value.after == wait


def test_a_conflict_with_a_try_that_may_have_been_sent_is_asked_again(context: MakeContext):
    ctx = context(lambda _: answer_of({"message": "in progress"}, 409))

    with pytest.raises(
        Retry, match=r"^the API may still work on an earlier try: POST /orders answered 409: in progress$"
    ):
        creating().write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=True))


def test_a_conflict_on_the_first_try_is_the_records_own_refusal(context: MakeContext):
    ctx = context(lambda _: answer_of({"message": "number taken"}, 409))

    outcome = creating().write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome.status, outcome.reason) == ("refused", "the API answered 409: number taken")


@pytest.mark.parametrize(
    ("change", "external_id"),
    [
        (upsert("1003", ORDER), "1003"),
        (upsert("1003", {**ORDER, "id": "1003-1"}, piece=1), "1003-1"),
        (upsert("1003", {**ORDER, "ref": 77}), 77),
        (upsert("1003#1", {"total": ORDER["total"]}), "1003#1"),
        (upsert("1003", {**ORDER, "ref": ""}), "1003"),
    ],
    ids=["its-key", "a-piece-by-its-own-key", "its-own", "a-key-like-a-piece", "an-empty-one"],
)
def test_a_record_is_named_by_an_external_id(context: MakeContext, change: Change, external_id: object):
    ctx = context(lambda _: answer_of({}))

    creating(ExternalId("ref")).write_each(ctx.ctx, change)

    assert ctx.http.calls[0].json["ref"] == external_id


def test_a_piece_without_a_key_of_its_own_is_never_named_by_an_external_id(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    outcome = creating(ExternalId("ref")).write_each(ctx.ctx, upsert("1003", {"total": ORDER["total"]}, piece=1))

    assert (outcome.status, ctx.http.calls) == ("refused", [])
    assert outcome.reason is not None and outcome.reason.startswith("it is a piece of a split record")


@pytest.mark.parametrize("maybe_sent", [False, True])
def test_an_external_id_the_api_has_already_is_sent_the_update(context: MakeContext, maybe_sent: bool):
    ctx = context(by_method(POST=answer_of({"message": "exists"}, 409), PATCH=answer_of({})))
    writer = creating(ExternalId("ref"), update=Sent("PATCH", "/orders/ref:{key}"))

    outcome = writer.write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=maybe_sent))

    assert (outcome, sent(ctx)[-1]) == (Outcome("applied"), ("PATCH", "/orders/ref:1003"))
    assert ctx.http.calls[-1].json == {"id": 1003, "total": 50.0, "ref": "1003"}


def test_an_external_id_the_record_holds_is_the_one_its_update_goes_to(context: MakeContext):
    ctx = context(by_method(POST=answer_of({"message": "exists"}, 409), PATCH=answer_of({})))
    writer = creating(ExternalId("ref"), update=Sent("PATCH", "/orders/ref:{key}"))

    writer.write_each(ctx.ctx, upsert("1003", {**ORDER, "ref": "ABC"}))

    assert sent(ctx)[-1] == ("PATCH", "/orders/ref:ABC")


@pytest.mark.parametrize(
    ("options", "reason"),
    [({}, HAS_IT_ALREADY), ({"update": UPDATE}, NO_ID % "PATCH /orders/{id}")],
    ids=["no-call-to-update-it", "an-id-nobody-knows"],
)
def test_an_external_id_the_api_has_already_is_never_taken_for_written(
    context: MakeContext, options: dict[str, Any], reason: str
):
    ctx = context(lambda _: answer_of({"message": "exists"}, 409))

    outcome = creating(ExternalId("ref"), **options).write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=True))

    assert (outcome.status, outcome.reason, len(ctx.http.calls)) == ("refused", reason, 1)


@pytest.mark.parametrize(
    "nothing",
    [answer_of({"orders": []}), answer_of({"orders": None}), answer_of({"message": "none"}, 404), answer_of("", 410)],
    ids=["an-empty-list", "null", "not-found", "gone"],
)
def test_a_record_not_found_is_created(context: MakeContext, nothing: WebAnswer):
    ctx = context(by_method(GET=nothing, POST=answer_of({"id": "S-1"}, 201)))

    outcome = creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome.dest_id, sent(ctx)) == ("S-1", [("GET", "/orders?reference=1003"), ("POST", "/orders")])


@pytest.mark.parametrize(
    ("find", "found"),
    [
        (FIND, {"orders": [{"id": "S-9", "reference": "9"}, {"id": "S-1", "reference": 1003}]}),
        (SearchFirst("/orders/{key}", key="ref.ours"), {"id": "S-1", "ref": {"ours": "1003"}}),
        (SearchFirst("/orders?q={key}", key="reference"), [{"id": "S-1", "reference": "1003"}]),
    ],
    ids=["at-a-place", "the-answer-itself", "a-list"],
)
def test_a_record_found_is_updated_by_the_apis_id(context: MakeContext, find: SearchFirst, found: object):
    ctx = context(by_method(GET=answer_of(found), PATCH=answer_of({})))

    outcome = creating(find, update=UPDATE, created_id="data.id").write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome.dest_id, sent(ctx)[-1]) == ("S-1", ("PATCH", "/orders/S-1"))


def test_a_record_is_found_by_the_operations_key_unless_told_otherwise(context: MakeContext):
    ctx = context(by_method(GET=answer_of({"id": 1003}), PATCH=answer_of({})))

    creating(SearchFirst("/orders/{key}"), update=UPDATE).write_each(ctx.ctx, upsert("1003", ORDER))

    assert sent(ctx)[-1] == ("PATCH", "/orders/1003")


@pytest.mark.parametrize("maybe_sent", [False, True])
def test_a_record_found_is_never_taken_for_written(context: MakeContext, maybe_sent: bool):
    ctx = context(by_method(GET=answer_of({"orders": [{"id": "S-1", "reference": 1003}]})))

    outcome = creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=maybe_sent))

    assert (outcome.status, outcome.reason) == ("refused", HAS_IT_ALREADY)


def test_a_piece_with_the_key_of_another_is_not_searched_for(context: MakeContext):
    ctx = context(lambda _: answer_of({"orders": []}))

    outcome = creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER, piece=1, maybe_sent=True))

    assert (outcome.status, ctx.http.calls) == ("refused", [])


def test_finding_is_left_to_the_write_which_searches_before_each_create(context: MakeContext):
    ctx = context(lambda _: answer_of({"orders": [{"id": "S-1", "reference": 1003}]}))

    assert (creating(FIND).find(ctx.ctx, upsert("1003", ORDER, maybe_sent=True)), ctx.http.calls) == (None, [])


def test_another_addresss_not_found_never_leads_to_a_second_record(context: MakeContext):
    ctx = context(by_method(GET=answer_of("", 404, is_redirected=True)))

    with pytest.raises(Fail, match=r"^GET /orders\?reference=\{key\} was redirected to an address that answered 404$"):
        creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER))


def test_a_conflict_after_a_search_is_the_records_own_refusal(context: MakeContext):
    ctx = context(by_method(GET=answer_of("", 404), POST=answer_of({"message": "exists"}, 409)))

    assert creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER, maybe_sent=True)).status == "refused"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            {"query": "1003", "total": 0},
            'the answer of the search GET /orders?reference={key} has no records at "orders": check records=',
        ),
        (
            {"orders": [{"id": 7, "reference": "9", "customer_id": 1003}, "1003"]},
            (
                'the search GET /orders?reference={key} found no records with its key in "reference", and 2 in all, so it '
                "is not known which is this one: check records= and key= of SearchFirst"
            ),
        ),
        (
            {"orders": [{"id": 1, "reference": 1003}, {"id": 2, "reference": 1003}]},
            (
                'the search GET /orders?reference={key} found 2 records with its key in "reference", and 2 in all, so it '
                "is not known which is this one: check records= and key= of SearchFirst"
            ),
        ),
        (
            {"orders": [], "has_more": True},
            (
                "the search GET /orders?reference={key} gave an empty page and says there are more: "
                "give one that finds one record"
            ),
        ),
        (
            {"orders": [{"id": 1, "reference": 1003}], "has_more": True},
            (
                "the search GET /orders?reference={key} gave one page and says there are more: "
                "give one that finds one record"
            ),
        ),
    ],
    ids=["no-such-place", "only-others", "two", "more-pages", "one-of-more-pages"],
)
def test_a_search_that_does_not_say_sets_the_record_aside_and_creates_none(
    context: MakeContext, answer: object, reason: str
):
    ctx = context(lambda _: answer_of(answer))

    outcome = creating(FIND, update=UPDATE).write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome.status, outcome.reason, len(ctx.http.calls)) == ("refused", reason, 1)


def test_a_refused_search_sets_the_record_aside_and_creates_none(context: MakeContext):
    ctx = context(lambda _: answer_of({"message": "bad reference"}, 422))

    outcome = creating(FIND).write_each(ctx.ctx, upsert("1003", ORDER))

    assert (outcome.reason, len(ctx.http.calls)) == ("the API answered 422: bad reference", 1)


def test_a_search_the_side_has_no_right_to_fails_the_block(context: MakeContext):
    with pytest.raises(Fail, match=r"^GET /orders\?reference=\{key\} answered 403: no$"):
        creating(FIND).write_each(context(lambda _: answer_of({"message": "no"}, 403)).ctx, upsert("1003", ORDER))


def test_a_block_holds_one_record_so_what_the_api_took_is_kept_before_the_next_call():
    assert RecordDestination.records_per_block == 1


# -- what a flow may not say, and what is logged ------------------------------------------------------------


def test_setting_by_id_does_not_make_a_create_safe():
    with refused_as("repeat-not-safe-for-create"):
        orders(create=CREATE, repeat=SetById())


@pytest.mark.parametrize("repeat", [SetById(), IdempotencyKey(), ExternalId("ref")])
def test_a_call_that_sets_without_naming_the_record_is_refused_pointing_to_create(repeat: object):
    with pytest.raises(FlowCodeError) as refused:
        orders(set=CREATE, repeat=repeat)

    assert refused.value.code == "path-without-key"
    assert "create=, with update= beside it" in str(refused.value)


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({}, "no-write-call"),
        ({"set": SET, "create": CREATE}, "no-write-call"),
        ({"set": SET, "update": UPDATE}, "update-without-create"),
        ({"set": "PUT /orders"}, "bad-call"),
        ({"set": SET, "delete": Sent("DELETE", "/orders")}, "path-without-key"),
        ({"create": CREATE, "update": Sent("PATCH", "/orders")}, "path-without-key"),
        ({"set": Sent("PUT", "/orders/{id}")}, "id-not-known-yet"),
        ({"set": SET, "delete": DELETE_ITS_ID}, "id-not-known-yet"),
        ({"create": Sent("POST", "/orders/{id}")}, "id-not-known-yet"),
        ({"create": CREATE, "created_id": ""}, "bad-created-id"),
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
        "update-of-all",
        "set-by-id",
        "delete-by-id-of-one-set",
        "create-by-id",
        "no-place-for-the-id",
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


@pytest.mark.parametrize("options", [{"records": ""}, {"key": 5}], ids=["records", "key"])
def test_a_search_needs_places_that_can_be_looked_at(options: dict[str, Any]):
    with refused_as("bad-search"):
        SearchFirst("/orders?reference={key}", **options)


def test_a_write_logs_no_record_or_key(context: MakeContext, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)

    setting().write_each(context(lambda _: answer_of({}, 422)).ctx, upsert("4711", {"id": "4711", "name": "Meera"}))

    assert not [message for message in caplog.messages if "4711" in message or "Meera" in message]
