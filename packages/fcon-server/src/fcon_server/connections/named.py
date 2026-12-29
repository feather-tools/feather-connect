"""The connections the code names, and their fields (connection-secrets decisions 1 and 2).

A connection is a name, not a row: the names that the catalog's entries in the code use, at
each entry's latest recorded version, a dataset's source's and a route's destination's
`connection`. `connection_of` is the one place that picks it. A dataset read from a table of
slices (#94) has no source of its own: each row's source is its store's connector, so a slice
takes its row's (`of_slice`) and the dataset is one use per row (`uses`). A connection's fields are the union of those connectors' `settings_schema`
properties, by name, the first entry by name winning when two describe one: a plain setting by
its property's name, a secret by its secret's name (`x-fcon-secret`), the name the host resolves
it by. A connector bound from a connector package's stream or operation has a `side`; its
connection has a read side and a write side, each with every field of the package's connection,
named `<side>.<name>` (`read.api-key`), so the tables, the sealing and the audit keep them
unchanged (connector-packages, design decision 4; ADR 0041). A dataset's webhook secret (its
`change`'s `secret`) is a secret of its source's connection, by its own name, so it is listed,
set and sealed as any other; no connector's schema names it, so it never goes to a host
(webhooks decision 3). A connection a connector package signs in to keeps the first such
connector by name, whose declaration names its sign-in's fields (oauth2-tokens, decision 9).
Reads the catalog only; never writes.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, LiteralString, cast

from fcon_server.store.transaction import Transaction

type Schema = Mapping[str, Any]

SIDES = ("read", "write")  # a connector package's connection's sides: its streams read, its operations write


@dataclass(frozen=True)
class NamedConnection:
    """A connection the code names: the entries that use it, in name order, and its fields.

    `settings` maps a plain setting's name to its schema property; `secrets` a secret's name to
    the property that names it; `sign_in` is the first connector by name that signs in to it,
    None when none does; `side_users` are the users of each side, for a connector package's.
    """

    name: str
    users: tuple[str, ...]
    settings: Mapping[str, Schema]
    secrets: Mapping[str, str]
    sign_in: Schema | None = None
    side_users: Mapping[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])


@dataclass(frozen=True)
class _InCode:
    """An entry in the code as the query reads it: its name and its latest definition."""

    name: str
    definition: dict[str, Any]


# The datasets and routes the code declares now, each with its latest version's definition.
_IN_CODE = """
    SELECT e.name, d.definition
    FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s
        AND e.is_in_code AND e.kind IN ('dataset', 'route')
"""

# The definitions of the installed versions not withdrawn (package-switch): a version switched on
# for the first time needs its connections' values first, while its entries are not in the code yet.
_INSTALLED: LiteralString = """
    SELECT d.name, d.definition
    FROM fcon.catalog_definition d
    JOIN fcon.catalog_entry e ON e.tenant_id = d.tenant_id AND e.id = d.entry_id
    JOIN fcon.package_version v ON v.tenant_id = d.tenant_id AND v.id = d.package_version_id
    JOIN fcon.package p ON p.tenant_id = v.tenant_id AND p.name = v.package
    JOIN fcon.published_version pv ON pv.tenant_id = p.tenant_id AND pv.package_id = p.id AND pv.version = v.version
    WHERE d.tenant_id = %(tenant_id)s AND e.tenant_id = %(tenant_id)s AND v.tenant_id = %(tenant_id)s
        AND p.tenant_id = %(tenant_id)s AND pv.tenant_id = %(tenant_id)s
        AND e.kind IN ('dataset', 'route') AND pv.installed_at IS NOT NULL AND pv.state <> 'withdrawn'
"""
_COMING: LiteralString = _INSTALLED + " AND pv.first_served_at IS NULL"


def as_text(value: object) -> str:
    """A setting's value as the environment's text spells it, which the host reads back as the same value."""
    match value:
        case str():
            return value
        case bool():
            return "true" if value else "false"
        case None:
            return "none"
        case _:
            return str(value)


def connector_of(definition: Schema) -> Schema | None:
    """The connector an entry's definition reaches its system through: a dataset's source, a route's destination."""
    found = definition.get("source", definition.get("destination"))
    return None if found is None else cast(Schema, found)


def connection_of(definition: Schema) -> str | None:
    """The connection an entry's definition uses, or None when its connector names none."""
    connector = connector_of(definition)
    return None if connector is None else connector.get("connection")


def connector_name(connector: Schema) -> str:
    """The connector's own name, its class without its module; "" when the definition holds none."""
    return str(connector.get("class", "")).rpartition(".")[2]


def of_slice(definition: Schema, values: Mapping[str, object] | None) -> Schema:
    """The definition a slice is read with: a table dataset's with its row's source as its source; else as it is.

    The row is the one whose name is the slice's value of the table's field.
    """
    table = cast(Schema | None, definition.get("slices"))
    if table is None or values is None:
        return definition
    rows = cast(list[Schema], table["rows"])
    row = next((row for row in rows if row["name"] == values.get(table["field"])), None)
    return definition if row is None else {**definition, "source": row["source"]}


@dataclass(frozen=True)
class Use:
    """One connector an entry reaches its system through, named for people, and its slice when it is a row's."""

    user: str
    definition: Schema
    slice: Mapping[str, str] | None = None


def uses(name: str, definition: Schema) -> list[Use]:
    """The connectors entry `name` uses: its own; for a dataset read from a table, each row's, as `<name> (<row>)`."""
    table = cast(Schema | None, definition.get("slices"))
    if table is None:
        return [Use(name, definition)]
    slice_field = str(table["field"])
    rows = [str(row["name"]) for row in cast(list[Schema], table["rows"])]
    return [Use(f"{name} ({row})", of_slice(definition, {slice_field: row}), {slice_field: row}) for row in rows]


def side_of(connector: Schema) -> str | None:
    """The connection's side a connector uses, read or write; None for one bound from no connector package."""
    side = connector.get("side")
    return side if side in SIDES else None


def connector_package_of(connector: Schema) -> str | None:
    """The connector package a connector was bound from, by its distribution's name; None for one of no package."""
    binding = connector.get("binding")
    package = cast(Schema, binding).get("package") if isinstance(binding, Mapping) else None
    return package if isinstance(package, str) else None


def side_name(side: str | None, name: str) -> str:
    """A field's name on the server: `<side>.<name>` for a side's, the name itself for a connection without sides."""
    return name if side is None else f"{side}.{name}"


def _properties(connector: Schema) -> Mapping[str, Schema]:
    """The properties of a connector's settings schema, none when it has no settings."""
    schema = cast(Schema | None, connector.get("settings_schema")) or {}
    return cast(Mapping[str, Schema], schema.get("properties", {}))


def _fields(connector: Schema) -> tuple[dict[str, Schema], dict[str, str]]:
    """The connector's plain settings (name to property) and secrets (secret's name to property's), on each side it has."""
    settings: dict[str, Schema] = {}
    secrets: dict[str, str] = {}
    sides = SIDES if side_of(connector) is not None else (None,)
    for side in sides:
        for name, property_schema in _properties(connector).items():
            if "x-fcon-secret" in property_schema:
                secrets[side_name(side, str(property_schema["x-fcon-secret"]))] = side_name(side, name)
            else:
                settings[side_name(side, name)] = property_schema
    return settings, secrets


def _webhooks(definition: Schema) -> Schema:
    """A dataset's webhook events as the catalog keeps them: a polled dataset's `pushes` (#207), else its change."""
    events = definition.get("pushes") or definition.get("change")
    return cast(Schema, events) if isinstance(events, Mapping) else {}


def webhook_secret(definition: Schema) -> str | None:
    """The name of the secret a dataset's webhook is signed with, or None when it takes no webhook."""
    secret = _webhooks(definition).get("secret")
    return secret if isinstance(secret, str) else None


def webhook_signature(definition: Schema) -> str | None:
    """The scheme a dataset's webhook is signed by, such as `hmac-sha256`, or None when it names none."""
    signature = _webhooks(definition).get("signature")
    return signature if isinstance(signature, str) else None


def merged(entries: Iterable[tuple[str, Schema]]) -> dict[str, NamedConnection]:
    """The connections that `entries` (name, definition) name, each with its users and merged fields.

    The entries are taken in name order, so the first by name wins a field two connectors describe.
    """
    found: dict[str, NamedConnection] = {}
    for user, definition in sorted(entries, key=lambda entry: entry[0]):
        connector = connector_of(definition)
        name = connection_of(definition)
        if connector is None or name is None:
            continue
        settings, secrets = _fields(connector)
        if (webhook := webhook_secret(definition)) is not None:
            secrets[webhook] = webhook
        before = found.get(name, NamedConnection(name, (), {}, {}))
        signs_in = connector if connector.get("sign_in") is not None and side_of(connector) is not None else None
        side = side_of(connector)
        side_users = {} if side is None else {side: (*before.side_users.get(side, ()), user)}
        found[name] = NamedConnection(
            name,
            (*before.users, user),
            {**settings, **before.settings},
            {**secrets, **before.secrets},
            before.sign_in or signs_in,
            {**before.side_users, **side_users},
        )
    return found


def named_connections(tx: Transaction) -> dict[str, NamedConnection]:
    """Every connection the code names in the transaction's tenant, by name."""
    in_code = tx.fetch_all(_InCode, _IN_CODE)
    return merged((use.user, use.definition) for entry in in_code for use in uses(entry.name, entry.definition))


def _well_formed_uses(entries: Iterable[_InCode]) -> list[tuple[str, Schema]]:
    """The connectors `entries` use, as `merged` takes them, passing over an entry not shaped as the code describes one.

    An installed version's definitions are its package code's answer, not yet switched on: one that
    is malformed must not stop the tenant's other connections being set.
    """
    found: list[tuple[str, Schema]] = []
    for entry in entries:
        try:
            for use in uses(entry.name, entry.definition):
                read = merged([(use.user, use.definition)])  # reads every field `merged` reads
                if any(not hasattr(each, "get") for one in read.values() for each in one.settings.values()):
                    continue  # its settings are read as mappings too
                found.append((use.user, use.definition))
        except AttributeError, KeyError, TypeError:
            continue
    return found


def coming_connections(tx: Transaction) -> frozenset[str]:
    """The names of the connections an installed version that has never served names, whose switch is still to come."""
    return frozenset(merged(_well_formed_uses(tx.fetch_all(_InCode, _COMING))))


def settable_connections(tx: Transaction) -> dict[str, NamedConnection]:
    """The connections an operator may give values to: those the code names, and those an installed version names.

    An installed version not withdrawn may be switched on, and its switch refuses a connection
    without its values: they are set first. The code's description of a connection wins a field
    both describe, its sign-in included.
    """
    in_code = named_connections(tx)
    installed = merged(_well_formed_uses(tx.fetch_all(_InCode, _INSTALLED)))
    found = dict(in_code)
    for name, other in installed.items():
        known = found.get(name)
        if known is None:
            found[name] = other
        else:
            found[name] = NamedConnection(
                name,
                known.users,
                {**other.settings, **known.settings},
                {**other.secrets, **known.secrets},
                known.sign_in or other.sign_in,
                known.side_users,
            )
    return found
