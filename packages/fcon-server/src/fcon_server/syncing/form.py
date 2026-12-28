"""What the dashboard's Sync by ID pages read (sync-by-id, design decision 5; issue 208).

`takes_syncs` says whether a dataset can be synced by id at all, so its pages show the tab;
`sync_form` reads what the form shows, the dataset's header and every route with its pause, for
a caller with the right to sync; `asked_sync` finds a sync of the dataset for its answers page.
The answers themselves come from `fcon_server.syncing.answers`.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fcon_server.catalog.in_force import entries_by_name
from fcon_server.catalog.known_settings import NONE, Kind
from fcon_server.catalog.operator_settings import EntrySettings
from fcon_server.data.browsing import DatasetHead, the_dataset
from fcon_server.events.inbox import NotPushedError, pushed_dataset
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require


@dataclass(frozen=True)
class RouteToPush:
    """A route of the dataset a force push may go to, by full name, and when its pause ends, if it is paused."""

    name: str
    paused_until: datetime | None


@dataclass(frozen=True)
class SyncForm:
    """What the sync form shows: the dataset's header, and its routes by name."""

    dataset: DatasetHead
    routes: tuple[RouteToPush, ...]


@dataclass(frozen=True)
class AskedSync:
    """A sync of a dataset, as its answers page names it: its id and when it was asked."""

    id: UUID
    asked_at: datetime


def _fetches_by_key(tx: Transaction, name: str) -> bool:
    """Whether the dataset `name` is fed by trigger events, which its source fetches by key."""
    try:
        return pushed_dataset(tx, name).event_kind == "trigger"
    except LookupError, NotPushedError:
        return False


def takes_syncs(store: Store, caller: Caller, name: str) -> bool:
    """Whether the dataset `name` of the caller's tenant can be synced by id: it is fed by events it fetches by key."""
    with store.transaction(caller.context) as tx:
        return _fetches_by_key(tx, name)


def _paused_until(entry: EntrySettings, now: datetime) -> datetime | None:
    """When the route's pause ends; None when it is not paused, or its pause is over."""
    values = {each.setting: each.value for each in entry.settings}
    if values["paused-until"] == NONE:
        return None
    until = datetime.fromisoformat(values["paused-until"])
    return until if until > now else None


def sync_form(store: Store, caller: Caller, name: str) -> SyncForm:
    """The form's facts for a caller who may sync records (refused and audited otherwise).

    Raises `NotFoundError` when the caller's tenant has no such dataset, or it can't be synced by id.
    """
    require(store, caller, Action.SYNC_RECORDS)
    with store.transaction(caller.context) as tx:
        _, head = the_dataset(tx, name)
        if not _fetches_by_key(tx, name):
            raise NotFoundError
        now = tx.now()
        routes = tuple(
            RouteToPush(entry.name, _paused_until(entry, now)) for entry in entries_by_name(tx, Kind.ROUTE, head.routes)
        )
    return SyncForm(head, routes)


_ASKED = """
    SELECT r.id, r.created_at AS asked_at FROM fcon.sync_request r
    JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = r.dataset_id
    WHERE r.tenant_id = %(tenant_id)s AND r.id = %(id)s AND e.name = %(name)s
"""


def asked_sync(store: Store, caller: Caller, name: str, sync_id: UUID) -> AskedSync:
    """The sync `sync_id` of the dataset `name`, for a caller who may sync records (refused and audited otherwise).

    Raises `NotFoundError` when the caller's tenant has no such sync of that dataset.
    """
    require(store, caller, Action.SYNC_RECORDS)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_one(AskedSync, _ASKED, {"id": sync_id, "name": name})
    if found is None:
        raise NotFoundError
    return found
