"""Switching a package to an installed version (package-switch, design decisions 1, 5 and 7; spec: package-switch).

`switch` is the API's switch route's service: for an operator or above, it locks the version
asked for and the package's state row (made at the package's first switch), runs the switch-on
checks (`switch_readiness`), naming every one that fails, and writes the row at the version it read: switching to the
version, from when it was asked, no start failed yet. A worker takes it live once it has started
the version (`going_live`). A new switch replaces one in progress; a switch to the version on
cancels one; one to the version already on its way changes nothing. A page's form names the state
row's version it read, and is refused once someone else moved it
(packages-flows-workers-pages, design decision 2). `cancel_switch` ends a switch in progress or failed; `restart_switch` starts a failed
one again, checking the version again. `list_packages` shows each package, for a viewer. Each is
audited through the state row's writes (who, the package, from which version to which), with the
caller's reason; a refusal too. One `fcon.registry` line each.
"""

import logging
from dataclasses import dataclass, replace
from typing import Literal
from uuid import UUID

from fcon_server.registry.install_refusals import Reason, VersionActionRefusedError
from fcon_server.registry.switch_readiness import AskedVersion, Problem, problems_of
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.tables import PACKAGE_STATE, PUBLISHED_VERSION
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require
from fcon_server.worker.listing import GONE_AFTER

logger = logging.getLogger("fcon.registry")

NONE, SWITCHING, FAILED = "none", "switching", "failed"
type SwitchState = Literal["none", "switching", "failed"]


@dataclass(frozen=True)
class PackageShown:
    """A package as `fcon packages` and `fcon switch` show it.

    `live` and `checksum` are the switched-on version's (None before a first switch takes
    effect); `target`, the version of a switch in progress or failed; `live_withdrawn`, whether
    the switched-on version was withdrawn since. `already` when the version asked for was on;
    `waiting_for_worker` while a switch is in progress and no worker of the tenant is running.
    """

    package: str
    live: str | None
    checksum: str | None
    target: str | None
    state: SwitchState
    failed_starts: int
    last_error: str | None
    live_withdrawn: bool
    already: bool = False
    waiting_for_worker: bool = False


@dataclass(frozen=True)
class _State:
    """A package's state row, locked, with its switched-on version's number."""

    id: UUID
    live_version_id: UUID | None
    live: str | None
    target_version_id: UUID | None
    state: str
    row_version: int


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


@dataclass(frozen=True)
class _Count:
    """A count."""

    count: int


_LOCKED_VERSION = """
    SELECT version.id, version.package_id, package.name AS package, version.version, version.state,
        version.installed_at, version.first_served_at
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s
        AND package.name = %(package)s AND version.version = %(version)s
    FOR UPDATE OF version
"""
_PACKAGE = "SELECT id FROM fcon.package WHERE tenant_id = %(tenant_id)s AND name = %(package)s"
_LOCKED_STATE = """
    SELECT state.id, state.live_version_id, live.version AS live, state.target_version_id, state.state,
        state.row_version
    FROM fcon.package_state AS state
    LEFT JOIN fcon.published_version AS live ON live.tenant_id = %(tenant_id)s AND live.id = state.live_version_id
    WHERE state.tenant_id = %(tenant_id)s AND state.package_id = %(package_id)s
    FOR UPDATE OF state
"""
_LISTED = """
    SELECT package.name AS package, live.version AS live, live.checksum, target.version AS target,
        coalesce(state.state, 'none') AS state, coalesce(state.failed_starts, 0) AS failed_starts,
        state.last_error, coalesce(live.state = 'withdrawn', false) AS live_withdrawn
    FROM fcon.package AS package
    LEFT JOIN fcon.package_state AS state ON state.tenant_id = %(tenant_id)s AND state.package_id = package.id
    LEFT JOIN fcon.published_version AS live ON live.tenant_id = %(tenant_id)s AND live.id = state.live_version_id
    LEFT JOIN fcon.published_version AS target
        ON target.tenant_id = %(tenant_id)s AND target.id = state.target_version_id
    WHERE package.tenant_id = %(tenant_id)s
"""
_ALL = _LISTED + ' ORDER BY package.name COLLATE "und-x-icu"'
_ONE = _LISTED + " AND package.name = %(package)s"
_LIVE_WORKERS = """
    SELECT count(*) AS count FROM fcon.worker
    WHERE tenant_id = %(tenant_id)s AND stopped_at IS NULL AND last_heard_at >= statement_timestamp() - %(gone_after)s
"""


def _refused(reason: Reason, problem: str, fix: str) -> VersionActionRefusedError:
    """A switch, cancel or restart refused."""
    return VersionActionRefusedError("switch", reason, problem, fix)


def _refuse_unready(problems: list[Problem]) -> None:
    """Refuses a switch to a version failing any switch-on check, naming each one and its fix."""
    if problems:
        raise _refused(
            "not-ready", "; ".join(each.problem for each in problems), " ".join(each.fix for each in problems)
        )


def _not_failed(package: str) -> VersionActionRefusedError:
    """The refusal of restarting a switch that has not failed."""
    return _refused("not-failed", f"the switch of {package} has not failed", "fcon packages shows each package.")


def _locked_version(tx: Transaction, package: str, version: str) -> AskedVersion:
    """The version asked for, locked; refuses one the registry does not hold published."""
    row = tx.fetch_one(AskedVersion, _LOCKED_VERSION, {"package": package, "version": version})
    if row is None or row.state == "incomplete":
        raise _refused("not-found", f"{package} {version} is not published here", "Check the version's number.")
    return row


def _locked_state(tx: Transaction, package_id: UUID) -> _State:
    """The package's state row, made at its first switch, locked."""
    tx.insert_if_absent(PACKAGE_STATE, {"package_id": package_id, "state": NONE})
    state = tx.fetch_one(_State, _LOCKED_STATE, {"package_id": package_id})
    assert state is not None  # noqa: S101 - just made, or there already
    return state


def _locked_state_of(tx: Transaction, package: str) -> _State:
    """The state row of the package named, locked; refuses a package the registry does not hold."""
    found = tx.fetch_one(_Id, _PACKAGE, {"package": package})
    if found is None:
        raise _refused("not-found", f"{package} is not published here", "Check the package's name.")
    return _locked_state(tx, found.id)


def _shown(tx: Transaction, package: str, *, already: bool = False) -> PackageShown:
    """The package as it is now in `tx`, saying whether a switch in progress waits for a worker."""
    shown = tx.fetch_one(PackageShown, _ONE, {"package": package})
    assert shown is not None  # noqa: S101 - its state row was just locked
    waiting = False
    if shown.state == SWITCHING:
        live = tx.fetch_one(_Count, _LIVE_WORKERS, {"gone_after": GONE_AFTER})
        waiting = live is not None and live.count == 0
    return replace(shown, already=already, waiting_for_worker=waiting)


def _switching_to(tx: Transaction, state: _State, version_id: UUID) -> None:
    """Writes the state row, at the version read, as switching to `version_id` from now, no start failed."""
    values = {
        "target_version_id": version_id,
        "state": SWITCHING,
        "started_at": tx.now(),
        "failed_starts": 0,
        "last_error": None,
    }
    tx.update(PACKAGE_STATE, {"id": state.id}, values, state.row_version)


def _no_switch(tx: Transaction, state: _State) -> None:
    """Writes the state row, at the version read, with no switch in progress."""
    values = {"target_version_id": None, "state": NONE, "started_at": None, "failed_starts": 0, "last_error": None}
    tx.update(PACKAGE_STATE, {"id": state.id}, values, state.row_version)


def _existing_state(tx: Transaction, package_id: UUID) -> _State | None:
    """The package's state row, locked, when it has one: a package never switched has none."""
    return tx.fetch_one(_State, _LOCKED_STATE, {"package_id": package_id})


def cancel_switch_to(tx: Transaction, package_id: UUID, version_id: UUID) -> bool:
    """Cancels the package's switch to `version_id` in `tx`, if one is in progress or failed; whether it did.

    For withdrawing or uninstalling the target of a switch (#64 round 1), which lock the version first.
    """
    state = _existing_state(tx, package_id)
    if state is None or state.target_version_id != version_id:
        return False
    _no_switch(tx, state)
    return True


def is_switched_on(tx: Transaction, package_id: UUID, version_id: UUID) -> bool:
    """Whether `version_id` is the package's switched-on version, its state row locked in `tx`."""
    state = _existing_state(tx, package_id)
    return state is not None and state.live_version_id == version_id


def _audit_refusal(store: Store, caller: Caller, named: str, refused: VersionActionRefusedError) -> None:
    """Audits and logs a refused switch, cancel or restart, in a transaction of its own."""
    with store.transaction(caller.context) as tx:
        tx.refuse(PUBLISHED_VERSION, named, f"switch refused: {refused.problem}")
    logger.warning(
        "tenant %s: switch of %s refused: %s; request %s",
        caller.context.tenant_id,
        named,
        refused.problem,
        caller.context.request_id,
    )


def _log(caller: Caller, what: str, shown: PackageShown) -> None:
    """Logs one line for a switch, cancel or restart done."""
    logger.info(
        "tenant %s: %s of %s from %s to %s; request %s",
        caller.context.tenant_id,
        what,
        shown.package,
        shown.live or "none",
        shown.target or shown.live or "none",
        caller.context.request_id,
    )


def _refuse_moved(state: _State, read_version: int | None) -> None:
    """Refuses to act on a state row someone else wrote since it was read at `read_version`; None acts on what is there.

    A package never switched is read at 0; `_locked_state` has just made its row, at 1.
    """
    if read_version is not None and state.row_version != max(read_version, 1):
        raise ChangedBySomeoneElseError


def _switched(tx: Transaction, package: str, version: str, read_version: int | None) -> PackageShown:
    """Switches the package to the version in `tx`; raises the refusal of every check it fails."""
    row = _locked_version(tx, package, version)
    state = _locked_state(tx, row.package_id)
    is_on = state.live_version_id == row.id
    is_on_its_way = state.state == SWITCHING and state.target_version_id == row.id
    if is_on_its_way or (is_on and state.state == NONE):
        return _shown(tx, package, already=is_on)
    _refuse_moved(state, read_version)
    if is_on:
        _no_switch(tx, state)
        return _shown(tx, package, already=True)
    _refuse_unready(problems_of(tx, row, state.live))
    _switching_to(tx, state, row.id)
    return _shown(tx, package)


def switch(
    store: Store, caller: Caller, package: str, version: str, *, read_version: int | None = None
) -> PackageShown:
    """Switches the package to the installed version, for an operator or above; a worker then takes it live.

    A switch to the version already on its way is left as it is, its failed starts still counted.
    `read_version` is the package's state row's version as a page read it, 0 before its first
    switch. Raises `NotAllowedError` (audited), `VersionActionRefusedError` (audited) for a version
    not published here or failing a switch-on check, naming every check it fails, and
    `ChangedBySomeoneElseError` for a package changed since it was read.
    """
    require(store, caller, Action.SWITCH_VERSIONS)
    try:
        with store.transaction(caller.context) as tx:
            shown = _switched(tx, package, version, read_version)
    except VersionActionRefusedError as refused:
        _audit_refusal(store, caller, f"{package}/{version}", refused)
        raise
    _log(caller, "already on, no switch" if shown.already else "switch", shown)
    return shown


def cancel_switch(store: Store, caller: Caller, package: str, *, read_version: int | None = None) -> PackageShown:
    """Cancels the package's switch in progress or failed, for an operator or above; the version on stays on.

    Raises `NotAllowedError` (audited), `VersionActionRefusedError` (audited) for a package with
    no switch in progress, and `ChangedBySomeoneElseError` for one changed since it was read, at
    `read_version`, as `switch` does.
    """
    require(store, caller, Action.SWITCH_VERSIONS)
    try:
        with store.transaction(caller.context) as tx:
            state = _locked_state_of(tx, package)
            if state.state == NONE:
                raise _refused("no-switch", f"{package} has no switch in progress", "fcon packages shows each package.")
            _refuse_moved(state, read_version)
            _no_switch(tx, state)
            shown = _shown(tx, package)
    except VersionActionRefusedError as refused:
        _audit_refusal(store, caller, package, refused)
        raise
    _log(caller, "switch cancelled", shown)
    return shown


def _restarted(tx: Transaction, package: str) -> PackageShown:
    """Starts the package's failed switch again in `tx`, its version checked again.

    The version is locked before the state row, in the order every switch and withdrawal locks them.
    """
    shown = tx.fetch_one(PackageShown, _ONE, {"package": package})
    if shown is None or shown.state != FAILED or shown.target is None:
        raise _not_failed(package)
    row = _locked_version(tx, package, shown.target)
    state = _locked_state(tx, row.package_id)
    if state.state != FAILED or state.target_version_id != row.id:
        raise _not_failed(package)
    _refuse_unready(problems_of(tx, row, state.live))
    _switching_to(tx, state, row.id)
    return _shown(tx, package)


def restart_switch(store: Store, caller: Caller, package: str) -> PackageShown:
    """Starts the package's failed switch again, for an operator or above, its count of failed starts back to 0.

    Raises `NotAllowedError` (audited), and `VersionActionRefusedError` (audited) for a switch that
    has not failed, or a version that now fails a switch-on check.
    """
    require(store, caller, Action.SWITCH_VERSIONS)
    try:
        with store.transaction(caller.context) as tx:
            shown = _restarted(tx, package)
    except VersionActionRefusedError as refused:
        _audit_refusal(store, caller, package, refused)
        raise
    _log(caller, "switch restarted", shown)
    return shown


def list_packages(store: Store, caller: Caller) -> list[PackageShown]:
    """Every package of the registry, sorted by name, with its switched-on version and switch; for a viewer."""
    require(store, caller, Action.SEE_PACKAGES)
    with store.transaction(caller.context) as tx:
        return tx.fetch_all(PackageShown, _ALL)
