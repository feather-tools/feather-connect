"""The stream "records": what the hub asks of a list, and of one record by its key (design decisions 4 and 7).

`RecordSource.read` gives the records of a list the flow describes: `listing` reads its pages,
`seen` says what to give of them. The deletes follow the records in blocks of their own; only the
last block gives the read's position, since the pages come in the API's order and a read the hub
keeps part way must start again where it began. A
record the list no longer gives is never deleted by the list alone. `FetchingSource` also fetches
by key, for a flow that gives `one=`: the hub asks it for a record an event names, and, for a list
read whole, for one the list left out (#206). Only the API's "not found" for the record's own path
says it is gone, and only once that path has found another record. No key, parameter or record is
logged.
"""

import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import timedelta
from typing import Any, Self, cast

from fcon_connector_http.answers import answer_in, holding, key_in
from fcon_connector_http.calls import KEY, Api, checked_key_path, checked_path, filled, with_params
from fcon_connector_http.changed import ChangedSince, Marked, Moment, asked_since, spelled
from fcon_connector_http.listing import FindRecords, RecordList, checked_records
from fcon_connector_http.pages import NextRequest, Pages, checked_pages
from fcon_connector_http.refusals import SetAside, is_not_there, is_success, refused_call
from fcon_connector_http.seen import Seen, is_marked
from fcon_sdk.boundary.frames import DELETED_KEYS_CAP
from fcon_sdk.boundary.signing_in import SignInFail
from fcon_sdk.changes import Block, Fail, Record
from fcon_sdk.connectors import CheckNote, Context, Source
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Deleted, Partition, Position

BLOCK_RECORDS = 500  # records a block holds at most, however many an answer gives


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
        self.records = checked_records(records)
        self.params = dict(params or {})
        self.list = RecordList(self.path, self.key, self.records, checked_pages(pages))
        self.changed = _checked("changed", changed, ChangedSince, 'ChangedSince("updated_since", field="updated_at")')
        self.one = None if one is None else checked_key_path("one", one)
        self.deleted = _checked("deleted", deleted, Marked, 'Marked("status", "archived")')
        self.deletes_note = _missing_kept(self.path, self.one, changed)
        self.overlap = overlap  # the dataset's look-back, which the hub takes off the position
        if overlap is not None and changed is None:
            raise FlowCodeError(
                "overlap-without-changed",
                "overlap",
                "a look-back is given, and the list isn't asked for what changed",
                "Give changed=ChangedSince(...) too, or leave overlap out.",
            )

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """The blocks of what the API says changed since `pos`, or of the whole list; then the deletes, then the position.

        The deletes come in blocks of their own, so a block's header never holds both its deleted
        keys and the keys of records a transform skips (review 4, level 2.3).

        Raises `Fail` for an answer that can't be read or a page that came before, and `Retry` for
        a page that may pass. `partition` is not used: a stream reads no slices of its own.
        """
        began, seen, pages = ctx.clock(), Seen(self.key, self.changed, self.deleted), 0
        of = with_params(self.path, self.params)
        since = None if self.changed is None else asked_since(pos, of)
        held: tuple[Record, ...] = ()  # the block to give next: the last one waits for what the read's end says
        for page in self.list.pages_from(Api(ctx), self._asked(since)):
            pages += 1
            for records in _in_blocks(seen.kept(page.records), self._key_text, BLOCK_RECORDS):
                if held:
                    yield Block(held)
                held = tuple(records)
        seen.refuse_wrong_change_field(self.path)
        ctx.log.info("read %d records of %s in %d pages", seen.records, self.path, pages)
        yield from (Block(deletes=[Deleted(key) for key in keys]) for keys in _in_blocks(seen.deleted, str, most=None))
        yield Block(seen.not_deleted(held), seen.position(since, began, of), last=True)

    def _key_text(self, record: Record) -> str:
        """The record's key as the host names it when a transform skips it; none for a record without one."""
        return key_in(record, self.key) or ""

    def _asked(self, since: Moment | None) -> Mapping[str, object]:
        """The list's parameters, with the one that asks for what changed since a time."""
        if since is None or self.changed is None:
            return self.params
        return {**self.params, self.changed.param: spelled(since)}


def _in_blocks[T](items: Iterable[T], key_of: Callable[[T], str], most: int | None) -> list[list[T]]:
    """The items, in order, in blocks of at most `most`, whose keys the hub takes in one block's header (`DELETED_KEYS_CAP`).

    A block's header names its deletes' keys, or the keys of its records a transform skips, which
    may be every one (review 5, level 2.2). Measured as the hub measures them, the length of their
    list as `json.dumps` spells it: two brackets, each key in quotes and escaped, and ", " between two.
    """
    blocks: list[list[T]] = []
    size = 0
    for item in items:
        more = len(json.dumps(key_of(item)))
        if blocks and size + 2 + more <= DELETED_KEYS_CAP and (most is None or len(blocks[-1]) < most):
            blocks[-1].append(item)
            size += 2 + more
        else:
            blocks.append([item])
            size = 2 + more
    return blocks


class FetchingSource(RecordSource):
    """A list whose flow also gives the path of one record, so the hub can ask for a record by its key."""

    def fetch(self, ctx: Context, keys: Sequence[str]) -> Iterator[Block]:
        """The records of `keys` as they are now, one call each; one the API says is not there, or marks, as `Deleted`.

        Raises `Fail` or `Retry` for any other answer, an error or one without the record, and when
        the path finds no record at all: never a delete.
        """
        api = Api(ctx)
        found = {key: self._one(api, key) for key in dict.fromkeys(keys)}
        missing = [key for key, record in found.items() if record is None]
        if missing and len(missing) == len(found):
            self._check_path_finds_one(api, missing)
        records = [each for each in found.values() if each is not None and not is_marked(self.deleted, each)]
        gone = [key for key, each in found.items() if each is None or is_marked(self.deleted, each)]
        yield Block(records, deletes=map(Deleted, gone), last=True)

    def check_read(self, ctx: Context) -> str | None:
        """Proves the path for one record finds the list's first record, for the connection's self-check.

        Raises `Fail` when the path answers "not found" for it, or as a fetch does; returns a
        warning for an empty list, which can show nothing.
        """
        api = Api(ctx)
        listed = [record for record in self.list.first_page(api, self.params) if key_in(record, self.key) is not None]
        listed.sort(key=lambda record: is_marked(self.deleted, record))  # a deleted one's path may find nothing
        if not listed:
            return (
                f"the list {self.path} is empty, so the path for one record, {self.one}, can't be shown to work: "
                "test again once it has a record"
            )
        key = cast(str, key_in(listed[0], self.key))
        if self._one(api, key) is None:
            raise Fail(f"fetching record {key} by its path answered not found: check the one= path")
        return None

    def _one(self, api: Api, key: str) -> Record | None:
        """The record of `key`, None when the API says it is not there.

        Raises `Fail` for an answer without it, or with two objects of that key side by side, such
        as an order and its customer: which is the record is not known.
        """
        path = cast(str, self.one)
        try:
            url = api.url(filled(path, KEY, key))
        except SetAside:
            raise Fail(f"a record's key can't be put in {path}: it is empty, only dots, or not text") from None
        answer = api.read(url, path)
        if is_not_there(answer, path):
            return None
        if not is_success(answer):
            raise refused_call(answer, path)
        found = holding(answer_in(answer, path).body, lambda record: key_in(record, self.key) == key)
        if not found:
            raise Fail(f'the answer of {path} holds no record with the "{self.key}" asked for')
        if len(found) > 1:
            raise Fail(
                f'the answer of {path} holds {len(found)} objects with the "{self.key}" asked for, '
                "so it is not known which is the record"
            )
        return found[0]

    def _check_path_finds_one(self, api: Api, missing: Sequence[str]) -> None:
        """Raises `Fail` unless the path finds another record, one of the list's first page, or the list is empty.

        A mistyped path answers "not found" for every record, and would delete each one asked for.
        """
        finds_none = f"the path for one record, {self.one}, finds none"
        try:
            listed = self.list.first_page(api, self.params)
        except SignInFail:
            raise
        except Fail as err:
            raise Fail(f"{finds_none}, and its list can't show that the path is right: {err.reason}") from None
        if not listed:
            return
        others = [record for record in listed if key_in(record, self.key) not in (None, *missing)]
        others.sort(key=lambda record: is_marked(self.deleted, record))  # a deleted one's path may find nothing
        if not others or self._one(api, str(key_in(others[0], self.key))) is None:
            raise Fail(f"{finds_none}, not even one that {self.path} gives: check one=")


def _missing_kept(path: str, one: str | None, changed: ChangedSince | None) -> CheckNote | None:
    """What `fcon check` warns of: a record the list no longer gives is kept, and what the flow can do about it.

    None for a whole list with `one=`: a full read asks the API for a record its list left out (#206).
    """
    if one is not None and changed is None:
        return None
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


def checked_key(key: object) -> str:
    """The key field a flow gives; raises `FlowCodeError` for one that names no field."""
    if isinstance(key, str) and key:
        return key
    raise FlowCodeError(
        "bad-key", "key", f"{key!r} names no field", 'Give the field that identifies a record: key="id".'
    )


def _checked[T](option: str, given: object, kind: type[T], example: str) -> T | None:
    """An option that is a `kind` or left out; raises `FlowCodeError` for anything else, with an `example`."""
    if given is None or isinstance(given, kind):
        return given
    raise FlowCodeError(f"bad-{option}", option, f"it is given {given!r}", f"Give {example}, or leave it out.")
