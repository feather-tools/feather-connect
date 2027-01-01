"""The switch-on checks that are plain rules (package-switch, design decision 5; #64 point 4).

`needed_values` lists the secrets of a version's datasets' and routes' connectors, and the settings
they mark as required with no default, by connection; `missing_values` keeps those with no value in
the environment. `sides_not_ready` lists what keeps a side whose operator chooses how it signs in
from signing in, by the rule the worker and the pages use (`sign_in_choices.unmet`). `never_served` refuses going back to an older version that has never served
(R2.21). `slices_with_parent` names a route that replaces whole slices and waits for a parent, which the
flow library refuses since #202 item 12, in a version published before. The switch (`switching`) reads the values and asks these; flows waiting for another
package's data are `fcon_server.catalog.waiting`'s.
"""

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, cast

from fcon_server.connections.named import connection_of, connector_of, side_name, side_of, uses
from fcon_server.connections.sign_in_choices import choice_side, unmet
from fcon_server.registry.version_order import is_older


@dataclass(frozen=True)
class Needed:
    """A value a connection needs before a version may run: a setting, or a secret, by its name on the server.

    `wrong` is what is wrong with the value it has; empty for one that has none.
    """

    connection: str
    name: str
    is_secret: bool
    wrong: str = ""

    def problem(self) -> str:
        """What is wrong: it has no value, or one that can't be used."""
        what = "secret" if self.is_secret else "setting"
        if self.wrong:
            return f"the connection {self.connection}'s {what} {self.name} {self.wrong}"
        return f"the connection {self.connection} has no value for its {what} {self.name}"


type Entries = Iterable[tuple[str, Mapping[str, Any]]]  # each dataset's and route's name and definition
type Named = tuple[str, str]  # a value by its connection and name

_NOT_OFFERED = "is a kind of sign-in this version doesn't offer"
_ANOTHER_ADDRESS = "was set for another address"


def _connectors(entries: Entries) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Each connector of the entries that names a connection, with it, in order."""
    for name, definition in entries:
        for use in uses(name, definition):
            connector, connection = connector_of(use.definition), connection_of(use.definition)
            if connector is not None and connection is not None:
                yield connection, connector


def _needed_of(connector: Mapping[str, Any], connection: str) -> list[Needed]:
    """The values one connector needs, named as the server names them (`<side>.<name>`).

    Every secret but one that may be left unset, its type allowing null (a secret field's default is
    only the secret's name, `fcon_sdk.settings`), and each plain setting its schema requires with
    no default; none of the fields a choice of sign-in names, which are `sides_not_ready`'s.
    """
    schema = cast(Mapping[str, Any], connector.get("settings_schema") or {})
    properties = cast(Mapping[str, Mapping[str, Any]], schema.get("properties", {}))
    required = {str(each) for each in cast(list[object], schema.get("required", []))}
    side, choosing = side_of(connector), choice_side(connector)
    signs_in = frozenset[str]() if choosing is None else choosing.choice.named_fields()
    needed: list[Needed] = []
    for field, described in properties.items():
        if field in signs_in:
            continue
        secret = described.get("x-fcon-secret")
        if secret is not None:
            if "null" not in described.get("type", ""):
                needed.append(Needed(connection, side_name(side, str(secret)), is_secret=True))
        elif field in required and "default" not in described:
            needed.append(Needed(connection, side_name(side, str(field)), is_secret=False))
    return needed


def needed_values(entries: Entries) -> list[Needed]:
    """The values the entries' connectors need, each once, in the order they are first met."""
    return list(
        dict.fromkeys(
            needed for connection, connector in _connectors(entries) for needed in _needed_of(connector, connection)
        )
    )


def sides_not_ready(
    entries: Entries, *, settings: Mapping[Named, str], secrets: Mapping[Named, str | None]
) -> list[Needed]:
    """What each side whose operator chooses how it signs in can't sign in without yet, each once.

    `settings` are the values the environment holds, and `secrets` the fingerprint of the
    addresses each secret it holds was saved for.
    """
    found: dict[Needed, None] = {}
    for connection, connector in _connectors(entries):
        side = choice_side(connector)
        if side is None:
            continue
        named = {name: (connection, side.stored(name)) for name in side.fields()}
        plain = {name: settings.get(named[name], side.default(name)) for name in named if not side.is_secret(name)}
        saved_for = {name: secrets[named[name]] for name in named if side.is_secret(name) and named[name] in secrets}
        for each in unmet(side, plain, saved_for):
            wrong = _ANOTHER_ADDRESS if each.is_for_another_address else ""
            if each.name == side.choice.kind and plain[each.name]:
                wrong = _NOT_OFFERED
            found[Needed(*named[each.name], is_secret=side.is_secret(each.name), wrong=wrong)] = None
    return list(found)


def missing_values(
    needed: Iterable[Needed], *, settings: Collection[Named], secrets: Collection[Named]
) -> list[Needed]:
    """The needed values with no value: `settings` and `secrets` are the (connection, name) pairs the environment holds."""
    return [each for each in needed if (each.connection, each.name) not in (secrets if each.is_secret else settings)]


def slices_with_parent(entries: Entries) -> list[str]:
    """The routes that replace whole slices and wait for a parent, which the flow library refuses since #202 item 12."""
    return [
        name
        for name, definition in entries
        if definition.get("write_mode") == "replace_slice" and definition.get("parent")
    ]


def never_served(version: str, *, live: str | None, has_served: bool) -> bool:
    """Whether switching to `version` goes back past the switched-on `live` version to one that never served here."""
    return live is not None and not has_served and is_older(version, live)
