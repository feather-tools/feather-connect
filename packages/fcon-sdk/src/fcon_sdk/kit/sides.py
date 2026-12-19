"""A connection's side, checked before a bound connector's first call (connector-packages, design decision 4; R13.20).

A stream's source reads through its connection's read side, an operation's destination writes
through its write side. When no value of that side is given (no setting by an operator, the
project or the environment, no secret), the call fails before anything is called, as
`read-not-configured` or `write-not-configured`, naming the connection and how to set the side.
A connector bound from no package is never refused here. The package host checks it; the
self-check uses `is_side_set` to say a side is not configured. Never imports the server or the
command line.
"""

from collections.abc import Mapping

from fcon_sdk.connectors import Destination, Source
from fcon_sdk.errors import FlowCodeError


def is_side_set(settings: Mapping[str, Mapping[str, object]], secrets: Mapping[str, str]) -> bool:
    """Whether a side is given any value: a setting in a layer of `settings` ("project", "environment"), or a secret."""
    return bool(secrets) or any(values for values in settings.values())


def check_side(
    connector: Source | Destination, settings: Mapping[str, Mapping[str, object]], secrets: Mapping[str, str]
) -> None:
    """Refuses a call through a package's connection whose side the task was given no value of.

    `settings` and `secrets` are the task's, already its connector's side's only. Raises
    `FlowCodeError` (`read-not-configured`, `write-not-configured`) naming the connection.
    """
    binding = connector.binding
    if binding is None or is_side_set(settings, secrets):
        return
    side, connection = binding.side, connector.connection
    raise FlowCodeError(
        f"{side}-not-configured",
        f"connection {connection}",
        f"{side} not configured",
        f'Set the {side} side of {connection}: fcon connections set {connection} {side}.<setting> <value> --reason "...", '
        f'or fcon connections set-secret {connection} {side}.<secret> --reason "...".',
    )
