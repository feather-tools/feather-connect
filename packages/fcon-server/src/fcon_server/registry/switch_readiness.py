"""The switch-on checks of a version (package-switch, design decision 5): what stops a package switching to it.

`problems_of` runs every check and names each one that fails, with what to do and where: the
version installed and not withdrawn; not older than the version on, unless it has served here; a
value for each setting and secret its connections need; no switched-on flow left waiting for
another package's flow that is off or gone (R2.20); and no pushed dataset whose source could fetch
by key left without `fetch` (`fcon_server.catalog.fetch_kept`), going back said apart. `fcon_server.registry.switching` runs it on
locked rows; the confirmation of a switch (`fcon_server.registry.switch_preview`), on rows as
they are.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from fcon_server.catalog.fetch_kept import GO_BACK_FIX, KEEP_FETCH, fetch_taken_away, taken_away
from fcon_server.catalog.waiting import flows_in_code, flows_of_version, unready
from fcon_server.registry.switch_checks import (
    missing_values,
    needed_values,
    never_served,
    sides_not_ready,
    slices_with_parent,
)
from fcon_server.registry.version_order import is_older
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class AskedVersion:
    """A published version a switch asks for, with its package."""

    id: UUID
    package_id: UUID
    package: str
    version: str
    state: str
    installed_at: datetime | None
    first_served_at: datetime | None


@dataclass(frozen=True)
class Problem:
    """One switch-on check that failed: what is wrong, and what to do, as the command line says it.

    `connection`, or `flow` (one in the code now), is where it is fixed, when it is on one of them;
    `is_command` when what to do is a command, which a page says its own way.
    """

    problem: str
    fix: str
    connection: str | None = None
    flow: str | None = None
    is_command: bool = False


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


@dataclass(frozen=True)
class _Named:
    """A catalog item a version declares: its name and definition."""

    name: str
    definition: dict[str, Any]


@dataclass(frozen=True)
class _Pair:
    """A connection and one of its settings that has a value, with it; or a secret, with the addresses it was saved for."""

    connection: str
    name: str
    value: str | None


ASKED_VERSION: LiteralString = """
    SELECT version.id, version.package_id, package.name AS package, version.version, version.state,
        version.installed_at, version.first_served_at
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s
        AND package.name = %(package)s AND version.version = %(version)s
"""
# The version's kept definitions in the catalog (`fcon_server.catalog.recording.keep_definitions`).
_KEPT_VERSION = """
    SELECT id FROM fcon.package_version WHERE tenant_id = %(tenant_id)s AND package = %(package)s AND version = %(version)s
"""
_CONNECTED = """
    SELECT d.name, d.definition FROM fcon.catalog_definition AS d
    JOIN fcon.catalog_entry AS e ON e.tenant_id = d.tenant_id AND e.id = d.entry_id
    WHERE d.tenant_id = %(tenant_id)s AND e.tenant_id = %(tenant_id)s AND d.package_version_id = %(version_id)s
        AND e.kind IN ('dataset', 'route')
    ORDER BY d.name
"""
SLICES_WITH_PARENT_FIX = (
    "Publish a new version whose route updates by key, or leaves out the parent: a child left out of a slice's "
    "replacement would be removed from the destination."
)
_SETTINGS = "SELECT connection, setting AS name, value FROM fcon.connection_setting WHERE tenant_id = %(tenant_id)s AND value IS NOT NULL"
_SECRETS = "SELECT connection, secret AS name, addresses_fingerprint AS value FROM fcon.connection_secret WHERE tenant_id = %(tenant_id)s"


def _value_problems(tx: Transaction, version_id: UUID) -> list[Problem]:
    """A problem for each setting or secret the version's connections need with no value in the environment, or none they can use."""
    entries = [(each.name, each.definition) for each in tx.fetch_all(_Named, _CONNECTED, {"version_id": version_id})]
    settings = {(each.connection, each.name): each.value or "" for each in tx.fetch_all(_Pair, _SETTINGS)}
    secrets = {(each.connection, each.name): each.value for each in tx.fetch_all(_Pair, _SECRETS)}
    missing = missing_values(needed_values(entries), settings=settings, secrets=secrets)
    missing += sides_not_ready(entries, settings=settings, secrets=secrets)
    return [
        Problem(
            each.problem(),
            f"Set it: fcon connections {'set-secret' if each.is_secret else 'set'} {each.connection} {each.name}.",
            connection=each.connection,
            is_command=True,
        )
        for each in missing
    ]


def _slices_problems(tx: Transaction, version_id: UUID) -> list[Problem]:
    """A problem for each route of the version that replaces whole slices and waits for a parent (#202 item 12)."""
    entries = [(each.name, each.definition) for each in tx.fetch_all(_Named, _CONNECTED, {"version_id": version_id})]
    return [
        Problem(f"the route {name} replaces whole slices and waits for a parent", SLICES_WITH_PARENT_FIX)
        for name in slices_with_parent(entries)
    ]


def _waiting_problems(tx: Transaction, package: str, version_id: UUID) -> list[Problem]:
    """A problem for each switched-on flow the switch would leave waiting for another package's flow that is off or gone (R2.20)."""
    now = flows_in_code(tx)
    coming = flows_of_version(tx, version_id)
    in_code, names = {each.name for each in now}, {each.name for each in coming}
    after = [each for each in now if each.package != package] + coming
    gone = [each for each in now if each.package == package and each.name not in names]
    found = [each for each in unready(after, gone) if package in (each.waiting.package, each.producer.package)]
    return [
        Problem(
            each.problem(),
            f"Switch {each.waiting.name} off first, or switch {each.producer.name} on."
            if not each.is_gone
            else f"Switch {each.waiting.name} off first, or keep {each.producer.name} in the new version.",
            flow=fixed_on
            if (fixed_on := each.waiting.name if each.is_gone else each.producer.name) in in_code
            else None,
        )
        for each in found
    ]


def _fetch_problems(tx: Transaction, row: AskedVersion, live: str | None, version_id: UUID) -> list[Problem]:
    """A problem for each pushed dataset whose source the version leaves without `fetch`; going back, its own fix."""
    fix = GO_BACK_FIX if live is not None and is_older(row.version, live) else KEEP_FETCH
    return [Problem(taken_away(dataset), fix) for dataset in fetch_taken_away(tx, version_id)]


def problems_of(tx: Transaction, row: AskedVersion, live: str | None) -> list[Problem]:
    """Every switch-on check the version fails (design decision 5); none when it may be switched on.

    The environment's require-signed check (#69) joins this list.
    """
    named = f"{row.package} {row.version}"
    problems: list[Problem] = []
    kept = tx.fetch_one(_Id, _KEPT_VERSION, {"package": row.package, "version": row.version})
    if row.installed_at is None or kept is None:
        problems.append(
            Problem(f"{named} is not installed", f"Install it first: fcon install {named}.", is_command=True)
        )
    if row.state == "withdrawn":
        problems.append(
            Problem(f"{named} is withdrawn", "Publish a new version with the fix, install it, then switch to that.")
        )
    if never_served(row.version, live=live, has_served=row.first_served_at is not None):
        problems.append(
            Problem(
                f"{named} is older than {live} and has never served here",
                "Go back only to a version that served, or publish the fix as a new version.",
            )
        )
    if kept is not None:
        problems += _value_problems(tx, kept.id) + _waiting_problems(tx, row.package, kept.id)
        problems += _slices_problems(tx, kept.id)
        problems += _fetch_problems(tx, row, live, kept.id)
    return problems
