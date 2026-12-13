"""Lookups pinned per delivery and per read: the state of another dataset a transform reads (route-transforms, decision 4).

The hub cannot know which datasets a transform looks up without running it, so the first lookup
of a dataset by a delivery or a read pins that dataset's last commit number: one `lookup_pin` row
per owner and dataset, read first and else written with `ON CONFLICT DO NOTHING` and read back,
so a retry, and an attempt racing this one, get the same number. A snapshot pin keeps that state
readable. Lookups are answered from the snapshot as of the pinned commit. A delivery that has
ended, or a read sealed, looks nothing up: its snapshot pins were let go (`release`).

A dataset is named as package code names it, in its own package: "customers" is
`<package>.customers`, found only in the context's tenant (convention 11).
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, LiteralString, cast
from uuid import UUID

from fcon_sdk.changes import Record
from fcon_server.data import snapshot
from fcon_server.data.versions import Dataset
from fcon_server.delivery import ledger
from fcon_server.delivery.routes import dataset_of
from fcon_server.store.context import Context
from fcon_server.store.tables import LOOKUP_PIN
from fcon_server.store.transaction import Store, Transaction

log = logging.getLogger("fcon.lookups")

type OwnerColumn = Literal["delivery_id", "read_id"]


@dataclass(frozen=True)
class Owner:
    """Whose lookups a pin fixes: a delivery or a read, by the column that names it."""

    column: OwnerColumn
    id: UUID


def of_delivery(delivery_id: UUID) -> Owner:
    """The owner of a delivery's lookup pins."""
    return Owner("delivery_id", delivery_id)


def of_read(read_id: UUID) -> Owner:
    """The owner of a read's lookup pins, which the versions it seals carry as their `read_id`."""
    return Owner("read_id", read_id)


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


_DATASET_NAMED = """
    SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND kind = 'dataset' AND name = %(name)s
"""


@dataclass(frozen=True)
class _Pinned:
    """A lookup pin: the commit it fixes, and the snapshot pin keeping that commit readable, None once let go."""

    id: UUID
    commit_number: int
    snapshot_pin_id: UUID | None
    row_version: int


_PINNED: dict[OwnerColumn, LiteralString] = {
    "delivery_id": """
        SELECT id, commit_number, snapshot_pin_id, row_version FROM fcon.lookup_pin
        WHERE tenant_id = %(tenant_id)s AND delivery_id = %(owner_id)s AND dataset_id = %(dataset_id)s FOR UPDATE
    """,
    "read_id": """
        SELECT id, commit_number, snapshot_pin_id, row_version FROM fcon.lookup_pin
        WHERE tenant_id = %(tenant_id)s AND read_id = %(owner_id)s AND dataset_id = %(dataset_id)s FOR UPDATE
    """,
}


def _pinned(tx: Transaction, owner: Owner, dataset_id: UUID) -> _Pinned | None:
    """The owner's pin of the dataset, its row locked until the transaction ends; None before its first lookup."""
    return tx.fetch_one(_Pinned, _PINNED[owner.column], {"owner_id": owner.id, "dataset_id": dataset_id})


def _held_again(tx: Transaction, owner: Owner, dataset_id: UUID, pinned: _Pinned) -> None:
    """Gives a lookup pin whose snapshot pin was let go a new one at its commit: a cleaned-up read is tried again.

    If compaction removed that state meanwhile, reading it fails saying so, never giving newer state.
    """
    pin_id = snapshot.pin(tx, dataset_id, pinned.commit_number, _pin_reason(owner))
    tx.update(LOOKUP_PIN, {"id": pinned.id}, {"snapshot_pin_id": pin_id}, pinned.row_version)


@dataclass(frozen=True)
class _State:
    """A delivery's state."""

    state: str


# Shared, so a move to a final state, which lets the delivery's pins go, waits for this lookup's pin.
_DELIVERY_STATE = """
    SELECT state FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(owner_id)s FOR SHARE
"""
_READ_SEALED = """
    SELECT 'sealed' AS state FROM fcon.version
    WHERE tenant_id = %(tenant_id)s AND read_id = %(owner_id)s AND state = 'sealed' LIMIT 1
"""


def _ended(tx: Transaction, owner: Owner) -> str | None:
    """Why the owner looks nothing up any more: a delivery in a final state, or a read sealed; None while it may.

    Its snapshot pins were let go then, so a pin taken now would never be.
    """
    if owner.column == "delivery_id":
        found = tx.fetch_one(_State, _DELIVERY_STATE, {"owner_id": owner.id})
        return "the delivery has ended" if found is not None and found.state in ledger.FINAL else None
    return "the read is sealed" if tx.fetch_one(_State, _READ_SEALED, {"owner_id": owner.id}) else None


def _pin_reason(owner: Owner) -> str:
    """Why a lookup pin holds a snapshot pin: it names the owner."""
    return f"looked up by {owner.column.removesuffix('_id')} {owner.id}"


def _pin(tx: Transaction, owner: Owner, dataset: Dataset) -> int | None:
    """Pins the dataset's last commit for the owner, with a snapshot pin that keeps it readable; gives the commit.

    None when another attempt pinned the dataset for the owner meanwhile: this one's snapshot pin
    is let go, and the caller reads the other's.
    """
    commit = snapshot.last_commit(tx, dataset)
    pin_id = snapshot.pin(tx, dataset.id, commit, _pin_reason(owner))
    values = {owner.column: owner.id, "dataset_id": dataset.id, "commit_number": commit, "snapshot_pin_id": pin_id}
    if tx.insert_if_absent(LOOKUP_PIN, values) is None:
        snapshot.unpin(tx, dataset.id, pin_id)
        return None
    return commit


@dataclass(frozen=True)
class _Copied:
    """A delivery's lookup pin, as a replay copies it."""

    dataset_id: UUID
    commit_number: int


_DELIVERY_PINS = """
    SELECT dataset_id, commit_number FROM fcon.lookup_pin
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s ORDER BY dataset_id
"""


def copy_pins(tx: Transaction, replayed_id: UUID, replay_id: UUID) -> None:
    """Gives a replay the lookup pins of the delivery it replays, each with a snapshot pin of its own.

    So the replay sends what that delivery looked up (#49 point 5: "retries and replays see the
    same state"). The replayed delivery's snapshot pins may be gone, with it applied; a state
    compacted away since then fails the replay's lookup, naming why, never giving newer state.
    """
    owner = of_delivery(replay_id)
    for each in tx.fetch_all(_Copied, _DELIVERY_PINS, {"delivery_id": replayed_id}):
        pin_id = snapshot.pin(tx, each.dataset_id, each.commit_number, _pin_reason(owner))
        values = {"dataset_id": each.dataset_id, "commit_number": each.commit_number, "snapshot_pin_id": pin_id}
        tx.insert(LOOKUP_PIN, {"delivery_id": replay_id, **values})


@dataclass(frozen=True)
class _Held:
    """A lookup pin that still holds a snapshot pin."""

    id: UUID
    dataset_id: UUID
    snapshot_pin_id: UUID
    row_version: int


_HELD: dict[OwnerColumn, LiteralString] = {
    "delivery_id": """
        SELECT id, dataset_id, snapshot_pin_id, row_version FROM fcon.lookup_pin
        WHERE tenant_id = %(tenant_id)s AND delivery_id = %(owner_id)s AND snapshot_pin_id IS NOT NULL
        ORDER BY id FOR UPDATE
    """,
    "read_id": """
        SELECT id, dataset_id, snapshot_pin_id, row_version FROM fcon.lookup_pin
        WHERE tenant_id = %(tenant_id)s AND read_id = %(owner_id)s AND snapshot_pin_id IS NOT NULL
        ORDER BY id FOR UPDATE
    """,
}


def release(tx: Transaction, owner: Owner) -> None:
    """Lets go the snapshot pins of the owner's lookup pins: it will look nothing up again.

    The lookup pins are kept, with their commits: they say what the owner looked up.
    """
    for held in tx.fetch_all(_Held, _HELD[owner.column], {"owner_id": owner.id}):
        tx.update(LOOKUP_PIN, {"id": held.id}, {"snapshot_pin_id": None}, held.row_version)
        snapshot.unpin(tx, held.dataset_id, held.snapshot_pin_id)


@dataclass(frozen=True)
class LookedUp:
    """A dataset an owner looked up, as shown: its full name, its version at the pinned commit, and that commit.

    `version` is the number of the dataset's newest version at or below the commit; None before its first.
    """

    dataset: str
    version: int | None
    commit: int


@dataclass(frozen=True)
class _LookedUpRow:
    """A lookup pin as shown, with its owner's id."""

    owner_id: UUID
    dataset: str
    version: int | None
    commit: int


_LOOKED_UP_COLUMNS = """
    e.name AS dataset, p.commit_number AS commit,
    (SELECT v.number FROM fcon.version v
     WHERE v.tenant_id = %(tenant_id)s AND v.dataset_id = p.dataset_id AND v.commit_number <= p.commit_number
     ORDER BY v.commit_number DESC LIMIT 1) AS version
    FROM fcon.lookup_pin p JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = p.dataset_id
"""
_LOOKED_UP: dict[OwnerColumn, LiteralString] = {
    "delivery_id": "SELECT p.delivery_id AS owner_id,"
    + _LOOKED_UP_COLUMNS
    + "WHERE p.tenant_id = %(tenant_id)s AND p.delivery_id = ANY(%(owner_ids)s) ORDER BY e.name",
    "read_id": "SELECT p.read_id AS owner_id,"
    + _LOOKED_UP_COLUMNS
    + "WHERE p.tenant_id = %(tenant_id)s AND p.read_id = ANY(%(owner_ids)s) ORDER BY e.name",
}


def looked_up(tx: Transaction, column: OwnerColumn, owner_ids: Sequence[UUID]) -> dict[UUID, list[LookedUp]]:
    """What each of these deliveries, or reads, looked up, by its id, each dataset by name; an owner that looked nothing up is left out."""
    found: dict[UUID, list[LookedUp]] = {}
    for row in tx.fetch_all(_LookedUpRow, _LOOKED_UP[column], {"owner_ids": list(owner_ids)}):
        found.setdefault(row.owner_id, []).append(LookedUp(row.dataset, row.version, row.commit))
    return found


class LookupFailedError(Exception):
    """A lookup that cannot be answered; the message names the dataset as package code named it, and why."""


class PinnedLookups:
    """The lookups of one attempt of a delivery or read, as the supervisor answers them: by name, in the package, as pinned.

    Make one per attempt: each key's record at the pinned commit is read once, at its first
    lookup, with the other keys that lookup asks and has not seen; a later lookup of the key in
    the attempt is answered from it. The state never changes (the commit is pinned, its snapshot
    pin held until the owner ends), so keeping it costs memory for the keys looked up, never freshness.
    """

    def __init__(self, store: Store, context: Context, package: str, owner: Owner) -> None:
        self._store = store
        self._context = context
        self._package = package
        self._owner = owner
        self._seen: dict[tuple[str, str], Mapping[str, object] | None] = {}  # by dataset name and key; None: none

    def records(self, dataset: str, keys: Sequence[str]) -> Mapping[str, Mapping[str, object]]:
        """The records of `keys` the dataset held at the owner's pinned commit, by key; a key it had none of is left out.

        Raises `LookupFailedError` for a dataset the package has none of in the tenant, an owner
        that has ended (its pins let go), and a state compaction removed since it was pinned.
        """
        if missing := [key for key in dict.fromkeys(keys) if (dataset, key) not in self._seen]:
            found = self._read(dataset, missing)
            self._seen |= {(dataset, key): found.get(key) for key in missing}
        return {key: record for key in keys if (record := self._seen[dataset, key]) is not None}

    def _read(self, dataset: str, keys: Sequence[str]) -> snapshot.Content:
        """The records of `keys` at the owner's pinned commit of the dataset, pinned at its first lookup; raises as `records`.

        The pin is taken in a short transaction of its own, which holds the delivery's row shared,
        and the records read in another once it commits: the snapshot pin keeps that state
        readable, and the attempt's lease renewal, which locks the row, never waits for the read.
        """
        with self._store.transaction(self._context) as tx:
            looked_up, commit = self._pinned_commit(tx, dataset)
        with self._store.transaction(self._context) as tx:
            try:
                return snapshot.records_as_of(tx, looked_up, keys, commit)
            except snapshot.SnapshotError as err:
                raise LookupFailedError(f"{dataset} cannot be looked up as pinned: {err}") from None

    def _pinned_commit(self, tx: Transaction, dataset: str) -> tuple[Dataset, int]:
        """The looked-up dataset and the commit the owner's lookups of it read, pinned now when not yet.

        Raises `LookupFailedError` for an owner that has ended and a dataset the package has none of.
        """
        if (why := _ended(tx, self._owner)) is not None:
            raise LookupFailedError(f"no lookup of {dataset}: {why}")
        found = tx.fetch_one(_Id, _DATASET_NAMED, {"name": f"{self._package}.{dataset}"})
        if found is None:
            raise LookupFailedError(f"no dataset {dataset} to look up")
        looked_up = dataset_of(tx, found.id)
        return looked_up, self._commit(tx, looked_up, dataset)

    def _commit(self, tx: Transaction, dataset: Dataset, name: str) -> int:
        """The commit the owner's lookups of the dataset read: its pin's, else the dataset's last, pinned now and logged.

        A pin whose snapshot pin was let go, by a read cleaned up before this retry, holds its commit again.
        """
        found = _pinned(tx, self._owner, dataset.id)
        if found is not None:
            if found.snapshot_pin_id is None:
                _held_again(tx, self._owner, dataset.id, found)
            return found.commit_number
        made = _pin(tx, self._owner, dataset)
        if made is None:  # another attempt pinned it first: its commit is read
            return cast(_Pinned, _pinned(tx, self._owner, dataset.id)).commit_number
        log.info(
            "tenant %s: %s pinned %s.%s at commit %d",
            self._context.tenant_id,
            _pin_reason(self._owner),
            self._package,
            name,
            made,
        )
        return made


class DatasetLookup:
    """One dataset's records by key as a transform reads them through `ctx.lookup(name)`, answered as pinned.

    For a transform run in the hub's own process (`fcon data deliver`), not in a package host.
    """

    def __init__(self, lookups: PinnedLookups, name: str) -> None:
        self._lookups = lookups
        self._name = name

    def get(self, key: str) -> Record | None:
        """The record of `key`, or None when the dataset has none."""
        return self.get_many([key])[key]

    def get_many(self, keys: Sequence[str]) -> dict[str, Record | None]:
        """The records of `keys`, None for each the dataset has none of.

        Raises `KeyError`, a programming error of the transform, for a dataset the package has
        none of, as the host's lookup does.
        """
        try:
            found = self._lookups.records(self._name, keys)
        except LookupFailedError as err:
            raise KeyError(str(err)) from None
        return {key: dict(found[key]) if key in found else None for key in keys}
