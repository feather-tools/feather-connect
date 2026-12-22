"""Installing a published version (package-install, design decisions 2, 3, 5 and 6; spec: package-install).

`install` is the API's install route's service: for an operator or above, it takes the version
named, or the newest one not withdrawn (`version_order`; trial versions only when asked for),
locks it, and, unless it is installed or being installed already, marks it installing and
queues one install request for any worker to claim (`fcon_server.worker.installs`). The
version's row, audited, names its checksum and publisher. `wait_for_install` then waits a
bounded time, finishing the request once a worker has answered. `finish_install`, called by the
route and by the sweeper, whoever comes first, checks the worker's answer in the server
(`load_answers`, and no name another package's) and keeps its definitions in the catalog in the
same transaction as the version becomes installed (`fcon_server.catalog.recording`), or marks it
refused with the check that failed; the catalog's entries move to them only when a switch to the
version takes effect (package-switch, design decision 4). The server never imports package code.
One `fcon.registry` line per install asked, finished or refused.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal
from uuid import UUID

from fcon_server.catalog.recording import (
    ChangedDefinitionsError,
    KindChangedError,
    RenameAcrossKindsError,
    SharedWebhookSecretError,
    keep_definitions,
)
from fcon_server.catalog.sign_ins import SignInConflictError, SignInDeclarationError
from fcon_server.registry.install_refusals import InstallRefusedError, VersionActionRefusedError
from fcon_server.registry.load_answers import read_answer
from fcon_server.registry.version_order import newest
from fcon_server.store.context import Context
from fcon_server.store.tables import INSTALL_REQUEST, PUBLISHED_VERSION
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require
from fcon_server.worker.listing import GONE_AFTER

logger = logging.getLogger("fcon.registry")

WAIT_S = 45.0  # how long the install route waits for the outcome: below the command's 60-second read (decision 5)
POLL_S = 0.5
INSTALLING, INSTALLED, REFUSED, WITHDRAWN = "installing", "installed", "refused", "withdrawn"
_FIX_THE_CODE = "Fix the package's code so fcon build passes, then publish a new version."

type State = Literal["installing", "installed", "refused"]


@dataclass(frozen=True)
class InstallAsked:
    """An install as asked: the package, its version (None for the newest), and whether a trial version may be chosen."""

    package: str
    version: str | None = None
    trial: bool = False


@dataclass(frozen=True)
class Refusal:
    """Why a version was refused: the check, what is wrong, and the fix."""

    check: str
    problem: str
    fix: str


@dataclass(frozen=True)
class InstallShown:
    """What the install command says: the version, its checksum and publisher, its state, and how it got there.

    `chosen` when no version was named; `already` when it was installed before this asked;
    `waiting_for_worker` while it is installing and no worker of the tenant is running.
    """

    package: str
    version: str
    checksum: str
    published_by: str
    state: State
    chosen: bool = False
    already: bool = False
    waiting_for_worker: bool = False
    refusal: Refusal | None = None


@dataclass(frozen=True)
class _Version:
    """A version's row, with its package's name, as installing reads it."""

    id: UUID
    package: str
    version: str
    checksum: str
    state: str
    installed_at: datetime | None
    published_by: str
    row_version: int


@dataclass(frozen=True)
class _Candidate:
    """A version an install without a version may choose."""

    version: str


@dataclass(frozen=True)
class _Count:
    """A count."""

    count: int


@dataclass(frozen=True)
class _Refusal:
    """The refusal a request recorded, if any."""

    refused_check: str | None
    refused_problem: str | None
    refused_fix: str | None


@dataclass(frozen=True)
class _Answered:
    """An answered request, locked, with its version."""

    id: UUID
    row_version: int
    answer: bytes | None
    refused_check: str | None
    refused_problem: str | None
    refused_fix: str | None
    version_id: UUID


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


@dataclass(frozen=True)
class _Name:
    """A catalog entry's name."""

    name: str


_SELECT_VERSION = """
    SELECT version.id, package.name AS package, version.version, version.checksum, version.state,
        version.installed_at, version.created_by AS published_by, version.row_version
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s
"""
_NAMED_VERSION = _SELECT_VERSION + " AND package.name = %(package)s AND version.version = %(version)s"
_LOCKED_VERSION = _NAMED_VERSION + " FOR UPDATE OF version"
_VERSION_BY_ID = _SELECT_VERSION + " AND version.id = %(id)s"
_LOCKED_VERSION_BY_ID = _VERSION_BY_ID + " FOR UPDATE OF version"
# The versions an install without a version chooses from: neither incomplete nor withdrawn.
_CANDIDATES = """
    SELECT version.version FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s AND package.name = %(package)s
        AND version.state NOT IN ('incomplete', 'withdrawn')
"""
_LIVE_WORKERS = """
    SELECT count(*) AS count FROM fcon.worker
    WHERE tenant_id = %(tenant_id)s AND stopped_at IS NULL AND last_heard_at >= statement_timestamp() - %(gone_after)s
"""
_LATEST_REFUSAL = """
    SELECT refused_check, refused_problem, refused_fix FROM fcon.install_request
    WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s
    ORDER BY created_at DESC, id DESC LIMIT 1
"""
_ANSWERED_OF_VERSION = """
    SELECT id FROM fcon.install_request
    WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s AND state <> 'done' AND state = 'answered'
"""
_LOCKED_ANSWERED = """
    SELECT id, row_version, answer, refused_check, refused_problem, refused_fix, version_id
    FROM fcon.install_request
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'answered'
    FOR UPDATE
"""
# A name the version declares that the catalog holds for another package (#64 round 1).
_NAME_OF_ANOTHER = """
    SELECT name FROM fcon.catalog_entry
    WHERE tenant_id = %(tenant_id)s AND name = ANY(%(names)s::text[]) AND package <> %(package)s
    ORDER BY name LIMIT 1
"""


def _not_found(package: str, version: str | None) -> VersionActionRefusedError:
    """The refusal of an install of a version the registry does not hold published."""
    named = package if version is None else f"{package} {version}"
    return VersionActionRefusedError(
        "install", "not-found", f"{named} is not published here", "Publish it first: fcon publish <file> --env <name>."
    )


def _chosen_version(tx: Transaction, asked: InstallAsked) -> str:
    """The newest version of the package not withdrawn, trial versions only when asked for; refuses when there is none."""
    candidates = [each.version for each in tx.fetch_all(_Candidate, _CANDIDATES, {"package": asked.package})]
    chosen = newest(candidates, trial=asked.trial)
    if chosen is not None:
        return chosen
    if candidates:
        raise VersionActionRefusedError(
            "install",
            "not-found",
            f"{asked.package} has only trial versions published",
            f"Name the version, or ask for trial versions: fcon install {asked.package} --trial.",
        )
    raise _not_found(asked.package, None)


def _shown(tx: Transaction, row: _Version, *, chosen: bool, already: bool = False) -> InstallShown:
    """What the install command says of the version, as its row is now."""
    state: State = INSTALLED if row.installed_at is not None else REFUSED if row.state == REFUSED else INSTALLING
    waiting = False
    if state == INSTALLING:
        live = tx.fetch_one(_Count, _LIVE_WORKERS, {"gone_after": GONE_AFTER})
        waiting = live is not None and live.count == 0
    refusal = None
    if state == REFUSED:
        found = tx.fetch_one(_Refusal, _LATEST_REFUSAL, {"version_id": row.id})
        if found is not None and found.refused_check is not None:
            refusal = Refusal(found.refused_check, str(found.refused_problem), str(found.refused_fix))
    return InstallShown(
        row.package, row.version, row.checksum, row.published_by, state, chosen, already, waiting, refusal
    )


def _start(tx: Transaction, row: _Version, *, chosen: bool) -> InstallShown:
    """Marks the version installing and queues its install, unless it is installed or being installed already."""
    if row.state == WITHDRAWN and row.installed_at is None:
        raise VersionActionRefusedError(
            "install",
            "withdrawn",
            f"{row.package} {row.version} is withdrawn",
            "Publish a new version with the fix, then install that.",
        )
    if row.installed_at is not None:
        return _shown(tx, row, chosen=chosen, already=True)
    if row.state != INSTALLING:
        values = {"state": INSTALLING, "refused_because": None}
        version = tx.update(PUBLISHED_VERSION, {"id": row.id}, values, row.row_version)
        tx.insert_if_absent(INSTALL_REQUEST, {"version_id": row.id, "state": "queued"})
        row = replace(row, state=INSTALLING, row_version=version)
    return _shown(tx, row, chosen=chosen)


def _refuse_asked(store: Store, caller: Caller, asked: InstallAsked, refused: VersionActionRefusedError) -> None:
    """Audits and logs a refused install, in a transaction of its own."""
    named = f"{asked.package}/{asked.version or ''}"
    with store.transaction(caller.context) as tx:
        tx.refuse(PUBLISHED_VERSION, named, f"install refused: {refused.problem}")
    logger.warning(
        "tenant %s: install of %s refused: %s; request %s",
        caller.context.tenant_id,
        named,
        refused.problem,
        caller.context.request_id,
    )


def install(store: Store, caller: Caller, asked: InstallAsked) -> InstallShown:
    """Installs the version asked for, for an operator or above, and says where it stands; queues it for a worker.

    Raises `NotAllowedError` (audited) for a caller who may not install, and
    `VersionActionRefusedError` (audited) for a version not published here or withdrawn.
    """
    require(store, caller, Action.INSTALL_VERSIONS)
    try:
        with store.transaction(caller.context) as tx:
            version = asked.version or _chosen_version(tx, asked)
            row = tx.fetch_one(_Version, _LOCKED_VERSION, {"package": asked.package, "version": version})
            if row is None or row.state == "incomplete":
                raise _not_found(asked.package, version)
            shown = _start(tx, row, chosen=asked.version is None)
    except VersionActionRefusedError as refused:
        _refuse_asked(store, caller, asked, refused)
        raise
    logger.info(
        "tenant %s: install of %s %s, checksum %s, published by %s: %s%s; request %s",
        caller.context.tenant_id,
        shown.package,
        shown.version,
        shown.checksum,
        shown.published_by,
        shown.state,
        " (chosen as the newest)" if shown.chosen else "",
        caller.context.request_id,
    )
    return shown


@dataclass(frozen=True)
class Waiting:
    """How long `wait_for_install` waits, and the sleep and clock it uses (a test's own)."""

    wait_s: float = WAIT_S
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic


def wait_for_install(store: Store, caller: Caller, shown: InstallShown, waiting: Waiting = Waiting()) -> InstallShown:
    """The install's state once it is installed or refused, or after `waiting.wait_s`; at once while no worker runs.

    Finishes the version's install whenever a worker has answered it.
    """
    deadline = waiting.clock() + waiting.wait_s
    while shown.state == INSTALLING and not shown.waiting_for_worker and waiting.clock() < deadline:
        waiting.sleep(POLL_S)
        with store.transaction(caller.context) as tx:
            row = tx.fetch_one(_Version, _NAMED_VERSION, {"package": shown.package, "version": shown.version})
            answered = [] if row is None else tx.fetch_all(_Id, _ANSWERED_OF_VERSION, {"version_id": row.id})
        for each in answered:
            finish_install(store, caller.context, each.id)
        with store.transaction(caller.context) as tx:
            row = tx.fetch_one(_Version, _NAMED_VERSION, {"package": shown.package, "version": shown.version})
            if row is None:  # pragma: no cover - a published version's row is never removed
                return shown
            shown = _shown(tx, row, chosen=shown.chosen)
    return shown


def _definitions_of(tx: Transaction, answered: _Answered, row: _Version) -> None:
    """Checks the worker's answer and records its catalog in `tx`; raises `InstallRefusedError` for a refusal."""
    if answered.refused_check is not None:
        check = "environment" if answered.refused_check == "environment" else "load"
        raise InstallRefusedError(check, str(answered.refused_problem), str(answered.refused_fix))
    try:
        definitions = read_answer(answered.answer or b"", row.package, row.version)
    except InstallRefusedError:
        raise
    except Exception:  # an answer is untrusted: one the reading did not foresee refuses, never leaves it installing
        logger.exception("tenant %s: %s %s: reading its answer failed", tx.tenant_id, row.package, row.version)
        raise InstallRefusedError("load", "its answer could not be read", _FIX_THE_CODE) from None
    names = [each.name for each in definitions.definitions]
    taken = tx.fetch_one(_Name, _NAME_OF_ANOTHER, {"names": names, "package": row.package})
    if taken is not None:
        raise InstallRefusedError("load", f"the name {taken.name} belongs to another package", _FIX_THE_CODE)
    try:
        keep_definitions(tx, definitions)
    except (
        ChangedDefinitionsError,
        KindChangedError,
        RenameAcrossKindsError,
        SharedWebhookSecretError,
        SignInDeclarationError,
        SignInConflictError,
    ) as err:
        raise InstallRefusedError("load", f"the catalog can't record it: {err}", _FIX_THE_CODE) from None


def _locked(tx: Transaction, request_id: UUID) -> tuple[_Answered, _Version] | None:
    """The answered request and its version, both locked; None when it is not answered (finished, or not yet)."""
    answered = tx.fetch_one(_Answered, _LOCKED_ANSWERED, {"id": request_id})
    if answered is None:
        return None
    row = tx.fetch_one(_Version, _LOCKED_VERSION_BY_ID, {"id": answered.version_id})
    if row is None:  # pragma: no cover - a request's version is never removed (foreign key)
        return None
    return answered, row


def _end(tx: Transaction, answered: _Answered, row: _Version, refused: InstallRefusedError | None) -> None:
    """Marks the version installed, or refused with why, and the request done, its answer dropped."""
    done: dict[str, object] = {"state": "done", "answer": None}
    if refused is None:
        values: dict[str, object] = {"state": INSTALLED, "installed_at": tx.now(), "refused_because": None}
    else:
        values = {"state": REFUSED, "refused_because": f"{refused.check}: {refused.problem}"}
        done |= {"refused_check": refused.check, "refused_problem": refused.problem, "refused_fix": refused.fix}
    if row.state == INSTALLING:  # a version withdrawn meanwhile keeps its state
        tx.update(PUBLISHED_VERSION, {"id": row.id}, values, row.row_version)
    tx.update(INSTALL_REQUEST, {"id": answered.id}, done, answered.row_version)


def finish_install(store: Store, context: Context, request_id: UUID) -> bool:
    """Finishes an answered install: the version installed with its catalog recorded, or refused; whether it did.

    Run in the request's tenant (`context`), by the install route while it waits or by the
    sweeper; each locks the request and rechecks it, so it is finished once.
    """
    try:
        with store.transaction(context) as tx:
            found = _locked(tx, request_id)
            if found is None:
                return False
            _definitions_of(tx, *found)
            _end(tx, *found, None)
        refused = None
    except InstallRefusedError as err:
        refused = err
        with store.transaction(context) as tx:
            found = _locked(tx, request_id)
            if found is None:  # pragma: no cover - finished by another between the two transactions
                return False
            _end(tx, *found, refused)
    _, row = found
    outcome = "installed" if refused is None else f"refused by its {refused.check} check: {refused.problem}"
    logger.info("tenant %s: %s %s, checksum %s, %s", context.tenant_id, row.package, row.version, row.checksum, outcome)
    return True
