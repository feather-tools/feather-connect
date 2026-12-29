"""The declarations a flow is written with: `Dataset`, `Route`, `ParentRoute`, `Flow`, a table of slices, and `Ready` (#49 point 1; #94).

Declarations are plain data, checked when they are made, so a mistake stops the import with
what is wrong and how to fix it (R1.10); making one connects nowhere and reads no secret.
Behaviour beyond the defaults is a function the developer attaches: `@dataset.transform`
(change -> change or `Skip`), `@route.transform` (change -> change, a list of changes,
`Skip` or `Delete()`) and `@route.transform_table` (a block's upserts as an Arrow table -> a table). They are kept in order here; the in-memory engine (#51) and the host run them.
What of a route waits for a person is its `approval` and `@route.needs_approval` (`fcon_sdk.approval`).
A table of slices (`Slices`, a `Slice` per row, such as a store) lists a dataset's slices in
code: a dataset read from it has a slice per row, read through the row's source, and a route over
it fans out to a route per row, named `<route>-<row>`, sending to the row's destination (#94).
A flow that waits for its datasets says so with `Ready` and `Delivered` (events-and-readiness, decision 5).
Names are the local half of a catalog name (`shop-flows.orders`): a letter, then up to 63 of
a-z, 0-9, `-` and `_`.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Literal, cast, overload

from fcon_sdk.approval import Approval, Check, Precondition, approval_required, approval_settings
from fcon_sdk.change_detection import ChangeDetection, Compare, Cursor, Events, Full
from fcon_sdk.connectors import DELETES, REPEAT_SAFE, Destination, Source, implements
from fcon_sdk.core.gate import Mode, Scope
from fcon_sdk.core.gate_policy import Required
from fcon_sdk.core.partitions import Scheme
from fcon_sdk.core.schedules import TOO_LONG, TOO_SHORT, WHAT_A_SCHEDULE_IS, ScheduleError, read_schedule
from fcon_sdk.core.shape import Shape, read_shape
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.partitioning import ByKeyHash, ByValue, Split, checked_zone, scheme_of, splits_of
from fcon_sdk.review import Review, bad_review
from fcon_sdk.values import Partition, is_count

type OnInvalid = Literal["set_aside", "fail_version"]
type WriteMode = Literal["upsert", "replace_slice", "append"]
type Transform = Callable[..., object]

_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_BUDGET_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")  # the server's rule for a budget's name, as a connection's: no _
_ON_INVALID = ("set_aside", "fail_version")
_WRITE_MODES = ("upsert", "replace_slice", "append")


def check_name(kind: str, name: object) -> str:
    """`name` when it can be a local catalog name; `kind` says what it names, for the error."""
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise FlowCodeError(
            "bad-name",
            f"{kind} {name!r}",
            f"{name!r} cannot name a {kind}",
            "A name is a letter, then up to 63 of a-z, 0-9, - and _, such as orders or orders-sync.",
        )
    return name


def check_budget_name(name: object) -> str:
    """`name` when it can name a call budget, which the server allows no `_` in (call-budgets, decision 1)."""
    if not isinstance(name, str) or not _BUDGET_NAME.fullmatch(name):
        raise FlowCodeError(
            "bad-name",
            f"budget {name!r}",
            f"{name!r} cannot name a budget",
            "A budget's name is a letter, then up to 63 of a-z, 0-9 and -, such as shop-api.",
        )
    return name


def _refuse(where: str, code: str, message: str, fix: str) -> FlowCodeError:
    """A declaration's error, for `raise`."""
    return FlowCodeError(code, where, message, fix)


def _check_schedule(where: str, schedule: str) -> None:
    """Raises `FlowCodeError` unless `schedule` is five cron fields or an interval of a minute to 366 days."""
    try:
        read_schedule(schedule)
    except ScheduleError as err:
        if err.too_short:
            raise _refuse(
                where,
                "schedule-too-short",
                f"the schedule {schedule} is too short: {TOO_SHORT}",
                "Give every 1m or longer.",
            ) from None
        if err.too_long:
            raise _refuse(
                where,
                "schedule-too-long",
                f"the schedule {schedule} is too long: {TOO_LONG}",
                "Give every 366d or shorter.",
            ) from None
        raise _refuse(
            where, "bad-schedule", f"the schedule {schedule!r} is not a schedule", f"Give {WHAT_A_SCHEDULE_IS}."
        ) from None


@dataclass(frozen=True)
class Slice:
    """One row of a table of slices, such as a store: its name, and the source, destination and schedule it uses.

    Each is optional; the use that needs one refuses a row without it. A row with no schedule
    runs on its flow's.
    """

    name: str
    source: Source | None = None
    destination: Destination | None = None
    schedule: str | None = None

    def __post_init__(self) -> None:
        check_name("slice", self.name)
        if self.schedule is not None:
            _check_schedule(f"slice {self.name}", self.schedule)


@dataclass(frozen=True)
class Slices:
    """A table of slices in the package's code: the field a row's name is the value of (`store`), and its rows.

    The hub sets the field on each record a row's source reads to the row's name, before the
    dataset's transforms and checks. Keys must be unique across the table: a record whose key
    another row already holds is set aside, never moved to this row or merged with that row's.
    The key is read before any dataset transform runs, and a transform may not change it, so
    when two stores can share an id the source builds a key that includes the store, from the
    slice it is asked to read::

        def read(self, ctx, pos, partition=None):
            store = partition.values["store"]
            sales = [{**sale, "sale_ref": f"{store}-{sale['sale_id']}"} for sale in self.sales_of(store)]
            yield fc.Block(sales, last=True)  # sale_ref: store-01-1001

    with the dataset's `key="sale_ref"`. A child dataset (a sale's lines) links through the same
    combined key in its link field.
    """

    field: str
    rows: Sequence[Slice]

    def __post_init__(self) -> None:
        check_name("slice field", self.field)
        where = f"slices {self.field}"
        if not self.rows:
            raise _refuse(where, "table-without-rows", "the table has no rows", "Give at least one Slice.")
        names = [row.name for row in self.rows]
        if twice := next((name for name in names if names.count(name) > 1), None):
            raise _refuse(where, "slice-named-twice", f"two rows are named {twice}", "Give each row its own name.")

    def row(self, name: object) -> Slice:
        """The row named `name`; raises `FlowCodeError` when the table has none."""
        found = next((row for row in self.rows if row.name == name), None)
        if found is None:
            raise _refuse(
                f"slices {self.field}",
                "no-such-slice",
                f"the table has no {self.field} {name}",
                "Read the slices the table lists.",
            )
        return found

    def needing(self, what: Literal["source", "destination"], doing: str) -> None:
        """Refuses a row without its `what`, naming the row; `doing` says what the row's `what` is for."""
        for row in self.rows:
            if getattr(row, what) is None:
                raise _refuse(
                    f"slice {row.name}",
                    f"slice-without-{what}",
                    f"the {self.field} {row.name} has no {what} {doing}",
                    f"Give the row its {what}=.",
                )


@dataclass(eq=False)
class Dataset:
    """The data one source gives: its source, key, partitions, how change is found, and optionally its shape.

    `shape` maps fields to Python types; `on_invalid` sets an invalid record aside or fails the
    read; `personal` and `person_key` name personal fields and the field that identifies a
    person (#31 point 13); `transform_version` is bumped when a transform's output changes;
    `budget` names the call budget its reads and event fetches count against (call-budgets, decision 1);
    `fingerprint_exclude` names fields that change on every read; `allow_empty` lets a
    complete read empty a slice; `partition_labels` gives a slice's labels from its values.
    A polled dataset (`change=Cursor(...)`) may also take webhooks, `pushes=Events(...)`, and a full
    comparison on a schedule of its own, `compare=Compare(...)` (#207 decision 1).
    A dataset whose `source` is a table of slices is split by the table's field, a slice per row.
    One whose source was bound from a connector package's stream takes the stream's key, change
    and shape where it gives none of its own (`fcon_sdk.kit`).
    """

    name: str
    source: Source | Slices
    key: str | None = None
    partition: Split | Sequence[Split] | None = None
    change: ChangeDetection | None = None
    shape: Shape | Mapping[str, object] | None = None
    on_invalid: OnInvalid = "set_aside"
    personal: tuple[str, ...] = ()
    person_key: str | None = None
    renamed_from: str | None = None
    budget: str | None = None
    transform_version: int = 1
    fingerprint_exclude: tuple[str, ...] = ()
    allow_empty: bool = False
    partition_labels: Callable[[Mapping[str, object]], Mapping[str, str]] | None = None
    pushes: Events | None = None
    compare: Compare | None = None
    transforms: list[Transform] = field(default_factory=list[Transform], init=False)
    scheme: Scheme = field(default_factory=Scheme, init=False)

    def __post_init__(self) -> None:
        check_name("dataset", self.name)
        where = f"dataset {self.name}"
        source = cast(object, self.source)  # the code that made it is not type-checked
        if isinstance(source, Slices):
            source.needing("source", "to read through")
        elif not isinstance(source, Source):
            raise _refuse(
                where, "not-a-source", f"the source is {self.source!r}", "Give an instance of a Source class."
            )
        else:
            self._take_from_stream(source)
        if not isinstance(self.key, str) or not self.key:
            raise _refuse(
                where,
                "dataset-without-key",
                f"the dataset {self.name} has no key",
                'Name the field that identifies a record, such as key="order_id".',
            )
        self._check_change(where)
        self._check_triggers(where)
        self._check_fetched_key(where)
        self.scheme = scheme_of(where, self._splits(where))
        self._check_shape(where)
        self._check_rest(where)

    def _take_from_stream(self, source: Source) -> None:
        """Takes the key, change and shape of the stream `source` was bound from, where the dataset gives none (ADR 0041)."""
        binding = source.binding
        if binding is None:
            return
        if self.key is None:
            self.key = binding.key
        if self.change is None:
            self.change = binding.change
        if self.shape is None:
            self.shape = binding.shape

    def _check_fetched_key(self, where: str) -> None:
        """Refuses a pushed dataset's own key, or one with webhooks or a comparison, over a stream that fetches by its own.

        Such a dataset asks its source by key, and a key looked up by another is "not there" (convention 21).
        """
        source = self.source
        if not isinstance(source, Source) or source.binding is None:
            return
        binding = source.binding
        if self._takes_events and self.key != binding.key and implements(source, "fetch"):
            raise _refuse(
                where,
                "key-not-the-streams",
                f"the dataset's key {self.key} is not {binding.key}, the key its stream fetches records by",
                f"Leave out key, or give the stream the key {self.key}.",
            )

    @property
    def _takes_events(self) -> bool:
        """Whether the dataset takes events by key: it is pushed, or polled with webhooks or a comparison too."""
        return isinstance(self.change, Events) or self.pushes is not None or self.compare is not None

    def _check_triggers(self, where: str) -> None:
        """Refuses webhooks or a comparison of the wrong kind, beside a change that is not a cursor, or over a table."""
        triggers = {"pushes": (self.pushes, Events), "compare": (self.compare, Compare)}
        for name, (given, kind) in triggers.items():
            if given is not None and not isinstance(cast(object, given), kind):
                raise _refuse(
                    where, "bad-trigger", f"{name} is {given!r}", f"Give {name}={kind.__name__}(...), or leave it out."
                )
        if self.pushes is None and self.compare is None:
            return
        if not isinstance(self.change, Cursor):
            why = (
                "a pushed dataset already takes events; its full comparison is its flow's schedule"
                if isinstance(self.change, Events)
                else "a full read already compares in full"
            )
            raise _refuse(
                where,
                "trigger-without-cursor",
                f"pushes= and compare= go beside a cursor only: {why}",
                'Give change=Cursor("updated_at") to keep them, or take pushes= and compare= away.',
            )
        if isinstance(self.source, Slices):
            raise _refuse(
                where,
                "trigger-on-table",
                "a dataset read from a table of slices takes no pushes= or compare=",
                "Take pushes= and compare= away, or read the dataset from one source split by partition=.",
            )

    def _check_change(self, where: str) -> None:
        """Refuses a dataset that does not say how change is found."""
        if not isinstance(self.change, Cursor | Full | Events):
            raise _refuse(
                where,
                "dataset-without-change",
                f"the dataset {self.name} does not say how change is found",
                'Give change=Cursor("updated_at"), Full() or Events().',
            )

    def _splits(self, where: str) -> tuple[Split, ...]:
        """The dataset's splits; a pushed dataset is split by its key's hash only, four buckets by default.

        A polled one with webhooks or a comparison is split by its key's hash only too, or not at
        all: a record that could move between slices is left for a later change (the owner, 29-Dec-2026).
        """
        splits = splits_of(where, self.partition)
        if isinstance(self.source, Slices):
            if splits:
                raise _refuse(
                    where,
                    "table-with-partition",
                    "a dataset read from a table is also given a partition",
                    "Leave partition out: the table's rows are its slices.",
                )
            splits = (ByValue(self.source.field),)
        if not isinstance(self.change, Events):
            if self._takes_events and any(not isinstance(each, ByKeyHash) for each in splits):
                raise _refuse(
                    where,
                    "triggers-on-split",
                    "webhooks and a comparison go on a dataset split by its key's hash only",
                    "Leave partition out, or give ByKeyHash(buckets), or take pushes= and compare= away.",
                )
            return splits
        if not splits:
            return (ByKeyHash(),)
        if any(not isinstance(each, ByKeyHash) for each in splits):
            raise _refuse(
                where,
                "pushed-dataset-split",
                "a pushed dataset is split by something other than its key's hash",
                "Leave partition out, or give ByKeyHash(buckets), so each key keeps its order.",
            )
        return splits

    def _check_shape(self, where: str) -> None:
        """Reads the declared shape into plain data, and refuses an `on_invalid` it does not know."""
        if self.shape is not None and not isinstance(self.shape, tuple):
            try:
                self.shape = read_shape(self.shape)
            except ValueError as err:
                raise _refuse(
                    where,
                    "bad-shape",
                    str(err),
                    "Give each field one of str, int, float, Decimal, bool, date, datetime, dict or list, or one | None.",
                ) from None
        if self.on_invalid not in _ON_INVALID:
            raise _refuse(
                where, "bad-on-invalid", f"on_invalid is {self.on_invalid!r}", 'Give "set_aside" or "fail_version".'
            )

    def _check_rest(self, where: str) -> None:
        """Refuses a rename to itself, a budget that is no name, a key left out of the fingerprint, a `transform_version` below 1."""
        if self.budget is not None:
            check_budget_name(self.budget)
        if self.renamed_from is not None and check_name("dataset", self.renamed_from) == self.name:
            raise _refuse(where, "renamed-from-itself", "it is renamed from its own name", "Leave out renamed_from.")
        if self.key in self.fingerprint_exclude:
            raise _refuse(
                where,
                "key-not-fingerprinted",
                f"the key {self.key} is left out of the fingerprint",
                "Leave only fields that change on every read out of fingerprint_exclude.",
            )
        if not is_count(self.transform_version, least=1):
            raise _refuse(
                where,
                "bad-transform-version",
                f"transform_version is {self.transform_version!r}",
                "Give a whole number from 1 up, and raise it when a transform's output changes.",
            )

    @property
    def table(self) -> Slices | None:
        """The table of slices the dataset is read from, or None."""
        return self.source if isinstance(self.source, Slices) else None

    @property
    def first_source(self) -> Source:
        """The dataset's source, or its table's first row's: what a check of its settings reads."""
        return self.source_of(None if self.table is None else Partition({self.table.field: self.table.rows[0].name}))

    def source_of(self, partition: Partition | None) -> Source:
        """The source a slice is read through: its row's, for a dataset read from a table; else the dataset's one."""
        if isinstance(self.source, Source):
            return self.source
        source = self.source.row(None if partition is None else partition.values.get(self.source.field)).source
        assert source is not None  # noqa: S101 - every row of a dataset's table has a source (`needing`)
        return source

    @property
    def key_field(self) -> str:
        """The field that identifies a record, always set once the dataset is made."""
        return self.key or ""

    @property
    def declared_shape(self) -> Shape | None:
        """The shape as plain data, once the dataset is made; None when none is declared."""
        return self.shape if isinstance(self.shape, tuple) else None

    def transform(self, function: Transform) -> Transform:
        """Attaches a dataset transform, run before sealing: `fn(change, ctx)` returns a change or `Skip`."""
        self.transforms.append(function)
        return function


@dataclass(frozen=True)
class ParentRoute:
    """The route a child route waits for, record by record: the parent dataset, its route's name, the linking field."""

    dataset: Dataset
    route: str
    link_field: str


def _destination_name(destination: Destination) -> str:
    """The destination's name, for a route's default name."""
    name = getattr(destination, "name", None)
    if not isinstance(name, str):
        raise _refuse(
            f"destination {type(destination).__name__}",
            "destination-without-name",
            "the destination has no name",
            "Call super().__init__(name) in its __init__, or give the route a name=.",
        )
    return name


def _check_destination(where: str, destination: object) -> None:
    """Refuses a destination that is not one, says no way to be repeat-safe, or cannot write."""
    if not isinstance(destination, Destination):
        raise _refuse(
            where,
            "not-a-destination",
            f"the destination is {destination!r}",
            "Give an instance of a Destination class.",
        )
    kind = type(destination).__name__
    if destination.repeat_safe not in REPEAT_SAFE:
        raise _refuse(
            where,
            "not-repeat-safe",
            f"{kind} does not say how sending a change twice does no harm",
            f"Set repeat_safe to one of {', '.join(REPEAT_SAFE)}.",
        )
    if destination.deletes not in DELETES:
        raise _refuse(
            where,
            "bad-deletes",
            f"{kind} does deletes {destination.deletes!r}",
            f"Set deletes to one of {', '.join(DELETES)}.",
        )
    if destination.repeat_safe == "search_first" and not implements(destination, "find"):
        raise _refuse(
            where,
            "search-first-without-find",
            f"{kind} searches first but has no find()",
            "Implement find(ctx, change).",
        )
    if not (implements(destination, "write") or implements(destination, "write_each")):
        raise _refuse(where, "cannot-write", f"{kind} has neither write() nor write_each()", "Implement one of them.")


@dataclass(eq=False)
class Route:
    """One destination of a flow: its name in the catalog (the destination's by default), how it writes, its parent.

    `write_mode` "append" needs a `dedupe_key`; `priority` orders its work beside other routes';
    `budget` names the call budget its deliveries and reversals count against (call-budgets, decision 1).
    A route whose `destination` is a table of slices needs a name; its flow fans it out to a route
    per row (`fanned_out`), each sharing its settings, its budget and its transforms. `approval` says
    which changes wait for a person: an `Approval`, or its mode alone, such as "every-record"; without
    one, only a mass delete waits. `review` says which field names a record to the person who
    approves its change, and which fields matter most to them: a `Review`.
    """

    destination: Destination | Slices
    name: str | None = None
    parent: ParentRoute | None = None
    priority: int | None = None
    write_mode: WriteMode = "upsert"
    dedupe_key: str | None = None
    renamed_from: str | None = None
    approval: Approval | Mode | Literal["always", "per-record"] | None = None
    budget: str | None = None
    review: Review | None = None
    transforms: list[Transform] = field(default_factory=list[Transform], init=False)
    table_transforms: list[Transform] = field(default_factory=list[Transform], init=False)
    preconditions: dict[str, Precondition] = field(default_factory=dict[str, Precondition], init=False)
    fanned_from: str | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.name = check_name("route", self._checked_name())
        where = f"route {self.name}"
        if self.write_mode not in _WRITE_MODES:
            raise _refuse(
                where, "bad-write-mode", f"write_mode is {self.write_mode!r}", f"Give one of {', '.join(_WRITE_MODES)}."
            )
        if (self.write_mode == "append") != (self.dedupe_key is not None):
            raise _refuse(
                where,
                "dedupe-key",
                "an appending route needs a dedupe key, and only an appending route takes one",
                'Give write_mode="append" with dedupe_key="<field>", or neither.',
            )
        if self.renamed_from is not None and check_name("route", self.renamed_from) == self.name:
            raise _refuse(where, "renamed-from-itself", "it is renamed from its own name", "Leave out renamed_from.")
        if self.approval is not None and not isinstance(self.approval, Approval):
            self.approval = Approval(mode=self.approval)
        if self.budget is not None:
            check_budget_name(self.budget)
        review = cast(object, self.review)  # the code that made it is not type-checked
        if review is not None and not isinstance(review, Review):
            raise bad_review(where, review)

    def _checked_name(self) -> str:
        """The route's name, its own or its destination's, once its destination, or each row's, is checked."""
        table = cast(object, self.destination)  # the code that made it is not type-checked
        if not isinstance(table, Slices):
            _check_destination("route", table)
            return self.name if self.name is not None else _destination_name(cast(Destination, table))
        if self.name is None:
            raise _refuse(
                f"slices {table.field}",
                "fan-out-without-name",
                "a route over a table has no name",
                'Give it one, such as Route(stores, name="store-pos").',
            )
        if self.renamed_from is not None:
            raise _refuse(
                f"route {self.name}",
                "fan-out-renamed",
                "a route over a table is renamed from another",
                "Leave out renamed_from: each row's route is named after its row, so one old name cannot carry over.",
            )
        if self.parent is not None:
            raise _refuse(
                f"route {self.name}",
                "fan-out-with-parent",
                "a route over a table waits for a parent route",
                "Leave out parent: one parent route cannot stand for every row's route.",
            )
        table.needing("destination", "to send to")
        for row in table.rows:
            _check_destination(f"slice {row.name}", row.destination)
            check_name("route", f"{self.name}-{row.name}")
        return self.name

    @property
    def local_name(self) -> str:
        """The route's name, always set once it is made."""
        return self.name or ""

    @property
    def connector(self) -> Destination:
        """The route's destination; a route over a table has none of its own, only the routes it fans out to."""
        assert isinstance(self.destination, Destination)  # noqa: S101 - a flow holds only fanned-out routes
        return self.destination

    def fanned_out(self) -> tuple[Route, ...]:
        """The route itself, or a route per row of its table, named `<route>-<row>`, sharing its transforms."""
        if not isinstance(self.destination, Slices):
            return (self,)
        routes: list[Route] = []
        for row in self.destination.rows:
            assert row.destination is not None  # noqa: S101 - checked when the route was made
            route = Route(
                row.destination,
                name=f"{self.local_name}-{row.name}",
                parent=self.parent,
                priority=self.priority,
                write_mode=self.write_mode,
                dedupe_key=self.dedupe_key,
                approval=self.approval,
                budget=self.budget,
                review=self.review,
            )
            route.transforms = self.transforms  # one list: a transform attached later reaches every row
            route.table_transforms = self.table_transforms
            route.preconditions = self.preconditions
            route.fanned_from = self.local_name
            routes.append(route)
        return tuple(routes)

    def transform(self, function: Transform) -> Transform:
        """Attaches a route transform: `fn(change, ctx)` returns a change, a list of changes (not for a delete), `Skip` or `Delete()`.

        `Skip` never deletes: a record sent before, and a piece the record no longer makes, stay at
        the destination as they were. Only a deletion at the source or `Delete()` deletes, for
        example `if change.record["discontinued"]: return fc.Delete()`.
        It should not read the clock or random values: a retry runs it again on the same block
        and must make the same pieces. Data it needs from another dataset comes through
        `ctx.lookup`, which a retry answers as the first attempt saw it; `get_many` looks many keys
        up in one question, where `get` asks one each.
        """
        self._refuse_on_one_row()
        self.transforms.append(function)
        return function

    def transform_table(self, function: Transform) -> Transform:
        """Attaches a route table transform: `fn(table, ctx)` gets a block's upserts as an Arrow table and returns one.

        It runs after the route's record transforms; the n-th row of a key is that key's piece n,
        and deletes never reach it (`fcon_sdk.core.table_transforms`). Like a record transform, it
        should not read the clock or random values: a retry must make the same pieces. Look the
        table's keys up at once, with `ctx.lookup(name).get_many(keys)`: one question, not one per row.
        """
        self._refuse_on_one_row()
        self.table_transforms.append(function)
        return function

    @overload
    def needs_approval(self, function: Check, /) -> Check: ...

    @overload
    def needs_approval(self, /, *, hold: Scope = "change", required: bool = False) -> Callable[[Check], Check]: ...

    def needs_approval(
        self, function: Check | None = None, /, *, hold: Scope = "change", required: bool = False
    ) -> Check | Callable[[Check], Check]:
        """Attaches a precondition: `fn(change)`, the change as the route would send it, is true when a person must approve it.

        It is a rule of the route named after the function, with hyphens, which an operator can
        switch off by that name. `hold` says how much waits with the change: only it, its "group"
        or the whole "delivery"; a `required` one can't be switched off::

            @tills.needs_approval(required=True)
            def clearance_items(change):
                return change.op == "upsert" and change.record["category"] == "clearance"

        It should not read the clock or random values: a retry asks it again.
        """

        def attach(function: Check) -> Check:
            self._refuse_on_one_row()
            precondition = Precondition(function, hold, required)
            name = precondition.name
            if name in self.preconditions or (self._approval is not None and name in self._approval.rules):
                raise _refuse(
                    f"route {self.name}",
                    "rule-named-twice",
                    f"two of its approval rules are named {name}",
                    "Give each its own name: a precondition's is its function's.",
                )
            self.preconditions[name] = precondition
            return function

        return attach if function is None else attach(function)

    @property
    def approval_settings(self) -> dict[str, str]:
        """What the flow says of approval, as the route's settings (`fcon_sdk.core.gate_policy`); empty when it says nothing."""
        return approval_settings(self._approval, self.preconditions)

    @property
    def approval_required(self) -> Required:
        """Which of its approval rules the flow requires, and whether it requires its mass-delete limits."""
        return approval_required(self._approval, self.preconditions)

    @property
    def _approval(self) -> Approval | None:
        """The approval, always an `Approval` or None once the route is made."""
        return self.approval if isinstance(self.approval, Approval) else None

    def _refuse_on_one_row(self) -> None:
        """Refuses a transform or precondition attached to one row's route: it would reach every row's, which share one list."""
        if self.fanned_from is not None:
            raise _refuse(
                f"route {self.name}",
                "transform-on-fanned-route",
                "a function is attached to one row's route, and every row's route shares it",
                f"Attach it to the table's route, {self.fanned_from}, and check the row there if it is for one row.",
            )


type Period = Literal["hour", "day"]
_PERIODS = ("hour", "day")
_WAITS_FOR = "Give datasets, or Delivered(dataset, route=...) for a dataset delivered through a route."


def _waited_for(where: str, dataset: object) -> Dataset:
    """`dataset`, when it is a dataset a flow can wait for; refused otherwise."""
    if not isinstance(dataset, Dataset):
        raise _refuse(where, "ready-for-not-a-dataset", f"it waits for {dataset!r}", _WAITS_FOR)
    return dataset


@dataclass(frozen=True)
class Delivered:
    """A dataset a flow waits for until its records are delivered through the route `route`, not only read.

    `route` is the route's local name in this package, such as `warehouse`.
    """

    dataset: Dataset
    route: str

    def __post_init__(self) -> None:
        _waited_for("Delivered", self.dataset)
        check_name("route", self.route)


@dataclass(frozen=True)
class Ready:
    """What a flow waits for before it runs, per period (events-and-readiness, design decision 5).

    The flow runs once per `period` ("hour" or "day", in `time_zone`) when every dataset named is
    read through it, and each `Delivered` one delivered through its route. With `split`, a
    partition field of every dataset named, it runs per period and value of that field. `quiet`
    is how long a dataset fed by events must have had no event before its period counts as in.
    Refused when made with anything else, with what is wrong and how to fix it.
    """

    datasets: Sequence[Dataset | Delivered]
    period: Period = "day"
    time_zone: str = "UTC"
    split: str | None = None
    quiet: timedelta | None = None

    def __post_init__(self) -> None:
        where = "Ready"
        if not self.datasets:
            raise _refuse(where, "ready-for-nothing", "it waits for no dataset", _WAITS_FOR)
        for each in self.datasets:
            _waited_for(where, each.dataset if isinstance(each, Delivered) else each)
        if self.period not in _PERIODS:
            raise _refuse(where, "bad-period", f"the period is {self.period!r}", 'Give period="hour" or period="day".')
        checked_zone(where, self.time_zone)
        self._check_split(where)
        quiet = cast(object, self.quiet)  # the code that made it is not type-checked
        if quiet is not None and (
            not isinstance(quiet, timedelta) or quiet < timedelta(0) or quiet % timedelta(seconds=1)
        ):
            raise _refuse(
                where, "bad-quiet", f"the quiet time is {quiet!r}", "Give a timedelta of whole seconds, 0 or more."
            )

    @property
    def waited_for(self) -> tuple[tuple[Dataset, str | None], ...]:
        """Each dataset waited for, with the route it must be delivered through, or None when read through is enough."""
        return tuple(
            (each.dataset, each.route) if isinstance(each, Delivered) else (each, None) for each in self.datasets
        )

    def _check_split(self, where: str) -> None:
        """Refuses a split that is not a partition field of every dataset waited for."""
        if self.split is None:
            return
        for dataset, _ in self.waited_for:
            if self.split not in (each.name for each in dataset.scheme.fields):
                raise _refuse(
                    where,
                    "split-not-a-partition-field",
                    f"the split {self.split} is not a partition field of the dataset {dataset.name}",
                    'Split by a field every dataset waited for is partitioned by, such as ByValue("shop"), or leave split out.',
                )


@dataclass(eq=False)
class Flow:
    """A piece of work that runs: one dataset, sent to its routes, on an optional schedule or when ready.

    A schedule is five cron fields or an interval of a minute or more (`fcon_sdk.core.schedules`).
    A flow `when_ready` runs once its datasets are in for a period (`Ready`), so it has no schedule.

    `to` takes routes and destinations; a destination gets a default route, and a route over a
    table a route per row. Two routes need different names.
    """

    name: str
    dataset: Dataset
    to: Sequence[Route | Destination]
    schedule: str | None = None
    when_ready: Ready | None = None
    routes: tuple[Route, ...] = field(default=(), init=False)

    def __post_init__(self) -> None:
        check_name("flow", self.name)
        where = f"flow {self.name}"
        dataset = cast(object, self.dataset)  # the code that made it is not type-checked
        if not isinstance(dataset, Dataset):
            raise _refuse(where, "not-a-dataset", f"the dataset is {self.dataset!r}", "Give a Dataset.")
        given = [each if isinstance(each, Route) else Route(each) for each in self.to]
        if self.dataset.table is not None and any(isinstance(each.destination, Slices) for each in given):
            raise _refuse(
                where,
                "fan-out-of-a-table-dataset",
                f"a route fans out over a table, and the dataset is read from a table: every {self.dataset.table.field} "
                f"would get every {self.dataset.table.field}'s records",
                "Fan out a dataset read whole, such as prices, or send a table's dataset to one destination.",
            )
        self.routes = tuple(route for each in given for route in each.fanned_out())
        if self.schedule is not None:
            _check_schedule(where, self.schedule)
        self._check_ready(where)
        if not self.routes:
            raise _refuse(
                where, "flow-without-routes", "the flow sends its dataset nowhere", "Give to=[a destination]."
            )
        names = [route.local_name for route in self.routes]
        if twice := next((name for name in names if names.count(name) > 1), None):
            raise _refuse(
                where,
                "route-named-twice",
                f"two routes are named {twice}",
                'Give one of them its own name, such as Route(destination, name="crm-eu").',
            )

    def _check_ready(self, where: str) -> None:
        """Refuses a `when_ready` that is not a `Ready`, and one beside a schedule."""
        ready = cast(object, self.when_ready)  # the code that made it is not type-checked
        if ready is None:
            return
        if not isinstance(ready, Ready):
            raise _refuse(where, "not-ready", f"when_ready is {ready!r}", "Give when_ready=Ready([datasets]).")
        if self.schedule is not None:
            raise _refuse(
                where,
                "ready-with-schedule",
                "the flow has a schedule and waits for its datasets",
                "Leave the schedule out: a flow that waits runs once its datasets are in.",
            )

    @property
    def table(self) -> Slices | None:
        """The table of slices the flow's dataset is read from, or None: each row runs on its own schedule."""
        return self.dataset.table

    def route(self, name: str) -> Route:
        """The flow's route of that name, to attach its transforms.

        Raises `FlowCodeError` when the flow has none.
        """
        found = next((route for route in self.routes if route.name == name), None)
        if found is None:
            known = ", ".join(route.local_name for route in self.routes)
            raise _refuse(
                f"flow {self.name}", "no-such-route", f"the flow has no route {name}", f"Use one of: {known}."
            )
        return found
