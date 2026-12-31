"""A task's dataset as the catalog defines it at the task's package version: what the read, plan and seal tasks share.

A read or seal task names its partition, a slice of a dataset (`partition_of`); a plan task only
its flow, whose definition names the dataset by its full name (`flow_dataset_of`). Either gives
the dataset's definition at the task's package version, from which `dataset_of` makes what
reading and sealing need to know of it.
"""

from dataclasses import dataclass
from itertools import product
from typing import Any, cast
from uuid import UUID

from fcon_sdk.core.partitions import Field, Scheme, Values, values_key
from fcon_sdk.values import JsonValue
from fcon_server.data.versions import Dataset
from fcon_server.engine.claims import ClaimedTask
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class PartitionDefinition:
    """A task's partition, with its dataset's catalog entry and definition at the task's version."""

    dataset_id: UUID
    dataset_name: str
    package: str
    values: dict[str, JsonValue]
    position: JsonValue
    definition: dict[str, object]
    package_version_id: UUID


_PARTITION = """
    SELECT dataset.id AS dataset_id, dataset.name AS dataset_name, dataset.package, partition."values",
        partition.position, definition.definition, version.id AS package_version_id
    FROM fcon.partition AS partition
    JOIN fcon.catalog_entry AS dataset
        ON dataset.tenant_id = partition.tenant_id AND dataset.id = partition.dataset_id
    JOIN fcon.package_version AS version
        ON version.tenant_id = dataset.tenant_id AND version.package = dataset.package AND version.version = %(version)s
    JOIN fcon.catalog_definition AS definition
        ON definition.tenant_id = version.tenant_id AND definition.package_version_id = version.id
            AND definition.entry_id = dataset.id
    WHERE partition.tenant_id = %(tenant_id)s AND dataset.tenant_id = %(tenant_id)s
        AND version.tenant_id = %(tenant_id)s AND definition.tenant_id = %(tenant_id)s
        AND partition.id = %(partition_id)s
"""


def partition_of(tx: Transaction, claimed: ClaimedTask) -> PartitionDefinition:
    """The claimed read or seal task's partition, with its dataset's entry and definition at the task's version."""
    params = {"partition_id": claimed.partition_id, "version": claimed.package_version}
    partition = tx.fetch_one(PartitionDefinition, _PARTITION, params)
    assert partition is not None  # noqa: S101 - a task's partition and version are in its tenant's catalog
    return partition


def dataset_of(dataset_id: UUID, definition: dict[str, object], package_version_id: UUID) -> Dataset:
    """What reading and sealing need to know of the dataset `dataset_id`, from its definition at a package version."""
    shape = cast(dict[str, object] | None, definition["shape"])
    # Any: each a Field's own attributes, as the catalog wrote them
    fields = cast(list[dict[str, Any]], definition["partition"])
    table = cast(dict[str, Any] | None, definition.get("slices"))  # a table of slices (#94)
    return Dataset(
        id=dataset_id,
        key_field=str(definition["key"]),
        scheme=Scheme(tuple(Field(**each) for each in fields), str(definition["time_zone"])),
        shape=None if shape is None else tuple(shape),
        fingerprint_exclude=tuple(str(each) for each in cast(list[object], definition.get("fingerprint_exclude", []))),
        allows_empty=bool(definition["allow_empty"]),
        package_version_id=package_version_id,
        row_field=None if table is None else str(table["field"]),
        row_names=() if table is None else tuple(str(row["name"]) for row in table["rows"]),
        is_pushed=definition.get("event_kind") in ("full", "trigger"),
    )


def change_kind(definition: dict[str, object]) -> str | None:
    """How the dataset's change is found, as its definition says: "full", "cursor" or "events"."""
    change = cast(dict[str, object] | None, definition["change"])
    return None if change is None else str(change["kind"])


@dataclass(frozen=True)
class FlowDataset:
    """A plan task's flow's dataset: its catalog entry, and its definition at the task's package version; both names."""

    dataset_id: UUID
    definition: dict[str, object]
    package_version_id: UUID
    flow: str
    dataset: str


# The flow's definition at the task's version names its dataset by its full name, in its package.
_FLOW_DATASET = """
    SELECT dataset.id AS dataset_id, definition.definition, version.id AS package_version_id, flow.name AS flow,
        dataset.name AS dataset
    FROM fcon.catalog_entry AS flow
    JOIN fcon.package_version AS version
        ON version.tenant_id = flow.tenant_id AND version.package = flow.package AND version.version = %(version)s
    JOIN fcon.catalog_definition AS flow_definition
        ON flow_definition.tenant_id = version.tenant_id AND flow_definition.package_version_id = version.id
            AND flow_definition.entry_id = flow.id
    JOIN fcon.catalog_entry AS dataset
        ON dataset.tenant_id = flow.tenant_id AND dataset.kind = 'dataset'
            AND dataset.name = flow_definition.definition ->> 'dataset'
    JOIN fcon.catalog_definition AS definition
        ON definition.tenant_id = version.tenant_id AND definition.package_version_id = version.id
            AND definition.entry_id = dataset.id
    WHERE flow.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s
        AND flow_definition.tenant_id = %(tenant_id)s AND dataset.tenant_id = %(tenant_id)s
        AND definition.tenant_id = %(tenant_id)s AND flow.id = %(flow_id)s
"""


def flow_dataset_of(tx: Transaction, claimed: ClaimedTask) -> FlowDataset:
    """The claimed plan task's flow's dataset, with its definition at the task's version."""
    params = {"flow_id": claimed.flow_id, "version": claimed.package_version}
    found = tx.fetch_one(FlowDataset, _FLOW_DATASET, params)
    assert found is not None  # noqa: S101 - a task's flow and version are in its tenant's catalog, with its dataset
    return found


@dataclass(frozen=True)
class _SliceValues:
    """A slice's values."""

    values: dict[str, Any]


_DATASET_SLICES = 'SELECT "values" FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s'


def comparison_slices(tx: Transaction, dataset_id: UUID, definition: dict[str, object]) -> list[Values]:
    """Every slice a comparison through the dataset's whole slice covers: the whole slice first, then each other.

    Each slice the dataset has, and each bucket of a split by its key's hash, had or not
    (several-triggers, decision 3). A slice found for the first time later gets a changes-only version.
    """
    fields = cast(list[dict[str, Any]], definition["partition"])  # Any: as the catalog wrote them
    buckets: list[Values] = []
    if fields and all(each.get("buckets") for each in fields):
        names = [str(each["name"]) for each in fields]
        counts = [range(int(each["buckets"])) for each in fields]
        buckets = [dict(zip(names, values, strict=True)) for values in product(*counts)]
    had = [each.values for each in tx.fetch_all(_SliceValues, _DATASET_SLICES, {"dataset_id": dataset_id})]
    every = {values_key(values): values for values in [{}, *buckets, *had]}
    return list(every.values())
