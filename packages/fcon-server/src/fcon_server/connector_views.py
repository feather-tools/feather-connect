"""What the Connectors pages print: the list of connector packages in use, and a package's page (connector-packages, decision 8).

Each view function takes what `fcon_server.catalog.connector_packages` read and gives a frozen
dataclass of texts and addresses, so the templates only print. The list has one line per package
in use at one version: its name ("Connector for Till") linked to its page, its version, how many
streams and operations it has, and the flow packages that use it; with none, what to run to list
them from the command line. A package's page says what it can do and what uses it, its
connections linked to their pages, then its streams and its operations. The words for a
package's parts are the service's, so the pages and `fcon connectors list` say the same.
"""

from dataclasses import dataclass
from urllib.parse import quote

from fcon_server.catalog.connector_packages import (
    OperationInUse,
    PackageInUse,
    StreamInUse,
    deletes_text,
    key_text,
    limits_text,
    reading_text,
    reads_text,
    repeat_text,
    safe_to_repeat_text,
)
from fcon_server.connection_views import connection_path
from fcon_server.run_views import CONNECTORS_PATH, Link, Shell, Who, shell

LIST_COMMAND = "fcon connectors list"


def package_path(name: str, version: str) -> str:
    """A package's page: `/connectors/<name>/<version>`."""
    return f"{CONNECTORS_PATH}/{quote(name, safe='')}/{quote(version, safe='')}"


def used_by_text(package: PackageInUse) -> str:
    """The flow packages that use the package, each at its latest recorded version: "shop-flows 1.0"."""
    return ", ".join(f"{each.package} {each.version}" for each in package.used_by)


# -- the list ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ListLine:
    """A package in use as the list shows it."""

    name: str
    href: str
    version: str
    streams: str
    operations: str
    used_by: str


@dataclass(frozen=True)
class ListView:
    """The Connectors page: one line per package in use; with none, `empty` and the command that lists them."""

    shell: Shell
    lines: tuple[ListLine, ...]
    empty: str = "No connector package is in use. A package appears here once recorded code uses one."
    command: str = LIST_COMMAND


def list_view(who: Who, packages: list[PackageInUse]) -> ListView:
    """The Connectors page for `who`."""
    lines = tuple(
        ListLine(
            name=each.display_name,
            href=package_path(each.name, each.version),
            version=each.version,
            streams=str(len(each.streams)),
            operations=str(len(each.operations)),
            used_by=used_by_text(each),
        )
        for each in packages
    )
    return ListView(shell=shell(who, current=CONNECTORS_PATH, heading="Connectors", path=CONNECTORS_PATH), lines=lines)


# -- a package ------------------------------------------------------------------------------


@dataclass(frozen=True)
class AboutLine:
    """A row of a package's "About": its label, and its text or its links."""

    label: str
    text: str
    links: tuple[Link, ...] = ()


@dataclass(frozen=True)
class StreamLine:
    """A stream as its package's page shows it."""

    name: str
    key: str
    read_by: str
    may_set: str


@dataclass(frozen=True)
class OperationLine:
    """An operation as its package's page shows it."""

    name: str
    key: str
    safe_to_repeat: str
    deletes: str
    may_set: str


@dataclass(frozen=True)
class PackageView:
    """A package's page: what it can do and what uses it, its streams and its operations, or that it offers none."""

    shell: Shell
    about: tuple[AboutLine, ...]
    streams: tuple[StreamLine, ...]
    operations: tuple[OperationLine, ...]
    no_streams: str = "It offers no stream."
    no_operations: str = "It offers no operation."


def _may_set(options: tuple[str, ...]) -> str:
    """The options a flow may set, or "nothing"."""
    return ", ".join(options) or "nothing"


def _stream_line(stream: StreamInUse) -> StreamLine:
    """A stream's row on its package's page: its name, key, how it reads changes, what a flow may set."""
    return StreamLine(
        name=stream.name,
        key=key_text(stream.key, general=stream.general),
        read_by=reading_text(stream.change, stream.change_field, general=stream.general),
        may_set=_may_set(stream.overridable),
    )


def _operation_line(operation: OperationInUse) -> OperationLine:
    """An operation's row on its package's page: its name, key, whether it is safe to repeat and deletes, what a flow may set."""
    return OperationLine(
        name=operation.name,
        key=key_text(operation.key, general=operation.general),
        safe_to_repeat=repeat_text(operation.repeat_safe, general=operation.general),
        deletes=deletes_text(operation.deletes),
        may_set=_may_set(operation.overridable),
    )


def _about(package: PackageInUse) -> tuple[AboutLine, ...]:
    """The rows of a package's "About": its version and name, connections, limits, reads and writes, what uses it."""
    capabilities = package.capabilities
    links = tuple(Link(name, connection_path(name)) for name in package.connections)
    repeats = safe_to_repeat_text(capabilities.repeat_safe, general=package.leaves_repeats_to_flows)
    return (
        AboutLine("Version", package.version),
        AboutLine("Package", package.name),
        AboutLine("Connections" if len(links) > 1 else "Connection", "" if links else "none", links),
        AboutLine("Limits", limits_text(capabilities)),
        AboutLine("Reads by", reads_text(capabilities)),
        AboutLine("Writes", repeats if package.operations else "nothing"),
        AboutLine("Deletes", deletes_text(capabilities.deletes)),
        AboutLine("Used by", used_by_text(package)),
        AboutLine("Flows", ", ".join(package.flows) or "none yet"),
    )


def package_view(who: Who, package: PackageInUse) -> PackageView:
    """A package's page for `who`."""
    path = package_path(package.name, package.version)
    heading = package.display_name
    return PackageView(
        shell=shell(
            who,
            current=CONNECTORS_PATH,
            heading=heading,
            path=path,
            crumbs=(Link("Connectors", CONNECTORS_PATH), Link(heading, path)),
        ),
        about=_about(package),
        streams=tuple(_stream_line(each) for each in package.streams),
        operations=tuple(_operation_line(each) for each in package.operations),
    )
