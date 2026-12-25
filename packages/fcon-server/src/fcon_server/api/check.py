"""Checking a project against an environment (server-commands, design decision 6): for `fcon check --env`.

The command line sends what the project declares (its catalog, as `fcon build` writes it) and,
for each dataset and route, the names of the settings the project's `fcon.toml` gives values.
The server answers what only it can know, as findings in the project commands' form:
`setting-without-value`, an error, for a setting a source or destination declares with no
default (its schema's `required`), no value in the project, and no operator's value there. The
command line adds them to the offline findings, in one report.

Names shared with another package need no check here: recording accepts only names prefixed
with the package's own (R2.6), and a package's own duplicates are found offline.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from fcon_server.api.environment import Environment
from fcon_server.catalog.definitions import Definition, PackageDefinitions
from fcon_server.catalog.known_settings import Kind
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

ERROR = "error"
_CONNECTOR = {Kind.DATASET: "source", Kind.ROUTE: "destination"}  # where an item keeps its connector


@dataclass(frozen=True)
class CheckFinding:
    """One thing the check found, as the project commands spell a finding."""

    level: str
    code: str
    where: str
    message: str
    fix: str


@dataclass(frozen=True)
class ProjectToCheck:
    """What the project declares, and the names of the settings its `fcon.toml` gives values, by full name."""

    definitions: PackageDefinitions
    project_settings: Mapping[str, frozenset[str]]


@dataclass(frozen=True)
class _Set:
    """A setting an operator gave a value, of the entry `name`."""

    name: str
    setting: str


_SET = """
    SELECT e.name, s.setting
    FROM fcon.operator_setting s
    JOIN fcon.catalog_entry e ON e.tenant_id = s.tenant_id AND e.id = s.entry_id
    WHERE s.tenant_id = %(tenant_id)s AND e.tenant_id = %(tenant_id)s
        AND e.name = ANY(%(names)s) AND s.value IS NOT NULL
"""


def _required(definition: Definition) -> tuple[str, list[str]]:
    """The settings schema's title and the settings it requires, of the item's source or destination."""
    connector = definition.body.get(_CONNECTOR.get(definition.kind, ""))
    schema = cast(dict[str, object], connector).get("settings_schema") if isinstance(connector, dict) else None
    if not isinstance(schema, dict):
        return "", []
    schema = cast(dict[str, object], schema)
    required = schema.get("required")
    names = [str(each) for each in cast(list[object], required)] if isinstance(required, list) else []
    return str(schema.get("title", definition.name)), names


def _without_value(tx: Transaction, project: ProjectToCheck, environment: str) -> list[CheckFinding]:
    """A finding for each required setting with no value in the project and no operator's value in the environment."""
    names = [each.name for each in project.definitions.definitions]
    operators = {(each.name, each.setting) for each in tx.fetch_all(_Set, _SET, {"names": names})}
    findings: list[CheckFinding] = []
    for definition in project.definitions.definitions:
        title, required = _required(definition)
        given = project.project_settings.get(definition.name, frozenset())
        findings += [
            CheckFinding(
                ERROR,
                "setting-without-value",
                f"{title}.{setting}",
                f"{setting} has no value on {environment}",
                f"Give it a default in the code or a value in fcon.toml, or ask an operator of {environment} to set it.",
            )
            for setting in required
            if setting not in given and (definition.name, setting) not in operators
        ]
    return findings


def check_project(
    store: Store, caller: Caller, environment: Environment, project: ProjectToCheck
) -> list[CheckFinding]:
    """What the environment finds wrong with the project, for an operator: settings without a value."""
    require(store, caller, Action.CHECK_PROJECT)
    with store.transaction(caller.context) as tx:
        return _without_value(tx, project, environment.name)
