"""A connector package's one object, and binding its streams and operations by name (ADR 0041; design decisions 1 to 3).

`ConnectorPackage` holds what a package declares: its distribution's name, the system it
connects to, its connection's `Settings` class, its capabilities, streams and operations, and
its sign-in `check`, which the self-check runs once per side of a connection.
`stream(name, connection=..., **options)` and `operation(...)` check the options against those
the package lets a flow set, make today's `Source` or `Destination` with the defaults and the
options, and set its connection, its settings class and its `Binding`. `own_stream` and
`own_operation` bind a flow's own one on the package's connection, built on the package's when
it says `based_on`. A general stream or operation is bound with the key and change its `general`
makes from the defaults and options, once every option it `needs` is given (connector-postgres,
design decision 1). The version is the installed distribution's, never written by hand.

Each refused binding raises `FlowCodeError` and logs one line on `fcon.connectors`, naming the
binding and what is wrong, never a value given. Never imports the server or the command line.
"""

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from importlib.metadata import PackageNotFoundError, version
from typing import Any, Literal, cast

from fcon_sdk.change_detection import ChangeDetection
from fcon_sdk.connectors import Destination, Source
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit.parts import Capabilities, Check, Operation, Stream, check_function
from fcon_sdk.kit.sign_in import OAuth2
from fcon_sdk.kit.sign_in_choice import SignInChoice
from fcon_sdk.settings import Settings

type Kind = Literal["stream", "operation"]
type Side = Literal["read", "write"]

log = logging.getLogger("fcon.connectors")

_PACKAGE = re.compile(r"[a-z][a-z0-9-]{0,63}")  # the catalog's rule for a package's name (fcon_sdk.catalog)


@dataclass(frozen=True)
class Binding:
    """Which connector package's stream or operation a bound `Source` or `Destination` was made from.

    `made_from` is the stream or operation as bound: a flow's own one already merged with the
    package's it is built on. `own` says the flow declared it; `version` is the package's
    installed version when it was bound.
    """

    package: ConnectorPackage
    version: str
    made_from: Stream | Operation
    own: bool = False

    @property
    def kind(self) -> Kind:
        """Whether it is a stream or an operation."""
        return "stream" if isinstance(self.made_from, Stream) else "operation"

    @property
    def side(self) -> Side:
        """The connection's side it uses: a stream reads, an operation writes (R13.20)."""
        return "read" if isinstance(self.made_from, Stream) else "write"

    @property
    def name(self) -> str:
        """The stream's or operation's name."""
        return self.made_from.name

    @property
    def based_on(self) -> str | None:
        """The name of the package's stream or operation a flow's own one builds on, or None."""
        return self.made_from.based_on

    @property
    def key(self) -> str | None:
        """The field that identifies a record, for a declaration that gives none."""
        return self.made_from.key

    @property
    def change(self) -> ChangeDetection | None:
        """How a stream's change is found, for a dataset that gives none; None for an operation."""
        return self.made_from.change if isinstance(self.made_from, Stream) else None

    @property
    def shape(self) -> Mapping[str, object] | None:
        """The fields and their types, for a declaration that gives none."""
        return self.made_from.shape


@dataclass(frozen=True, eq=False)
class ConnectorPackage:
    """A connector package: its distribution's `name`, the `system` it connects to, its connection, and what it offers.

    `name` is the installed distribution's (`fcon-connector-till`); `connection` is the
    `Settings` class of what an operator sets for each side of a connection (addresses, users,
    secrets). `check`, when given, signs in to the other system with one side's settings
    (`ctx.settings`) and raises with why it could not. `sign_in`, when given, says the connection
    signs in with OAuth2 and which of its fields hold the sign-in's parts, or which ways an
    operator may choose for each side (`SignInChoice`); the hub then signs in for the package
    (oauth2-tokens, design decision 1; ADR 0057). Made once, in the package's own code, and
    bound by the flows that use it.
    """

    name: str
    system: str
    connection: type[Settings]
    capabilities: Capabilities = field(default_factory=Capabilities)
    streams: Sequence[Stream] = ()
    operations: Sequence[Operation] = ()
    check: Check | None = None
    sign_in: OAuth2 | SignInChoice | None = None

    def __post_init__(self) -> None:
        where = f"package {self.name!r}"
        name = cast(object, self.name)  # the code that made it is not type-checked
        if not isinstance(name, str) or not _PACKAGE.fullmatch(name):
            raise FlowCodeError(
                "bad-package-name",
                where,
                f"{self.name!r} cannot name a connector package",
                "Give its distribution's name: a letter, then up to 63 of a-z, 0-9 and -, such as fcon-connector-till.",
            )
        connection = cast(object, self.connection)  # the code that made it is not type-checked
        if not (isinstance(connection, type) and issubclass(connection, Settings)):
            raise FlowCodeError(
                "connection-not-settings",
                where,
                f"its connection is {connection!r}",
                "Give the Settings class of what an operator sets for a connection.",
            )
        check_function("check-not-a-function", where, self.check)
        self._check_sign_in(where)
        for kind, parts in (("stream", self.streams), ("operation", self.operations)):
            names = [part.name for part in parts]
            if twice := next((name for name in names if names.count(name) > 1), None):
                raise FlowCodeError(
                    f"{kind}-named-twice", where, f"two {kind}s are named {twice}", f"Give each {kind} its own name."
                )

    def _check_sign_in(self, where: str) -> None:
        """Refuses a sign-in that is neither an `OAuth2` declaration nor a `SignInChoice`, or that does not fit the connection."""
        sign_in = cast(object, self.sign_in)  # the code that made it is not type-checked
        if sign_in is None:
            return
        if not isinstance(sign_in, OAuth2 | SignInChoice):
            raise FlowCodeError(
                "sign-in-not-oauth2",
                where,
                f"its sign-in is {sign_in!r}",
                "Give OAuth2(...) or SignInChoice(kinds=...) naming the connection's fields, or leave sign_in out.",
            )
        sign_in.check_fields(self.connection.schema(), where)

    def connection_schema(self) -> dict[str, Any]:
        """The connection's JSON Schema as the catalog keeps it, each field of its sign-in marked."""
        schema = self.connection.schema()
        return schema if self.sign_in is None else self.sign_in.marked(schema)

    @property
    def display_name(self) -> str:
        """The package as people read it: "Connector for Till"."""
        return f"Connector for {self.system}"

    def stream(self, name: str, *, connection: str, **options: object) -> Source:
        """The package's stream `name`, as a `Source` reading through `connection`, with `options` a flow may set.

        Raises `FlowCodeError` for a stream the package does not offer, an option it does not let
        a flow set, or a package that is not installed.
        """
        stream = self._offered(self.streams, "stream", name)
        self._check_options("stream", stream, options)
        return self._bound_source(stream, connection, options, own=False)

    def operation(self, name: str, *, connection: str, **options: object) -> Destination:
        """The package's operation `name`, as a `Destination` writing through `connection`, with `options` a flow may set.

        Raises `FlowCodeError` as `stream` does.
        """
        operation = self._offered(self.operations, "operation", name)
        self._check_options("operation", operation, options)
        return self._bound_destination(operation, connection, options, own=False)

    def own_stream(self, stream: Stream, *, connection: str) -> Source:
        """The flow's own `stream`, as a `Source` reading through `connection`, built on the package's when it says so.

        Raises `FlowCodeError` when it builds on a stream the package does not offer, or the
        package is not installed.
        """
        if stream.based_on is not None:
            stream = stream.built_on(self._offered(self.streams, "stream", stream.based_on))
        return self._bound_source(stream, connection, {}, own=True)

    def own_operation(self, operation: Operation, *, connection: str) -> Destination:
        """The flow's own `operation`, as a `Destination` writing through `connection`, built on the package's when it says so.

        Raises `FlowCodeError` as `own_stream` does.
        """
        if operation.based_on is not None:
            operation = operation.built_on(self._offered(self.operations, "operation", operation.based_on))
        return self._bound_destination(operation, connection, {}, own=True)

    def _bound_source(self, stream: Stream, connection: str, options: Mapping[str, object], *, own: bool) -> Source:
        """A source made from `stream` with its defaults and `options`, bound to `connection`."""
        given = {**stream.defaults, **options}
        stream = self._made_general(stream, given)
        source = stream.source(**given)
        self._bind(source, Binding(self, self._version(stream), stream, own), connection)
        return source

    def _bound_destination(
        self, operation: Operation, connection: str, options: Mapping[str, object], *, own: bool
    ) -> Destination:
        """A destination made from `operation`, named after it, with its defaults and `options`, bound to `connection`.

        Refused when it writes otherwise than its class says, which is the mode the catalog lists (Codex's review).
        """
        given = {**operation.defaults, **options}
        operation = self._made_general(operation, given)
        destination = operation.destination(operation.name, **given)
        if destination.write_mode != operation.destination.write_mode:
            raise FlowCodeError(
                "write-mode-changed",
                f"operation {operation.name}",
                f"it writes {destination.write_mode!r}, though its class says {operation.destination.write_mode!r}",
                "Give each write mode an operation of its own, whose class says it.",
            )
        self._bind(destination, Binding(self, self._version(operation), operation, own), connection)
        return destination

    def _made_general[P: (Stream, Operation)](self, part: P, given: Mapping[str, object]) -> P:
        """A general part with the key (and a stream's change) its `general` makes from `given`; any other as it is.

        Refused when `given` lacks an option the part needs, naming each one, with the package's words for why.
        """
        if missing := [option for option in part.needs if option not in given]:
            kind = "stream" if isinstance(part, Stream) else "operation"
            why = "".join(f": {part.why_needed[option]}" for option in missing if option in part.why_needed)
            raise self._refused(
                part,
                "needs-option",
                f"the {kind} {part.name} needs {_listed(missing)} from the flow{why}",
                f"Give {', '.join(f'{option}=' for option in missing)} when the flow binds the {kind} {part.name}.",
            )
        if part.general is None:
            return part
        made = part.general(given)
        if isinstance(part, Stream):
            return replace(part, key=made.key, change=made.change)
        return replace(part, key=made.key)

    def _bind(self, connector: Source | Destination, binding: Binding, connection: str) -> None:
        """Sets the connector's connection, its settings class (the package's connection's) and its binding."""
        connector.connection = connection
        connector.settings = self.connection
        connector.binding = binding

    def _version(self, part: Stream | Operation) -> str:
        """The installed distribution's version; refused when it is not installed."""
        try:
            return version(self.name)
        except PackageNotFoundError:
            raise self._refused(
                part,
                "package-not-installed",
                f"{self.name} is not installed",
                f"Install it in the flow package's environment, such as uv add {self.name}.",
            ) from None

    def _offered[P: (Stream, Operation)](self, parts: Sequence[P], kind: Kind, name: str) -> P:
        """The stream or operation of that name the package offers; refused when it offers none."""
        found = next((part for part in parts if part.name == name), None)
        if found is None:
            offered = f"Use one of: {', '.join(part.name for part in parts)}; or" if parts else "Or"
            raise self._refused_name(
                kind,
                name,
                f"no-such-{kind}",
                f"{self.name} offers no {kind} {name}",
                f"{offered} add the flow's own with own_{kind}.",
            )
        return found

    def _check_options(self, kind: Kind, part: Stream | Operation, options: Mapping[str, object]) -> None:
        """Refuses an option the package does not let a flow set, naming the ones it does (design decision 2)."""
        refused = sorted(set(options) - set(part.overridable))
        if not refused:
            return
        allowed = f"A flow can set: {', '.join(part.overridable)}." if part.overridable else ""
        raise self._refused(
            part,
            "option-not-overridable",
            f"the {kind} {part.name} does not let a flow set {', '.join(refused)}",
            allowed or "A flow can set none of its options.",
        )

    def _refused(self, part: Stream | Operation, code: str, message: str, fix: str) -> FlowCodeError:
        """The refusal of binding `part`, logged once."""
        return self._refused_name("stream" if isinstance(part, Stream) else "operation", part.name, code, message, fix)

    def _refused_name(self, kind: Kind, name: str, code: str, message: str, fix: str) -> FlowCodeError:
        """The refusal of binding the `kind` `name`, for `raise`, logged once on `fcon.connectors` without a value given."""
        log.warning("refused binding the %s %s of %s: %s: %s", kind, name, self.name, code, message)
        return FlowCodeError(code, f"{kind} {name} of {self.name}", message, fix)


def _listed(options: Sequence[str]) -> str:
    """Options as a sentence names them, each with its article: "a table and a key", "a sheet, a key and an outlet"."""
    named = [f"{'an' if option[0] in 'aeiou' else 'a'} {option}" for option in options]
    return named[0] if len(named) == 1 else f"{', '.join(named[:-1])} and {named[-1]}"
