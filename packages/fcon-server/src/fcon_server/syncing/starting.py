"""Starting a sync by id or a force push (sync-by-id, design decisions 1, 2 and 5, § Threats; ADR 0060).

`sync_records` is the one service the dashboard, the API and the command line call: it checks the
caller's right, then `start_sync` checks what was asked at the edge, stores the request audited
(with the routes a force push goes to) and puts one manual trigger event per id into the inbox, in
its slice. From there the event seal of today fetches, seals and delivers. A request id given
twice stores one sync. Its log line names counts and the request, never an id.
"""

import logging
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from fcon_server.api.environment import LONGEST_REASON, is_plain_text
from fcon_server.delivery.routes import routes_of
from fcon_server.events.inbox import Event, NotPushedError, PushedDataset, pushed_dataset, store_events
from fcon_server.store.ids import new_id
from fcon_server.store.tables import SYNC_REQUEST, SYNC_ROUTE
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

logger = logging.getLogger("fcon.syncing")

MOST_IDS = 100  # ids in one sync (point 4 of issue 164's design)
LONGEST_ID = 200  # characters in an id, as in an event's key

type Check = Literal["ids", "dataset", "fetch", "reason", "routes", "request"]

_SEPARATORS = re.compile(r"[\s,]+")


class SyncRefusedError(ValueError):
    """A sync refused by `check`: `problem` says what is wrong and `fix` what to do; str() gives the problem."""

    def __init__(self, check: Check, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.check: Check = check
        self.problem = problem
        self.fix = fix


@dataclass(frozen=True)
class SyncAsked:
    """What a caller asks for: the dataset's full name, the ids, and for a force push the routes by full name.

    No routes with a force push is every route of the dataset; the routes of a sync that is no
    force push are not kept, since a change goes to every route. `request_id` is the sync's own
    id, made when the form is drawn or by the program, so a sync sent twice is stored once.
    """

    dataset: str
    ids: Sequence[str]
    force: bool = False
    routes: Sequence[str] = ()
    request_id: UUID | None = None


@dataclass(frozen=True)
class SyncStarted:
    """A sync stored, or found stored already (`is_new` false): its id, dataset, ids in order and routes ticked."""

    id: UUID
    dataset_id: UUID
    keys: tuple[str, ...]
    is_force: bool
    route_ids: tuple[UUID, ...]
    is_new: bool = True


def ids_from_text(text: str) -> list[str]:
    """The ids a person typed, split by spaces, commas and lines, in order: what the page hands `SyncAsked`."""
    return [each for each in _SEPARATORS.split(text) if each]


def sync_records(store: Store, caller: Caller, asked: SyncAsked) -> SyncStarted:
    """Starts the sync `asked` for an operator or above, the reason in the caller's context.

    Raises `NotAllowedError` for a caller below an operator (audited) and `SyncRefusedError` for a
    sync that breaks a rule, storing nothing.
    """
    require(store, caller, Action.SYNC_RECORDS)
    with store.transaction(caller.context) as tx:
        return start_sync(tx, asked, caller.context.reason)


def start_sync(tx: Transaction, asked: SyncAsked, reason: str | None) -> SyncStarted:
    """Checks the sync, stores it and its routes audited, and its ids as manual events, in the caller's transaction.

    A `request_id` already stored for this dataset gives that sync back and stores nothing; one of
    another dataset is refused. Raises `SyncRefusedError` for a broken rule.
    """
    keys = checked_ids(asked.ids)
    dataset = _dataset(tx, asked.dataset)
    _check_reason(reason, is_force=asked.force)
    request_id = asked.request_id or new_id()
    found = _stored(tx, request_id, dataset)
    if found is not None:
        return found
    route_ids = _route_ids(tx, dataset, asked.routes) if asked.force else ()
    values = {"id": request_id, "dataset_id": dataset.id, "keys": list(keys), "is_force": asked.force}
    if tx.insert_if_absent(SYNC_REQUEST, values | {"reason": reason}) is None:
        return _raced(tx, request_id, dataset)
    for route_id in route_ids:
        tx.insert(SYNC_ROUTE, {"sync_request_id": request_id, "route_id": route_id})
    events = [Event(f"fcon-sync-{request_id}-{number}", key=key) for number, key in enumerate(keys, start=1)]
    store_events(tx, dataset, events, sync_request_id=request_id)
    kind = "force push" if asked.force else "sync"
    logger.info("%s %s of dataset %s of tenant %s: %d ids", kind, request_id, dataset.id, tx.tenant_id, len(keys))
    return SyncStarted(request_id, dataset.id, keys, asked.force, route_ids)


def checked_ids(ids: Sequence[str]) -> tuple[str, ...]:
    """The ids, duplicates dropped in order; raises `SyncRefusedError` for none, too many, or one the hub can't keep."""
    unique = tuple(dict.fromkeys(ids))
    if not unique:
        raise SyncRefusedError("ids", "give at least one id", "Give the ids of the records to sync.")
    if len(unique) > MOST_IDS:
        raise SyncRefusedError("ids", f"give at most {MOST_IDS} ids: split the list", "Sync the rest in another go.")
    for each in unique:
        if not 1 <= len(each) <= LONGEST_ID:
            raise SyncRefusedError("ids", f"an id is 1 to {LONGEST_ID} characters", "Check the ids given.")
        if "\x00" in each:
            raise SyncRefusedError("ids", "an id holds a NUL character, which the hub cannot keep", "Check the ids.")
    return unique


_NOT_FETCHED = "sync by id needs a dataset fed by events whose source fetches by key"


def _dataset(tx: Transaction, name: str) -> PushedDataset:
    """The dataset to sync; raises `SyncRefusedError` when there is none, or it is not fed by events it fetches."""
    try:
        dataset = pushed_dataset(tx, name)
    except LookupError:
        raise SyncRefusedError("dataset", f"no dataset {name} in the catalog", "Check the dataset's name.") from None
    except NotPushedError:
        dataset = None
    if dataset is None or dataset.event_kind != "trigger":
        raise SyncRefusedError("fetch", _NOT_FETCHED, "Sync a dataset whose source can fetch a record by its id.")
    return dataset


def _check_reason(reason: str | None, *, is_force: bool) -> None:
    """Raises `SyncRefusedError` for a force push without a reason, or a reason that is not one line of plain text."""
    if is_force and not (reason or "").strip():
        raise SyncRefusedError("reason", "a force push needs a reason", "Say why the records are sent again.")
    if reason is not None and not is_plain_text(reason, LONGEST_REASON):
        raise SyncRefusedError(
            "reason",
            f"a reason is at most {LONGEST_REASON} characters, with no control character",
            "Say why in a sentence, on one line.",
        )


def _route_ids(tx: Transaction, dataset: PushedDataset, names: Sequence[str]) -> tuple[UUID, ...]:
    """The routes a force push goes to: those named, or every route of the dataset; refuses a name not its own.

    A route is named by its full name (`shop-orders.warehouse`) or by its local name (`warehouse`)
    when no other route of the dataset has that local name.
    """
    routes = routes_of(tx, dataset.id)
    if not names:
        return tuple(each.id for each in routes)
    locals_ = Counter(_local(each.name) for each in routes)
    own = {_local(each.name): each.id for each in routes if locals_[_local(each.name)] == 1}
    own |= {each.name: each.id for each in routes}
    for name in names:
        if name not in own:
            raise SyncRefusedError(
                "routes", f"{name} is not a route of {dataset.name}", "Name routes of the dataset, or none for all."
            )
    return tuple(dict.fromkeys(own[name] for name in names))


def _local(name: str) -> str:
    """A route's local name, its full name without the package: `warehouse` for `shop-orders.warehouse`."""
    return name.partition(".")[2]


@dataclass(frozen=True)
class _Request:
    """A sync stored: its dataset, ids, whether it is a force push, and the routes it ticks."""

    dataset_id: UUID
    keys: list[str]
    is_force: bool
    route_ids: list[UUID]


_REQUEST = """
    SELECT r.dataset_id, r.keys, r.is_force,
        coalesce(array_agg(s.route_id ORDER BY s.created_at, s.id) FILTER (WHERE s.id IS NOT NULL), '{}') AS route_ids
    FROM fcon.sync_request r
    LEFT JOIN fcon.sync_route s ON s.tenant_id = %(tenant_id)s AND s.sync_request_id = r.id
    WHERE r.tenant_id = %(tenant_id)s AND r.id = %(id)s
    GROUP BY r.dataset_id, r.keys, r.is_force
"""


def _stored(tx: Transaction, request_id: UUID, dataset: PushedDataset) -> SyncStarted | None:
    """The sync stored with this id, of this dataset; None when there is none; refuses one of another dataset."""
    found = tx.fetch_one(_Request, _REQUEST, {"id": request_id})
    if found is None:
        return None
    if found.dataset_id != dataset.id:
        raise SyncRefusedError(
            "request", "the sync id names a sync of another dataset", "Open the sync form of this dataset again."
        )
    return SyncStarted(request_id, found.dataset_id, tuple(found.keys), found.is_force, tuple(found.route_ids), False)


def _raced(tx: Transaction, request_id: UUID, dataset: PushedDataset) -> SyncStarted:
    """The sync another call stored with this id between the check and the insert."""
    found = _stored(tx, request_id, dataset)
    if found is None:  # pragma: no cover - the insert found the row there
        raise LookupError(f"no sync {request_id}")
    return found
