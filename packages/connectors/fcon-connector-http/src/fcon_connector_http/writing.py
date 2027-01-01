"""The operation "records": writes each record of a delivery in one call of its own (design decision 6).

A flow gives `set=`, or `create=` with `update=`. An upsert goes to:

1. `set=`, when given: it creates or updates the record by the hub's key;
2. `update=`, when the hub knows it created the record, or a search finds it at the API;
3. `create=` otherwise. When the API says it has the record's external id already, `update=` too.

A record the API has already may be an older version of it, sent by a try whose answer was lost.
So it is never taken for written: it is updated, or set aside when the flow gives no `update=`.
`{key}` in a path is always the hub's key; `{id}` the id the API gave when it created the record.
What is about one record sets it aside (`SetAside`); what is about the call itself fails the
block; an answer that may pass is the kit's `Retry`. No key or record reaches a reason or the log.
"""

from collections.abc import Mapping
from typing import cast

from fcon_connector_http.answers import answer_in, text_of, value_at
from fcon_connector_http.calls import ID, KEY, Api, body_of, filled
from fcon_connector_http.reading import checked_key
from fcon_connector_http.refusals import CONFLICT, SetAside, is_not_there, is_success, refused_write, said
from fcon_connector_http.repeats import Call, ExternalId, IdempotencyKey, Repeat, SearchFirst
from fcon_connector_http.searching import found_first
from fcon_connector_http.write_calls import WriteCalls
from fcon_sdk.changes import Change, Fail, Outcome, Record, Retry
from fcon_sdk.connectors import Context, Destination, WriteMode
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit.web import WebAnswer

_NO_UPDATE = "the API has it already, perhaps an older version, and the flow gives no call to update it: give update="


class RecordDestination(Destination):
    """Writes records to the API by the calls a flow gives, each safe to send twice in the way it names."""

    write_mode: WriteMode | None = "upsert"

    # One call a record, so one record a block: what the API took is kept before the next call, and a busy API
    # stops a delivery where it is, instead of sending again what it had done.
    records_per_block = 1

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
        created_id: str = "id",
    ) -> None:
        super().__init__(name)
        self.key = checked_key(key)
        self.calls = WriteCalls(repeat, set, create, update, delete)
        self.created_id = _checked_place(created_id)
        self.repeat_safe = repeat.way
        self.deletes = "skip" if delete is None else "apply"

    # -- the hub's calls ----------------------------------------------------------------------------------

    def write_each(self, ctx: Context, change: Change) -> Outcome:
        """Writes one change and answers for it: applied, already gone, or refused with why.

        Raises `Retry` for an answer that may pass, and `Fail` for one about the call itself.
        """
        api = Api(ctx)
        try:
            return self._deleted(api, change) if change.op == "delete" else self._written(api, change)
        except SetAside as err:
            return Outcome("refused", reason=err.reason)

    def find(self, ctx: Context, change: Change) -> Outcome | None:
        """None always: the write searches before each create itself, and what it finds may be an older version."""
        return None

    # -- one record ------------------------------------------------------------------------------------------

    def _written(self, api: Api, change: Change) -> Outcome:
        """Sends an upsert to the call for it, as the top of this file says."""
        calls = self.calls
        if calls.set is not None:
            self._taken(self._send(api, calls.set, change), calls.set, change)
            return Outcome("applied", dest_id=self._our_id(change))  # the key its path was filled with
        is_known = change.change_id in change.dest_ids
        if is_known and (calls.update is not None or not isinstance(calls.repeat, ExternalId)):
            return self._updated(api, change, change.dest_ids[change.change_id])
        if isinstance(calls.repeat, SearchFirst):
            found = found_first(calls.repeat, api, self._key_of(change), self.key)
            if found is not None:
                return self._updated(api, change, _id_at(found, self.created_id.rpartition(".")[2]))
        return self._created(api, change)

    def _created(self, api: Api, change: Change) -> Outcome:
        """Creates the record, and keeps the id the API's answer gives it; updates one its external id says is there."""
        call = cast(Call, self.calls.create)
        answer = self._send(api, call, change)
        if answer.status == CONFLICT and isinstance(self.calls.repeat, ExternalId):
            return self._updated(api, change, None)
        self._taken(answer, call, change)
        return Outcome("applied", dest_id=self._id_given(answer))

    def _updated(self, api: Api, change: Change, api_id: str | None) -> Outcome:
        """Updates a record the API has, `api_id` its id there when known; raises `SetAside` without a call that updates."""
        if self.calls.update is None:
            raise SetAside(_NO_UPDATE)
        self._taken(self._send(api, self.calls.update, change, api_id), self.calls.update, change)
        return Outcome("applied", dest_id=api_id)

    def _deleted(self, api: Api, change: Change) -> Outcome:
        """Sends a delete to the flow's call for one; already current when there is no such call, or no such record.

        The hub sends no deletes to a destination that skips them (#146); one that comes all the
        same is answered here, sending nothing.
        """
        call = self.calls.delete
        if call is None:
            return Outcome("already_current")
        answer = self._send(api, call, change, change.dest_ids.get(change.change_id))
        if is_not_there(answer, str(call)):
            return Outcome("already_current")
        self._taken(answer, call, change)
        return Outcome("applied")

    def _send(self, api: Api, call: Call, change: Change, api_id: str | None = None) -> WebAnswer:
        """The answer to one call for a change, its record the body; `api_id` is the API's id for it, when known."""
        record = change.record
        body = None if change.op == "delete" or record is None else body_of(self._with_external_id(change, record))
        return api.send(call.method, self._path(call, change, api_id), body, self._headers(change))

    def _taken(self, answer: WebAnswer, call: Call, change: Change) -> None:
        """Returns when the API took the call; else raises what its refusal is.

        A conflict over an idempotency key is asked again when the API says when to, or when an
        earlier try may have reached it: that one may still be at work, or have written the record.
        """
        if is_success(answer):
            return
        is_same_key = answer.status == CONFLICT and isinstance(self.calls.repeat, IdempotencyKey)
        if is_same_key and (change.maybe_sent or "retry-after" in answer.headers):
            raise Retry(answer.retry_after, f"the API may still work on an earlier try: {call} answered {said(answer)}")
        raise refused_write(answer, str(call), names_the_record=call.names_the_record)

    # -- what a call carries -------------------------------------------------------------------------------------

    def _path(self, call: Call, change: Change, api_id: str | None) -> str:
        """The call's path with the hub's key and the API's id in their places.

        Raises `SetAside` when it needs an id nobody knows: never another in its place.
        """
        path = call.path
        if KEY in path:
            path = filled(path, KEY, self._our_id(change))
        if ID not in path:
            return path
        if api_id is None:
            raise SetAside(
                f"the hub doesn't know the API's id for it, which {call} needs: "
                f'the create\'s answer gave none at "{self.created_id}" (created_id=), or was lost'
            )
        return filled(path, ID, api_id)

    def _key_of(self, change: Change) -> str:
        """The key a change's record has in a path or a search: its key field's value, else the key the hub gave it.

        A delete goes to the key `set=` wrote. Raises `SetAside` for a piece of a split record with
        the key of another: it would write, or delete, that one.
        """
        written = change.dest_ids.get(change.change_id) if change.op == "delete" and self.calls.set else None
        in_record = (change.record or {}).get(self.key)
        key = written or (change.key if in_record is None else str(in_record))
        if key == change.key and change.change_id != f"{change.key}#0":
            raise SetAside(
                f'it is a piece of a split record with the key of another: give each piece an "{self.key}" of its own'
            )
        return key

    def _our_id(self, change: Change) -> str:
        """The key a change's record is named by in a path: the external id it holds, when that is how repeats do no harm.

        A delete goes to the key `set=` wrote first, whatever the version it carries holds.
        """
        repeat, record = self.calls.repeat, None if change.op == "delete" else change.record
        held = text_of(record.get(repeat.field)) if isinstance(repeat, ExternalId) and record is not None else None
        return held or self._key_of(change)

    def _with_external_id(self, change: Change, record: Record) -> Record:
        """The record as it is sent: with our id for it, unless it holds one (not empty), when the API keeps one record for each.

        Our id is the key its paths are filled with, so a piece of a split record needs a key of its own.
        """
        repeat = self.calls.repeat
        if not isinstance(repeat, ExternalId) or text_of(record.get(repeat.field)) is not None:
            return record
        return {**record, repeat.field: self._key_of(change)}

    def _headers(self, change: Change) -> Mapping[str, str]:
        """The headers a change's call carries: its idempotency key, when that is how the flow has repeats do no harm."""
        repeat = self.calls.repeat
        return {repeat.header: change.idem_key} if isinstance(repeat, IdempotencyKey) else {}

    def _id_given(self, answer: WebAnswer) -> str | None:
        """The API's id for a record it created, at the flow's place in the answer; None when there is none."""
        try:
            return _id_at(answer_in(answer, "").body, self.created_id)
        except Fail:  # no JSON, such as an empty answer: the record is there all the same
            return None


def _id_at(value: object, place: str) -> str | None:
    """The API's id for a record at a place in what it gave, None when it is no text or number."""
    return text_of(value_at(value, place))


def _checked_place(place: object) -> str:
    """The place of a created record's id; raises `FlowCodeError` for one that names no field."""
    if isinstance(place, str) and place:
        return place
    raise FlowCodeError(
        "bad-created-id",
        "created_id",
        f"{place!r} is no place in an answer",
        "Give where the create's answer holds the new record's id, a dotted place such as \"data.id\".",
    )
