"""The self-check of a connector package's connection, run in the package host (connector-packages, design decision 5; R13.1).

The supervisor sends a `check` task naming the flow package, the connector package (its
distribution's name, as the catalog records it) and the connection, with both sides' values:
each side's settings by layer and its secrets. The host finds the package among the
`fcon.connectors` entry points of what is installed where it runs (`installed_package`) and
makes one line per side, stream and operation, in that order:

- a side: not configured when it was given no value; else its settings resolved and the
  package's sign-in `check` run with them (not tried when the package has none). For a package
  that signs in with OAuth2, the supervisor signed each set side in first and hands it, as for
  a task, the access token and its `sign_in`, never the sign-in's other fields: its check, streams
  and operations make signed-in calls, and with no check the side's sign-in is its line. A side
  whose sign-in failed is handed only why, and is its failed line (oauth2-tokens, design decision
  10; issue 88, A14). A side whose operator chose another way is handed its key, or its user and
  password, the same way, which only the package's own check can try (http-connector, decision 2);
- a stream, on the read side: its source made with its defaults, its first block read, then the
  read stopped; a general stream is not tried, since only a flow names what it reads;
- an operation, on the write side: its `check_write`, a write that changes nothing; not tried
  when it has none;
- a dataset of the flow package that uses the connection, when the task names it, it is not read
  from a table, and its source has a `check_read`: that run on the read side, a warning when it returns one (http-connector,
  the `one=` path proved). The supervisor names the datasets and the flow package's modules.

A stream or operation whose side is not configured is not configured; one whose side could not
sign in is not tried. Each line runs on a thread of its own, within `LINE_TIME_LIMIT_S`; past it
the line failed, and the rest go on. The whole check ends within `CHECK_TIME_LIMIT_S`: a line
still running then failed, and the lines not started are not tried. The self-check never calls a
destination's `write`. It is OK unless a line failed. Reasons are cut to a header's text; the
wire masks every secret of both sides in what it sends. The server keeps the lines with the
connection's test.
"""

import inspect
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from importlib.metadata import entry_points
from typing import Literal, cast

from fcon_sdk.boundary.context import HostContext, Wire, cut
from fcon_sdk.boundary.signing_in import SignIn, TaskSignIn, hidden_values, sign_in_of_task
from fcon_sdk.boundary.web import WebClient
from fcon_sdk.changes import Block, Fail
from fcon_sdk.connectors import Context, Source, implements
from fcon_sdk.contract import check_contract
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit import ConnectorPackage, Operation, Stream
from fcon_sdk.kit.sides import is_side_set
from fcon_sdk.reading import import_declarations
from fcon_sdk.settings import Settings
from fcon_sdk.values import JsonValue

type Part = Literal["side", "stream", "operation", "dataset", "warning"]
type LineOutcome = Literal["ok", "failed", "not_tried", "not_configured", "warning"]

PARTS: tuple[Part, ...] = ("side", "stream", "operation", "dataset", "warning")  # a warning is added by the server
LINE_OUTCOMES: tuple[LineOutcome, ...] = ("ok", "failed", "not_tried", "not_configured", "warning")
SIDES = ("read", "write")
ENTRY_POINTS = "fcon.connectors"  # the group a connector package registers its package object under (ADR 0041)
LINE_TIME_LIMIT_S = 15.0  # one line of a self-check
# The whole self-check: inside the supervisor's 60 s for a connection's test (hosting/session.py), so its lines come back.
CHECK_TIME_LIMIT_S = 50.0

NO_SIGN_IN_CHECK = "the package has no sign-in check"
CANT_CHECK_WITHOUT_WRITING = "it can't be checked without writing"
FLOW_NAMES_WHAT_IT_READS = "a flow names what it reads"  # a general stream's line (connector-postgres, decision 1)
ENDED_WITHOUT_RETURNING = "it ended without returning"
GAVE_WORK_STILL_TO_RUN = "it gave work still to run: a check runs when it is called"
OUT_OF_TIME = "the self-check ran out of time"
CUT_SHORT = "no answer before the self-check ran out of time"


@dataclass(frozen=True)
class CheckLine:
    """One line of a self-check: a side, a stream, an operation (or a warning), its outcome, and why when it says."""

    part: Part
    name: str
    outcome: LineOutcome
    reason: str | None = None

    def as_json(self) -> dict[str, JsonValue]:
        """The line as it crosses the wire and as the server keeps it."""
        return cast(dict[str, JsonValue], asdict(self))


@dataclass(frozen=True)
class SideValues:
    """What a side of the connection is given: its settings by layer ("project", "environment"), and its secrets.

    For a side that signs in, `sign_in` says how, and its base origin (`signing_in`), its access
    token, key or password among the secrets; or `sign_in_failed` says why it could not sign in.
    """

    settings: Mapping[str, Mapping[str, object]]
    secrets: Mapping[str, str] = field(default_factory=dict[str, str], repr=False)  # never printed
    sign_in: Mapping[str, object] | None = None
    sign_in_failed: str | None = None

    def as_json(self) -> dict[str, object]:
        """The side as a `check` frame carries it: a side that signs in no way, as before sign-ins."""
        spelled: dict[str, object] = {
            "settings": {layer: dict(values) for layer, values in self.settings.items()},
            "secrets": dict(self.secrets),
        }
        if self.sign_in is not None:
            spelled["sign_in"] = dict(self.sign_in)
        if self.sign_in_failed is not None:
            spelled["sign_in_failed"] = self.sign_in_failed
        return spelled

    @classmethod
    def from_json(cls, given: Mapping[str, object]) -> SideValues:
        """The side a `check` frame carries (`as_json`); one it does not give is given nothing."""
        sign_in, failed = given.get("sign_in"), given.get("sign_in_failed")
        return cls(
            cast(dict[str, dict[str, object]], given.get("settings") or {}),
            cast(dict[str, str], given.get("secrets") or {}),
            cast(dict[str, object], sign_in) if isinstance(sign_in, dict) else None,
            failed if isinstance(failed, str) else None,
        )


@dataclass(frozen=True)
class CheckTask:
    """A `check` task as the supervisor sends it: whose flow package, which connector package and connection, each side's values.

    `modules` are the flow package's, and `datasets` the names of its datasets that use the
    connection, each tried by its source's `check_read`.
    """

    package: str
    contract: int
    connector_package: str
    connection: str
    sides: Mapping[str, SideValues]
    modules: tuple[str, ...] = ()
    datasets: tuple[str, ...] = ()

    @classmethod
    def from_header(cls, header: Mapping[str, JsonValue]) -> CheckTask:
        """The task a `check` frame's header describes; a side it does not give is given nothing."""
        given = cast(dict[str, dict[str, object]], header.get("sides") or {})
        sides = {side: SideValues.from_json(given.get(side, {})) for side in SIDES}
        return cls(
            package=cast(str, header["package"]),
            contract=cast(int, header["contract"]),
            connector_package=cast(str, header["connector_package"]),
            connection=cast(str, header["connection"]),
            sides=sides,
            modules=tuple(cast(list[str], header.get("modules") or [])),
            datasets=tuple(cast(list[str], header.get("datasets") or [])),
        )

    def hidden_values(self) -> list[str]:
        """Every text of both sides for the wire to mask: their secrets, and a password as it is sent."""
        return [value for side in self.sides.values() for value in hidden_values(side.sign_in, side.secrets)]


def installed_package(name: str) -> ConnectorPackage:
    """The connector package of that distribution name, among the `fcon.connectors` entry points installed.

    Only the entry points of a distribution of that name are loaded; one with no distribution's
    metadata is never loaded. Raises `FlowCodeError` when none gives a connector package of that
    name.
    """
    wanted = _normal(name)
    for entry in entry_points(group=ENTRY_POINTS):
        if entry.dist is None or _normal(entry.dist.name) != wanted:
            continue
        found = cast(object, entry.load())
        if isinstance(found, ConnectorPackage) and found.name == name:
            return found
    raise FlowCodeError(
        "connector-package-not-installed",
        name,
        f"no {ENTRY_POINTS} entry point gives the connector package {name}",
        "Install the connector package where the flow package runs, the version its lock file pins.",
    )


def _normal(name: str) -> str:
    """A distribution's name as its installed metadata may spell it: lower case, `_` and `.` as `-`."""
    return name.lower().replace("_", "-").replace(".", "-")


def _reason(err: Exception) -> str:
    """Why a line failed, as the package said it: a `Fail`'s reason, a flow code error's code and text, else its kind."""
    if isinstance(err, Fail):
        return err.reason
    if isinstance(err, FlowCodeError):
        return f"{err.code}: {err}"
    return f"{type(err).__name__}: {err}"


@dataclass(frozen=True)
class _Run:
    """What every line of one self-check shares: the wire, and when the whole check must end, on the monotonic clock."""

    wire: Wire
    ends_at: float

    def time_left_s(self) -> float:
        """The seconds left before the whole check must end; zero or less once it is past."""
        return self.ends_at - time.monotonic()


def _unrun(given: object) -> str | None:
    """Why a check that handed back work still to run (awaitable or generator, async or not) failed; None otherwise.

    A coroutine or generator is closed unrun, so Python does not warn that it was never awaited.
    """
    if inspect.iscoroutine(given) or inspect.isgenerator(given):
        given.close()
    elif not (inspect.isawaitable(given) or inspect.isasyncgen(given)):
        return None
    return GAVE_WORK_STILL_TO_RUN


def _timed(
    work: Callable[[Context], None], settings: Settings, name: str, run: _Run, sign_in: TaskSignIn | None = None
) -> str | None:
    """Runs `work(ctx)` on a thread within `LINE_TIME_LIMIT_S` and the check's time left: None when it returned, else why not.

    Its context's log lines reach the supervisor only while it runs: past the limit the line is
    failed, its log handler taken off, and the thread left to end on its own. A thread that ended
    neither returning nor raising an `Exception` (package code raised `SystemExit`, say) failed.
    """
    ended: list[str | None] = []  # None once the work returned, else why it failed; empty when it did neither
    limit_s = min(LINE_TIME_LIMIT_S, run.time_left_s())
    with HostContext(settings, name, run.wire, WebClient(sign_in)) as ctx:

        def attempt() -> None:
            try:
                given = work(ctx)
            except Exception as err:  # noqa: BLE001  # any error of the package's is the line's failure
                ended.append(cut(_reason(err)))
            else:
                ended.append(_unrun(given))

        thread = threading.Thread(target=attempt, name=f"fcon-check-{name}", daemon=True)
        thread.start()
        thread.join(limit_s)
        if thread.is_alive():
            return CUT_SHORT if limit_s < LINE_TIME_LIMIT_S else f"no answer within {LINE_TIME_LIMIT_S:g} s"
    return ended[0] if ended else ENDED_WITHOUT_RETURNING


def _first_block(stream: Stream) -> Callable[[Context], None]:
    """Reads the first block of the stream's source, made with its defaults, then stops the read."""

    def read(ctx: Context) -> None:
        blocks: Iterator[Block] = iter(stream.source(**stream.defaults).read(ctx, None, None))
        try:
            next(blocks, None)
        finally:
            close = getattr(blocks, "close", None)
            if close is not None:
                close()

    return read


@dataclass(frozen=True)
class _Side:
    """A side as its line left it: the line, its settings when its streams or operations may be tried, its sign-in."""

    line: CheckLine
    settings: Settings | None
    sign_in: TaskSignIn | None = None


def _side(package: ConnectorPackage, side: str, values: SideValues, run: _Run) -> _Side:
    """The side's line: failed to sign in, not configured, failed to resolve or check, not tried, or signed in."""
    if values.sign_in_failed is not None:
        return _Side(CheckLine("side", side, "failed", cut(values.sign_in_failed)), None)
    if not is_side_set(values.settings, values.secrets):
        return _Side(CheckLine("side", side, "not_configured"), None)
    try:
        settings = package.connection.resolve(
            project=values.settings.get("project", {}),
            environment=cast(Mapping[str, str], values.settings.get("environment", {})),
            secrets=values.secrets,
            worker_only=frozenset() if package.sign_in is None else package.sign_in.worker_only(),
        ).values
    except FlowCodeError as err:
        return _Side(CheckLine("side", side, "failed", cut(_reason(err))), None)
    sign_in = sign_in_of_task(values.sign_in, values.secrets)
    if package.check is None:
        if isinstance(sign_in, SignIn):  # the supervisor signed it in with OAuth2: that is the side's check
            return _Side(CheckLine("side", side, "ok"), settings, sign_in)
        return _Side(CheckLine("side", side, "not_tried", NO_SIGN_IN_CHECK), settings, sign_in)
    if run.time_left_s() <= 0:
        return _Side(CheckLine("side", side, "not_tried", OUT_OF_TIME), None)
    failed = _timed(package.check, settings, f"{side}-side", run, sign_in)
    if failed is not None:
        return _Side(CheckLine("side", side, "failed", failed), None)
    return _Side(CheckLine("side", side, "ok"), settings, sign_in)


def _part(  # noqa: PLR0913  # the part, its name and side, the side's state, its check and the check's run
    part: Part, name: str, side_name: str, side: _Side, work: Callable[[Context], None] | None, run: _Run
) -> CheckLine:
    """A stream's or operation's line, tried with its side's settings unless the side, the part or the time rules it out."""
    if side.line.outcome == "not_configured":
        return CheckLine(part, name, "not_configured", f"the {side_name} side is not set")
    if work is None:
        return CheckLine(part, name, "not_tried", CANT_CHECK_WITHOUT_WRITING)
    if run.time_left_s() <= 0:
        return CheckLine(part, name, "not_tried", OUT_OF_TIME)
    if side.settings is None:
        return CheckLine(part, name, "not_tried", f"the {side_name} side could not sign in")
    failed = _timed(work, side.settings, f"{part}-{name}", run, side.sign_in)
    return CheckLine(part, name, "ok") if failed is None else CheckLine(part, name, "failed", failed)


def _stream_line(stream: Stream, side: _Side, run: _Run) -> CheckLine:
    """A stream's line: not tried for a general stream, whose reads only a flow names; else its first block read."""
    if stream.general is not None:
        return CheckLine("stream", stream.name, "not_tried", FLOW_NAMES_WHAT_IT_READS)
    return _part("stream", stream.name, "read", side, _first_block(stream), run)


def _checked_read(source: Source, warnings: list[str]) -> Callable[[Context], None]:
    """Runs the source's `check_read`, keeping in `warnings` the one it returns."""

    def check(ctx: Context) -> None:
        given = cast(object, source.check_read(ctx))  # package code may not be type-checked
        unrun = _unrun(given)
        if unrun is not None:
            raise Fail(unrun)
        if isinstance(given, str):
            warnings.append(given)

    return check


def _dataset_line(name: str, source: Source | str, side: _Side, run: _Run) -> CheckLine:
    """A dataset's line: failed when `source` is why it can't be found, else its `check_read` tried on the read side."""
    if isinstance(source, str):
        return CheckLine("dataset", name, "failed", source)
    warnings: list[str] = []
    line = _part("dataset", name, "read", side, _checked_read(source, warnings), run)
    return CheckLine("dataset", name, "warning", cut(warnings[0])) if line.outcome == "ok" and warnings else line


def check_lines(
    package: ConnectorPackage,
    sides: Mapping[str, SideValues],
    wire: Wire,
    datasets: Mapping[str, Source | str] | None = None,
) -> list[CheckLine]:
    """Every line of the package's self-check with these sides' values: the sides, each stream, each operation, each dataset.

    `datasets` are the flow's datasets to try by name: their sources, or why one can't be found;
    one whose source has no `check_read` gets no line. The check ends within
    `CHECK_TIME_LIMIT_S` from now.
    """
    run = _Run(wire, time.monotonic() + CHECK_TIME_LIMIT_S)
    read, write = (_side(package, side, sides[side], run) for side in SIDES)
    streams = [_stream_line(each, read, run) for each in package.streams]
    operations: Sequence[Operation] = package.operations
    writes = [_part("operation", each.name, "write", write, each.check_write, run) for each in operations]
    tried = {
        name: source
        for name, source in (datasets or {}).items()
        if isinstance(source, str) or implements(source, "check_read")
    }
    reads = [_dataset_line(name, source, read, run) for name, source in tried.items()]
    return [read.line, write.line, *streams, *writes, *reads]


def _datasets(task: CheckTask) -> dict[str, Source | str]:
    """The task's datasets by name: each one's source, or why the flow package gives none; none without modules.

    A dataset read from a table is left out: each of its rows may use another connection.
    """
    if not task.datasets:
        return {}
    declared = {each.name: each for each in import_declarations(*task.modules).datasets}
    found: dict[str, Source | str] = {}
    for name in task.datasets:
        dataset = declared.get(name)
        if dataset is None:
            found[name] = f"the package declares no dataset {name}"
        elif dataset.table is None:
            found[name] = dataset.first_source
    return found


def _said(line: CheckLine) -> str:
    """A failed line as the check's reason: "read side: the till refused the key"."""
    what = f"{line.name} side" if line.part == "side" else f"{line.part} {line.name}"
    return f"{what}: {line.reason}"


def run_check(task: CheckTask, wire: Wire) -> dict[str, object]:
    """Runs the task's self-check and gives how it ended, as the `end` frame's fields: its outcome, reason and lines.

    A contract the host does not support, or a package that cannot be found or breaks as it
    loads, fails it with no line; the wire masks the reason as it does every line's.
    """
    try:
        check_contract(task.package, task.contract)
        package = installed_package(task.connector_package)
        datasets = _datasets(task)
    except Exception as err:  # noqa: BLE001  # any error finding or loading the packages is the check's failure
        return {"outcome": "failed", "reason": cut(_reason(err)), "lines": []}
    lines = check_lines(package, task.sides, wire, datasets)
    failed = next((line for line in lines if line.outcome == "failed"), None)
    ending: dict[str, object] = {"outcome": "ok" if failed is None else "failed"}
    if failed is not None:
        ending["reason"] = _said(failed)
    return ending | {"lines": [line.as_json() for line in lines]}
