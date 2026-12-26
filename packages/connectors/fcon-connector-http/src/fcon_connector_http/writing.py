"""The operation "records": writes each record of a delivery in one call of its own (design decision 6).

A record goes to the call that sets it by its id, or is created and then updated: `update=` takes
it once the hub knows the API's id for it, which each write's outcome gives. A call whose answer
was lost is sent again in the way the flow names (`repeats`), so the API holds the record once: a
search that doesn't say clearly whether the record is there fails rather than create a second. The
API's refusal of one record is that record's own, with the API's message; an answer about the call
itself (no right to it, a wrong path) fails the block; an answer that may pass is the kit's
`Retry`. No key or record reaches a reason or the log.
"""

from collections.abc import Mapping
from typing import cast
from urllib.parse import unquote, urlsplit

from fcon_connector_http.answers import answer_in, api_message, holding, says_more
from fcon_connector_http.calls import Api, BodyNotJson, KeyNotInPath, body_of, checked_path, with_key
from fcon_connector_http.reading import NOT_FOUND, UNAUTHORIZED, checked_key, is_not_there, is_success, refused_call
from fcon_connector_http.repeats import (
    REPEATS,
    Call,
    ExternalId,
    IdempotencyKey,
    Repeat,
    SearchFirst,
    SetById,
)
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Change, Fail, Outcome, Record, Retry
from fcon_sdk.connectors import Context, Destination
from fcon_sdk.errors import FlowCodeError

CONFLICT = 409  # the API has such a record already, or still works on an earlier try
# Answers about the call itself, not the record it carries: no sign-in, no right to it, no such method or kind of body.
_ABOUT_THE_CALL = frozenset({UNAUTHORIZED, 402, 403, 405, 406, 407, 415})
_NO_JSON = "it holds a value that can't be written as JSON"
_BAD_KEY = "its key can't be put in a path: it is empty, only dots, or not text"
_NO_UPDATE = "the API has it already, and the flow gives no call to update it: give update="


class RecordDestination(Destination):
    """Writes records to the API by the calls a flow gives, each safe to send twice in the way it names."""

    def __init__(  # noqa: PLR0913  # the flow's options, as the kit makes the destination with them
        self,
        name: str,
        *,
        key: str,
        repeat: Repeat,
        set: Call | None = None,  # the option's name in the flow
        create: Call | None = None,
        update: Call | None = None,
        delete: Call | None = None,
    ) -> None:
        super().__init__(name)
        self.key = checked_key(key)
        self.repeat = _checked_repeat(repeat)
        self.set = _checked_call("set", set)
        self.create = _checked_call("create", create)
        self.update = _checked_call("update", update, needs_key=True)
        self.delete = _checked_call("delete", delete, needs_key=True)
        self._check_calls()
        self.repeat_safe = self.repeat.way
        self.deletes = "skip" if self.delete is None else "apply"

    def _check_calls(self) -> None:
        """Refuses calls that don't go together, or that the way of a repeat can't keep from writing a record twice."""
        if (self.set is None) == (self.create is None):
            raise FlowCodeError(
                "no-write-call",
                "the operation records",
                "it needs one call that sets a record, or one that creates it",
                'Give set=Call("PUT", "/orders/{key}"), or create=Call("POST", "/orders") with update= beside it.',
            )
        if self.update is not None and self.create is None:
            raise FlowCodeError(
                "update-without-create",
                "the operation records",
                "a call that updates is given, and none that creates",
                "Give create= beside it, or only set=.",
            )
        made = self.create or self.set
        is_a_create = self.create is not None or (
            made is not None and made.method == "POST" and not made.names_the_record
        )
        if isinstance(self.repeat, SetById) and is_a_create:
            raise FlowCodeError(
                "repeat-not-safe-for-create",
                "the operation records",
                f"{made} makes a new record each time, so one sent twice could make two, and SetById() can't prevent it",
                "Give repeat=IdempotencyKey(), ExternalId(field) or SearchFirst(find), as the API allows, or set the "
                "record by its id.",
            )
        if isinstance(self.repeat, SearchFirst) and self.create is None:
            raise FlowCodeError(
                "search-without-create",
                "the operation records",
                "a search before a create is given, and no call that creates",
                "Give create=, or repeat=SetById() with set=.",
            )

    # -- the hub's calls ----------------------------------------------------------------------------------

    def write_each(self, ctx: Context, change: Change) -> Outcome:
        """Writes one change in one call and answers for it: applied, already current, or refused with why.

        Raises `Retry` for an answer that may pass, and `Fail` for one about the call itself.
        """
        api = Api(ctx)
        try:
            return self._deleted(api, change) if change.op == "delete" else self._written(api, change)
        except KeyNotInPath:
            return Outcome("refused", reason=_BAD_KEY)
        except BodyNotJson:
            return Outcome("refused", reason=_NO_JSON)

    def find(self, ctx: Context, change: Change) -> Outcome | None:
        """The outcome of a create an earlier try sent, found by the flow's search; None when it was not.

        None too for a change that creates nothing, which is safe to send again, and for one a call
        can update: the write searches for it, and updates what it finds.
        """
        if change.op == "delete" or change.change_id in change.dest_ids or self.update is not None:
            return None
        try:
            api_id = self._searched(Api(ctx), change)
        except KeyNotInPath:  # it was never sent: the write refuses it
            return None
        return None if api_id is None else Outcome("applied", dest_id=api_id)

    # -- one record ------------------------------------------------------------------------------------------

    def _written(self, api: Api, change: Change) -> Outcome:
        """Sends an upsert to the call for it: the one that sets, updates or creates."""
        record = cast(Record, change.record)
        if self._shares_its_key(change):
            return Outcome(
                "refused",
                reason=f'it is a piece of a split record with the key of another: give each piece an "{self.key}" of its own',
            )
        body = body_of(self._named(change, record))
        if self.set is not None:
            return self._called(api, self.set, change, body, self._key_of(change))
        api_id = self._api_id(change)
        if api_id is None and isinstance(self.repeat, SearchFirst):
            api_id = self._searched(api, change)
        if api_id is None or (self.update is None and isinstance(self.repeat, ExternalId)):
            return self._called(api, cast(Call, self.create), change, body, None)
        if self.update is None:
            return Outcome("refused", reason=_NO_UPDATE)
        return self._called(api, self.update, change, body, api_id)

    def _deleted(self, api: Api, change: Change) -> Outcome:
        """Sends a delete to the flow's call for one; already current when there is no such call, or no such record.

        The hub sends no deletes to a destination that skips them (#146); one that comes all the
        same is answered here, sending nothing.
        """
        if self.delete is None:
            return Outcome("already_current")
        answer = api.send(
            self.delete.method,
            with_key(self.delete.path, self._api_id(change) or self._key_of(change)),
            headers=self._headers(change),
        )
        if answer.status in NOT_FOUND:
            return Outcome("already_current")
        return Outcome("applied") if is_success(answer) else _refusal(answer, self.delete)

    def _called(  # the call and what it carries
        self, api: Api, call: Call, change: Change, body: bytes, api_id: str | None
    ) -> Outcome:
        """Makes one call and gives its outcome, with the API's id for the record: `api_id`, or what a create's answer says."""
        path = with_key(call.path, api_id or self._key_of(change)) if call.names_the_record else call.path
        answer = api.send(call.method, path, body, self._headers(change))
        if is_success(answer):
            return Outcome("applied", dest_id=api_id or self._id_given(answer) or self._key_of(change))
        if answer.status == CONFLICT and change.maybe_sent and api_id is None:
            if isinstance(self.repeat, IdempotencyKey):
                raise Retry(reason=f"{call} answered {CONFLICT}: the API still works on an earlier try")
            if isinstance(self.repeat, ExternalId):
                return Outcome("already_current", dest_id=self._key_of(change))
        return _refusal(answer, call)

    def _searched(self, api: Api, change: Change) -> str | None:
        """The API's id of the record the flow's search finds for the change, None when it says there is none.

        A found record holds the change's key in one of its fields. Raises `Fail` for an answer
        that doesn't say clearly: taken for "not there", it would make a second record.
        """
        path, key = cast(SearchFirst, self.repeat).find, self._key_of(change)
        answer = api.get(api.url(with_key(path, key)))
        if is_not_there(answer, f"GET {path}"):
            return None
        if not is_success(answer):
            raise refused_call(answer, f"GET {path}")
        read = answer_in(answer, path)
        found = holding(read.body, lambda record: key in map(str, record.values()))
        if len(found) > 1:
            raise Fail(f"the answer of {path} holds {len(found)} records for one key")
        if found:
            return str(found[0].get(self.key) or key)
        if says_more(read):
            raise Fail(f"the answer of {path} has more pages: give a search that finds one record")
        if not _says_none(read.body):
            raise Fail(f"the answer of {path} doesn't say whether the record is there")
        return None

    # -- what a call carries -------------------------------------------------------------------------------------

    def _key_of(self, change: Change) -> str:
        """The key a change's record is written under: its key field's value, else the key the hub gave it."""
        value = (change.record or {}).get(self.key)
        return change.key if value is None else str(value)

    def _api_id(self, change: Change) -> str | None:
        """The API's id for a record it has from the hub; None for one it was never sent."""
        if change.change_id not in change.dest_ids:
            return None
        return change.dest_ids[change.change_id] or self._key_of(change)

    def _shares_its_key(self, change: Change) -> bool:
        """Whether a piece after a split record's first has no key of its own, where the key says which record is written."""
        is_first = change.change_id == f"{change.key}#0"
        return not is_first and self._key_of(change) == change.key and isinstance(self.repeat, SetById | SearchFirst)

    def _named(self, change: Change, record: Record) -> Record:
        """The record as it is sent: with our id for it, unless it holds one, when the API keeps one record for each."""
        if not isinstance(self.repeat, ExternalId) or record.get(self.repeat.field) is not None:
            return record
        return {**record, self.repeat.field: change.change_id.removesuffix("#0")}

    def _headers(self, change: Change) -> Mapping[str, str]:
        """The headers a change's call carries: its idempotency key, when that is how the flow has repeats do no harm."""
        return {self.repeat.header: change.idem_key} if isinstance(self.repeat, IdempotencyKey) else {}

    def _id_given(self, answer: WebAnswer) -> str | None:
        """The API's id for a record it created: its key field in the answer, else the end of the `Location` header."""
        try:
            given = holding(answer_in(answer, "").body, lambda record: record.get(self.key) is not None)
        except Fail:  # no JSON, such as an empty answer
            given = []
        if given:
            return str(given[0][self.key])
        return unquote(urlsplit(answer.headers.get("location", "")).path.rpartition("/")[2]) or None


def _says_none(value: object) -> bool:
    """Whether a search's answer says it found none: an empty list or null, or records that are all others."""
    if isinstance(value, Mapping):
        return any(_says_none(each) for each in cast(Mapping[str, object], value).values())
    return value is None or isinstance(value, list)


def _refusal(answer: WebAnswer, call: Call) -> Outcome:
    """The outcome of a record the API refused, with the API's own message.

    Raises `Fail` for an answer about the call itself, which every record's call would get.
    """
    is_the_records = 400 <= answer.status < 500 and answer.status not in _ABOUT_THE_CALL
    if not is_the_records or (answer.status in NOT_FOUND and not call.names_the_record):
        raise refused_call(answer, str(call))
    message = api_message(answer)
    return Outcome("refused", reason=f"the API answered {answer.status}{'' if message is None else f': {message}'}")


def _checked_call(option: str, call: object, *, needs_key: bool = False) -> Call | None:
    """A call a flow gives, or None; raises `FlowCodeError` for no `Call`, or a path that must say `{key}` and doesn't."""
    if call is None:
        return None
    if not isinstance(call, Call):
        raise FlowCodeError(
            "bad-call",
            option,
            f"it is given {call!r}",
            'Give Call(method, path), such as Call("PUT", "/orders/{key}").',
        )
    if needs_key:
        checked_path(option, call.path, needs_key=True)
    return call


def _checked_repeat(repeat: object) -> Repeat:
    """The way a flow says a repeat does no harm; raises `FlowCodeError` for anything else."""
    if isinstance(repeat, REPEATS):
        return repeat
    raise FlowCodeError(
        "bad-repeat",
        "repeat",
        f"it is given {repeat!r}, which doesn't say how a call sent twice writes one record",
        "Give SetById(), IdempotencyKey(), ExternalId(field) or SearchFirst(find).",
    )
