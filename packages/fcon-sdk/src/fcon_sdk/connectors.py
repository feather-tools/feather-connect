"""The base classes a connector subclasses: `Source` reads, `Destination` writes (#49 rounds 3 to 6).

A source yields blocks; the hub works out what changed. A destination receives a block of
changes and answers with an outcome per change; one without bulk writes implements only
`write_each`. Optional methods are left as they are here when a connector does not have them;
`implements` tells the hub which ones a connector has. A connector is constructed with names
(a connection's, a table's), never a password, and connects nowhere until the hub calls it. Its
`settings` class says what an operator can set for it; its `connection` names the outside system
whose values an operator sets on the server, and its optional `test` signs in to it
(connection-secrets decisions 1 and 6). One made from a connector package's stream or operation
carries its `binding` (ADR 0041).
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from logging import Logger
from typing import TYPE_CHECKING, ClassVar, Literal, Protocol

from fcon_sdk.changes import Block, Change, ChangeBlock, Outcome, Outcomes, Record
from fcon_sdk.settings import Secret, Settings
from fcon_sdk.values import Partition, Position

if TYPE_CHECKING:
    from fcon_sdk.kit.package import Binding

type RepeatSafe = Literal["update_by_key", "same_transaction", "idempotency_key", "external_id", "search_first"]
type Deletes = Literal["apply", "skip", "soft"]
type WriteMode = Literal["upsert", "replace_slice", "append"]

REPEAT_SAFE: tuple[RepeatSafe, ...] = (
    "update_by_key",
    "same_transaction",
    "idempotency_key",
    "external_id",
    "search_first",
)
DELETES: tuple[Deletes, ...] = ("apply", "skip", "soft")
WRITE_MODES: tuple[WriteMode, ...] = ("upsert", "replace_slice", "append")
_DESCRIBED = (str, int, float, bool, type(None))
# Names and values a connector should never hold as plain text: left out of its description, so
# a mistake (a password in an attribute) never reaches the catalog.
_SECRET_LOOKING = re.compile(r"password|passwd|secret|token|api_?key|credential|dsn", re.IGNORECASE)
_URL_WITH_USER = re.compile(r"://[^/\s]*@")


class Lookup(Protocol):
    """Another dataset's records by key, as a transform reads them through `ctx.lookup(name)` (#49 point 5).

    The host's lookup asks the supervisor; the in-memory engine's reads the records the test gave the run.
    `get_many` asks for many keys in one question, where `get` asks one each: a transform that
    looks up a block's keys should gather them and call `get_many` once.
    """

    def get(self, key: str) -> Record | None:
        """The record of `key`, or None when the dataset has none."""
        ...

    def get_many(self, keys: Sequence[str]) -> dict[str, Record | None]:
        """The records of `keys`, None for each the dataset has none of."""
        ...


class Context(Protocol):
    """What the hub hands a connector's call: its settings, a logger, the clock, and whether to stop.

    Lookups and the shared web client join it with the builds that serve them (#49 builds 4 and 6).
    """

    settings: Settings | None
    log: Logger
    cancelled: bool

    def clock(self) -> datetime:
        """The time now, in UTC: the hub's clock, controlled in tests."""
        ...


class _Connector:
    """What sources and destinations share: their settings, their connection, a test, and how they describe themselves.

    `connection` is set as a class attribute or by `__init__`: a name of lowercase letters,
    digits and `-`, such as erp-prices, which the catalog checks. A connector made from a
    connector package's stream or operation (`fcon_sdk.kit`) has its `binding`, and its
    `settings` and `connection` set by the package (ADR 0041); any other has none.
    """

    settings: type[Settings] | None = None
    connection: str | None = None
    binding: Binding | None = None

    def test(self, ctx: Context) -> None:
        """Signs in to the connection with `ctx.settings` and returns, or raises with the reason it could not (optional)."""
        raise NotImplementedError

    def describe(self) -> dict[str, object]:
        """The connector's plain public attributes, for the catalog: texts, numbers, booleans, a secret's name.

        Anything else (a client, a callable) is left out, and so is a plain value whose name looks
        like a secret's (a password, a token) or an address with a user in it: a secret belongs in
        a `Secret`. The connection is left out too: the catalog writes it apart. Override it to
        describe more or less.
        """
        described: dict[str, object] = {}
        for name, value in vars(self).items():
            if name.startswith("_") or name == "connection":
                continue
            if isinstance(value, Secret):
                described[name] = {"secret": value.name}
            elif isinstance(value, _DESCRIBED) and not _looks_secret(name, value):
                described[name] = value
        return described


def _looks_secret(name: str, value: object) -> bool:
    """Whether a plain attribute may hold a secret: its name says so, or it is an address with a user."""
    return bool(_SECRET_LOOKING.search(name)) or (isinstance(value, str) and bool(_URL_WITH_USER.search(value)))


@dataclass(frozen=True)
class CheckNote:
    """What `fcon check` warns of a source: the warning's `code`, its `message`, and the `fix`."""

    code: str
    message: str
    fix: str


class Source(_Connector):
    """A source: `read` is required; `fetch` and `list_all` only where a dataset needs them.

    `check_read`, where a source has it, is how the connection's self-check tries a flow's
    dataset with the read side, as `check_write` tries an operation (http-connector).
    `deletes_note`, which a class or an instance may set, is what `fcon check` prints of a read by
    change stamp instead of its own warning that such a read misses deletes (http-connector,
    design decision 4). It says that a record missing from a read is not a deleted one.
    """

    deletes_note: CheckNote | None = None

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """The blocks of a read from `pos`, the dataset's position (None the first time).

        `partition` is None for the whole dataset, a row's slice for a dataset read from a table.
        The last block has `last=True`, even for an empty read.
        """
        raise NotImplementedError

    def fetch(self, ctx: Context, keys: Sequence[str]) -> Iterator[Block]:
        """The current records of `keys`, for a pushed dataset's trigger events; a key not found as `Deleted(key)`."""
        raise NotImplementedError

    def list_all(self, ctx: Context) -> Iterator[Block]:
        """Every record, for a pushed dataset's scheduled full comparison."""
        raise NotImplementedError

    def check_read(self, ctx: Context) -> str | None:
        """Tries the dataset's own reads with the read side, changing nothing, for the connection's self-check (optional).

        Raises `Fail` with why when they don't work; returns a warning when nothing can show
        they do, such as an empty list; None when they work.
        """
        raise NotImplementedError


class Destination(_Connector):
    """A destination, by its name: says how it writes and how it is repeat-safe, and writes a block, or each change.

    `write_mode` is how its routes write: "upsert" by key, "replace_slice" a slice's whole state at once,
    or "append" a row for each change; a route writes as its destination says, never otherwise (issue
    209, build 6). `repeat_safe` is how sending a change twice does no harm (#49 round 1, fix 2); `deletes`
    what it does with a delete. Each is the class's value, unless an instance sets its own, as an
    operation does from the flow's choice (connector-postgres, design decision 2; http-connector,
    design decision 6). `records_per_block` is how many records a block holds unless
    an operator sets the route's `batch-size`: a block's outcomes are kept only when it is done, so
    one that makes a call for each record gives a small number, and what the other system took is
    not sent again after a later call fails. None leaves the hub's own default.
    """

    write_mode: WriteMode | None = None
    repeat_safe: RepeatSafe | None = None
    deletes: Deletes = "apply"
    records_per_block: ClassVar[int | None] = None

    def __init__(self, name: str) -> None:
        self.name = name

    def write(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Writes the block's changes, in order, and answers for each: by default one `write_each` call per change."""
        return Outcomes({change.change_id: self.write_each(ctx, change) for change in block.changes})

    def write_each(self, ctx: Context, change: Change) -> Outcome:
        """Writes one change: for a destination without bulk writes, instead of `write`."""
        raise NotImplementedError

    def find(self, ctx: Context, change: Change) -> Outcome | None:
        """The outcome of a change an earlier attempt may have sent, found at the destination by its `change_id`.

        Required when `repeat_safe` is "search_first". None when it was not sent; for a delete,
        `already_current` when the record is gone. Search by `change_id`, never by `key`: the
        pieces of a record a route transform split share its key (`1001#0`, `1001#1`), so a search
        by key would answer for a piece never sent. The connector kit's checks catch it.
        """
        raise NotImplementedError

    def current(self, ctx: Context, changes: Sequence[Change]) -> Mapping[str, Record | None]:
        """The record the destination has now for each change, by `change_id`; None for one it lacks (optional).

        Asked before a change goes that a route's approval rules compare, and shown to the approver
        of one that waits, so it reads and never writes. Give the fields by the names the route
        sends them under, or the two can't be compared. A change it can't say anything of is left
        out: it then counts as not known. The changes are a whole block: read them in one query
        where the destination can. Raise `Retry` when it can't be read for now; the delivery is
        tried again. Without this method, a change is compared with the last value sent.
        """
        raise NotImplementedError

    def reverse(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Undoes what a block of an applied delivery wrote, and answers for each change (optional).

        An operator's reverse sends it the delivery's blocks again; it must be safe to repeat, as a
        reverse cut short is sent again. A destination without it cannot be reversed.
        """
        raise NotImplementedError


def implements(connector: _Connector, method: str) -> bool:
    """Whether the connector's class has its own `method`, not the base class's."""
    base = Destination if isinstance(connector, Destination) else Source
    return getattr(type(connector), method) is not getattr(base, method)
