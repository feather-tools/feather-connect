"""What crosses the contract between a connector and the hub: blocks read, changes sent, outcomes back (#49 rounds 3 to 6).

A source yields `Block`s; the hub works out the changes. A dataset transform sees a
`SourceChange`; a destination receives a `ChangeBlock` of `Change`s and answers with `Outcomes`,
one `Outcome` per `change_id`. `Retry` and `Fail` are raised, never returned: `Retry` is a
passing error (the block is tried again), `Fail` a lasting one of the whole block. Plain frozen
data: building one checks only what its own fields allow.
"""

# pyarrow ships no type information; only `Block` uses it, to take an Arrow table as its records.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal, Protocol, Self, cast

import pyarrow as pa

from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Deleted, Partition, Position, checked_json

type Record = Mapping[str, object]
type Op = Literal["upsert", "delete"]
type BlockKind = Literal["complete", "changes", "starting"]
type Status = Literal["applied", "already_current", "refused"]


class Rows(Protocol):
    """An Arrow table, as a block sees it: rows it can give as mappings."""

    def to_pylist(self) -> list[dict[str, object]]:
        """The table's rows, one mapping per row."""
        ...


@dataclass(frozen=True)
class Block:
    """One block a source yields: records, the read cursor to resume after it, deletes, and whether it is the last.

    An empty read still yields `Block(last=True)`; a read that ends without a last block is
    incomplete and decides no deletes. `cursor` is None where there is none (`fetch`). Records
    are plain mappings; an Arrow table given as the records becomes one mapping per row.
    `closed_through`, an aware time, says no more data with a time before it will come, so the
    dataset counts as read through every period that ends by then once the block is kept.
    """

    records: tuple[Record, ...] = ()
    cursor: Position = None
    deletes: tuple[Deleted, ...] = ()
    last: bool = False
    closed_through: datetime | None = None

    def __init__(
        self,
        records: Iterable[Record] | Rows = (),
        cursor: Position = None,
        deletes: Iterable[Deleted] = (),
        last: bool = False,
        closed_through: datetime | None = None,
    ) -> None:
        if closed_through is not None and closed_through.utcoffset() is None:
            raise FlowCodeError(
                "naive-closed-through",
                "Block",
                f"closed_through={closed_through} has no time zone",
                "Give an aware time, such as datetime(2026, 10, 19, tzinfo=UTC).",
            )
        rows = cast(Rows, records).to_pylist() if isinstance(records, pa.Table) else cast(Iterable[Record], records)
        object.__setattr__(self, "records", tuple(rows))
        object.__setattr__(self, "cursor", checked_json(cursor, "a block's read cursor"))
        object.__setattr__(self, "deletes", tuple(deletes))
        object.__setattr__(self, "last", last)
        object.__setattr__(self, "closed_through", closed_through)


@dataclass(frozen=True)
class SourceChange:
    """A record read, as a dataset transform sees it: always an upsert, by its key."""

    key: str
    record: Record
    op: Literal["upsert"] = "upsert"


@dataclass(frozen=True)
class Change:
    """One change sent to a destination, a piece of a record when a route transform split it.

    `change_id` is the source key and the split index; `idem_key` the idempotency key to pass on
    where the destination takes one; `dest_ids` the destination's ids of the key's pieces, by
    `change_id`, as far as the hub knows them; `maybe_sent` is true when an earlier attempt of
    this block may have sent it already.
    """

    change_id: str
    op: Op
    key: str
    record: Record | None
    idem_key: str
    dest_ids: Mapping[str, str | None] = field(default_factory=dict[str, str | None])
    maybe_sent: bool = False


@dataclass(frozen=True)
class ChangeBlock:
    """One sealed block of a version, as a delivery sends it: its key stays the same on every retry."""

    delivery_id: str
    block_no: int
    partition: Partition
    kind: BlockKind
    block_key: str
    changes: tuple[Change, ...]


@dataclass(frozen=True)
class Outcome:
    """A destination's answer for one change: applied, already current, or refused with its reason."""

    status: Status
    dest_id: str | None = None
    answer: object = None
    reason: str | None = None


class Outcomes(dict[str, Outcome]):
    """A destination's answers for a block, by `change_id`; a change left out counts as `Retry` for the block."""

    @classmethod
    def all_applied(cls, block: ChangeBlock) -> Self:
        """Every change of `block` applied, for a destination that applies a block whole."""
        return cls({change.change_id: Outcome("applied") for change in block.changes})


class Retry(Exception):
    """A passing error: the block is tried again, after `after` when the destination asks for a wait."""

    def __init__(self, after: timedelta | None = None, reason: str = "") -> None:
        if after is not None and after < timedelta(0):
            raise FlowCodeError("negative-wait", "Retry", f"a wait of {after} is negative", "Give a wait of 0 or more.")
        super().__init__(reason)
        self.after = after
        self.reason = reason


class Fail(Exception):
    """A lasting error of the whole block: the delivery fails at once with its reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
