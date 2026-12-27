"""The search of every page's header (R7.2; dashboard-pages): names that hold the words, and records whose key is exactly them.

Flows, datasets, routes and connections of the code now, each kind only for a caller who may open
its page; and the record of exactly that key in each dataset, with its slice and whether it is still
there, never a value of it; the part of a slice's name taken from a personal field is hidden. A search by part of a key would read every record.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fcon_server.api.environment import is_plain_text
from fcon_server.catalog.known_settings import Kind
from fcon_server.connections.named import settable_connections
from fcon_server.dashboard.in_code import Entry, entries_in_code
from fcon_server.data.masking import personal_of
from fcon_server.data.sealing import NOT_THERE
from fcon_server.delivery.routes import dataset_of
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import RIGHTS, Action, Caller, require

LONGEST_SEARCH = 200  # characters
MOST_FOUND = 25  # names of each kind, and records, a search shows
CONNECTION = "connection"
# What each kind of name opens needs.
OPENED_BY = {
    Kind.FLOW: Action.SEE_FLOWS,
    Kind.DATASET: Action.SEE_STORED_DATA,
    Kind.ROUTE: Action.SEE_DELIVERIES,
    CONNECTION: Action.SEE_CONNECTIONS,
}


@dataclass(frozen=True)
class FoundName:
    """A flow, dataset, route or connection whose name holds the words."""

    kind: str
    name: str


@dataclass(frozen=True)
class FoundRecord:
    """A record of exactly the key searched for: its dataset, its slice, and the version that last changed it."""

    dataset: str
    key: str
    slice: str
    version: int | None
    is_present: bool


@dataclass(frozen=True)
class Found:
    """What a search found; `is_cut` when a kind had more names, or the key more records, than are shown."""

    names: tuple[FoundName, ...] = ()
    records: tuple[FoundRecord, ...] = ()
    is_cut: bool = False


@dataclass(frozen=True)
class _Record:
    """A record's row as the query gives it, with its slice's values."""

    dataset_id: UUID
    values: dict[str, Any]
    labels: dict[str, str]
    version: int | None
    is_present: bool


# By the unique index of record state on a dataset and a key; a record never held, kept "not there", is no record.
_RECORDS = """
    SELECT r.dataset_id, p."values", p.labels, v.number AS version, r.is_present
    FROM fcon.record_state r
    JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = r.partition_id
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = r.changed_version_id
    WHERE r.tenant_id = %(tenant_id)s AND r.dataset_id = ANY(%(datasets)s) AND r.key = %(key)s
        AND r.changed_version_id <> %(not_there)s
    ORDER BY r.dataset_id
    LIMIT %(limit)s
"""


def _may(caller: Caller, action: Action) -> bool:
    """Whether the caller's role may do the action: nothing is refused here, so nothing is audited."""
    return caller.role.rank >= RIGHTS[action].rank


def _names(tx: Transaction, caller: Caller, entries: Sequence[Entry], words: str) -> list[FoundName]:
    """Every name the caller may open that holds the words, whatever their case, kind by kind."""
    kinds = [kind for kind, action in OPENED_BY.items() if _may(caller, action)]
    named = [FoundName(each.kind, each.name) for each in entries]
    if CONNECTION in kinds:
        named += [FoundName(CONNECTION, name) for name in sorted(settable_connections(tx))]
    wanted = words.casefold()
    return [each for kind in kinds for each in named if each.kind == kind and wanted in each.name.casefold()]


def _records(tx: Transaction, entries: Sequence[Entry], key: str) -> list[FoundRecord]:
    """The record of exactly this key in each dataset of the code, by the dataset's name: one more than are shown, if there is one."""
    names = {each.id: each.name for each in entries if each.kind == Kind.DATASET}
    rows = tx.fetch_all(
        _Record, _RECORDS, {"datasets": list(names), "key": key, "limit": MOST_FOUND + 1, "not_there": NOT_THERE}
    )
    datasets = {each: dataset_of(tx, each) for each in {row.dataset_id for row in rows}}
    personal = {each: personal_of(tx, each, dataset.key_field) for each, dataset in datasets.items()}
    found = [
        FoundRecord(
            names[row.dataset_id],
            key,
            personal[row.dataset_id].slice_name(datasets[row.dataset_id].scheme, row.values, row.labels),
            row.version,
            row.is_present,
        )
        for row in rows
    ]
    return sorted(found, key=lambda each: each.dataset)


def search(store: Store, caller: Caller, typed: str) -> Found:
    """What the words typed find, for anyone who may see the overview.

    Nothing for a blank search, and for one longer than `LONGEST_SEARCH` or holding a control character.
    """
    require(store, caller, Action.SEE_OVERVIEW)
    words = typed.strip()
    if not words or not is_plain_text(words, LONGEST_SEARCH):
        return Found()
    with store.transaction(caller.context) as tx:
        entries = entries_in_code(tx)
        names = _names(tx, caller, entries, words)
        records = _records(tx, entries, words) if _may(caller, Action.SEE_STORED_DATA) else []
    shown = [each for kind in OPENED_BY for each in [one for one in names if one.kind == kind][:MOST_FOUND]]
    is_cut = len(shown) < len(names) or len(records) > MOST_FOUND
    return Found(tuple(shown), tuple(records[:MOST_FOUND]), is_cut=is_cut)
