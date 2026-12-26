"""The `fcon connectors list` command: the connector packages the recorded code uses (connector-packages, decision 6).

It acts as `system:cli` in the request's tenant, through the catalog's service for the packages in
use, which reads only what recording stored: never the code installed on the machine it runs on.
Each package is a block, two apart by a blank line: a first line naming it as people read it
("Connector for Till 1.2"), its distribution and the flow packages that use it, then a line each,
indented, for its connections, flows, limits, how it reads and writes, and each stream and
operation. The words are the service's, so the Connectors pages say the same.
`fcon connectors check` is `fcon connections test` (`fcon_cli.connections`).
"""

from typing import TextIO

from fcon_cli.services import cli_caller, open_store
from fcon_cli.settings import DatabaseSettings
from fcon_server.catalog.connector_packages import (
    OperationInUse,
    PackageInUse,
    StreamInUse,
    deletes_text,
    in_use,
    key_text,
    limits_text,
    reading_text,
    reads_text,
    safe_to_repeat_text,
)

NONE_IN_USE = "no connector package is in use: none of the recorded code uses one."


def _stream_line(stream: StreamInUse) -> str:
    """A stream's line: its key and how it finds changes."""
    read_by = reading_text(stream.change, stream.change_field, general=stream.general)
    return f"  stream {stream.name}: key {key_text(stream.key, general=stream.general)}, read by {read_by}"


def _operation_line(operation: OperationInUse) -> str:
    """An operation's line: its key and how its writes are safe to repeat."""
    return (
        f"  operation {operation.name}: key {key_text(operation.key, general=operation.general)}, "
        f"{safe_to_repeat_text(operation.repeat_safe, general=operation.general)}"
    )


def _writes(package: PackageInUse) -> str:
    """How the package's writes are safe to repeat and what they do with a delete; "nothing" when it has no operation."""
    if not package.operations:
        return "nothing"
    capabilities = package.capabilities
    repeats = safe_to_repeat_text(capabilities.repeat_safe, general=package.leaves_repeats_to_flows)
    return f"{repeats}; deletes {deletes_text(capabilities.deletes)}"


def _block(package: PackageInUse) -> list[str]:
    """The lines of one package in use."""
    used_by = ", ".join(f"{each.package} {each.version}" for each in package.used_by)
    connections = ", ".join(package.connections) or "none"
    return [
        f"{package.display_name} {package.version} ({package.name}), used by {used_by}",
        f"  connection{'s' if len(package.connections) > 1 else ''}: {connections}",
        f"  flows: {', '.join(package.flows) or 'none yet'}",
        f"  limits: {limits_text(package.capabilities)}",
        f"  reads by: {reads_text(package.capabilities)}",
        f"  writes: {_writes(package)}",
        *(_stream_line(each) for each in package.streams),
        *(_operation_line(each) for each in package.operations),
    ]


def show_list(settings: DatabaseSettings, out: TextIO) -> None:
    """Print on `out` every connector package the recorded code uses now, a block each, or that none is in use."""
    packages = in_use(open_store(settings), cli_caller())
    if not packages:
        print(NONE_IN_USE, file=out)
        return
    print("\n\n".join("\n".join(_block(each)) for each in packages), file=out)
