"""A route as the ledger reads it: its catalog entry, its current definition and its settings in force; its dataset.

A route belongs to the dataset its current definition names (`fcon_sdk.catalog`'s `dataset`). A
setting's value in force is the operator's, else the code's, else the product's default, as
`fcon_server.catalog.operator_settings` decides; here it is read for many routes at once. What of
the route waits for a person is its `policy` (approval-gate, design decision 5).
"""

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

from fcon_sdk.core.gate_policy import Policy, Required, policy_in_force
from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.catalog.known_settings import Kind, setting_named
from fcon_server.data.versions import Dataset
from fcon_server.store.transaction import Transaction

_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}  # a length of time's unit, as `known_settings.Length` spells it


_WAITS_WHOLE = frozenset({"every-record", "by-group"})  # act as `every-delivery` on a route that replaces slices


@dataclass(frozen=True)
class Route:
    """A route in the code: its id and name, its package version, its dataset, its write mode and its settings.

    `code` and `operator` hold the code's and the operator's values; a setting neither gives is
    the product's default (`setting`). `approval_required` is what its flow requires of its
    approval, as its definition says it. `dataset_id` is None while the catalog has no dataset of
    the name its definition gives. `can_reverse` says whether its destination implements
    `reverse`, as the catalog records it (false when it says nothing). A child route names its
    parent route and the field of its records holding the parent's key (`parent_route`, `link_field`).
    `has_transforms` says its flow shapes what it sends, so any record of it may become a delete.
    """

    id: UUID
    name: str
    package_version_id: UUID
    dataset_id: UUID | None
    write_mode: str
    can_reverse: bool
    code: dict[str, str]
    operator: dict[str, str]
    approval_required: dict[str, object] | None = None
    parent_route: str | None = None
    link_field: str | None = None
    has_transforms: bool = False

    def setting(self, name: str) -> str:
        """The value in force of the route's setting `name`."""
        return self.operator.get(name) or self.code.get(name) or setting_named(Kind.ROUTE, name).default

    @property
    def policy(self) -> Policy:
        """What waits for a person as it applies now: the operator's over the flow's, the stricter where that is required.

        On a route that replaces whole slices a record left out would be removed, so each delivery
        waits whole: the modes that decide less at once act as `every-delivery` (design decision 4).
        `Policy.fingerprint` tells whether a delivery was judged under the same one.
        """
        policy = policy_in_force(self.code, self.operator, Required.from_json(self.approval_required))
        if self.replaces_slices and policy.mode in _WAITS_WHOLE:
            return replace(policy, mode="every-delivery")
        return policy

    def length(self, name: str) -> timedelta:
        """The value in force of the route's length-of-time setting `name`, such as `time-limit`."""
        text = self.setting(name)
        return timedelta(seconds=int(text[:-1]) * _SECONDS[text[-1]])

    @property
    def replaces_slices(self) -> bool:
        """Whether the route replaces whole slices, so it always gets a slice's state."""
        return self.write_mode == "replace_slice"


# One query for both: a route by its id, or the routes of a dataset (the other parameter null).
_ROUTES = """
    SELECT e.id, e.name, e.package_version_id, ds.id AS dataset_id, d.definition ->> 'write_mode' AS write_mode,
        coalesce((d.definition -> 'destination' ->> 'can_reverse')::boolean, false) AS can_reverse,
        COALESCE(d.definition -> 'settings', '{}'::jsonb) AS code, COALESCE(o.chosen, '{}'::jsonb) AS operator,
        d.definition -> 'approval_required' AS approval_required,
        d.definition -> 'parent' ->> 'route' AS parent_route, d.definition -> 'parent' ->> 'link_field' AS link_field,
        coalesce(d.definition -> 'transforms', '[]') <> '[]' OR coalesce(d.definition -> 'table_transforms', '[]') <> '[]'
            AS has_transforms
    FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    LEFT JOIN fcon.catalog_entry ds
        ON ds.tenant_id = %(tenant_id)s AND ds.kind = 'dataset' AND ds.name = d.definition ->> 'dataset'
    LEFT JOIN LATERAL (
        SELECT jsonb_object_agg(s.setting, s.value) AS chosen FROM fcon.operator_setting s
        WHERE s.tenant_id = %(tenant_id)s AND s.entry_id = e.id AND s.value IS NOT NULL
    ) o ON true
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.kind = 'route' AND e.is_in_code
        AND (%(id)s::uuid IS NULL OR e.id = %(id)s)
        AND (%(dataset_id)s::uuid IS NULL OR ds.id = %(dataset_id)s)
    ORDER BY e.id
"""


def routes_of(tx: Transaction, dataset_id: UUID) -> list[Route]:
    """The routes in the code whose current definition names the dataset, in id order."""
    return tx.fetch_all(Route, _ROUTES, {"id": None, "dataset_id": dataset_id})


class RouteNotInCodeError(LookupError):
    """A route asked for that the code does not declare, or no longer does: `route_id`."""

    def __init__(self, route_id: UUID) -> None:
        super().__init__(f"no route {route_id} in the code")
        self.route_id = route_id


def route(tx: Transaction, route_id: UUID) -> Route:
    """The route `route_id`; raises `RouteNotInCodeError`, a `LookupError`, when it is not a route in the code."""
    found = tx.fetch_one(Route, _ROUTES, {"id": route_id, "dataset_id": None})
    if found is None:
        raise RouteNotInCodeError(route_id)
    return found


def route_is_in_code(tx: Transaction, route_id: UUID) -> bool:
    """Whether the code declares the route `route_id` now."""
    return tx.fetch_one(Route, _ROUTES, {"id": route_id, "dataset_id": None}) is not None


@dataclass(frozen=True)
class _DatasetDefinition:
    """A dataset's current definition in the catalog."""

    definition: dict[str, Any]


_DATASET = """
    SELECT d.definition FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.id = %(id)s
"""


def dataset_of(tx: Transaction, dataset_id: UUID) -> Dataset:
    """The dataset as its current definition gives it: its key and its partition scheme.

    Raises `LookupError` when the catalog has no such dataset.
    """
    found = tx.fetch_one(_DatasetDefinition, _DATASET, {"id": dataset_id})
    if found is None:
        raise LookupError(f"no dataset {dataset_id} in the catalog")
    definition = found.definition
    # Any: each a Field's own attributes, as the catalog wrote them
    fields = cast(list[dict[str, Any]], definition.get("partition", []))
    scheme = Scheme(tuple(Field(**each) for each in fields), str(definition.get("time_zone", "UTC")))
    return Dataset(dataset_id, str(definition["key"]), scheme)


def moves_records(tx: Transaction, dataset_id: UUID) -> bool:
    """Whether the dataset's split can move a record between slices: by a value, a day or a month; not by key hash.

    A route of such a dataset applies its deliveries in one slice at a time (`fcon_server.delivery.order`).
    """
    return any(each.kind != "bucket" for each in dataset_of(tx, dataset_id).scheme.fields)
