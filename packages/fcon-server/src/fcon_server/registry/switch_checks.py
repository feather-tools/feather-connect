"""The switch-on checks that are plain rules (package-switch, design decision 5; #64 point 4).

`needed_values` lists the secrets of a version's datasets' and routes' connectors, and the settings
they mark as required with no default, by connection; `missing_values` keeps those with no value in
the environment. `never_served` refuses going back to an older version that has never served
(R2.21). The switch (`switching`) reads the values and asks these; flows waiting for another
package's data are `fcon_server.catalog.waiting`'s.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from fcon_server.connections.named import connection_of, connector_of, side_name, side_of, uses
from fcon_server.registry.version_order import is_older


@dataclass(frozen=True)
class Needed:
    """A value a connection needs before a version may run: a setting, or a secret, by its name on the server."""

    connection: str
    name: str
    is_secret: bool

    def problem(self) -> str:
        """What is wrong when it has no value."""
        what = "secret" if self.is_secret else "setting"
        return f"the connection {self.connection} has no value for its {what} {self.name}"


def _needed_of(connector: Mapping[str, Any], connection: str) -> list[Needed]:
    """The values one connector needs, named as the server names them (`<side>.<name>`).

    Every secret but one that may be left unset, its type allowing null (a secret field's default is
    only the secret's name, `fcon_sdk.settings`), and each plain setting its schema requires with
    no default.
    """
    schema = cast(Mapping[str, Any], connector.get("settings_schema") or {})
    properties = cast(Mapping[str, Mapping[str, Any]], schema.get("properties", {}))
    required = {str(each) for each in cast(list[object], schema.get("required", []))}
    side = side_of(connector)
    needed: list[Needed] = []
    for field, described in properties.items():
        secret = described.get("x-fcon-secret")
        if secret is not None:
            if "null" not in described.get("type", ""):
                needed.append(Needed(connection, side_name(side, str(secret)), is_secret=True))
        elif field in required and "default" not in described:
            needed.append(Needed(connection, side_name(side, str(field)), is_secret=False))
    return needed


def needed_values(entries: Iterable[tuple[str, Mapping[str, Any]]]) -> list[Needed]:
    """The values the entries' connectors need, each once, in the order they are first met; `entries` are (name, definition)."""
    found: dict[Needed, None] = {}
    for name, definition in entries:
        for use in uses(name, definition):
            connector, connection = connector_of(use.definition), connection_of(use.definition)
            if connector is not None and connection is not None:
                found |= dict.fromkeys(_needed_of(connector, connection))
    return list(found)


def missing_values(
    needed: Iterable[Needed], *, settings: set[tuple[str, str]], secrets: set[tuple[str, str]]
) -> list[Needed]:
    """The needed values with no value: `settings` and `secrets` are the (connection, name) pairs the environment holds."""
    return [each for each in needed if (each.connection, each.name) not in (secrets if each.is_secret else settings)]


def never_served(version: str, *, live: str | None, has_served: bool) -> bool:
    """Whether switching to `version` goes back past the switched-on `live` version to one that never served here."""
    return live is not None and not has_served and is_older(version, live)
