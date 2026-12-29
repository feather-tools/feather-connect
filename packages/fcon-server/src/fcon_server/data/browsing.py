"""The stored data as the dashboard's Data pages list it: datasets, a dataset's slices, a slice's versions (R7.16).

For anyone signed in (dashboard-pages, design decision 1). Each list is read a page at a time by
its key (convention 14). The deliveries themselves are an operator's; a version says only what
came of it on each route.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from fcon_server.data.masking import personal_of
from fcon_server.data.partitions import Partition
from fcon_server.data.versions import Dataset, VersionKind, VersionState, partitions
from fcon_server.delivery.routes import dataset_of
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

PAGE = 25  # datasets, slices or versions a page shows


@dataclass(frozen=True)
class DatasetRow:
    """A dataset in the list: the flows that read it, how many slices it has, and its newest version."""

    name: str
    is_in_code: bool
    flows: list[str]
    slices: int
    last_version: int | None
    last_changed: datetime | None


@dataclass(frozen=True)
class DatasetsPage:
    """A page of the datasets, by name, and the name the next page starts after, None on the last."""

    datasets: tuple[DatasetRow, ...]
    next: str | None


_DATASETS = """
    SELECT e.name, e.is_in_code,
        ARRAY(SELECT f.name FROM fcon.catalog_entry f
            JOIN fcon.catalog_definition d ON d.tenant_id = %(tenant_id)s AND d.entry_id = f.id
                AND d.package_version_id = f.package_version_id
            WHERE f.tenant_id = %(tenant_id)s AND f.kind = 'flow' AND f.is_in_code
                AND d.definition ->> 'dataset' = e.name
            ORDER BY f.name) AS flows,
        (SELECT count(*) FROM fcon.partition p WHERE p.tenant_id = %(tenant_id)s AND p.dataset_id = e.id) AS slices,
        v.number AS last_version, v.sealed_at AS last_changed
    FROM fcon.catalog_entry e
    LEFT JOIN LATERAL (
        SELECT number, sealed_at FROM fcon.version
        WHERE tenant_id = %(tenant_id)s AND dataset_id = e.id AND commit_number IS NOT NULL
        ORDER BY commit_number DESC LIMIT 1
    ) v ON true
    WHERE e.tenant_id = %(tenant_id)s AND e.kind = 'dataset' AND (%(after)s::text IS NULL OR e.name > %(after)s)
    ORDER BY e.name LIMIT %(limit)s
"""


def datasets_page(store: Store, caller: Caller, after: str | None = None) -> DatasetsPage:
    """The datasets whose name comes after `after` (from the first when None); for anyone who may see stored data."""
    require(store, caller, Action.SEE_STORED_DATA)
    with store.transaction(caller.context) as tx:
        rows = tx.fetch_all(DatasetRow, _DATASETS, {"after": after, "limit": PAGE + 1})
    shown = tuple(rows[:PAGE])
    return DatasetsPage(shown, shown[-1].name if len(rows) > PAGE else None)


@dataclass(frozen=True)
class DatasetHead:
    """What the pages of a dataset say of it: its flows, its source's connection, its routes, its key, what it is split by.

    How its changes are found, for its triggers (#207): `change_kind` its code's `change` (cursor,
    full or events; None when it gives none), `pushes` whether it takes webhooks beside its poll,
    `compares` whether it declares a full comparison of its own.
    """

    id: UUID
    name: str
    flows: list[str]
    connection: str | None
    routes: list[str]
    key: str
    split_by: tuple[str, ...] = ()
    change_kind: str | None = None
    pushes: bool = False
    compares: bool = False


@dataclass(frozen=True)
class _Declared:
    """A dataset's entry, with what reads and sends it in the code, and how its changes are found."""

    id: UUID
    flows: list[str]
    connection: str | None
    routes: list[str]
    change_kind: str | None
    pushes: bool
    compares: bool


_DATASET = """
    SELECT e.id, d.definition -> 'source' ->> 'connection' AS connection,
        d.definition -> 'change' ->> 'kind' AS change_kind,
        jsonb_typeof(d.definition -> 'pushes') IS NOT DISTINCT FROM 'object' AS pushes,
        jsonb_typeof(d.definition -> 'compare') IS NOT DISTINCT FROM 'object' AS compares,
        ARRAY(SELECT o.name FROM fcon.catalog_entry o
            JOIN fcon.catalog_definition od ON od.tenant_id = %(tenant_id)s AND od.entry_id = o.id
                AND od.package_version_id = o.package_version_id
            WHERE o.tenant_id = %(tenant_id)s AND o.kind = 'flow' AND o.is_in_code
                AND od.definition ->> 'dataset' = e.name ORDER BY o.name) AS flows,
        ARRAY(SELECT o.name FROM fcon.catalog_entry o
            JOIN fcon.catalog_definition od ON od.tenant_id = %(tenant_id)s AND od.entry_id = o.id
                AND od.package_version_id = o.package_version_id
            WHERE o.tenant_id = %(tenant_id)s AND o.kind = 'route' AND o.is_in_code
                AND od.definition ->> 'dataset' = e.name ORDER BY o.name) AS routes
    FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d ON d.tenant_id = %(tenant_id)s AND d.entry_id = e.id
        AND d.package_version_id = e.package_version_id
    WHERE e.tenant_id = %(tenant_id)s AND e.kind = 'dataset' AND e.name = %(name)s
"""


def the_dataset(tx: Transaction, name: str) -> tuple[Dataset, DatasetHead]:
    """The dataset `name`; raises `NotFoundError` when the caller's tenant has none."""
    found = tx.fetch_one(_Declared, _DATASET, {"name": name})
    if found is None:
        raise NotFoundError
    dataset = dataset_of(tx, found.id)
    split_by = tuple(each.name for each in dataset.scheme.fields)
    head = DatasetHead(
        found.id,
        name,
        found.flows,
        found.connection,
        found.routes,
        dataset.key_field,
        split_by,
        found.change_kind,
        found.pushes,
        found.compares,
    )
    return dataset, head


def the_slice(tx: Transaction, dataset: Dataset, slice_id: UUID) -> tuple[Partition, str]:
    """The dataset's slice and its name, a personal part hidden; raises `NotFoundError` for one that is not the dataset's."""
    found = [each for each in partitions(tx, [slice_id]) if each.dataset_id == dataset.id]
    if not found:
        raise NotFoundError
    personal = personal_of(tx, dataset.id, dataset.key_field)
    return found[0], personal.slice_name(dataset.scheme, found[0].values, found[0].labels)


@dataclass(frozen=True)
class SliceRow:
    """A slice in its dataset's list: its last version, how many records it has now, and when it last changed."""

    id: UUID
    name: str
    version: int | None
    records: int
    last_changed: datetime | None


@dataclass(frozen=True)
class SlicesPage:
    """A dataset with a page of its slices, the newest period first, and the slice the next page starts after."""

    dataset: DatasetHead
    slices: tuple[SliceRow, ...]
    next: UUID | None


@dataclass(frozen=True)
class _SliceRow:
    """A slice as the list's query reads it."""

    id: UUID
    values: dict[str, Any]
    labels: dict[str, str]
    version: int | None
    records: int
    last_changed: datetime | None


# A slice with no period of its own, such as a store's, comes by its values.
_SLICES = """
    SELECT p.id, p."values", p.labels, v.number AS version, v.sealed_at AS last_changed,
        (SELECT count(*) FROM fcon.record_state s
            WHERE s.tenant_id = %(tenant_id)s AND s.partition_id = p.id AND s.is_present) AS records
    FROM fcon.partition p
    LEFT JOIN fcon.partition a ON a.tenant_id = %(tenant_id)s AND a.dataset_id = %(dataset_id)s AND a.id = %(after)s
    LEFT JOIN fcon.version v
        ON v.tenant_id = %(tenant_id)s AND v.partition_id = p.id AND v.number = p.last_version_number
    WHERE p.tenant_id = %(tenant_id)s AND p.dataset_id = %(dataset_id)s AND (a.id IS NULL
        OR coalesce(p.starts_at, 'infinity') < coalesce(a.starts_at, 'infinity')
        OR (coalesce(p.starts_at, 'infinity') = coalesce(a.starts_at, 'infinity') AND p.values_key > a.values_key))
    ORDER BY coalesce(p.starts_at, 'infinity') DESC, p.values_key LIMIT %(limit)s
"""


def slices_page(store: Store, caller: Caller, name: str, after: UUID | None = None) -> SlicesPage:
    """The dataset `name` and its slices after the slice `after`; for anyone who may see stored data.

    Raises `NotFoundError` when the caller's tenant has no such dataset.
    """
    require(store, caller, Action.SEE_STORED_DATA)
    with store.transaction(caller.context) as tx:
        dataset, head = the_dataset(tx, name)
        personal = personal_of(tx, dataset.id, dataset.key_field)
        rows = tx.fetch_all(_SliceRow, _SLICES, {"dataset_id": dataset.id, "after": after, "limit": PAGE + 1})
    shown = tuple(
        SliceRow(
            row.id,
            personal.slice_name(dataset.scheme, row.values, row.labels),
            row.version,
            row.records,
            row.last_changed,
        )
        for row in rows[:PAGE]
    )
    return SlicesPage(head, shown, shown[-1].id if len(rows) > PAGE else None)


@dataclass(frozen=True)
class RouteState:
    """What came of a version on one route: its delivery's state."""

    route: str
    delivery_id: UUID
    state: str


@dataclass(frozen=True)
class VersionLine:
    """A version in its slice's list: when it was read, what it added, changed and deleted, and what came of it."""

    id: UUID
    number: int
    read_at: datetime
    kind: VersionKind
    state: VersionState
    added: int
    changed: int
    deleted: int
    set_aside: int
    deliveries: tuple[RouteState, ...] = ()


@dataclass(frozen=True)
class VersionsPage:
    """A slice with a page of its versions, newest first, and the number the next page is before."""

    dataset: DatasetHead
    slice_id: UUID
    slice_name: str
    records: int
    last_version: int
    versions: tuple[VersionLine, ...]
    older: int | None


@dataclass(frozen=True)
class _Version:
    """A version as the list's query reads it."""

    id: UUID
    number: int
    read_at: datetime
    kind: VersionKind
    state: VersionState
    added: int
    changed: int
    deleted: int
    set_aside: int


@dataclass(frozen=True)
class _Count:
    """How many records a slice has now."""

    count: int


@dataclass(frozen=True)
class _Sent:
    """The newest delivery of a version on a route."""

    version_id: UUID
    route: str
    delivery_id: UUID
    state: str


_VERSIONS = """
    SELECT v.id, v.number, coalesce(v.sealed_at, v.created_at) AS read_at, v.kind, v.state, v.added, v.changed,
        v.deleted, (SELECT count(*) FROM fcon.set_aside_record s
            WHERE s.tenant_id = %(tenant_id)s AND s.version_id = v.id AND s.route_id IS NULL) AS set_aside
    FROM fcon.version v
    WHERE v.tenant_id = %(tenant_id)s AND v.partition_id = %(slice_id)s AND v.number IS NOT NULL
        AND (%(before)s::bigint IS NULL OR v.number < %(before)s)
    ORDER BY v.number DESC LIMIT %(limit)s
"""
_RECORDS = """
    SELECT count(*) AS count FROM fcon.record_state
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(slice_id)s AND is_present
"""
_SENT = """
    SELECT DISTINCT ON (d.version_id, e.name) d.version_id, e.name AS route, d.id AS delivery_id, d.state
    FROM fcon.delivery d JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = d.route_id
    WHERE d.tenant_id = %(tenant_id)s AND d.version_id = ANY(%(version_ids)s)
    ORDER BY d.version_id, e.name, d.created_at DESC, d.id DESC
"""


def versions_page(store: Store, caller: Caller, name: str, slice_id: UUID, before: int | None = None) -> VersionsPage:
    """The versions of the dataset's slice older than `before` (the newest when None); for anyone who may see stored data.

    Raises `NotFoundError` for a dataset or a slice the caller's tenant has not.
    """
    require(store, caller, Action.SEE_STORED_DATA)
    with store.transaction(caller.context) as tx:
        dataset, head = the_dataset(tx, name)
        partition, slice_name = the_slice(tx, dataset, slice_id)
        rows = tx.fetch_all(_Version, _VERSIONS, {"slice_id": slice_id, "before": before, "limit": PAGE + 1})
        records = tx.fetch_one(_Count, _RECORDS, {"slice_id": slice_id})
        sent = tx.fetch_all(_Sent, _SENT, {"version_ids": [row.id for row in rows[:PAGE]]})
    shown = tuple(VersionLine(**vars(row), deliveries=_of_version(sent, row.id)) for row in rows[:PAGE])
    older = shown[-1].number if len(rows) > PAGE else None
    now = 0 if records is None else records.count
    return VersionsPage(head, slice_id, slice_name, now, partition.last_version_number, shown, older)


def _of_version(sent: Sequence[_Sent], version_id: UUID) -> tuple[RouteState, ...]:
    """What came of the version on each route, by the route's name."""
    return tuple(RouteState(each.route, each.delivery_id, each.state) for each in sent if each.version_id == version_id)
