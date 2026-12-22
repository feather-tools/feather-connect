"""Flows that wait for another package's data (R2.20; package-switch, design decision 5).

A flow *produces* its dataset and may *wait for* other datasets (its `ready` item, `fcon_sdk.catalog`).
A switched-on flow waiting for another package's dataset needs a flow producing it to be on.
`unready` finds each one left waiting, from the flows as they would be after a change and the
flows the change takes away; `flows_in_code` and `flows_of_version` read them from the catalog.
Called by the package switch (`fcon_server.registry.switching`) and when one flow is switched on
(`fcon_server.catalog.operator_settings`). A package's own flows are left to its developer, who
switches them together.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class FlowFacts:
    """What the rule needs of one flow: its name, package, whether it is on, the dataset it produces, those it waits for."""

    name: str
    package: str
    is_on: bool
    produces: str | None
    waits_for: tuple[str, ...]

    @classmethod
    def of(cls, name: str, package: str, is_on: bool, definition: Mapping[str, Any]) -> FlowFacts:
        """The facts of a flow from its definition, as the catalog keeps it."""
        ready = cast(Mapping[str, Any], definition.get("ready") or {})
        waited = cast(list[Mapping[str, Any]], ready.get("datasets", []))
        produces = definition.get("dataset")
        return cls(
            name,
            package,
            is_on,
            None if produces is None else str(produces),
            tuple(str(each["dataset"]) for each in waited),
        )


@dataclass(frozen=True)
class Unready:
    """A switched-on flow left waiting for `producer`'s data: `producer` is off, or gone with the change."""

    waiting: FlowFacts
    producer: FlowFacts
    is_gone: bool

    def problem(self) -> str:
        """What is wrong, naming both flows."""
        why = "which the new version no longer has" if self.is_gone else "which is off"
        return f"{self.waiting.name} waits for the data of {self.producer.name}, {why}"


def _unready_wait(
    waiting: FlowFacts, dataset: str, after: Sequence[FlowFacts], gone: Sequence[FlowFacts]
) -> Unready | None:
    """Why `waiting` can't have `dataset`, when another package's flow produces it and none of them is on."""
    producers = [each for each in after if each.produces == dataset and each.package != waiting.package]
    if producers:
        return None if any(each.is_on for each in producers) else Unready(waiting, producers[0], is_gone=False)
    dropped = [each for each in gone if each.produces == dataset and each.package != waiting.package]
    return Unready(waiting, dropped[0], is_gone=True) if dropped else None


def unready(after: Sequence[FlowFacts], gone: Sequence[FlowFacts]) -> list[Unready]:
    """Each switched-on flow of `after` waiting for another package's dataset whose producing flows are all off or `gone`."""
    found: list[Unready] = []
    for waiting in after:
        if waiting.is_on:
            found += [each for dataset in waiting.waits_for if (each := _unready_wait(waiting, dataset, after, gone))]
    return found


@dataclass(frozen=True)
class _Flow:
    """A flow as the queries read it: its name, package, whether it is on, its definition."""

    name: str
    package: str
    is_on: bool
    definition: dict[str, Any]


# A flow's `on` in force: the operator's, else the code's, else off (`known_settings`).
_FLOWS = """
    SELECT d.name, e.package, d.definition,
        coalesce(o.value, d.definition -> 'settings' ->> 'on', 'off') = 'on' AS is_on
    FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d ON d.tenant_id = e.tenant_id AND d.entry_id = e.id
    LEFT JOIN fcon.operator_setting o
        ON o.tenant_id = %(tenant_id)s AND o.entry_id = e.id AND o.setting = 'on' AND o.value IS NOT NULL
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.kind = 'flow'
"""
_IN_CODE = _FLOWS + " AND e.is_in_code AND d.package_version_id = e.package_version_id"
_OF_VERSION = _FLOWS + " AND d.package_version_id = %(version_id)s"


def flows_in_code(tx: Transaction) -> list[FlowFacts]:
    """Every flow of the tenant's switched-on code, as it is now."""
    return [FlowFacts.of(row.name, row.package, row.is_on, row.definition) for row in tx.fetch_all(_Flow, _IN_CODE)]


def flows_of_version(tx: Transaction, version_id: UUID) -> list[FlowFacts]:
    """Every flow a kept package version declares, under its name there, each on or off as its entry is now."""
    found = tx.fetch_all(_Flow, _OF_VERSION, {"version_id": version_id})
    return [FlowFacts.of(row.name, row.package, row.is_on, row.definition) for row in found]
