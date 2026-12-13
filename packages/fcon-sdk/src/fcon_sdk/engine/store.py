"""The in-memory engine's store: what the data model (#31) keeps, as plain Python data, for one tenant.

One `Store` lives on an engine and is kept between its runs (design decision 6): the position of
each dataset and the read in progress, record state per key, the snapshot of each key's latest
record, versions per slice with their sealed blocks, deliveries per route, the holds, and the
cross-references (a route's destination ids of each key's pieces, by `change_id`). Reading,
sealing and delivering change it; nothing else does.
"""

from dataclasses import dataclass, field
from itertools import count

from fcon_sdk.changes import BlockKind, Op, Record
from fcon_sdk.engine.results import Hold
from fcon_sdk.values import Deleted, Partition, Position

type RouteId = tuple[str, str]
"""A route by its flow's name and its own."""


@dataclass
class KeyState:
    """A key's record state: its fingerprint, its slice, whether the source still has it, the version that last changed it."""

    fingerprint: bytes
    partition_key: str
    present: bool
    version_id: str


@dataclass(frozen=True)
class Entry:
    """One change of a sealed block: an upsert with the record, or a delete of the key with its last stored content."""

    op: Op
    key: str
    record: Record | None


@dataclass(frozen=True)
class Version:
    """A sealed version of one slice: its number within the slice and its blocks of changes, which never change."""

    id: str
    tenant: str
    dataset: str
    partition: Partition
    partition_key: str
    number: int
    blocks: tuple[tuple[Entry, ...], ...]


@dataclass
class Delivery:
    """A version on its way to one route: its state, its tries and crashes, and its blocks' progress.

    `blocks` are fixed when the delivery is made (a complete block's records are pinned then).
    `started` holds the blocks an attempt began (the "block started" mark), so a later attempt of a
    block with no recorded outcomes marks its changes maybe sent.
    """

    id: str
    tenant: str
    route: RouteId
    version: Version
    kind: BlockKind
    blocks: tuple[tuple[Entry, ...], ...]
    state: str = "waiting"
    reason: str | None = None
    tries: int = 0
    crashes: int = 0
    attempts: int = 0
    started: set[int] = field(default_factory=set[int])


@dataclass
class OpenRead:
    """A read in progress: the records and deletes its blocks gave so far, and where to resume each slice."""

    records: list[Record] = field(default_factory=list[Record])
    deletes: list[Deleted] = field(default_factory=list[Deleted])
    cursors: dict[str, Position] = field(default_factory=dict[str, Position])
    finished: dict[str, bool] = field(default_factory=dict[str, bool])


@dataclass
class Store:
    """Everything one engine keeps between runs, for its one tenant."""

    tenant: str
    positions: dict[tuple[str, str], Position] = field(default_factory=dict[tuple[str, str], Position])
    open_reads: dict[str, OpenRead] = field(default_factory=dict[str, OpenRead])
    states: dict[str, dict[str, KeyState]] = field(default_factory=dict[str, dict[str, KeyState]])
    snapshot: dict[str, dict[str, Record]] = field(default_factory=dict[str, dict[str, Record]])
    partitions: dict[tuple[str, str], Partition] = field(default_factory=dict[tuple[str, str], Partition])
    versions: dict[str, list[Version]] = field(default_factory=dict[str, list[Version]])
    deliveries: dict[RouteId, list[Delivery]] = field(default_factory=dict[RouteId, list[Delivery]])
    holds: dict[RouteId, list[Hold]] = field(default_factory=dict[RouteId, list[Hold]])
    cross_references: dict[tuple[RouteId, str], dict[str, str | None]] = field(
        default_factory=dict[tuple[RouteId, str], dict[str, str | None]]
    )
    _ids: count[int] = field(default_factory=count)

    def new_id(self, kind: str) -> str:
        """A new id for a version or a delivery, unique in this store: `version-1`, `delivery-2`."""
        return f"{kind}-{next(self._ids) + 1}"

    def dataset_state(self, dataset: str) -> dict[str, KeyState]:
        """The record state of a dataset, by key, made empty the first time."""
        return self.states.setdefault(dataset, {})

    def pieces(self, route: RouteId, key: str) -> dict[str, str | None]:
        """The route's destination ids of the key's pieces, by `change_id`, made empty the first time."""
        return self.cross_references.setdefault((route, key), {})
