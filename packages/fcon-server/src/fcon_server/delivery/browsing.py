"""The routes as the dashboard's Routes pages list them, a page at a time (dashboard-pages; #174).

The routes with their settings in force, what is open on each and its last delivery; a route's
deliveries, newest first, narrowed to a state or to one error of the failed ones; its set-aside
records, those set aside as they were read included. For an operator or above
(`SEE_DELIVERIES`). `fcon_server.delivery.one_delivery` reads one delivery whole. A list is paged by
key, `PAGE` rows at once; the command line's lists (`listing`) give all.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from fcon_server.catalog.in_force import entries_by_name
from fcon_server.catalog.known_settings import NONE, Kind
from fcon_server.catalog.operator_settings import EntrySettings, InForce
from fcon_server.connections.named import connector_name
from fcon_server.dashboard.paging import Key
from fcon_server.data.masking import SliceNames, slice_names
from fcon_server.delivery.listing import OPEN_NOW, Counts
from fcon_server.delivery.retrying import RETRYING, RETRYING_COLUMNS, Retrying, RetryingFacts, retrying
from fcon_server.delivery.routes import dataset_of
from fcon_server.delivery.routes import route as route_of
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.names import names_of
from fcon_server.users.rights import Action, Caller, require

PAGE = 25  # rows a page shows


@dataclass(frozen=True)
class OpenWork:
    """What is open on a route: its deliveries that wait and that failed, the holds that wait, its open set-aside records."""

    waiting: int = 0
    failed: int = 0
    holds: int = 0
    set_aside: int = 0


@dataclass(frozen=True)
class LastDelivery:
    """A route's newest delivery: when it was made, and its state now."""

    route_id: UUID
    id: UUID
    made_at: datetime
    state: str


@dataclass(frozen=True)
class ShownRoute:
    """A route in the code: its settings in force, its flow, dataset and destination, what is open, its last delivery.

    `destination` is the connection it sends through, None for a destination that needs none, and
    `connector` the destination's own name.
    `paused_until` is None once a pause has ended, and for a route that is off.
    """

    entry: EntrySettings
    flow: str
    dataset: str
    destination: str | None
    connector: str
    write_mode: str
    open: OpenWork
    last: LastDelivery | None
    paused_until: datetime | None

    def setting(self, name: str) -> InForce:
        """The route's setting `name` in force."""
        return next(each for each in self.entry.settings if each.setting == name)

    @property
    def is_on(self) -> bool:
        """Whether the route is switched on, paused or not."""
        return self.setting("on").value == "on"


@dataclass(frozen=True)
class SetAsideAtRead:
    """How many records of a dataset were set aside as they were read and still are, and the first route that sends it, if any."""

    dataset: str
    records: int
    route: str | None


@dataclass(frozen=True)
class RoutesPage:
    """A page of the routes, the name after which the next page starts, None when this is the last, and what is set aside on no route."""

    routes: tuple[ShownRoute, ...]
    after: str | None
    set_aside_at_read: tuple[SetAsideAtRead, ...] = ()


@dataclass(frozen=True)
class _Declared:
    """A route as its current definition gives it."""

    id: UUID
    name: str
    flow: str
    dataset: str
    destination: dict[str, Any] | None
    write_mode: str


# The routes in the code after the name `after`, or the one named `name`.
_ROUTES = """
    SELECT e.id, e.name, coalesce(d.definition ->> 'flow', '') AS flow, coalesce(d.definition ->> 'dataset', '') AS dataset,
        d.definition -> 'destination' AS destination, d.definition ->> 'write_mode' AS write_mode
    FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = %(tenant_id)s AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND e.kind = 'route' AND e.is_in_code
        AND (%(name)s::text IS NULL OR e.name = %(name)s)
        AND (%(after)s::text IS NULL OR e.name COLLATE "und-x-icu" > %(after)s::text COLLATE "und-x-icu")
    ORDER BY e.name COLLATE "und-x-icu" LIMIT %(limit)s
"""


@dataclass(frozen=True)
class _Open:
    """How much is open on a route."""

    route_id: UUID
    waiting: int
    failed: int
    holds: int
    set_aside: int


_OPEN = """
    SELECT r.id AS route_id,
        (SELECT count(*) FROM fcon.delivery d WHERE d.tenant_id = %(tenant_id)s AND d.route_id = r.id
            AND d.state = 'waiting') AS waiting,
        (SELECT count(*) FROM fcon.delivery d WHERE d.tenant_id = %(tenant_id)s AND d.route_id = r.id
            AND d.state = 'failed') AS failed,
        (SELECT count(*) FROM fcon.hold h WHERE h.tenant_id = %(tenant_id)s AND h.route_id = r.id
            AND h.state = 'waiting') AS holds,
        (SELECT count(*) FROM fcon.set_aside_record s WHERE s.tenant_id = %(tenant_id)s AND s.route_id = r.id
            AND s.state = 'open') AS set_aside
    FROM unnest(%(ids)s::uuid[]) AS r (id)
"""
# Each route's newest delivery, by the index delivery_route_created_at.
_LAST = """
    SELECT r.id AS route_id, l.id, l.created_at AS made_at, l.state FROM unnest(%(ids)s::uuid[]) AS r (id)
    CROSS JOIN LATERAL (
        SELECT d.id, d.created_at, d.state FROM fcon.delivery d
        WHERE d.tenant_id = %(tenant_id)s AND d.route_id = r.id
        ORDER BY d.created_at DESC, d.id DESC LIMIT 1
    ) AS l
"""


# A record set aside as it was read is on no route; the page of any route that sends its dataset lists it.
_AT_READ_BY_DATASET = """
    SELECT e.name AS dataset, s.records, (
        SELECT r.name FROM fcon.catalog_entry r
        JOIN fcon.catalog_definition d
            ON d.tenant_id = %(tenant_id)s AND d.package_version_id = r.package_version_id AND d.entry_id = r.id
        WHERE r.tenant_id = %(tenant_id)s AND r.kind = 'route' AND r.is_in_code
            AND d.definition ->> 'dataset' = e.name
        ORDER BY r.name COLLATE "und-x-icu" LIMIT 1) AS route
    FROM (
        SELECT dataset_id, count(*) AS records FROM fcon.set_aside_record
        WHERE tenant_id = %(tenant_id)s AND route_id IS NULL AND state = 'open' GROUP BY dataset_id
    ) s
    JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = s.dataset_id
    ORDER BY e.name COLLATE "und-x-icu"
"""


def _shown_routes(tx: Transaction, declared: Sequence[_Declared]) -> tuple[ShownRoute, ...]:
    """The routes declared, with their settings, what is open on each and its last delivery."""
    ids = {"ids": [each.id for each in declared]}
    entries = {each.name: each for each in entries_by_name(tx, Kind.ROUTE, [each.name for each in declared])}
    open_now = {row.route_id: row for row in tx.fetch_all(_Open, _OPEN, ids)}
    last = {row.route_id: row for row in tx.fetch_all(LastDelivery, _LAST, ids)}
    now = tx.now()
    return tuple(
        ShownRoute(
            entry=entries[each.name],
            flow=each.flow,
            dataset=each.dataset,
            destination=(each.destination or {}).get("connection"),
            connector=connector_name(each.destination or {}),
            write_mode=each.write_mode,
            open=_open_work(open_now[each.id]),
            last=last.get(each.id),
            paused_until=_paused_until(entries[each.name], now),
        )
        for each in declared
    )


def _open_work(row: _Open) -> OpenWork:
    """What the query counted, without its route."""
    return OpenWork(row.waiting, row.failed, row.holds, row.set_aside)


def _paused_until(entry: EntrySettings, now: datetime) -> datetime | None:
    """When the route's pause ends; None when it is off, not paused, or its pause is over."""
    values = {each.setting: each.value for each in entry.settings}
    if values["on"] != "on" or values["paused-until"] == NONE:
        return None
    until = datetime.fromisoformat(values["paused-until"])
    return until if until > now else None


def routes_page(store: Store, caller: Caller, after: str | None = None) -> RoutesPage:
    """The page of the routes in the code after the name `after`, sorted by name; for an operator or above."""
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_all(_Declared, _ROUTES, {"name": None, "after": after, "limit": PAGE + 1})
        shown = _shown_routes(tx, found[:PAGE])
        at_read = tuple(tx.fetch_all(SetAsideAtRead, _AT_READ_BY_DATASET))
    return RoutesPage(shown, shown[-1].entry.name if len(found) > PAGE else None, at_read)


def show_route(store: Store, caller: Caller, name: str) -> ShownRoute:
    """The route `name`; for an operator or above. Raises `NotFoundError` when the code declares no such route."""
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_all(_Declared, _ROUTES, {"name": name, "after": None, "limit": 1})
        if not found:
            raise NotFoundError
        return _shown_routes(tx, found)[0]


# -- a route's deliveries ----------------------------------------------------------------------


@dataclass(frozen=True)
class Narrowed:
    """How a route's deliveries or set-aside records are narrowed: to a state, or to one error (`ErrorGroup.id`)."""

    state: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class DeliveryRow:
    """A delivery as its route's list shows it: its slice, version, kind, state, counts and tries.

    `reason` is why it is held, skipped or the like; `error` its last attempt's. `version` is None for one that
    sends a slice's state or records. `retrying` says how far one being tried again has got.
    """

    id: UUID
    made_at: datetime
    partition_id: UUID
    slice: str
    version: int | None
    kind: str
    state: str
    reason: str | None
    counts: Counts
    tries: int
    error: str | None
    retrying: Retrying | None = None


@dataclass(frozen=True)
class DeliveriesPage:
    """A page of a route's deliveries, newest first, and the key older ones start after; None when there are none."""

    deliveries: tuple[DeliveryRow, ...]
    older: Key | None


@dataclass(frozen=True)
class ErrorGroup:
    """The failed deliveries, and those being tried again, whose last attempt ended with the same error.

    `deliveries` counts the failed ones, `retrying` those being tried again; `newest` is when the newest was made.
    """

    id: str
    kind: str | None
    message: str | None
    deliveries: int
    newest: datetime
    retrying: int = 0


@dataclass(frozen=True)
class RouteInCode:
    """A route in the code, its dataset's id and name."""

    id: UUID
    dataset_id: UUID
    dataset: str


_ROUTE = """
    SELECT e.id, ds.id AS dataset_id, ds.name AS dataset FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = %(tenant_id)s AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    JOIN fcon.catalog_entry ds
        ON ds.tenant_id = %(tenant_id)s AND ds.kind = 'dataset' AND ds.name = d.definition ->> 'dataset'
    WHERE e.tenant_id = %(tenant_id)s AND e.kind = 'route' AND e.is_in_code AND e.name = %(name)s
"""


def route_in_code(tx: Transaction, name: str) -> RouteInCode:
    """The route `name` in the code; raises `NotFoundError` when there is none."""
    found = tx.fetch_one(RouteInCode, _ROUTE, {"name": name})
    if found is None:
        raise NotFoundError
    return found


@dataclass(frozen=True)
class _Delivery(RetryingFacts):
    """A delivery as the query reads it, with its slice's values, and whether it is being tried again."""

    id: UUID
    made_at: datetime
    partition_id: UUID
    values: dict[str, Any]
    labels: dict[str, str]
    version: int | None
    kind: str
    state: str
    reason: str | None
    applied: int
    already_current: int
    refused: int
    set_aside: int
    waiting_for_approval: int
    waiting_for_parent: int
    waiting_for_earlier: int
    replaced: int
    tries: int | None
    error: str | None


# A delivery's last attempt, and what tells its error from another's: a digest, as an address may carry it.
_LAST_ATTEMPT: LiteralString = """
    LEFT JOIN LATERAL (
        SELECT t.number, t.state, t.error_kind, t.error_message,
            left(encode(sha256(convert_to(coalesce(t.error_kind, '') || chr(10) || coalesce(t.error_message, ''), 'UTF8')),
                'hex'), 16) AS error_id
        FROM fcon.delivery_attempt t WHERE t.tenant_id = %(tenant_id)s AND t.delivery_id = d.id
        ORDER BY t.number DESC LIMIT 1
    ) a ON true
"""
# A delivery the error table counts: failed, or being tried again (`retrying`), by its last attempt `a`.
_WITH_AN_ERROR: LiteralString = "(d.state = 'failed' OR (d.state IN ('waiting', 'applying') AND a.state = 'retried'))"
_DELIVERIES_READ: LiteralString = (
    """
    SELECT d.id, d.created_at AS made_at, d.partition_id, p."values", p.labels, v.number AS version, d.kind, d.state,
        CASE WHEN d.state = 'held' THEN coalesce(d.verdict ->> 'why', d.reason) ELSE d.reason END AS reason,
        d.applied, d.already_current, d.refused, d.replaced, a.number AS tries, a.error_message AS error,"""
    + RETRYING_COLUMNS
    + """,
"""
)
_DELIVERIES_FROM: LiteralString = """
    FROM fcon.delivery d
    JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = d.partition_id
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
"""
_DELIVERIES_WANTED: LiteralString = (
    """
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s
        AND (%(state)s::text IS NULL OR d.state = %(state)s)
        AND (%(error)s::text IS NULL OR ("""
    + _WITH_AN_ERROR
    + """ AND a.error_id = %(error)s))
        AND (%(before_at)s::timestamptz IS NULL OR (d.created_at, d.id) < (%(before_at)s, %(before_id)s))
    ORDER BY d.created_at DESC, d.id DESC LIMIT %(limit)s
"""
)
_DELIVERIES = _DELIVERIES_READ + OPEN_NOW + _DELIVERIES_FROM + _LAST_ATTEMPT + RETRYING + _DELIVERIES_WANTED
_ERRORS_READ: LiteralString = """
    SELECT a.error_id AS id, a.error_kind AS kind, a.error_message AS message,
        count(*) FILTER (WHERE d.state = 'failed') AS deliveries, count(*) FILTER (WHERE d.state <> 'failed') AS retrying,
        max(d.created_at) AS newest
    FROM fcon.delivery d
"""
_ERRORS_GROUPED: LiteralString = (
    """
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND a.error_id IS NOT NULL AND """
    + _WITH_AN_ERROR
    + """
    GROUP BY a.error_id, a.error_kind, a.error_message
    ORDER BY count(*) DESC, max(d.created_at) DESC, a.error_id LIMIT %(limit)s
"""
)
_ERRORS = _ERRORS_READ + _LAST_ATTEMPT + _ERRORS_GROUPED


def _page_params(narrowed: Narrowed, before: Key | None) -> dict[str, object]:
    """The parameters a page of a route's rows is read with: how it is narrowed, and where it starts."""
    return {
        "state": narrowed.state,
        "error": narrowed.error,
        "before_at": None if before is None else before.at,
        "before_id": None if before is None else before.id,
        "limit": PAGE + 1,
    }


def route_deliveries(
    store: Store, caller: Caller, name: str, narrowed: Narrowed | None = None, before: Key | None = None
) -> DeliveriesPage:
    """The page of the route's deliveries older than `before` (else the newest), narrowed as asked; for an operator.

    Raises `NotFoundError` when the code declares no route `name`.
    """
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        route = route_in_code(tx, name)
        params = {"route_id": route.id, **_page_params(narrowed or Narrowed(), before)}
        rows = tx.fetch_all(_Delivery, _DELIVERIES, params)
        names = slice_names(tx, dataset_of(tx, route.dataset_id), may_see=caller.may_see_personal_data)
        most_tries = int(route_of(tx, route.id).setting("tries")) if any(row.is_retrying for row in rows) else 0
    shown = tuple(_delivery_row(row, names, most_tries) for row in rows[:PAGE])
    return DeliveriesPage(shown, Key(shown[-1].made_at, shown[-1].id) if len(rows) > PAGE else None)


def _delivery_row(row: _Delivery, names: SliceNames, most_tries: int) -> DeliveryRow:
    """The delivery as it is listed, its slice by its business name for the caller; its route gives it `most_tries`."""
    return DeliveryRow(
        id=row.id,
        made_at=row.made_at,
        partition_id=row.partition_id,
        slice=names.of(row.values, row.labels),
        version=row.version,
        kind=row.kind,
        state=row.state,
        reason=row.reason,
        counts=Counts(
            row.applied,
            row.already_current,
            row.refused,
            row.set_aside,
            row.waiting_for_approval,
            row.waiting_for_parent,
            row.waiting_for_earlier,
            row.replaced,
        ),
        tries=row.tries or 0,
        error=row.error,
        retrying=retrying(row, most_tries),
    )


def route_errors(store: Store, caller: Caller, name: str) -> list[ErrorGroup]:
    """The route's failed deliveries, and those being tried again, by the error their last attempt ended with.

    The most first, `PAGE` groups at most.

    For an operator or above. Raises `NotFoundError` when the code declares no route `name`.
    """
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        return tx.fetch_all(ErrorGroup, _ERRORS, {"route_id": route_in_code(tx, name).id, "limit": PAGE})


# -- a route's set-aside records ---------------------------------------------------------------


@dataclass(frozen=True)
class SetAsideRow:
    """A record set aside: its key and slice, why, its state and version, and who changed it last, by name.

    `has_route` is false for one set aside as it was read, which no route can send again; its slice may not be known.
    Dismissed, its `reason` is why it was, and `first_reason` why it was set aside, None when the audit log no longer says.
    """

    id: UUID
    set_aside_at: datetime
    key: str
    slice: str | None
    partition_id: UUID | None
    reason_kind: str
    reason: str
    first_reason: str | None
    state: str
    row_version: int
    changed_by: str
    has_route: bool


@dataclass(frozen=True)
class SetAsidePage:
    """A page of a route's set-aside records, newest first, and the key older ones start after; None when there are none."""

    records: tuple[SetAsideRow, ...]
    older: Key | None


@dataclass(frozen=True)
class _SetAside:
    """A set-aside record as the query reads it, with its slice's values."""

    id: UUID
    set_aside_at: datetime
    key: str
    partition_id: UUID | None
    values: dict[str, Any] | None
    labels: dict[str, str] | None
    reason_kind: str
    reason: str
    first_reason: str | None
    state: str
    row_version: int
    changed_by: str
    has_route: bool


_SET_ASIDE_OF: LiteralString = """
    (SELECT s.id, s.created_at, s.key, s.version_id, s.delivery_id, s.reason_kind, s.reason, s.state, s.row_version,
        s.updated_by, s.route_id IS NOT NULL AS has_route
    FROM fcon.set_aside_record s
    WHERE s.tenant_id = %(tenant_id)s AND (%(state)s::text IS NULL OR s.state = %(state)s)
        AND (%(before_at)s::timestamptz IS NULL OR (s.created_at, s.id) < (%(before_at)s, %(before_id)s))
"""
_NEWEST: LiteralString = " ORDER BY s.created_at DESC, s.id DESC LIMIT %(limit)s) "
# The route's own, and those set aside as they were read, for every route of the dataset: each read by its own index.
_SET_ASIDE_READ: LiteralString = """
    SELECT s.id, s.created_at AS set_aside_at, s.key, p.id AS partition_id, p."values", p.labels, s.reason_kind, s.reason,
        dismissed.first_reason, s.state, s.row_version, s.updated_by AS changed_by, s.has_route
    FROM (
"""
_OF_THE_ROUTE: LiteralString = " AND s.route_id = %(route_id)s"
_AT_READ: LiteralString = " AND s.route_id IS NULL AND s.dataset_id = %(dataset_id)s"
_AND: LiteralString = " UNION ALL "
_WITH_ITS_SLICE: LiteralString = """
    ) s
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.version_id
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = s.delivery_id
    LEFT JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = coalesce(v.partition_id, d.partition_id)
    LEFT JOIN LATERAL (
        SELECT a.before ->> 'reason' AS first_reason FROM fcon.audit a
        WHERE a.tenant_id = %(tenant_id)s AND a.table_name = 'fcon.set_aside_record' AND a.row_key = s.id::text
            AND a.after ->> 'state' = 'dismissed'
        ORDER BY a.id DESC LIMIT 1
    ) dismissed ON s.state = 'dismissed'
    ORDER BY s.created_at DESC, s.id DESC LIMIT %(limit)s
"""
_SET_ASIDE = (
    _SET_ASIDE_READ
    + (_SET_ASIDE_OF + _OF_THE_ROUTE + _NEWEST)
    + _AND
    + (_SET_ASIDE_OF + _AT_READ + _NEWEST)
    + _WITH_ITS_SLICE
)


def set_aside_page(
    store: Store, caller: Caller, name: str, narrowed: Narrowed | None = None, before: Key | None = None
) -> SetAsidePage:
    """The page of the records set aside on the route older than `before` (else the newest), in a state if asked.

    Those set aside as they were read, for the route's dataset, are among them. For an operator or
    above; raises `NotFoundError` when the code declares no route `name`.
    """
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        route = route_in_code(tx, name)
        params = {"route_id": route.id, "dataset_id": route.dataset_id, **_page_params(narrowed or Narrowed(), before)}
        rows = tx.fetch_all(_SetAside, _SET_ASIDE, params)
        names = slice_names(tx, dataset_of(tx, route.dataset_id), may_see=caller.may_see_personal_data)
        people = names_of(tx, {row.changed_by for row in rows})
    shown = tuple(_set_aside_row(row, names, people) for row in rows[:PAGE])
    return SetAsidePage(shown, Key(shown[-1].set_aside_at, shown[-1].id) if len(rows) > PAGE else None)


@dataclass(frozen=True)
class _RecordKey:
    """The key of a record set aside."""

    key: str


_KEY = """
    SELECT key FROM fcon.set_aside_record
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
        AND (route_id = %(route_id)s OR (route_id IS NULL AND dataset_id = %(dataset_id)s))
"""


def set_aside_key(store: Store, caller: Caller, name: str, record_id: UUID) -> str | None:
    """The key of the record set aside on the route `name`, or as it was read of its dataset; None for no such record.

    For an operator or above; raises `NotFoundError` when the code declares no route `name`.
    """
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        route = route_in_code(tx, name)
        found = tx.fetch_one(_RecordKey, _KEY, {"id": record_id, "route_id": route.id, "dataset_id": route.dataset_id})
    return None if found is None else found.key


def _set_aside_row(row: _SetAside, names: SliceNames, people: Mapping[str, str]) -> SetAsideRow:
    """The record as it is listed, its slice by its business name for the caller and who changed it last by theirs."""
    return SetAsideRow(
        id=row.id,
        set_aside_at=row.set_aside_at,
        key=row.key,
        slice=None if row.values is None else names.of(row.values, row.labels),
        partition_id=row.partition_id,
        reason_kind=row.reason_kind,
        reason=row.reason,
        first_reason=row.first_reason,
        state=row.state,
        row_version=row.row_version,
        changed_by=people[row.changed_by],
        has_route=row.has_route,
    )
