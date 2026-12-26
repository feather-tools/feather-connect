"""The connector packages in use: what the recorded code binds now, and what each can do (connector-packages, decisions 6 and 8).

"In use" means bound by the latest recorded version of a flow package: the version its entries in
the code point to (`catalog_entry.is_in_code`), so a package that version no longer binds is not
listed. Each package is read from what recording stored (`fcon.connector_package_use`): its
definitions file's description, whole, never the code itself. A package in use at one version
by several flow packages is one package in use; two versions in use are two. Beside it come the
flow packages that use it, the connections its streams and operations reach, and the flows whose
dataset or routes go through it, read from the latest definitions of the entries in the code.
Everything is read in the caller's tenant only. `fcon connectors list` and the Connectors pages
read it; seeing it needs `SEE_SETTINGS`, as the catalog does. The words people read for its
parts are here too, so the command and the pages say the same.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from fcon_server.connections.named import connection_of, connector_of, connector_package_of, uses
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

type Json = Mapping[str, Any]


class NoSuchConnectorPackageError(Exception):
    """No flow package in the code uses that connector package at that version."""

    def __init__(self, name: str, version: str) -> None:
        super().__init__(f"no recorded code uses {name} {version}")
        self.name = name
        self.version = version


@dataclass(frozen=True, order=True)
class UsedBy:
    """A flow package that uses a connector package: its name and its latest recorded version."""

    package: str
    version: str


@dataclass(frozen=True)
class Capabilities:
    """What a connector package says it can do: how it reads, how its writes are safe to repeat, its deletes, its limits."""

    read_modes: tuple[str, ...] = ()
    repeat_safe: str | None = None
    deletes: str | None = None
    calls_per_minute: int | None = None
    calls_per_day: int | None = None


@dataclass(frozen=True)
class StreamInUse:
    """A stream a package offers: its name, key, how it finds changes (the kind, and a cursor's field), the options a flow may set.

    A `general` stream takes its key and how it finds changes from the flow that binds it.
    """

    name: str
    key: str | None
    change: str | None
    change_field: str | None
    overridable: tuple[str, ...]
    general: bool = False


@dataclass(frozen=True)
class OperationInUse:
    """An operation a package offers: its name, key, how its writes are safe to repeat, its deletes, the options a flow may set.

    A `general` operation takes its key from the flow that binds it.
    """

    name: str
    key: str | None
    repeat_safe: str | None
    deletes: str | None
    overridable: tuple[str, ...]
    general: bool = False


@dataclass(frozen=True)
class PackageInUse:
    """A connector package in use at one version, what it can do, and what uses it.

    `used_by` are the flow packages, `connections` the connections its bound streams and
    operations reach, `flows` the flows whose dataset or routes go through it; each sorted.
    """

    name: str
    version: str
    display_name: str
    capabilities: Capabilities
    streams: tuple[StreamInUse, ...]
    operations: tuple[OperationInUse, ...]
    used_by: tuple[UsedBy, ...]
    connections: tuple[str, ...]
    flows: tuple[str, ...]

    @property
    def leaves_repeats_to_flows(self) -> bool:
        """Whether an operation of its says nothing of repeats itself, as its flows say it."""
        return any(each.general and each.repeat_safe is None for each in self.operations)


@dataclass(frozen=True)
class _Use:
    """A connector package a flow package version uses, as the query reads it."""

    name: str
    version: str
    description: dict[str, Any]
    package: str
    package_version: str


@dataclass(frozen=True)
class _InCode:
    """An entry in the code as the query reads it: its name, kind, flow package and latest definition."""

    name: str
    kind: str
    package: str
    definition: dict[str, Any]


@dataclass
class _Reach:
    """What a connector package reaches in one flow package: the entries bound from it and their connections."""

    entries: set[str] = field(default_factory=set[str])
    connections: set[str] = field(default_factory=set[str])


# The connector packages that the version of each flow package now in the code uses.
_USES = """
    SELECT u.name, u.version, u.description, v.package, v.version AS package_version
    FROM fcon.connector_package_use u
    JOIN fcon.package_version v ON v.tenant_id = u.tenant_id AND v.id = u.package_version_id
    WHERE u.tenant_id = %(tenant_id)s AND v.tenant_id = %(tenant_id)s
        AND u.package_version_id IN (
            SELECT e.package_version_id FROM fcon.catalog_entry e WHERE e.tenant_id = %(tenant_id)s AND e.is_in_code
        )
"""

# The flows, datasets and routes the code declares now, each with its latest definition.
_IN_CODE = """
    SELECT e.name, e.kind, e.package, d.definition
    FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.is_in_code
"""


def _text(value: object) -> str | None:
    """A description's text, or None when it holds none there."""
    return value if isinstance(value, str) else None


def _count(value: object) -> int | None:
    """A description's whole number, or None when it holds none there."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _texts(value: object) -> tuple[str, ...]:
    """A description's list of texts, without what is not one; none when it holds no list."""
    items = cast(list[object], value) if isinstance(value, list) else []
    return tuple(each for each in items if isinstance(each, str))


def _object(value: object) -> Json:
    """A description's object, or an empty one when it holds none there."""
    return cast(Json, value) if isinstance(value, dict) else {}


def _objects(value: object) -> list[Json]:
    """A description's list of objects, without what is not one; none when it holds no list."""
    items = cast(list[object], value) if isinstance(value, list) else []
    return [cast(Json, each) for each in items if isinstance(each, dict)]


def _capabilities(given: object) -> Capabilities:
    """The capabilities a description gives, what it leaves out read as not said."""
    found = _object(given)
    return Capabilities(
        read_modes=_texts(found.get("read_modes")),
        repeat_safe=_text(found.get("repeat_safe")),
        deletes=_text(found.get("deletes")),
        calls_per_minute=_count(found.get("calls_per_minute")),
        calls_per_day=_count(found.get("calls_per_day")),
    )


def _stream(item: Json) -> StreamInUse:
    """A stream as its package's description gives it."""
    found = _object(item.get("change"))
    return StreamInUse(
        name=_text(item.get("name")) or "",
        key=_text(item.get("key")),
        change=_text(found.get("kind")),
        change_field=_text(found.get("field")),
        overridable=_texts(item.get("overridable")),
        general=item.get("general") is True,
    )


def _operation(item: Json) -> OperationInUse:
    """An operation as its package's description gives it."""
    return OperationInUse(
        name=_text(item.get("name")) or "",
        key=_text(item.get("key")),
        repeat_safe=_text(item.get("repeat_safe")),
        deletes=_text(item.get("deletes")),
        overridable=_texts(item.get("overridable")),
        general=item.get("general") is True,
    )


def _reach(in_code: Iterable[_InCode]) -> tuple[dict[tuple[str, str], _Reach], list[_InCode]]:
    """What each connector package reaches, by (connector package, flow package); and the flows in the code."""
    reach: dict[tuple[str, str], _Reach] = {}
    flows: list[_InCode] = []
    for entry in in_code:
        if entry.kind == "flow":
            flows.append(entry)
            continue
        for use in uses(entry.name, entry.definition):
            connector = connector_of(use.definition)
            package = None if connector is None else connector_package_of(connector)
            if package is not None:
                found = reach.setdefault((package, entry.package), _Reach())
                found.entries.add(entry.name)
                if (connection := connection_of(use.definition)) is not None:
                    found.connections.add(connection)
    return reach, flows


def _flows_through(reach: _Reach, flows: Iterable[_InCode]) -> set[str]:
    """The flows whose dataset, or one of whose routes, is an entry bound from the package."""
    found: set[str] = set()
    for flow in flows:
        routes = cast(list[object], flow.definition.get("routes") or [])
        if flow.definition.get("dataset") in reach.entries or any(route in reach.entries for route in routes):
            found.add(flow.name)
    return found


def _read(tx: Transaction) -> list[PackageInUse]:
    """Every connector package in use in the transaction's tenant, by name then version."""
    found: dict[tuple[str, str], list[_Use]] = {}
    for use in tx.fetch_all(_Use, _USES):
        found.setdefault((use.name, use.version), []).append(use)
    if not found:
        return []
    reach, flows = _reach(tx.fetch_all(_InCode, _IN_CODE))
    packages: list[PackageInUse] = []
    for (name, version), used in sorted(found.items()):
        description = used[0].description
        reached = [reach.get((name, each.package), _Reach()) for each in used]
        packages.append(
            PackageInUse(
                name=name,
                version=version,
                display_name=_text(description.get("display_name")) or name,
                capabilities=_capabilities(description.get("capabilities")),
                streams=tuple(_stream(each) for each in _objects(description.get("streams"))),
                operations=tuple(_operation(each) for each in _objects(description.get("operations"))),
                used_by=tuple(sorted(UsedBy(each.package, each.package_version) for each in used)),
                connections=tuple(sorted(set[str]().union(*(each.connections for each in reached)))),
                flows=tuple(sorted(set[str]().union(*(_flows_through(each, flows) for each in reached)))),
            )
        )
    return packages


def in_use(store: Store, caller: Caller) -> list[PackageInUse]:
    """Every connector package the code uses now, in the caller's tenant, by name then version."""
    require(store, caller, Action.SEE_SETTINGS)
    with store.transaction(caller.context) as tx:
        return _read(tx)


def package_in_use(store: Store, caller: Caller, name: str, version: str) -> PackageInUse:
    """The connector package `name` at `version`, as the code uses it now.

    Raises `NoSuchConnectorPackageError` when no flow package in the code uses it at that version.
    """
    found = next((each for each in in_use(store, caller) if (each.name, each.version) == (name, version)), None)
    if found is None:
        raise NoSuchConnectorPackageError(name, version)
    return found


# -- the words people read ------------------------------------------------------------------

NOT_SAID = "not said"
GIVEN_BY_FLOW = "given by the flow"  # a general part's key (connector-postgres, design decision 1)
FLOWS_CHOICE = "the flow's choice"  # how a general stream finds changes
FLOW_SAYS_REPEAT = "the flow says how a repeat does no harm"
_READS = {"cursor": "changes since a time", "full": "full reads, compared", "events": "events sent to the hub"}
_READ_MODES = {"cursor": "changes since a time", "full": "full reads", "events": "events"}
_BECAUSE = {
    "update_by_key": "updates by key",
    "same_transaction": "writes in the same transaction",
    "idempotency_key": "sends an idempotency key",
    "external_id": "writes by an external id",
    "search_first": "searches before it writes",
}
_DELETES = {"apply": "applied", "skip": "skipped", "soft": "marked as deleted"}


def key_text(key: str | None, *, general: bool) -> str:
    """A stream's or operation's key: its field, "given by the flow" for a general one, else "not said"."""
    if key is not None:
        return key
    return GIVEN_BY_FLOW if general else NOT_SAID


def reading_text(kind: str | None, change_field: str | None = None, *, general: bool = False) -> str:
    """How a stream finds its changes: "changes since a time, by updated_at", "full reads, compared", "the flow's choice", ..."""
    if kind is None:
        return FLOWS_CHOICE if general else NOT_SAID
    said = _READS.get(kind, kind)
    return f"{said}, by {change_field}" if kind == "cursor" and change_field else said


def reads_text(capabilities: Capabilities) -> str:
    """How a package's streams read: "changes since a time, full reads"."""
    return ", ".join(_READ_MODES.get(mode, mode) for mode in capabilities.read_modes) or NOT_SAID


def repeat_text(repeat_safe: str | None, *, general: bool = False) -> str:
    """Why a write is safe to repeat: "because it updates by key", or, for a `general` one that leaves it open, the flow says."""
    if repeat_safe is None:
        return FLOW_SAYS_REPEAT if general else NOT_SAID
    because = _BECAUSE.get(repeat_safe)
    return f"because it {because}" if because else f"because of {repeat_safe}"


def safe_to_repeat_text(repeat_safe: str | None, *, general: bool = False) -> str:
    """A write's safety, whole: "safe to repeat because it updates by key", that the flow says, or that nothing does."""
    if repeat_safe is None:
        return FLOW_SAYS_REPEAT if general else "not said how it is safe to repeat"
    return f"safe to repeat {repeat_text(repeat_safe)}"


def deletes_text(deletes: str | None) -> str:
    """What a write does with a delete: "applied", "skipped", "marked as deleted"."""
    return NOT_SAID if deletes is None else _DELETES.get(deletes, deletes)


def _calls(count: int, per: str) -> str:
    """A limit: "100 calls a minute", "1 call a day"."""
    return f"{count} call{'' if count == 1 else 's'} a {per}"


def limits_text(capabilities: Capabilities) -> str:
    """A package's call limits: "100 calls a minute, 5000 calls a day", or "none given"."""
    limits = [
        _calls(count, per)
        for count, per in ((capabilities.calls_per_minute, "minute"), (capabilities.calls_per_day, "day"))
        if count is not None
    ]
    return ", ".join(limits) or "none given"
