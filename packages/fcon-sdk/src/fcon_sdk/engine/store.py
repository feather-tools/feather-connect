"""The in-memory engine's store: what the data model (#31) keeps, as plain Python data, for one tenant.

One `Store` lives on an engine and is kept between its runs (design decision 6): the position of
each dataset and the read in progress, record state per key, the snapshot of each key's latest
record, versions per slice with their sealed blocks, deliveries per route, what waits for a person
and what waits behind it, and what each route's destination has: the cross-references (its ids of
each key's pieces, by `change_id`) and the records last sent. Reading,
sealing and delivering change it; nothing else does.
"""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import count

from fcon_sdk.changes import BlockKind, Change, Op, Record
from fcon_sdk.engine.results import Hold, SetAside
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


@dataclass(frozen=True)
class Kept:
    """A piece kept to wait for a person, as it would be sent; what of it is shown; the digest of the group it waits with."""

    piece: Change
    hold: Hold
    group: str | None = None

    @property
    def change_id(self) -> str:
        """The piece's change id."""
        return self.piece.change_id


@dataclass(frozen=True)
class KeptBlock:
    """A block of a delivery kept whole: its pieces, and the source keys whose delete the destination skips."""

    pieces: tuple[Kept, ...]
    undeleted: tuple[str, ...] = ()


@dataclass
class Delivery:
    """A version on its way to one route: its state, its tries and crashes, and its blocks' progress.

    `blocks` are fixed when the delivery is made (a complete block's records are pinned then).
    `started` holds the blocks an attempt began (the "block started" mark), so a later attempt of a
    block with no recorded outcomes marks its changes maybe sent. One that waits for a person as a
    whole is `held`, its blocks `kept` as they would be sent, with the records its slice would lose
    `removed`; once an approver lets it go, what was kept is what it sends. One made of what was
    taken out of another names it as `released_from`. `matched` counts its changes by the rule they matched. `taken` is what the
    destination took of a complete delivery so far.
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
    kept: tuple[KeptBlock, ...] | None = None
    removed: tuple[Hold, ...] = ()
    matched: Counter[str] = field(default_factory=Counter[str])
    taken: dict[str, Record] = field(default_factory=dict[str, Record])
    released_from: str | None = None

    @property
    def shown(self) -> list[Hold]:
        """What an approver is shown of a delivery that waits whole: its changes, and the records its slice would lose."""
        return [*(each.hold for block in self.kept or () for each in block.pieces), *self.removed]

    @property
    def keys(self) -> set[str]:
        """The source records' keys of what it shows."""
        return {each.key for each in self.shown}


@dataclass(frozen=True)
class TakenOut:
    """A piece taken out of a delivery to wait for a person, while the rest of it goes."""

    kept: Kept
    of: Delivery

    @property
    def key(self) -> str:
        """Its source record's key."""
        return self.kept.hold.key

    @property
    def slice_key(self) -> str:
        """The slice it was sent for."""
        return self.of.version.partition_key


@dataclass(frozen=True)
class Behind:
    """A later change of a waiting record, or of the waiting group with the digest `group`: not shaped, so not kept."""

    entry: Entry
    of: Delivery
    group: str | None = None

    @property
    def slice_key(self) -> str:
        """The slice it was sent for."""
        return self.of.version.partition_key


@dataclass
class OpenRead:
    """A read in progress: the records and deletes its blocks gave so far, and where to resume each slice.

    `slice_of` is the slice that listed each key last; `deleted`, how many deletes each slice
    reported of a record held or read, which a worker counts as records read; `replaced`, each
    copy a later block gave again, with its slice, which a worker counted in its own block.
    """

    records: list[Record] = field(default_factory=list[Record])
    deletes: list[Deleted] = field(default_factory=list[Deleted])
    cursors: dict[str, Position] = field(default_factory=dict[str, Position])
    finished: dict[str, bool] = field(default_factory=dict[str, bool])
    slice_of: dict[str, str] = field(default_factory=dict[str, str])
    deleted: dict[str, int] = field(default_factory=dict[str, int])
    replaced: list[tuple[str, Record]] = field(default_factory=list[tuple[str, Record]])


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
    waiting: dict[RouteId, list[TakenOut]] = field(default_factory=dict[RouteId, list[TakenOut]])
    behind: dict[RouteId, list[Behind]] = field(default_factory=dict[RouteId, list[Behind]])
    rejected: dict[RouteId, list[SetAside]] = field(default_factory=dict[RouteId, list[SetAside]])
    sent: dict[RouteId, dict[str, dict[str, Record]]] = field(
        default_factory=dict[RouteId, dict[str, dict[str, Record]]]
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

    def sent_to(self, route: RouteId, slice_key: str) -> Mapping[str, Record]:
        """What the route's destination has of a slice, as it was last sent, by `change_id`."""
        return self.sent.get(route, {}).get(slice_key, {})

    def last_sent(self, route: RouteId, slice_key: str, change: str) -> Record | None:
        """The record the route last sent of a piece, in the slice or in the one it moved from; None when its destination has none."""
        slices = [self.sent_to(route, slice_key), *self.sent.get(route, {}).values()]
        return next((records[change] for records in slices if change in records), None)

    def took(self, delivery: Delivery, change: Change) -> None:
        """Keeps that the destination took the change: with the others of a complete delivery, else for its slice at once."""
        if delivery.kind == "complete":
            delivery.taken[change.change_id] = dict(change.record or {})
            return
        slices = self.sent.setdefault(delivery.route, {})
        for records in slices.values():
            records.pop(change.change_id, None)
        if change.op == "upsert":
            slices.setdefault(delivery.version.partition_key, {})[change.change_id] = dict(change.record or {})

    def applied(self, delivery: Delivery) -> None:
        """Keeps that the delivery is applied: a complete one has replaced what the destination had of its slice."""
        delivery.state, delivery.reason = "applied", None
        if delivery.kind == "complete":
            self.sent.setdefault(delivery.route, {})[delivery.version.partition_key] = delivery.taken
