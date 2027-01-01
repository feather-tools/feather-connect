"""What a connector package declares: its `Capabilities`, its named `Stream`s (reads) and `Operation`s (writes) (ADR 0041).

Plain declarations, checked when they are made, so a mistake stops the import with what is wrong
and how to fix it. A stream names its `Source` class, an operation its `Destination` class, each
with its key, optional shape, default options and the options a flow may set. *Options* are the
class's constructor keywords, code-level; the connection's settings are what an operator sets
(design decision 1). A flow's own stream or operation may be built on the package's
(`based_on`), keeping what it does not give itself. A *general* stream or operation (`general=`)
takes its key, and a stream how change is found, from the options a flow binds it with, and may
name the options it can't do without (`needs=`), and why (`why_needed=`) (connector-postgres, design decision 1). An operation may name a write that changes
nothing (`check_write`), which the self-check runs on the connection's write side; it must leave
the other system as it was (design decision 5). `ConnectorPackage` binds them
(`fcon_sdk.kit.package`). Never imports the server or the command line.
"""

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Literal, cast

from fcon_sdk.change_detection import ChangeDetection, Cursor, Events, Full
from fcon_sdk.connectors import DELETES, REPEAT_SAFE, WRITE_MODES, Context, Deletes, Destination, RepeatSafe, Source
from fcon_sdk.core.shape import read_shape, shape_json
from fcon_sdk.declarations import check_name
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import is_count

type ReadMode = Literal["cursor", "full", "events"]
type Check = Callable[[Context], None]  # signs in, or tries a write that changes nothing; raises with why it could not
type MakeGeneral = Callable[[Mapping[str, object]], General]  # a general part's key and change, from the flow's options

READ_MODES: tuple[ReadMode, ...] = ("cursor", "full", "events")  # the kinds of change detection a stream can read by


@dataclass(frozen=True)
class General:
    """What a general stream or operation takes from the options a flow binds it with: its key, and a stream's change.

    `change` is how a stream's change is found; an operation's is None.
    """

    key: str
    change: ChangeDetection | None = None


@dataclass(frozen=True)
class Capabilities:
    """What a connector package can do: how it reads, how a write is safe to repeat, its deletes, its call limits.

    `read_modes` are the kinds of change detection its streams read by; `repeat_safe` and
    `deletes` are those of its operations (`Destination`); the call limits are the other
    system's, per minute and per day, None when it has none.
    """

    read_modes: tuple[ReadMode, ...] = ()
    repeat_safe: RepeatSafe | None = None
    deletes: Deletes = "apply"
    calls_per_minute: int | None = None
    calls_per_day: int | None = None

    def __post_init__(self) -> None:
        where = "Capabilities"
        if unknown := [mode for mode in self.read_modes if mode not in READ_MODES]:
            raise FlowCodeError(
                "bad-read-mode", where, f"the read mode {unknown[0]!r} is unknown", f"Give {', '.join(READ_MODES)}."
            )
        if self.repeat_safe is not None and self.repeat_safe not in REPEAT_SAFE:
            raise FlowCodeError(
                "bad-repeat-safe",
                where,
                f"repeat_safe is {self.repeat_safe!r}",
                f"Give one of {', '.join(REPEAT_SAFE)}, or None for a package that only reads.",
            )
        if self.deletes not in DELETES:
            raise FlowCodeError(
                "bad-deletes", where, f"deletes is {self.deletes!r}", f"Give one of {', '.join(DELETES)}."
            )
        for limit in (self.calls_per_minute, self.calls_per_day):
            if limit is not None and not is_count(limit, least=1):
                raise FlowCodeError(
                    "bad-call-limit",
                    where,
                    f"a call limit of {limit!r} is not a whole number from 1 up",
                    "Give the other system's limit, such as calls_per_minute=100, or None for none.",
                )

    def as_json(self) -> dict[str, object]:
        """The capabilities as the catalog keeps them."""
        return {
            "read_modes": list(self.read_modes),
            "repeat_safe": self.repeat_safe,
            "deletes": self.deletes,
            "calls_per_minute": self.calls_per_minute,
            "calls_per_day": self.calls_per_day,
        }


def check_function(code: str, where: str, given: object) -> None:
    """Refuses a check that cannot be called with a `ctx`: `code` names the refusal, `where` the declaration.

    An async, generator or async generator function is refused too: calling it runs none of its body, so it would always pass.
    """
    if given is None:
        return
    deferred = (
        inspect.iscoroutinefunction(given) or inspect.isgeneratorfunction(given) or inspect.isasyncgenfunction(given)
    )
    if not callable(given) or deferred:
        raise FlowCodeError(
            code,
            where,
            f"it is given {given!r}",
            "Give a plain function that takes ctx and raises when the check fails.",
        )


def _check_part(kind: str, part: Stream | Operation, base: type) -> None:
    """Refuses a stream or operation whose name, class, key, general part or shape cannot be used; `base` is the class it needs."""
    check_name(kind, part.name)
    where = f"{kind} {part.name}"
    made_by = cast(object, part.made_by)  # the code that made it is not type-checked
    if not (isinstance(made_by, type) and issubclass(made_by, base)):
        raise FlowCodeError(
            f"not-a-{base.__name__.lower()}-class",
            where,
            f"it is made by {made_by!r}",
            f"Give a {base.__name__} class, not an instance.",
        )
    if part.based_on is None and part.general is None and not part.key:
        raise FlowCodeError(
            f"{kind}-without-key",
            where,
            f"the {kind} {part.name} has no key",
            'Name the field that identifies a record, such as key="invoice_id", or build on one with based_on=.',
        )
    _check_general(where, part)
    if part.shape is not None:
        try:
            read_shape(part.shape)
        except ValueError as err:
            raise FlowCodeError(
                "bad-shape",
                where,
                str(err),
                "Give each field one of str, int, float, Decimal, bool, date, datetime, dict or list, or one | None.",
            ) from None


def _check_general(where: str, part: Stream | Operation) -> None:
    """Refuses a `general` that is not a function, or an option the part `needs` that a flow cannot set."""
    general = cast(object, part.general)  # the code that made it is not type-checked
    if general is not None and not callable(general):
        raise FlowCodeError(
            "general-not-a-function",
            where,
            f"it is given {general!r}",
            "Give a function of the flow's options that returns General(key, change).",
        )
    if unset := [option for option in part.needs if option not in part.overridable]:
        raise FlowCodeError(
            "needs-not-overridable",
            where,
            f"the {where} needs {', '.join(unset)}, which a flow cannot set",
            f"Add {', '.join(unset)} to overridable=.",
        )


@dataclass(frozen=True)
class Stream:
    """A named read a package offers: its `Source` class, key, change detection, shape and options.

    `defaults` are the options the class is made with; `overridable` names those a flow may set.
    A flow's own stream may give `based_on`, the name of the package's stream it builds on: it
    keeps that one's key, change, shape and defaults unless it gives its own (design decision 3).
    A general stream gives `general`, which makes its key and change from its defaults and the
    flow's options when it is bound, and may leave both out here; `needs` are the options binding
    it can't do without, each one a flow may set, and `why_needed` says why one is, for the
    refusal of a flow that leaves it out.
    """

    name: str
    source: type[Source]
    key: str | None = None
    change: ChangeDetection | None = None
    shape: Mapping[str, object] | None = None
    defaults: Mapping[str, object] = field(default_factory=dict[str, object])
    overridable: tuple[str, ...] = ()
    based_on: str | None = None
    general: MakeGeneral | None = None
    needs: tuple[str, ...] = ()
    why_needed: Mapping[str, str] = field(default_factory=dict[str, str])

    def __post_init__(self) -> None:
        _check_part("stream", self, Source)
        change = cast(object, self.change)  # the code that made it is not type-checked
        if self.based_on is None and self.general is None and not isinstance(change, Cursor | Full | Events):
            raise FlowCodeError(
                "stream-without-change",
                f"stream {self.name}",
                f"the stream {self.name} does not say how change is found",
                'Give change=Cursor("updated_at"), Full() or Events(), or build on one with based_on=.',
            )

    @property
    def made_by(self) -> type[Source]:
        """The class the stream's source is made from."""
        return self.source

    def built_on(self, base: Stream) -> Stream:
        """This stream, with what it does not give itself taken from `base`, the package's stream it builds on."""
        return replace(
            self,
            key=self.key or base.key,
            change=self.change or base.change,
            shape=self.shape if self.shape is not None else base.shape,
            defaults={**base.defaults, **self.defaults},
        )

    def as_json(self) -> dict[str, object]:
        """The stream as the catalog lists it among its package's; a general one says so, and what it needs."""
        return {
            "name": self.name,
            "key": self.key,
            "change": None if self.change is None else self.change.as_json(),
            "shape": _shape_json(self.shape),
            "overridable": list(self.overridable),
        } | _general_json(self)


@dataclass(frozen=True)
class Operation:
    """A named write a package offers: its `Destination` class, key, shape and options.

    The class is made with the operation's name, as a `Destination` is made with its name, and
    its options as keywords. `defaults`, `overridable` and `based_on` are as a `Stream`'s.
    `check_write`, when given, tries a write that changes nothing on the other system with the
    write side's settings (`ctx.settings`), and raises with why it could not; an operation
    without one is "not tried" by the self-check. `general`, `needs` and `why_needed` are as a `Stream`'s; an
    operation's `General` gives only its key. Its class says how it writes (`write_mode`), so the catalog lists the
    mode its routes write with (Codex's review).
    """

    name: str
    destination: type[Destination]
    key: str | None = None
    shape: Mapping[str, object] | None = None
    defaults: Mapping[str, object] = field(default_factory=dict[str, object])
    overridable: tuple[str, ...] = ()
    based_on: str | None = None
    check_write: Check | None = None
    general: MakeGeneral | None = None
    needs: tuple[str, ...] = ()
    why_needed: Mapping[str, str] = field(default_factory=dict[str, str])

    def __post_init__(self) -> None:
        _check_part("operation", self, Destination)
        check_function("check-write-not-a-function", f"operation {self.name}", self.check_write)
        if self.destination.write_mode not in WRITE_MODES:
            raise FlowCodeError(
                "no-write-mode",
                f"operation {self.name}",
                f"{self.destination.__name__} does not say how it writes",
                f"Set write_mode on the class to one of {', '.join(WRITE_MODES)}.",
            )

    @property
    def made_by(self) -> type[Destination]:
        """The class the operation's destination is made from."""
        return self.destination

    def built_on(self, base: Operation) -> Operation:
        """This operation, with what it does not give itself taken from `base`, the package's operation it builds on."""
        return replace(
            self,
            key=self.key or base.key,
            shape=self.shape if self.shape is not None else base.shape,
            defaults={**base.defaults, **self.defaults},
            check_write=self.check_write or base.check_write,
        )

    def as_json(self) -> dict[str, object]:
        """The operation as the catalog lists it among its package's, with how it writes and how that is safe to repeat."""
        return {
            "name": self.name,
            "key": self.key,
            "shape": _shape_json(self.shape),
            "write_mode": self.destination.write_mode,
            "repeat_safe": self.destination.repeat_safe,
            "deletes": self.destination.deletes,
            "overridable": list(self.overridable),
        } | _general_json(self)


def _general_json(part: Stream | Operation) -> dict[str, object]:
    """That a part is general and what it needs, for the catalog; empty for one that is not, so its listing is unchanged."""
    return {} if part.general is None else {"general": True, "needs": list(part.needs)}


def _shape_json(shape: Mapping[str, object] | None) -> dict[str, dict[str, object]] | None:
    """A declared shape as the catalog keeps it, or None."""
    return None if shape is None else shape_json(read_shape(shape))
