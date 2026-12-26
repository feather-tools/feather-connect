"""Memory connectors for a flow's tests: a source of sample records, destinations that keep what they receive, and faults (#49 point 6).

- `MemorySource`: records a test puts in and takes out between runs, read in blocks, by a cursor
  field or whole, with a read cursor after each block so a read resumes.
- `FetchingMemorySource`: the same, which also fetches a record by its key, so a complete read
  deletes a record taken out (newest-version-wins, design decision 7).
- `MemoryDestination`: keeps each key's latest record (repeat-safe by updating by key).
- `RecordingDestination`: keeps every block it was sent, failed attempts included, and recognises
  an idempotency key it already applied.
- `SearchFirstDestination`: finds what an earlier attempt sent, by `change_id` (`find()`).
- `Faults`: what a memory destination does wrong, and how many times: refuse a record, ask to try
  again, crash mid-write, fail for good, leave a change without an outcome.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import ClassVar

from fcon_sdk.changes import Block, Change, ChangeBlock, Fail, Outcome, Outcomes, Record, Retry
from fcon_sdk.connectors import Context, Destination, RepeatSafe, Source
from fcon_sdk.core.keys import record_key
from fcon_sdk.engine.context import Killed
from fcon_sdk.values import Deleted, Partition, Position

BLOCK_SIZE = 100  # records per block a memory source yields by default


def _position_of(value: object) -> str | int | float:
    """A cursor field's value as a position: a number or a text as it is, a time or a date in ISO 8601."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, int | float | str):
        return value
    return str(value)


def _at_or_after(value: str | float, pos: Position | None) -> bool:
    """Whether a cursor value is at the position or after it; None is before everything.

    Raises `TypeError` for a position of another kind than the value (a text against a number).
    """
    if pos is None:
        return True
    if isinstance(value, str) and isinstance(pos, str):
        return value >= pos
    if not isinstance(value, str) and isinstance(pos, int | float) and not isinstance(pos, bool):
        return value >= pos
    raise TypeError(f"the position {pos!r} cannot be compared with the cursor value {value!r}")


class MemorySource(Source):
    """Sample records, by key, read in blocks of `block_size`: from the position by the `cursor` field, else whole.

    `put` adds or replaces records; `remove` takes one out silently (a `Full()` read finds it
    missing, and keeps it, as this source can't fetch it by key: `FetchingMemorySource` can);
    `delete` takes one out and reports it as `Deleted` on the next read.
    """

    def __init__(
        self,
        records: Iterable[Record] = (),
        *,
        key: str,
        cursor: str | None = None,
        block_size: int = BLOCK_SIZE,
    ) -> None:
        self.key = key
        self.cursor = cursor
        self.block_size = block_size
        self.records: dict[str, Record] = {}
        self._deleted: list[Deleted] = []
        self.put(*records)

    def put(self, *records: Record) -> None:
        """Adds each record, or replaces the one with its key."""
        for record in records:
            self.records[record_key(record, self.key)] = dict(record)

    def remove(self, key: str) -> None:
        """Takes the record out without a word: only a complete read whose source fetches by key can see it is gone."""
        del self.records[key]

    def delete(self, key: str) -> None:
        """Takes the record out and reports it as deleted on the next read."""
        self.remove(key)
        self._deleted.append(Deleted(key))

    def _rows_from(self, pos: Position | None) -> tuple[list[Record], int]:
        """The records to read from `pos`, and the offset the first one is at (a read without a cursor field)."""
        rows = list(self.records.values())
        if self.cursor is not None:
            field_name = self.cursor
            rows.sort(key=lambda record: _position_of(record[field_name]))
            return [row for row in rows if _at_or_after(_position_of(row[field_name]), pos)], 0
        offset = pos.get("offset", 0) if isinstance(pos, dict) else 0
        offset = offset if isinstance(offset, int) else 0
        return rows[offset:], offset

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """The records from `pos` in blocks, the deletes with the last one; an empty read yields one last block."""
        rows, offset = self._rows_from(pos)
        starts = list(range(0, len(rows), self.block_size)) or [0]
        for at in starts:
            chunk = rows[at : at + self.block_size]
            last = at == starts[-1]
            cursor: Position
            if self.cursor is not None:
                cursor = _position_of(chunk[-1][self.cursor]) if chunk else pos
            else:
                cursor = {"offset": offset + at + len(chunk)}
            deletes, self._deleted = (self._deleted, []) if last else ([], self._deleted)
            yield Block(chunk, cursor=cursor, deletes=deletes, last=last)


class FetchingMemorySource(MemorySource):
    """A memory source that also fetches records by key: a key it no longer holds is `Deleted`.

    So a complete `Full()` read that no longer finds a record asks for it, and deletes it.
    """

    def fetch(self, ctx: Context, keys: Sequence[str]) -> Iterator[Block]:
        """The records it holds of `keys`, and a delete of each it does not, in one last block."""
        found = [self.records[key] for key in keys if key in self.records]
        yield Block(found, deletes=[Deleted(key) for key in keys if key not in self.records], last=True)


@dataclass
class Faults:
    """What a memory destination does wrong, each counted down as it happens.

    `refuse` maps keys to the reason they are refused, every time. `fail` is a lasting error's
    reason, `failures` times (None: always). `crashes` and `retries` count crashes mid-write and
    requests to try again (after `retry_after`), each after writing the block's first
    `written_first` changes. `unanswered` counts writes that leave the last change without an
    outcome.
    """

    refuse: Mapping[str, str] = field(default_factory=dict[str, str])
    fail: str | None = None
    failures: int | None = None
    crashes: int = 0
    retries: int = 0
    retry_after: timedelta | None = None
    written_first: int = 0
    unanswered: int = 0

    def interrupt(self) -> BaseException | None:
        """The error this write raises, counted down, or None for a write that goes ahead."""
        if self.fail is not None and (self.failures is None or self.failures > 0):
            self.failures = None if self.failures is None else self.failures - 1
            return Fail(self.fail)
        if self.crashes:
            self.crashes -= 1
            return Killed()
        if self.retries:
            self.retries -= 1
            return Retry(self.retry_after, "the destination asked to try again")
        return None


class MemoryDestination(Destination):
    """A destination that keeps each piece's latest record, by `change_id`, so a change sent twice leaves one copy; `faults` interrupt it.

    Its id for a piece is the piece's `change_id`, so the pieces of a split record each get their own.
    """

    repeat_safe: ClassVar[RepeatSafe | None] = "update_by_key"

    def __init__(self, name: str, faults: Faults | None = None) -> None:
        super().__init__(name)
        self.faults = faults if faults is not None else Faults()
        self.records: dict[str, Record] = {}

    def write(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Writes the block's changes, unless a fault interrupts it (after writing the first few), refusing those it must."""
        if (error := self.faults.interrupt()) is not None:
            if not isinstance(error, Fail):
                for change in block.changes[: self.faults.written_first]:
                    self.apply(change)
            raise error
        outcomes = Outcomes()
        for change in block.changes:
            reason = self.faults.refuse.get(change.key)
            outcomes[change.change_id] = Outcome("refused", reason=reason) if reason else self.apply(change)
        if self.faults.unanswered and outcomes:
            self.faults.unanswered -= 1
            outcomes.pop(next(reversed(outcomes)))
        return outcomes

    def apply(self, change: Change) -> Outcome:
        """Puts the record under its `change_id`, or takes that piece out."""
        if change.op == "delete":
            self.records.pop(change.change_id, None)
        else:
            self.records[change.change_id] = dict(change.record or {})
        return Outcome("applied", dest_id=change.change_id)


class RecordingDestination(MemoryDestination):
    """A destination that keeps every block it is sent, and answers `already_current` for an idempotency key it applied."""

    repeat_safe: ClassVar[RepeatSafe | None] = "idempotency_key"

    def __init__(self, name: str, faults: Faults | None = None) -> None:
        super().__init__(name, faults)
        self.blocks: list[ChangeBlock] = []
        self._applied: set[str] = set()

    def write(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Keeps the block, then writes it."""
        self.blocks.append(block)
        return super().write(ctx, block)

    def apply(self, change: Change) -> Outcome:
        """Writes the change once per idempotency key."""
        if change.idem_key in self._applied:
            return Outcome("already_current", dest_id=change.change_id)
        self._applied.add(change.idem_key)
        return super().apply(change)


class SearchFirstDestination(MemoryDestination):
    """A destination that finds what an earlier attempt sent, by `change_id`; `found` lists what it was asked."""

    repeat_safe: ClassVar[RepeatSafe | None] = "search_first"

    def __init__(self, name: str, faults: Faults | None = None) -> None:
        super().__init__(name, faults)
        self.found: list[str] = []
        self._sent: set[str] = set()

    def apply(self, change: Change) -> Outcome:
        """Writes the change and remembers its `change_id`."""
        self._sent.add(change.change_id)
        return super().apply(change)

    def find(self, ctx: Context, change: Change) -> Outcome | None:
        """`applied` when the change was sent before, for a delete `already_current` when the piece is gone; else None."""
        self.found.append(change.change_id)
        if change.op == "delete":
            return Outcome("already_current") if change.change_id not in self.records else None
        return Outcome("applied", dest_id=change.change_id) if change.change_id in self._sent else None
