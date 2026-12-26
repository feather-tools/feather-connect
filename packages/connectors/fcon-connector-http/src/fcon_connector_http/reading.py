"""The stream "records": a list of the API's read page by page, and one record by its key (design decisions 4, 5 and 7).

`RecordSource` reads a list a flow describes: its path and parameters, where its records are, their
key, how pages follow, how to ask for what changed and the mark of a deleted one. Only the last
block gives the read's position, since the pages come in the API's order and a read the hub keeps
part way must start again where it began. Deletes come only from the mark, in the last blocks too,
since a later page may still give the record again.
A record the list no longer gives is never deleted: `list_all` waits for the hub to ask before it
deletes (#206). `FetchingSource` also fetches by key, for a flow that gives `one=`: only the API's
"not found" for the record's own path says it is gone. No key, parameter or record is logged.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import batched
from typing import Any, Self, cast

from fcon_connector_http.answers import Answer, answer_in, api_message, holding, says_more, value_at
from fcon_connector_http.calls import Api, KeyNotInPath, Request, checked_path, with_key, with_params
from fcon_connector_http.changed import ChangedSince, Marked, Moment, asked_since, is_older, position_at, spelled
from fcon_connector_http.pages import NextRequest, OnePage, Pages, checked_pages
from fcon_sdk.boundary.signing_in import SignInFail
from fcon_sdk.boundary.web import PassingAnswer, WebAnswer
from fcon_sdk.changes import Block, Fail, Record, Retry
from fcon_sdk.connectors import CheckNote, Context, Source
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Deleted, Partition, Position

type FindRecords = Callable[[Answer], Iterable[Record]]

BLOCK_RECORDS = 500  # records a block holds at most, however many an answer gives
BLOCK_DELETES = 100  # deletes a block holds at most: the hub takes 32 KiB of their keys at once
UNAUTHORIZED = 401  # reaches a connector only from a side with no sign-in: the kit raises for the others
NOT_FOUND = (404, 410)  # the answers that say a record is not there: "not found" and "gone"


@dataclass
class _Seen:
    """What a read has seen so far: each key with when its record changed, the deleted ones, and the latest change."""

    changed_at: dict[str, Moment | None] = field(default_factory=dict[str, Moment | None])
    deleted: dict[str, None] = field(default_factory=dict[str, None])  # its keys, in the order seen
    latest: Moment | None = None
    records: int = 0
    pages: int = 0
    given_deleted_at: Moment | None = None  # the earliest change that deleted a record given before it
    says_when: bool = False  # whether any record had the field its changes are asked by


class RecordSource(Source):
    """A list of the API's, as a flow describes it; made with `one=`, it is a `FetchingSource`."""

    def __new__(cls, *_: Any, **options: Any) -> Self:  # Any: the options `__init__` takes
        """A source that can fetch when the flow gives a path for one record: the hub asks a source's class what it can do."""
        return super().__new__(cls if options.get("one") is None else cast(type[Self], FetchingSource))

    def __init__(  # noqa: PLR0913  # the flow's options, as the kit makes the source with them
        self,
        *,
        path: str,
        key: str,
        records: str | FindRecords | None = None,
        params: Mapping[str, object] | None = None,
        pages: Pages | NextRequest | None = None,
        changed: ChangedSince | None = None,
        overlap: timedelta | None = None,
        one: str | None = None,
        deleted: Marked | None = None,
    ) -> None:
        self.path = checked_path("path", path)
        self.key = checked_key(key)
        self.records = _checked_records(records)
        self.params = dict(params or {})
        self.pages = checked_pages(pages)
        self.changed = _checked("changed", changed, ChangedSince, 'ChangedSince("updated_since", field="updated_at")')
        self.one = None if one is None else checked_path("one", one, needs_key=True)
        self.deleted = _checked("deleted", deleted, Marked, 'Marked("status", "archived")')
        self.deletes_note = _missing_kept(self.path, self.one)
        self.overlap = overlap  # the dataset's look-back, which the hub takes off the position
        if overlap is not None and changed is None:
            raise FlowCodeError(
                "overlap-without-changed",
                "overlap",
                "a look-back is given, and the list isn't asked for what changed",
                "Give changed=ChangedSince(...) too, or leave overlap out.",
            )

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """The blocks of what the API says changed since `pos`, or of the whole list; the last with the deletes and position.

        Raises `Fail` for an answer that can't be read or a page that came before, and `Retry` for
        a page that may pass. `partition` is not used: a stream reads no slices of its own.
        """
        began, seen = ctx.clock(), _Seen()
        of = with_params(self.path, self.params)
        since = None if self.changed is None else asked_since(pos, of)
        held: tuple[Record, ...] = ()
        for answer in self._answers(Api(ctx), self._asked(since)):
            seen.pages += 1
            for records in batched(self._kept(answer.records, seen), BLOCK_RECORDS, strict=False):
                if held:
                    yield Block(held)
                held = records
        if self.changed is not None and seen.records and not seen.says_when:
            raise Fail(
                f'no record of {self.path} has the field "{self.changed.field}", by which its changes are asked for: '
                "check field= of its ChangedSince"
            )
        ctx.log.info("read %d records of %s in %d pages", seen.records, self.path, seen.pages)
        held = tuple(record for record in held if _key_in(record, self.key) not in seen.deleted)
        *earlier, last = [*batched(map(Deleted, seen.deleted), BLOCK_DELETES, strict=False)] or [()]
        yield from (Block(deletes=deletes) for deletes in earlier)
        yield Block(held, self._position(seen, since, began, of), last, last=True)

    def _asked(self, since: Moment | None) -> Mapping[str, object]:
        """The list's parameters, with the one that asks for what changed since a time."""
        if since is None or self.changed is None:
            return self.params
        return {**self.params, self.changed.param: spelled(since)}

    def _position(self, seen: _Seen, since: Moment | None, began: datetime, of: str) -> Position:
        """Where the read got to; None, which leaves the position, when it saw no change later than it asked for.

        Not past the mark of a record it had given before: the hub deletes only one it held when
        the read began, so the next read must find that mark again.
        """
        reached = seen.latest if seen.given_deleted_at is None else seen.given_deleted_at
        if reached is None or is_older(reached, since):
            return None
        return position_at(reached, began, of)

    def _kept(self, records: Iterable[Record], seen: _Seen) -> Iterator[Record]:
        """The records to give, `seen` told of each: not one deleted, nor a copy older than one already given."""
        for record in records:
            seen.records += 1
            moment = None if self.changed is None else self.changed.moment_of(record)
            seen.says_when = seen.says_when or (self.changed is not None and self.changed.is_said_by(record))
            key = _key_in(record, self.key)
            if key is None:  # the hub sets it aside
                yield record
                continue
            if is_older(moment, seen.changed_at.get(key)):
                continue
            was_given = key in seen.changed_at and key not in seen.deleted
            seen.changed_at[key] = moment
            if moment is not None and (seen.latest is None or is_older(seen.latest, moment)):
                seen.latest = moment
            if self.deleted is not None and self.deleted.is_on(record):
                seen.deleted[key] = None
                if was_given and (seen.given_deleted_at is None or is_older(moment, seen.given_deleted_at)):
                    seen.given_deleted_at = moment
            else:
                seen.deleted.pop(key, None)
                yield record

    # -- the pages ----------------------------------------------------------------------------------------

    def _answers(self, api: Api, params: Mapping[str, object]) -> Iterator[Answer]:
        """The answer of each page, its records found, until the last; raises `Fail` for a page asked for or given before."""
        request: Request | None = self.pages.start(Request(api.url(self.path), params))
        asked: set[str] = set()
        keys: set[str] = set()
        while request is not None:
            asked.add(request.address)
            answer = self._page(api, len(asked), request)
            following = self.pages.next(request, answer)
            if following is None:
                self._refuse_more(answer)
            elif following.address in asked:
                raise Fail(f"{self.pages.again} came back a second time, reading {self.path}")
            given = {key for record in answer.records if (key := _key_in(record, self.key)) is not None}
            if following is not None and given and given <= keys:
                raise Fail(f"page {len(asked)} of {self.path} gave the same records as an earlier one")
            keys |= given
            yield answer
            request = following

    def _refuse_more(self, answer: Answer) -> None:
        """Raises `Fail` when the last page the flow's way finds itself says that there is another."""
        if self.pages.finds_all or not says_more(answer):
            return
        if isinstance(self.pages, OnePage):
            raise Fail(f"the answer of {self.path} has more pages, and the flow names no way they follow")
        raise Fail(
            f"the answer of {self.path} has more pages, and the way the flow names did not find the next: "
            "check its pages="
        )

    def _page(self, api: Api, number: int, request: Request) -> Answer:
        """The answer of one page, its records found; its refusal, or a passing error, names the page and the status."""
        what = f"page {number} of {self.path}"
        answer = _got(api, request.address, what)
        if not is_success(answer):
            raise refused_call(answer, what)
        read = answer_in(answer, self.path)
        return Answer(read.status, read.headers, read.body, self._found(read))

    def _found(self, answer: Answer) -> tuple[Record, ...]:
        """The records in an answer, at the flow's place or by its function; raises `Fail` when there is no list of them."""
        if callable(self.records):
            given = cast(object, self.records(answer))  # the flow's code may not be type-checked
            is_list = isinstance(given, Iterable) and not isinstance(given, str | Mapping)
            where = f"the flow's function gave no list of records for the answer of {self.path}"
        else:
            given = answer.body if self.records is None else value_at(answer.body, self.records)
            is_list = isinstance(given, list)
            where = (
                f"the answer of {self.path} is not a list: say where in it the records are"
                if self.records is None
                else f'the answer of {self.path} has no list at "{self.records}"'
            )
        if not is_list:
            raise Fail(where)
        found = tuple(cast(Iterable[object], given))
        if not all(isinstance(record, Mapping) for record in found):
            raise Fail(f"the answer of {self.path} holds a record that is not an object")
        return cast(tuple[Record, ...], found)


class FetchingSource(RecordSource):
    """A list whose flow also gives the path of one record, so the hub can ask for a record by its key."""

    def fetch(self, ctx: Context, keys: Sequence[str]) -> Iterator[Block]:
        """The records of `keys` as they are now, one call each; one the API says is not there, or marks, as `Deleted`.

        Raises `Fail` or `Retry` for any other answer, an error or one without the record: never a delete.
        """
        api, path = Api(ctx), cast(str, self.one)
        records: list[Record] = []
        deletes: list[Deleted] = []
        for key in dict.fromkeys(keys):
            record = self._one(api, path, key)
            if record is None or (self.deleted is not None and self.deleted.is_on(record)):
                deletes.append(Deleted(key))
            else:
                records.append(record)
        yield Block(records, deletes=deletes, last=True)

    def _one(self, api: Api, path: str, key: str) -> Record | None:
        """The record of `key`, None when the API says it is not there."""
        try:
            url = api.url(with_key(path, key))
        except KeyNotInPath:
            raise Fail(f"a record's key can't be put in {path}: it is empty, only dots, or not text") from None
        answer = _got(api, url, path)
        if is_not_there(answer, path):
            return None
        if not is_success(answer):
            raise refused_call(answer, path)
        found = holding(answer_in(answer, path).body, lambda record: _key_in(record, self.key) == key)
        if not found:
            raise Fail(f'the answer of {path} holds no record with the "{self.key}" asked for')
        return found[0]


def _missing_kept(path: str, one: str | None) -> CheckNote:
    """What `fcon check` warns of: a record the list no longer gives is kept, and what the flow can do about it."""
    if one is None:
        return CheckNote(
            "missing-records-kept",
            f"records missing from the list of {path} are never deleted",
            'Give the path of one record, such as one="/orders/{key}", so the hub can ask for it, or the mark the API '
            "puts on a deleted one with deleted=.",
        )
    return CheckNote(
        "missing-records-kept",
        f"a record missing from the list of {path} is deleted only once {one} says it is not there, and the hub asks "
        "that only of a record an event names",
        "Send an event for a deleted record, or give the mark the API puts on one with deleted=.",
    )


def _got(api: Api, url: str, what: str) -> WebAnswer:
    """The answer to a GET; one that may pass, or none, raises `Retry` naming `what` and the status."""
    try:
        return api.get(url)
    except PassingAnswer as err:
        raise Retry(err.after, f"{what} answered {err.status}") from None
    except Retry as err:
        raise Retry(err.after, f"{what}: {err.reason}") from None


def is_not_there(answer: WebAnswer, what: str) -> bool:
    """Whether the API says that what the called address names is not there.

    Raises `Fail`, naming `what` was called, for a "not found" of another address it was
    redirected to: that says nothing of the record, which may still be there.
    """
    if answer.status in NOT_FOUND and answer.is_redirected:
        raise refused_call(answer, f"{what} was redirected to an address that")
    return answer.status in NOT_FOUND


def is_success(answer: WebAnswer) -> bool:
    """Whether the API did what it was asked."""
    return 200 <= answer.status < 300  # the success statuses


def refused_call(answer: WebAnswer, what: str) -> Fail:
    """The failure of a call the API refused, for `raise`: `what` was called, the status and the API's own message.

    An API that wants a sign-in, of a side that has none, fails the whole task, not one batch of keys.
    """
    message = api_message(answer)
    kind = SignInFail if answer.status == UNAUTHORIZED else Fail
    return kind(f"{what} answered {answer.status}{'' if message is None else f': {message}'}")


def _key_in(record: Record, key: str) -> str | None:
    """The record's key as the hub keeps it, its text; None for a record without one."""
    value = record.get(key)
    return None if value is None else str(value)


def checked_key(key: object) -> str:
    """The key field a flow gives; raises `FlowCodeError` for one that names no field."""
    if isinstance(key, str) and key:
        return key
    raise FlowCodeError(
        "bad-key", "key", f"{key!r} names no field", 'Give the field that identifies a record: key="id".'
    )


def _checked_records(records: Any) -> str | FindRecords | None:  # Any: the flow's code may not be type-checked
    """Where the flow says the records are; raises `FlowCodeError` for neither a place nor a function."""
    if records is None or callable(records) or (isinstance(records, str) and records):
        return cast(str | FindRecords | None, records)
    raise FlowCodeError(
        "bad-records",
        "records",
        f"{records!r} is no place in an answer",
        'Give a dotted place such as "data.orders", a function of the answer, or leave it out for an answer that is the list.',
    )


def _checked[T](option: str, given: object, kind: type[T], example: str) -> T | None:
    """An option that is a `kind` or left out; raises `FlowCodeError` for anything else, with an `example`."""
    if given is None or isinstance(given, kind):
        return given
    raise FlowCodeError(f"bad-{option}", option, f"it is given {given!r}", f"Give {example}, or leave it out.")
