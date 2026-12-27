"""Recording what one package version declares (design decisions 1 to 4 and 7; package-switch, decision 4).

In two steps, each in the caller's transaction, serialised per tenant and package by an advisory
lock, so two packages record in parallel and a package version is either all in the catalog or
not at all. Keeping a version declaring a webhook secret, and moving any package's entries, also
take the tenant's webhook lock; each is refused when a dataset of the version names a
connection's secret that another package's dataset in the code names (webhooks review). Two
versions kept while neither was in the code pass the first check; the second to move is refused.
A version whose connectors sign in is refused when it is kept, if a sign-in breaks the kit's rules
or one of its connections signs in another way elsewhere in the code (`fcon_server.catalog.sign_ins`):

1. `keep_definitions`: the package version goes in once (`insert_if_absent`); kept already with
   the same checksum, nothing is written; with another, it is refused. Each definition is tied to
   its entry, the stable identity that versions and settings point to: by its name; else, for a
   rename, by the old name; else a new entry, outside the code for now. A kind never changes.
   Each connector package the code binds is stored with the package version, whole
   (connector-packages, design decision 6).
2. `move_entries`: every entry of the package moves to a kept version, taking its name there,
   or is marked no longer in the code. A version whose source for a pushed dataset can't fetch by
   key, when the dataset's last definition could, is refused (`fcon_server.catalog.fetch_kept`). The operator's values of such entries stay, flagged:
   logged as a warning, and given back to say. A route new to its dataset (a new entry, one whose
   definition names another dataset, or one back in the code) starts from the dataset's current
   state (`fcon_server.delivery.starting`, ADR 0034).

An install's finish keeps (package-install, design decision 3); a switch taking effect moves
(`fcon_server.registry.going_live`); `fcon catalog record` does both at once.
"""

import logging
from collections import Counter
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_server.catalog.definitions import Definition, PackageDefinitions
from fcon_server.catalog.fetch_kept import refuse_taking_fetch_away
from fcon_server.catalog.known_settings import Kind
from fcon_server.catalog.sign_ins import refuse_bad_sign_ins
from fcon_server.delivery.starting import start_route
from fcon_server.store.tables import CATALOG_DEFINITION, CATALOG_ENTRY, CONNECTOR_PACKAGE_USE, PACKAGE_VERSION
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

logger = logging.getLogger("fcon.catalog")


@dataclass(frozen=True)
class Renamed:
    """An entry this recording moved from its old name to its new one."""

    old: str
    new: str


@dataclass(frozen=True)
class FlaggedValue:
    """An operator's value for an entry the code no longer declares: its name and the setting."""

    name: str
    setting: str


@dataclass(frozen=True)
class Recorded:
    """What a recording did: how many of each kind, the renames, the values now flagged.

    `already` is true when the package version was recorded already, with the same definitions,
    and nothing was written.
    """

    package: str
    version: str
    already: bool
    counts: dict[Kind, int]
    renamed: tuple[Renamed, ...] = ()
    flagged: tuple[FlaggedValue, ...] = ()


class ChangedDefinitionsError(Exception):
    """The package version is recorded already, with other definitions: a recorded version never changes."""

    def __init__(self, package: str, version: str) -> None:
        super().__init__(f"{package} {version} is recorded already, with other definitions")
        self.package = package
        self.version = version


class KindChangedError(Exception):
    """The package version declares a known name as another kind."""

    def __init__(self, name: str, was: Kind, now: Kind) -> None:
        super().__init__(f"{name} is a {was}, and cannot become a {now}")
        self.name = name


class RenameAcrossKindsError(Exception):
    """The package version renames an entry of one kind to a name of another."""

    def __init__(self, new: str, new_kind: Kind, old: str, old_kind: Kind) -> None:
        super().__init__(f"{new}, a {new_kind}, cannot be renamed from {old}, a {old_kind}")
        self.new = new
        self.old = old


class SharedWebhookSecretError(Exception):
    """A dataset's webhook secret is another package's dataset's on the same connection (`shared-webhook-secret`).

    A connection's secrets are the tenant's, so a request signed for one would be taken by the other.
    """

    def __init__(self, name: str, secret: str, connection: str, other: str, other_package: str) -> None:
        super().__init__(
            f"{name}'s webhook secret {secret} of the connection {connection} is also {other} of {other_package}'s,"
            " so a request signed for one would be taken by the other"
        )
        self.code = "shared-webhook-secret"


def _plural(count: int, kind: Kind) -> str:
    """The count and the kind in words: "1 flow", "2 datasets", "0 routes"."""
    return f"{count} {kind}{'' if count == 1 else 's'}"


def counted(recorded: Recorded) -> str:
    """How many of each kind a recording holds: "1 flow, 2 datasets, 0 routes"."""
    return ", ".join(_plural(recorded.counts.get(kind, 0), kind) for kind in Kind)


@dataclass
class _Entry:
    """An entry of the package, locked for the recording."""

    id: UUID
    kind: str
    name: str
    is_in_code: bool
    row_version: int
    dataset: str | None


@dataclass(frozen=True)
class _Checksum:
    """A recorded package version's checksum."""

    checksum: str


@dataclass(frozen=True)
class _Flagged:
    """An operator's value of an entry no longer in the code, as the query reads it."""

    name: str
    setting: str


_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended(%(tenant_id)s || '/' || %(package)s, 0))"
_SHARED_LOCK = "SELECT pg_advisory_xact_lock_shared(hashtextextended(%(tenant_id)s || '/' || %(package)s, 0))"


def hold_catalog(tx: Transaction, package: str) -> None:
    """Holds the package's lock shared till `tx` ends: no recording or switch moves its catalog meanwhile.

    Others holding it shared go on side by side; a recording or a switch, which takes it whole, waits.
    """
    tx.execute(_SHARED_LOCK, {"package": package})


WEBHOOK_LOCK_CLASS = 58  # the advisory lock class of a tenant's webhook secrets (issue 58); the leader's is 44
# Taken, after the package's lock, by a recording that declares a webhook secret: two packages
# naming one connection's secret then record one after the other, and the second sees the first.
_WEBHOOK_LOCK = "SELECT pg_advisory_xact_lock(%(lock_class)s, hashtext(%(tenant_id)s))"


@dataclass(frozen=True)
class _Holder:
    """A dataset of another package in the code naming the same connection's webhook secret."""

    name: str
    package: str


_WEBHOOK_HOLDER = """
    SELECT e.name, e.package FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.kind = 'dataset' AND e.is_in_code
        AND e.package <> %(package)s AND d.definition -> 'source' ->> 'connection' = %(connection)s
        AND d.definition -> 'change' ->> 'secret' = %(secret)s
    ORDER BY e.name LIMIT 1
"""


def _webhook_of(definition: Definition) -> tuple[str, str] | None:
    """The connection and secret a dataset's webhook is signed with, or None when it takes no webhook."""
    body = cast(dict[str, Any], definition.body)  # Any: as the code wrote it
    source, change = body.get("source"), body.get("change")
    connection = cast(dict[str, Any], source).get("connection") if isinstance(source, dict) else None
    secret = cast(dict[str, Any], change).get("secret") if isinstance(change, dict) else None
    if definition.kind != Kind.DATASET or not isinstance(connection, str) or not isinstance(secret, str):
        return None
    return connection, secret


def _refuse_shared_webhooks(tx: Transaction, definitions: PackageDefinitions) -> None:
    """Refuses a webhook secret another dataset of the version, or of another package in the code, names on the same connection.

    The version's own are checked too, as a definitions file need not come from today's SDK.
    Raises `SharedWebhookSecretError`. Holds the tenant's webhook lock till the transaction ends.
    """
    webhooks = [(each.name, found) for each in definitions.definitions if (found := _webhook_of(each))]
    if not webhooks:
        return
    first: dict[tuple[str, str], str] = {}
    for name, place in webhooks:
        if place in first:
            raise SharedWebhookSecretError(name, place[1], place[0], first[place], definitions.package)
        first[place] = name
    tx.execute(_WEBHOOK_LOCK, {"lock_class": WEBHOOK_LOCK_CLASS})
    for name, (connection, secret) in webhooks:
        params = {"package": definitions.package, "connection": connection, "secret": secret}
        if holder := tx.fetch_one(_Holder, _WEBHOOK_HOLDER, params):
            raise SharedWebhookSecretError(name, secret, connection, holder.name, holder.package)


@dataclass(frozen=True)
class _KeptHolder:
    """A dataset kept for a version, its connection and webhook secret, and another package's dataset in the code naming them."""

    name: str
    secret: str
    connection: str
    other: str
    other_package: str


# A dataset kept for the version whose webhook secret another package's dataset in the code names
# on the same connection: `_WEBHOOK_HOLDER` for the definitions `_KEPT` reads.
_KEPT_WEBHOOK_HOLDER = """
    SELECT mine.name, mine.definition -> 'change' ->> 'secret' AS secret,
        mine.definition -> 'source' ->> 'connection' AS connection, e.name AS other, e.package AS other_package
    FROM fcon.catalog_definition mine
    JOIN fcon.catalog_entry own ON own.tenant_id = mine.tenant_id AND own.id = mine.entry_id
    JOIN fcon.catalog_entry e ON e.tenant_id = mine.tenant_id
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE mine.tenant_id = %(tenant_id)s AND own.tenant_id = %(tenant_id)s AND e.tenant_id = %(tenant_id)s
        AND d.tenant_id = %(tenant_id)s AND mine.package_version_id = %(version_id)s AND own.kind = 'dataset'
        AND jsonb_typeof(mine.definition -> 'source' -> 'connection') = 'string'
        AND jsonb_typeof(mine.definition -> 'change' -> 'secret') = 'string'
        AND e.kind = 'dataset' AND e.is_in_code AND e.package <> %(package)s
        AND d.definition -> 'source' ->> 'connection' = mine.definition -> 'source' ->> 'connection'
        AND d.definition -> 'change' ->> 'secret' = mine.definition -> 'change' ->> 'secret'
    ORDER BY mine.name, e.name LIMIT 1
"""


def _refuse_kept_webhooks(tx: Transaction, package: str, version_id: UUID) -> None:
    """Refuses moving `package`'s entries to its kept version when one of its datasets' webhook secrets is another package's in the code.

    Two versions kept while neither was in the code both passed `_refuse_shared_webhooks`; the
    one whose entries move second is refused here. Raises `SharedWebhookSecretError`. Holds the
    tenant's webhook lock till the transaction ends.
    """
    tx.execute(_WEBHOOK_LOCK, {"lock_class": WEBHOOK_LOCK_CLASS})
    found = tx.fetch_one(_KeptHolder, _KEPT_WEBHOOK_HOLDER, {"package": package, "version_id": version_id})
    if found is not None:
        raise SharedWebhookSecretError(found.name, found.secret, found.connection, found.other, found.other_package)


_CHECKSUM = """
    SELECT checksum FROM fcon.package_version
    WHERE tenant_id = %(tenant_id)s AND package = %(package)s AND version = %(version)s
"""

# Every entry of the package, locked in id order (convention 13), with the dataset its current
# definition names (a route's).
_ENTRIES = """
    SELECT e.id, e.kind, e.name, e.is_in_code, e.row_version, d.definition ->> 'dataset' AS dataset
    FROM fcon.catalog_entry e
    LEFT JOIN fcon.catalog_definition d
        ON d.tenant_id = %(tenant_id)s AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND e.package = %(package)s
    ORDER BY e.id
    FOR UPDATE OF e
"""

# A kept version's definitions, each with its entry, as moving the entries to it reads them.
_KEPT = """
    SELECT entry_id, name, definition ->> 'dataset' AS dataset
    FROM fcon.catalog_definition
    WHERE tenant_id = %(tenant_id)s AND package_version_id = %(version_id)s
"""

_FLAGGED = """
    SELECT e.name, s.setting
    FROM fcon.operator_setting s
    JOIN fcon.catalog_entry e ON e.tenant_id = s.tenant_id AND e.id = s.entry_id
    WHERE s.tenant_id = %(tenant_id)s AND e.tenant_id = %(tenant_id)s
        AND e.package = %(package)s AND NOT e.is_in_code AND s.value IS NOT NULL
    ORDER BY e.name, s.setting
"""


@dataclass(frozen=True)
class _KeptDefinition:
    """One definition of a kept version, as moving the entries reads it: its entry, its name, a route's dataset."""

    entry_id: UUID
    name: str
    dataset: str | None


@dataclass(frozen=True)
class _Version:
    """A recorded package version's id."""

    id: UUID


_VERSION_ID = """
    SELECT id FROM fcon.package_version
    WHERE tenant_id = %(tenant_id)s AND package = %(package)s AND version = %(version)s
"""


@dataclass(frozen=True)
class Kept:
    """A package version whose definitions the catalog keeps: its id, and whether it was kept before this asked."""

    version_id: UUID
    already: bool


@dataclass(frozen=True)
class Moved:
    """What moving a package's entries to a version did: the renames, the values now flagged, the flows that left the code."""

    renamed: tuple[Renamed, ...]
    flagged: tuple[FlaggedValue, ...]
    dropped_flows: tuple[UUID, ...]


def _entry_of(found: dict[str, _Entry], definition: Definition) -> _Entry | None:
    """The entry a definition continues: the one of its name, else the one of the name it was renamed from.

    Raises `KindChangedError` or `RenameAcrossKindsError` for one of another kind.
    """
    entry = found.get(definition.name)
    if entry is not None:
        if entry.kind != definition.kind:
            raise KindChangedError(definition.name, Kind(entry.kind), definition.kind)
        return entry
    old = found.get(definition.renamed_from or "")
    if old is not None and old.kind != definition.kind:
        raise RenameAcrossKindsError(definition.name, definition.kind, old.name, Kind(old.kind))
    return old


def recorded_checksum(tx: Transaction, package: str, version: str) -> str | None:
    """The checksum the package version was recorded with in the tenant's catalog; None when it is not recorded."""
    recorded = tx.fetch_one(_Checksum, _CHECKSUM, {"package": package, "version": version})
    return None if recorded is None else recorded.checksum


def keep_definitions(tx: Transaction, definitions: PackageDefinitions) -> Kept:
    """Keeps the package version's definitions in `tx`, holding the package's lock, without moving any entry.

    Each definition is tied to its entry (by its name, else the name it was renamed from); a name
    the package never had gets a new entry, outside the code until the entries move to this version
    (`move_entries`). For an install's finish (package-switch, design decision 4), and `record`.
    Raises `ChangedDefinitionsError`, `KindChangedError`, `RenameAcrossKindsError` or
    `SharedWebhookSecretError`, after which the caller's transaction must not commit.
    """
    package, version = definitions.package, definitions.version
    tx.execute(_LOCK, {"package": package})
    values = {"package": package, "version": version, "checksum": definitions.checksum}
    key = tx.insert_if_absent(PACKAGE_VERSION, values)
    if key is None:
        if recorded_checksum(tx, package, version) != definitions.checksum:
            raise ChangedDefinitionsError(package, version)
        found = tx.fetch_one(_Version, _VERSION_ID, {"package": package, "version": version})
        assert found is not None  # noqa: S101 - just found by its checksum, under the package's lock
        return Kept(found.id, already=True)
    _refuse_shared_webhooks(tx, definitions)  # only a version written now: one kept already changes nothing
    refuse_bad_sign_ins(tx, definitions)
    version_id = cast(UUID, key["id"])
    found_entries = {entry.name: entry for entry in tx.fetch_all(_Entry, _ENTRIES, {"package": package})}
    for definition in definitions.definitions:
        entry = _entry_of(found_entries, definition)
        if entry is None:
            made = {"kind": definition.kind.value, "name": definition.name, "package": package}
            entry_id = cast(
                UUID, tx.insert(CATALOG_ENTRY, made | {"package_version_id": version_id, "is_in_code": False})["id"]
            )
        else:
            entry_id = entry.id
        copy = {
            "package_version_id": version_id,
            "entry_id": entry_id,
            "name": definition.name,
            "renamed_from": definition.renamed_from,
            "definition": Jsonb(definition.body),
        }
        tx.insert(CATALOG_DEFINITION, copy)
    for used in definitions.connector_packages:
        described = {"name": used["name"], "version": used["version"], "description": Jsonb(used)}
        tx.insert(CONNECTOR_PACKAGE_USE, {"package_version_id": version_id, **described})
    return Kept(version_id, already=False)


def _moved_entry(
    tx: Transaction, entry: _Entry, kept: _KeptDefinition, version_id: UUID, *, keeps_dataset: bool
) -> bool:
    """Moves one entry to the kept version's name and version, in the code; whether a route is new to its dataset."""
    is_new_to_dataset = entry.kind == Kind.ROUTE and not (entry.is_in_code and keeps_dataset)
    values = {"name": kept.name, "package_version_id": version_id, "is_in_code": True}
    tx.update(CATALOG_ENTRY, {"id": entry.id}, values, entry.row_version)
    return is_new_to_dataset


def move_entries(tx: Transaction, package: str, version_id: UUID) -> Moved:
    """Moves every entry of `package` to its kept version `version_id`, holding the package's lock.

    An entry the version declares takes its name (a rename) and version, and is in the code; every
    other entry of the package leaves the code, its operator's values flagged. A route new to its
    dataset starts from the dataset's current state (ADR 0034). For a switch taking effect
    (package-switch, design decision 4), and `record`. Raises `SharedWebhookSecretError` when a
    dataset of the version names a webhook secret another package's dataset in the code names, and
    `FetchTakenAwayError` when the version takes `fetch` away from a pushed dataset, after which
    the caller's transaction must not commit.
    """
    tx.execute(_LOCK, {"package": package})
    _refuse_kept_webhooks(tx, package, version_id)
    refuse_taking_fetch_away(tx, version_id)
    entries = {entry.id: entry for entry in tx.fetch_all(_Entry, _ENTRIES, {"package": package})}
    renamed: list[Renamed] = []
    new_routes: list[UUID] = []
    definitions = tx.fetch_all(_KeptDefinition, _KEPT, {"version_id": version_id})
    # A dataset renamed is the same one, so its name is looked up on each side; one of another package keeps its name.
    was: dict[str | None, UUID] = {entry.name: entry.id for entry in entries.values()}
    now: dict[str | None, UUID] = {kept.name: kept.entry_id for kept in definitions}
    for kept in definitions:
        entry = entries.pop(kept.entry_id)
        keeps_dataset = was.get(entry.dataset, entry.dataset) == now.get(kept.dataset, kept.dataset)
        if entry.name != kept.name:
            renamed.append(Renamed(entry.name, kept.name))
        if _moved_entry(tx, entry, kept, version_id, keeps_dataset=keeps_dataset):
            new_routes.append(entry.id)
    dropped_flows: list[UUID] = []
    for entry in entries.values():
        if entry.is_in_code:
            tx.update(CATALOG_ENTRY, {"id": entry.id}, {"is_in_code": False}, entry.row_version)
            dropped_flows += [entry.id] if entry.kind == Kind.FLOW else []
    for route_id in new_routes:
        start_route(tx, route_id, "added")
    found = tx.fetch_all(_Flagged, _FLAGGED, {"package": package})
    flagged = tuple(FlaggedValue(row.name, row.setting) for row in found)
    return Moved(tuple(renamed), flagged, tuple(dropped_flows))


def record_definitions(tx: Transaction, definitions: PackageDefinitions) -> Recorded:
    """Records the package version in `tx`: its definitions kept, then the package's entries moved to it; for `record`.

    Recorded already with the same definitions, nothing is written. Raises
    `ChangedDefinitionsError`, `KindChangedError`, `RenameAcrossKindsError`,
    `SharedWebhookSecretError`, `FetchTakenAwayError`, `SignInDeclarationError` or
    `SignInConflictError`, after which the caller's transaction must not commit.
    """
    package, version = definitions.package, definitions.version
    counts = dict(Counter(each.kind for each in definitions.definitions))
    kept = keep_definitions(tx, definitions)
    if kept.already:
        return Recorded(package, version, already=True, counts=counts)
    moved = move_entries(tx, package, kept.version_id)
    return Recorded(package, version, False, counts, moved.renamed, moved.flagged)


def record(store: Store, caller: Caller, definitions: PackageDefinitions) -> Recorded:
    """Records one package version's definitions, for a caller who may record the catalog.

    Logs one line per recording and a warning per flagged operator value. Raises
    `ChangedDefinitionsError`, `KindChangedError`, `RenameAcrossKindsError`,
    `SharedWebhookSecretError`, `FetchTakenAwayError`, `SignInDeclarationError` or
    `SignInConflictError`, and then writes nothing.
    """
    require(store, caller, Action.RECORD_CATALOG)
    with store.transaction(caller.context) as tx:
        recorded = record_definitions(tx, definitions)
    if recorded.already:
        logger.info("%s %s is recorded already", recorded.package, recorded.version)
        return recorded
    logger.info("recorded %s %s: %s", recorded.package, recorded.version, counted(recorded))
    for value in recorded.flagged:
        logger.warning("the operator's %s of %s is for a name the code no longer has", value.setting, value.name)
    return recorded
