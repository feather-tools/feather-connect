"""One read task, or one block of a deliver task, through a package host: hand it over, check what comes back, class how it ended.

Host-boundary decisions 3, 5, 6 and 7. The supervisor sends the host the task with the settings
values read at the claim and the secrets chosen for it, then answers frame by frame: a log line
is masked again and logged; a lookup is answered through `Lookups`; a block is checked a second
time (#49 round 4: package code could skip the host's checks), each failing record set aside
with its reason, and the rest written through #35's `Read.add_block` in a transaction that first
renews the task's lease (#42 round 2: fencing covers every write), whose cancel flag goes back
in the `ack`. The task's end is given to the caller, the workers (#45), as a `ReadEnding` to turn
into the engine's finish, retry, fail or cancel.

A deliver task's block (engine-tasks, decision 7) goes in one `deliver` frame with its changes
as Arrow; the host runs the route's transforms, whose lookups are answered as a read's are, and
answers with the destination's outcome of each piece it sent beside the piece, and the source
keys sent nothing, which `run_deliver` checks against the block's source keys and the
statuses (a host could lie), or with an `end`. Pieces shaped before and judged by the approval gate
(`judging`) go in a `deliver` frame marked `ready`, written as they are (`run_ready`). The deliver
task (`fcon_server.worker.deliveries`) records each block's answers through the ledger.

A read or deliver task of a connection that signs in carries its `sign_in` (how, and the base
address's origin; the one secret it sends is among its secrets). Only one signed in with an OAuth2
access token may end `token_rejected`, when the system turned the token down (oauth2-tokens,
design decision 7; A11); any other ending so breaks the protocol.

A read or deliver task whose dataset or route names a budget (call-budgets, design decisions 6
and 7) is given a `Calls`: its frames name the budget, the host's `calls` asks are answered as
its lookups are, and a host told to wait ends the read, or the block, `waiting`, with the wait the
supervisor answered. An ending the host says gives back what the task's block of calls did not
spend; one it did not say (a crash, a lost lease, a broken protocol) gives nothing back.

A connection's test (connection-secrets decision 6) goes in one `test` frame with the
connection's values; the host answers with an `end` saying ok, failed with a reason, or no test.
A host that gives no answer within the time limit is stopped, and the test failed. A connector
package's connection is tested by its self-check (connector-packages, design decision 5): one
`check` frame with both sides' values, answered by an `end` saying ok or failed, with a line per
side, stream and operation, each checked and masked again here.
"""

import json
import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import IO, Literal, Protocol, cast, get_args

from fcon_sdk import changes as sdk
from fcon_sdk.boundary.blocks import CrossingRecord, decode_block, encode_block
from fcon_sdk.boundary.context import masked, masked_record
from fcon_sdk.boundary.delivering import (
    BlockAnswer,
    CrossingOutcome,
    SentPiece,
    as_kept,
    decode_outcomes,
    encode_changes,
)
from fcon_sdk.boundary.event_reads import EventRecord, events_body
from fcon_sdk.boundary.frames import BLOCK_CAP, Frame, ProtocolError, StreamEndedError, read_frame, write_frame
from fcon_sdk.boundary.host import TOO_LATE
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.boundary.self_check import CheckLine, LineOutcome, Part, SideValues
from fcon_sdk.boundary.signing_in import hidden_values
from fcon_sdk.changes import ChangeBlock, Outcomes, Status
from fcon_sdk.core.keys import key_of, record_key
from fcon_sdk.core.partitions import checked_labels, slice_of
from fcon_sdk.core.shape import Shape, invalid_reasons
from fcon_sdk.engine.results import SetAside
from fcon_sdk.values import JsonValue, Partition, is_count
from fcon_server.budgets import MustWait
from fcon_server.data.lookups import LookupFailedError
from fcon_server.data.reading import Read, SliceLabels
from fcon_server.data.versions import AskAgainRefusedError, Dataset, OtherWayInProgressError, ReadInProgressError
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.leases import renew
from fcon_server.engine.settings import Settings
from fcon_server.hosting.calls import Calls
from fcon_server.hosting.process import Crash, StopReason
from fcon_server.store.transaction import Transaction

type Outcome = Literal["done", "cancelled", "passing", "lasting", "lease_lost", "crashed", "token_rejected", "waiting"]

_log = logging.getLogger("fcon.hosting")
DECODED_PER_BODY = 4  # a block may hold this many times its body's cap once read (room for typed columns)
_OUTCOMES = frozenset({"done", "cancelled", "passing", "lasting"})
_SIGNED_IN_ENDS = frozenset({"token_rejected"})  # how a task that signs in with a token may end besides (A11)
_BUDGETED_ENDS = frozenset({"waiting"})  # how a task with a budget may end besides (call-budgets, decision 6)
_FAILED_OUTCOMES = frozenset({"passing", "lasting"})  # how a fetch batch that raised ended: for now, or for good
_LONGEST_WAIT_S = 366 * 24 * 3600  # a wait a host may ask for: a year; the engine caps it far lower anyway
KEPT_SET_ASIDE = 1_000  # set-aside records a read's ending keeps; the rest are counted (#76)
LOGGED_LINES = 10_000  # lines a task's package may log; the rest are dropped, saying so once (#76)
KEPT_PER_BATCH = 100  # log lines a keeper is handed at once (basic-dashboard, decision 1)
_KEPT_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def _count(value: JsonValue) -> int:
    """A count of calls the host reported; anything but a whole number of 0 or more counts nothing."""
    return value if is_count(value, 0) else 0  # type: ignore[return-value]


def _budget_field(calls: Calls | None) -> dict[str, object]:
    """A task frame's `budget` field, for a task whose work names one (`Calls`); none for any other."""
    return {} if calls is None else {"budget": calls.budget}


def _waiting_reason(waited: MustWait) -> str:
    """The reason of a task ended waiting for its budget: "waiting for budget shop-api until 2026-12-22 00:00:00 UTC"."""
    return f"waiting for budget {waited.budget} until {waited.until.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"


def _answer_calls(host: Host, calls: Calls | None, frame: Frame, block_cap: int) -> int:
    """Answers the host's ask for calls (`Calls.answer`), and gives the calls it reported spending.

    Raises `ProtocolError` for an ask from a task with no budget, or one spelled wrong.
    """
    if calls is None:
        raise ProtocolError("only a task with a budget asks for calls")
    write_frame(host.outgoing, {"type": "calls", **calls.answer(frame.header)}, b"", block_cap)
    return _count(frame.header.get("calls"))


class Host(Protocol):
    """A package host as a session talks to it (`HostProcess`): its frames' streams, its redactor, stopping it, its end."""

    incoming: IO[bytes]
    outgoing: IO[bytes]
    redactor: Redactor

    def stop(self, why: StopReason) -> None:
        """Kills the host, remembering why."""
        ...

    def ended(self, timeout_s: float = 10.0) -> Crash:
        """Waits for the host to end, and classes its end."""
        ...


class Lookups(Protocol):
    """Where the supervisor finds the records a host looks up: by dataset name and keys, as of the pinned state.

    `fcon_server.data.lookups.PinnedLookups` on a worker (route-transforms, decision 4).
    """

    def records(self, dataset: str, keys: Sequence[str]) -> Mapping[str, Mapping[str, object]]:
        """The records of `keys` the dataset has, by key; a key it has none of is left out.

        Raises `LookupFailedError` for a lookup it cannot answer, naming why.
        """
        ...


@dataclass(frozen=True)
class ReadRequest:
    """What the host is handed for a read task: the package, the dataset, where to read from, the claim's settings, the secrets."""

    package: str
    contract: int
    modules: tuple[str, ...]
    dataset: str
    position: JsonValue = None
    settings: Mapping[str, Mapping[str, object]] = field(default_factory=dict[str, Mapping[str, object]])
    secrets: Mapping[str, str] = field(default_factory=dict[str, str], repr=False)
    block_cap: int = BLOCK_CAP
    partition: Partition | None = None  # a slice, for a `Full()` read split by slice; None for the whole dataset
    # An event seal's read (events-and-readiness, decision 4): the full events given, or the keys to fetch.
    events: tuple[EventRecord, ...] | None = None
    fetch: tuple[str, ...] | None = None
    fetch_batch_size: int = 1
    list_all: bool = False  # a pushed dataset's scheduled comparison: every record listed (webhooks decision 8)
    # A complete read's check of what its list lacked: each block it answers is kept across a wait (newest-version-wins, decision 7).
    keeps_answers: bool = False
    sign_in: Mapping[str, object] | None = None  # a connection that signs in: how, base origin, plain http allowed

    def hidden_values(self) -> list[str]:
        """Every text to mask in what the task leaves behind: its secrets, and a password as it is sent."""
        return hidden_values(self.sign_in, self.secrets)


@dataclass(frozen=True)
class DatasetChecks:
    """What the supervisor checks each block against, from the catalog: the declared shape, whether a misfit fails the read, whether the source fetches."""

    shape: Shape | None = None
    fail_version: bool = False
    fetches: bool = False  # its source fetches a record by its key, by the definition in force (`can_fetch`)


@dataclass(frozen=True)
class FailedFetch:
    """An event seal's fetch batch that raised: its keys, whether for good, the reason masked, the wait its source asked for.

    For good, its keys are set aside at once; for now, they wait the schedule's wait, or this one
    when longer (the owner, 18-Dec-2026).
    """

    keys: frozenset[str]
    is_permanent: bool
    reason: str | None
    retry_after: timedelta | None


@dataclass(frozen=True)
class ReadEnding:
    """How a read task ended, with what it did: its blocks and records written, its set-aside records, its counted calls.

    `retry_after` is the wait a passing end asked for; `crash` says how a host that ended
    without saying so ended; `complete` whether the read reached its last block. `set_aside`
    keeps the first `KEPT_SET_ASIDE` set-aside records; `set_aside_count` counts them all.
    """

    outcome: Outcome
    reason: str | None = None
    retry_after: timedelta | None = None
    crash: Crash | None = None
    complete: bool = False
    blocks: int = 0
    records: int = 0
    calls: int = 0
    set_aside: tuple[SetAside, ...] = ()
    set_aside_count: int = 0
    spends_try: bool = True  # False for a passing end that only waits for another read (no failure)
    answered: frozenset[str] = (
        frozenset()
    )  # an event seal's keys its blocks answered (events-and-readiness, decision 4)
    failing_key: str | None = None  # the key of the record that ended the read lasting, when one did
    failed_fetches: tuple[FailedFetch, ...] = ()  # an event seal's fetch batches that raised
    waited: MustWait | None = None  # the wait the supervisor answered, for a read ended waiting for its budget
    held_by: ReadInProgressError | None = field(default=None, compare=False)  # the open read met partway (#264)


LONGEST_REASON = 2_000  # characters of a host's reason that are kept


def _storable(text: str) -> str:
    """A text the host sent, as Postgres can store it: no NUL character, and cut at `LONGEST_REASON`."""
    return text.replace("\0", "")[:LONGEST_REASON]


class _Lasting(Exception):
    """A read that can't go on whatever is tried: its reason becomes the task's lasting error; `key` the record's that did it."""

    def __init__(self, reason: str, key: str | None = None) -> None:
        super().__init__(reason)
        self.key = key


def lookup_answer(lookups: Lookups, frame: Frame, block_cap: int) -> tuple[str, bytes, dict[str, object]]:
    """The frame that answers a host's lookup: its type, body and fields.

    The records found, as a block (`lookup_result`); or `lookup_failed` with the reason, for a
    lookup `lookups` cannot answer, which fails the transform in the host. Raises `ProtocolError`
    for a malformed lookup, and `_Lasting` for an answer over the block cap.
    """
    name, keys = frame.header.get("dataset"), frame.header.get("keys")
    if not isinstance(name, str) or not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise ProtocolError("a lookup must name a dataset and give keys as texts")
    try:
        found = lookups.records(name, cast(list[str], keys))
    except LookupFailedError as err:
        return "lookup_failed", b"", {"reason": str(err)}
    answer = encode_block([CrossingRecord(key, record) for key, record in found.items()])
    if len(answer) > block_cap:
        raise _Lasting(f"the answer to a lookup of {name} is over the block cap of {block_cap} bytes")
    return "lookup_result", answer, {}


def _checked(
    dataset: Dataset, checks: DatasetChecks, records: Sequence[CrossingRecord], *, by_source_key: bool = False
) -> tuple[list[dict[str, object]], list[SetAside]]:
    """The block's records that pass the second checks, and those set aside with their reasons.

    The host's reason sets a record aside as it is; then the key, its slice's fields, the key
    unchanged from the source's (#49 round 6) and the shape. A record is set aside under its
    key, or `by_source_key` under the key it was read with: an event seal's, which marks the
    events of that key. Raises `_Lasting` for a misfit when the dataset asks a misfit to fail the read.
    """
    passing: list[dict[str, object]] = []
    set_aside: list[SetAside] = []
    for each in records:
        key = each.source_key or "(no key)"
        try:
            if each.invalid is not None:
                raise ValueError(each.invalid)
            key = record_key(each.record, dataset.key_field)
            if "\x00" in key:
                raise ValueError("the key holds a NUL character, which the store cannot keep")
            slice_of(dataset.scheme, key, each.record)
            if key != each.source_key:
                raise ValueError(f"a dataset transform changed the key from {each.source_key} to {key}")
            if reasons := ([] if checks.shape is None else invalid_reasons(checks.shape, each.record)):
                if checks.fail_version:
                    raise _Lasting(f"the shape check failed the read: record {key}: {'; '.join(reasons)}", key)
                raise ValueError("; ".join(reasons))
        except ValueError as err:
            set_aside.append(SetAside(_storable(each.source_key if by_source_key else key), _storable(str(err))))
            continue
        passing.append(dict(each.record))
    return passing, set_aside


@dataclass(frozen=True)
class LogLine:
    """One line a task's package logged, masked: when it came, its level's name, its logger and its text."""

    logged_at: datetime
    level: str
    logger: str
    message: str


class LineKeeper(Protocol):
    """Where a task's log lines are kept: `fcon_server.worker.log_lines.TaskLogLines` on a worker."""

    def now(self) -> datetime:
        """The time a line comes, by the keeper's clock."""
        ...

    def keep(self, lines: Sequence[LogLine]) -> None:
        """Keeps the lines, in the order given; raises what writing them raises."""
        ...


class PackageLog:
    """The lines one task's package logged, logged by the supervisor masked again, up to `LOGGED_LINES`.

    With a `keeper`, the same lines are kept too, in batches of `KEPT_PER_BATCH` (basic-dashboard,
    decision 1); `flush` hands it what is left when the task ends.
    """

    def __init__(self, claimed: ClaimedTask, redactor: Redactor, keeper: LineKeeper | None = None) -> None:
        self.claimed = claimed
        self.redactor = redactor
        self.logged = 0
        self.keeper = keeper
        self.batch: list[LogLine] = []
        self.keeping_failed = False

    def log(self, frame: Frame) -> None:
        """Logs a line the package logged, masked again: package code can bypass the host's own masking.

        Past `LOGGED_LINES` in one task, lines are dropped, with one line saying so, so a package
        that logs without end can't fill the worker's log.
        """
        self.logged += 1
        if self.logged > LOGGED_LINES:
            if self.logged == LOGGED_LINES + 1:
                _log.warning("task %s logged more than %d lines; the rest are dropped", self.claimed.id, LOGGED_LINES)
                self._keep("WARNING", _log.name, f"more than {LOGGED_LINES} lines logged; the rest are dropped")
            return
        level = logging.getLevelNamesMapping().get(str(frame.header.get("level")), logging.WARNING)
        logger = self.redactor.text(str(frame.header.get("logger")))
        message = self.redactor.text(str(frame.header.get("message")))
        _log.log(level, "task %s, %s: %s", self.claimed.id, logger, message)
        name = logging.getLevelName(level)
        self._keep(name if name in _KEPT_LEVELS else "WARNING", logger, message)

    def note(self, logger: str, message: str) -> None:
        """Logs and keeps a line of the supervisor's own about the task, beside its package's lines: never masked, never capped."""
        _log.info("task %s, %s: %s", self.claimed.id, logger, message)
        self._keep("INFO", logger, message)

    def _keep(self, level: str, logger: str, message: str) -> None:
        """Adds a line to the batch, handing the batch to the keeper once it is full."""
        if self.keeper is None:
            return
        self.batch.append(LogLine(self.keeper.now(), level, logger, message))
        if len(self.batch) >= KEPT_PER_BATCH:
            self.flush()

    def flush(self) -> None:
        """Hands the keeper the lines not kept yet; a failure is logged once per task, and the task goes on."""
        if self.keeper is None or not self.batch:
            return
        lines, self.batch = self.batch, []
        try:
            self.keeper.keep(lines)
        except Exception as err:  # noqa: BLE001  # a log must never fail the work it describes
            if not self.keeping_failed:
                _log.warning("task %s: its log lines could not be kept (%s)", self.claimed.id, type(err).__name__)
            self.keeping_failed = True


def _keys(frame: Frame, name: str) -> list[str]:
    """The keys a block's header lists under `name`, none when it has none; raises `ProtocolError` for a list not of texts."""
    keys = frame.header.get(name) or []
    if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
        raise ProtocolError(f"a block's {name} must be a list of texts")
    return cast(list[str], keys)


def _labels(frame: Frame, dataset: Dataset, redactor: Redactor) -> list[SliceLabels]:
    """The labels a block gives the slices it names, masked; none when it gives none (#209 candidate 4).

    Raises `ProtocolError` for labels of another form than the package host sends, or that
    `checked_labels` refuses: the host refuses those first, saying what to change.
    """
    given = frame.header.get("labels") or []
    if not isinstance(given, list):
        raise ProtocolError("a block's labels must be a list")
    found: list[SliceLabels] = []
    for each in cast(list[object], given):
        named = cast(dict[str, object], each) if isinstance(each, dict) else {}
        values = named.get("values")
        if not isinstance(values, dict):
            raise ProtocolError("a block's labels each name the values of a slice")
        try:
            labels = checked_labels(dataset.scheme, named.get("labels"))
        except ValueError as err:
            raise ProtocolError(f"a block's labels: {err}") from None
        found.append(
            SliceLabels(cast(dict[str, object], values), {name: redactor.text(text) for name, text in labels.items()})
        )
    return found


def _closed_through(frame: Frame) -> datetime | None:
    """The time a block says its source closed through, None when it says none.

    Raises `ProtocolError` for one that is not an ISO 8601 time with its offset.
    """
    said = frame.header.get("closed_through")
    if said is None:
        return None
    try:
        moment = datetime.fromisoformat(said) if isinstance(said, str) else None
    except ValueError:
        moment = None
    if moment is None or moment.utcoffset() is None:
        raise ProtocolError("a block's closed_through must be a time with its offset")
    return moment


def _asked_keys(request: ReadRequest) -> frozenset[str] | None:
    """The keys an event seal's read asks about, the events' or the keys to fetch; None for any other read."""
    if request.events is None and request.fetch is None:
        return None
    return frozenset(each.key for each in request.events or ()) | frozenset(request.fetch or ())


def _check_asked(asked: frozenset[str] | None, keys: Sequence[str]) -> None:
    """Raises `ProtocolError` for a block naming keys deleted, answered or read that its read did not ask about.

    Only an event seal's read answers keys, and only its own (a forged delete could remove an
    unrelated record). The key is not named: a reason is kept and logged.
    """
    if not keys:
        return
    if asked is None:
        raise ProtocolError("only an event seal's read answers keys")
    if not asked.issuperset(keys):
        raise ProtocolError("a block names a key deleted, answered or read that the read did not ask about")


def _check_reported(dataset: Dataset, read_keys: Sequence[str], deleted: Sequence[str], *, of_a_slice: bool) -> None:
    """Checks the deletes a plain read's block reports: `read_keys` are the keys it read.

    Raises `_Lasting` for a read of one slice of a dataset split in slices, and `ProtocolError` for
    a key both read and deleted. A read of a split dataset's whole slice reads the whole source
    (ADR 0061), so its deletes are its source's word on the dataset.
    """
    if deleted and dataset.scheme.fields and of_a_slice:
        raise _Lasting(
            "the source reported deletes in a dataset split in slices, where one could remove another slice's "
            "record: read the dataset in one slice, or leave the deletes out"
        )
    if not set(deleted).isdisjoint(read_keys):
        raise ProtocolError("a block both gives and deletes a record")


class _Session:
    """The supervisor's half of one read task: its host, its read, its claim, its calls, and what it has done so far."""

    def __init__(  # noqa: PLR0913  # the read's host, claim and request, where its log lines are kept, its calls
        self,
        host: Host,
        read: Read,
        claimed: ClaimedTask,
        engine: Settings,
        request: ReadRequest,
        keeper: LineKeeper | None = None,
        calls: Calls | None = None,
    ) -> None:
        self.host = host
        self.block_cap = request.block_cap
        self.read = read
        self.claimed = claimed
        self.engine = engine
        self.done = ReadEnding("done")
        self.redactor = Redactor(request.hidden_values())
        self.package_log = PackageLog(claimed, self.redactor, keeper)
        self.asked = _asked_keys(request)
        self.outcomes = _OUTCOMES | _signed_in_ends(request.sign_in)
        self.calls = calls
        # Whether a wait keeps the blocks written: a plain read's, yes; an event seal's or a listing's start over.
        self.resumes = request.events is None and request.fetch is None and not request.list_all
        # A listing's cursor is its own, kept for a resumed list only: the slice's position stays the poll's (ADR 0061).
        self.moves_position = not request.list_all
        self.of_a_slice = request.partition is not None  # one slice of the source, not the whole of it
        self.keeps_answers = request.keeps_answers
        self.position = request.position  # where a try after a wait would start: moved on by each block's cursor
        if calls is not None:
            self.outcomes |= _BUDGETED_ENDS
            calls.begin_at(request.position)

    def send(self, kind: str, body: bytes = b"", /, **fields: object) -> None:
        """Sends the host one frame."""
        write_frame(self.host.outgoing, {"type": kind, **fields}, body, self.block_cap)

    def _block_counted(self, reported: JsonValue, cursor: JsonValue) -> None:
        """Counts a written block's calls against the task's budget, and its progress when its cursor moved on.

        A try after a wait starts from the last cursor, so a block with no cursor, or the same one,
        would be read again: it is no progress (adversarial round 3, convention 19); nor is one at a
        cursor this read was at before, in this claim or an earlier one, a cursor cycling (R5-1). A
        check's block is kept whatever it answers, an error included, so it is always progress
        (newest-version-wins, decision 7).
        """
        if self.calls is not None:
            self.calls.count_reported(reported)
            if self.keeps_answers:
                self.calls.progressed()
            if self.resumes and cursor is not None and cursor != self.position:
                self.calls.progressed(has_moved=self.calls.wrote_cursor(cursor))
        if cursor is not None:
            self.position = cursor

    def _take_reported(
        self, dataset: Dataset, checks: DatasetChecks, deleted: list[str], fence: Callable[[Transaction], object]
    ) -> None:
        """Takes the deletes a plain read's block reports: at once, unless its source fetches by key (convention 21).

        Then only a fetch's clear "not there" deletes: a complete read leaves them to its check of
        what its list lacked, which fetches each; a changes-only read of a dataset that takes events
        by key asks for them again (`Read.ask_again`). A plain polled dataset's are taken at once still.
        """
        if checks.fetches and self.read.is_complete:
            return
        if checks.fetches and dataset.is_pushed and self.read.asks_again is not None:
            self.read.ask_again(deleted, fence)
            return
        self.read.add_deletes(deleted, fence)

    def write_block(self, dataset: Dataset, checks: DatasetChecks, frame: Frame) -> None:
        """Checks a block again and writes what passes, fenced by the task's lease; answers the host with the cancel flag.

        A block also names the keys the source says are gone, written as deletes: an event seal's of
        those it asked about, a plain read's as `_check_reported` allows. An event seal's names the keys it
        answers too, kept on the ending (events-and-readiness, decision 4), with the fetch batch that
        raised, when one did (`FailedFetch`), and its records, each of a key its read asked about. A
        block saying its source closed through a time has it kept on the read (`closed_through`), and the
        labels it gives the slices it names on those slices (`_labels`). Raises `LeaseLostError` (nothing written), `_Lasting`, and `ProtocolError` for a
        block that does not decode or names, or holds a record of, a key its read did not ask about.
        """
        _check_library(checks, frame)
        records = [
            masked_record(self.redactor, each) for each in decode_block(frame.body, DECODED_PER_BODY * self.block_cap)
        ]
        if self.asked is not None:  # an event seal's record of a key not asked for would overwrite an unrelated one
            _check_asked(self.asked, [each.source_key for each in records])
        passing, set_aside = _checked(dataset, checks, records, by_source_key=self.asked is not None)
        cancel: list[bool] = []

        def fence(tx: Transaction) -> None:
            cancel.append(renew(tx, self.claimed, self.engine))

        cursor = frame.header.get("cursor")
        if "\\u0000" in json.dumps(cursor):
            raise _Lasting("the read cursor holds a NUL character, which the store cannot keep")
        answered = _keys(frame, "answered")
        deleted = [self.redactor.text(key) for key in _keys(frame, "deleted_keys") if "\x00" not in key]
        failed = _failed_fetch(frame, self.redactor)
        asked_about = deleted if self.asked is not None else []
        _check_asked(self.asked, asked_about + answered + sorted(failed.keys if failed else ()))
        crossed = [each.source_key for each in records if each.source_key]  # those set aside included
        _check_one_answer_each(crossed, _keys(frame, "skipped"))
        if self.asked is None:
            read_keys = [
                key for key in crossed + _keys(frame, "skipped") if "\x00" not in key
            ]  # skipped: by a transform
            _check_reported(dataset, read_keys, deleted, of_a_slice=self.of_a_slice)
            # before the block's own transaction, which may seal part of the way and move the position past them
            self._take_reported(dataset, checks, deleted, fence)
        else:  # an answered key with no record nor delete: skipped, whatever the host's library
            skipped = sorted(set(answered) - set(crossed) - set(deleted))
            read_keys = [key for key in crossed + skipped if "\x00" not in key]
        position = cursor if self.moves_position else None
        refused = self.read.add_block(
            passing,
            cursor,
            position,
            fence,
            closed_through=_closed_through(frame),
            read_keys=read_keys,
            labels=_labels(frame, dataset, self.redactor),
        )
        if self.asked is not None:
            self.read.add_deletes(deleted, fence)
        if refused and checks.fail_version:  # a key another store holds is a misfit too (slice-table, decision 2)
            raise _Lasting(f"the read failed: record {refused[0].key}: {refused[0].reason}", refused[0].key)
        set_aside += [SetAside(_storable(each.key), _storable(each.reason)) for each in refused]
        if set_aside and self.asked is not None:  # an event's key and reason can hold personal data: counts only
            _log.warning("task %s set %d records aside in a block", self.claimed.id, len(set_aside))
        elif set_aside:  # one line per block, so a source whose every record misfits can't flood the log
            first = set_aside[0]
            _log.warning(
                "task %s set %d records aside in a block; the first: key %s, %s",
                self.claimed.id,
                len(set_aside),
                first.key,
                first.reason,
            )
        reported = _count(frame.header.get("calls"))
        self._block_counted(frame.header.get("calls"), cursor)
        self.done = replace(
            self.done,
            blocks=self.done.blocks + 1,
            records=self.done.records + len(passing) - len(refused),
            calls=self.done.calls + reported,
            set_aside=(self.done.set_aside + tuple(set_aside))[:KEPT_SET_ASIDE],
            set_aside_count=self.done.set_aside_count + len(set_aside),
            answered=self.done.answered | set(answered),
            failed_fetches=self.done.failed_fetches + ((failed,) if failed else ()),
        )
        self.send("ack", cancel=cancel[0])

    def answer_lookup(self, lookups: Lookups, frame: Frame) -> None:
        """Answers a lookup (`lookup_answer`); raises `ProtocolError` for a malformed one, `_Lasting` for one over the cap."""
        kind, body, fields = lookup_answer(lookups, frame, self.block_cap)
        self.send(kind, body, **fields)

    def answer_calls(self, frame: Frame) -> None:
        """Answers an ask for calls (`_answer_calls`), counting the calls it reported; raises `ProtocolError` as it does."""
        self.done = replace(
            self.done, calls=self.done.calls + _answer_calls(self.host, self.calls, frame, self.block_cap)
        )

    def log(self, frame: Frame) -> None:
        """Logs a line the package logged (`PackageLog`)."""
        self.package_log.log(frame)

    def ended(self, frame: Frame) -> ReadEnding:
        """The task's end as the host said it, its block settled; raises `ProtocolError` for an outcome it does not know.

        A read ended `waiting` waits for the wait the supervisor answered, whatever the host says of it.
        """
        said = _said_end(frame, self.outcomes, "task", self.redactor)
        reported = _count(frame.header.get("calls"))
        reason, waited = said.reason, None
        if self.calls is not None:
            if said.outcome == "waiting":
                waited = self.calls.waiting()
                reason = _waiting_reason(waited)
            self.calls.settle_reported(frame.header.get("calls"))
        return replace(
            self.done,
            outcome=cast(Outcome, said.outcome),
            reason=reason,
            retry_after=said.retry_after,
            complete=frame.header.get("complete") is True,
            failing_key=_failing_key(frame, self.redactor),
            calls=self.done.calls + reported,
            waited=waited,
        )


def _check_library(checks: DatasetChecks, frame: Frame) -> None:
    """Raises `_Lasting` for a block of a host built with an earlier fcon-sdk that can't be written right.

    A fetching dataset's every block, from a host that does not say it keeps each key's last
    answer (`last_answers`): an earlier one sent each answer apart, so which came last is lost and
    an earlier one could win (the owner, 27-Dec-2026). And a block of deletes without their keys,
    of an fcon-sdk before they crossed.
    """
    if checks.fetches and frame.header.get("last_answers") is not True:
        raise _Lasting(
            "the package was built with an earlier fcon-sdk, which can't say which answer of a record came last, "
            "and its dataset's source fetches: install the package again with a newer fcon-sdk"
        )
    if frame.header.get("deletes") and not frame.header.get("deleted_keys"):
        raise _Lasting(
            "the source reported deletes without saying of which records: "
            "install the package again with a newer fcon-sdk"
        )


def _check_one_answer_each(given: Sequence[str], skipped: Sequence[str]) -> None:
    """Raises `_Lasting` for a block that gives a record of a key it also skips, before any of it is written.

    A host since fcon-sdk kept each key's last answer sends one answer per key; an earlier one sent
    them all apart, so which came last is lost and either could win (review 5, level 1.2). A
    fetching dataset refuses such a host's every block; this is for one that does not fetch.
    Counts only: a key can hold personal data.
    """
    if both := set(given) & set(skipped):
        raise _Lasting(
            f"a block both gives and skips {len(both)} of its records, "
            "so which came last is lost: install the package again with a newer fcon-sdk"
        )


def _failed_fetch(frame: Frame, redactor: Redactor) -> FailedFetch | None:
    """The fetch batch a block says raised, its `failed` field; None when it names none.

    Spelled as a task's end (`_said_end`), passing or lasting, with the batch's keys. Raises
    `ProtocolError` for one spelled wrong.
    """
    failed = frame.header.get("failed")
    if failed is None:
        return None
    if not isinstance(failed, dict):
        raise ProtocolError("a block's failed batch must be an object")
    said = _said_end(Frame(failed), _FAILED_OUTCOMES, "fetch batch", redactor)
    keys = _keys(Frame(failed), "keys")
    return FailedFetch(frozenset(keys), said.outcome == "lasting", said.reason, said.retry_after)


def _failing_key(frame: Frame, redactor: Redactor) -> str | None:
    """The key of the record an `end` frame says failed the read, masked; None when it names none, or not as a text."""
    key = frame.header.get("key")
    return _storable(redactor.text(key)) if isinstance(key, str) else None


@dataclass(frozen=True)
class _SaidEnd:
    """How a host said its task, or its block, ended: the outcome, the reason masked, the wait it asked for."""

    outcome: str
    reason: str | None
    retry_after: timedelta | None


def _said_end(frame: Frame, outcomes: frozenset[str], what: str, redactor: Redactor) -> _SaidEnd:
    """The end an `end` frame says, its reason masked and cut; raises `ProtocolError` for an outcome not in `outcomes`.

    `what` names what ended in the error: a task, or a block.
    """
    outcome, wait = frame.header.get("outcome"), frame.header.get("retry_after_s")
    if outcome not in outcomes:
        raise ProtocolError(f"a {what} cannot end {outcome}")
    if wait is not None and not (isinstance(wait, int | float) and 0 <= wait <= _LONGEST_WAIT_S):
        raise ProtocolError(f"a wait of {wait} seconds is not one a task can ask for")
    reason = frame.header.get("reason")
    return _SaidEnd(
        outcome,
        None if reason is None else _storable(redactor.text(str(reason))),
        None if wait is None else timedelta(seconds=wait),
    )


def _next_frame(host: Host, block_cap: int) -> Frame | None:
    """The host's next frame; None when the host has gone (its stream ended, even inside a frame)."""
    try:
        return read_frame(host.incoming, block_cap)
    except StreamEndedError:
        return None


def _converse(
    session: _Session, request: ReadRequest, dataset: Dataset, checks: DatasetChecks, lookups: Lookups
) -> ReadEnding:
    """Answers the host frame by frame until the task ends; raises `ProtocolError`, `LeaseLostError` and `_Lasting`."""
    while (frame := _next_frame(session.host, request.block_cap)) is not None:
        match frame.type:
            case "block":
                session.write_block(dataset, checks, frame)
            case "lookup":
                session.answer_lookup(lookups, frame)
            case "calls":
                session.answer_calls(frame)
            case "log":
                session.log(frame)
            case "end":
                return session.ended(frame)
            case "crash":
                return replace(session.done, outcome="crashed", crash=session.host.ended())
            case other:
                raise ProtocolError(f"the host sent {other}")
    return replace(session.done, outcome="crashed", crash=session.host.ended())


def run_read(  # noqa: PLR0913  # what one read task needs: the host, the claim, the read, and what to check and look up
    host: Host,
    claimed: ClaimedTask,
    engine: Settings,
    read: Read,
    request: ReadRequest,
    checks: DatasetChecks,
    lookups: Lookups,
    keeper: LineKeeper | None = None,
    calls: Calls | None = None,
) -> ReadEnding:
    """Runs one read task through `host` into `read`, and gives how it ended; its package's log lines go to `keeper`.

    `calls`, for a read whose dataset names a budget, names it in the `read` frame and answers the
    host's asks for calls; an ending the host says gives back what its block did not spend, and
    one it did not say (a crash, a lost lease, a broken protocol) gives nothing back.

    A lost lease is told to the host (`stop`) and nothing more is written; a block the dataset
    asks to fail the read, or a host that breaks the protocol, ends it lasting, and a host that
    broke the protocol is stopped. Raises what writing a block raises otherwise (such as another
    read holding a slice); the host is then waiting for an answer, so the caller stops it.
    """
    session = _Session(host, read, claimed, engine, request, keeper, calls)
    host.redactor = host.redactor.joined(request.hidden_values())
    try:  # the package's log lines are kept however the read ends, even when an error goes on up
        try:
            session.send("read", _events_body(request), **_task(request), **_budget_field(calls))
            ending = _converse(session, request, read.dataset, checks, lookups)
        except LeaseLostError:
            ending = _stopped(session, replace(session.done, outcome="lease_lost", reason="the task's lease was lost"))
        except ReadInProgressError as err:  # a passing error: the other read ends, then this one can go on
            ending = _stopped(
                session,
                replace(
                    session.done,
                    outcome="passing",
                    reason=f"another read holds a slice of the dataset: {err}",
                    spends_try=isinstance(err, OtherWayInProgressError),  # one that may never end (convention 19)
                    held_by=err,  # whether a same-way read is stuck is the worker's to say (`worker.reads`)
                ),
            )
        except _Lasting as err:
            ending = _stopped(session, replace(session.done, outcome="lasting", reason=str(err), failing_key=err.key))
        except AskAgainRefusedError as err:  # a seal partway that could not ask again: rolled back, position kept
            ending = _stopped(session, replace(session.done, outcome="lasting", reason=str(err)))
        except ProtocolError as err:
            host.stop("protocol")
            ending = replace(session.done, outcome="lasting", reason=f"the package host broke the protocol: {err}")
        except OSError:  # the host went while the supervisor was talking to it (a broken pipe; on Windows, errno 22)
            ending = replace(session.done, outcome="crashed", crash=host.ended())
    finally:
        session.package_log.flush()
    if ending.reason is not None:  # a reason can quote what the host sent, which may hold a secret
        ending = replace(ending, reason=session.redactor.text(ending.reason))
    _log_ending(claimed, request, ending)
    return ending


def _task(request: ReadRequest) -> dict[str, object]:
    """The `read` frame's fields for the request."""
    return {
        "package": request.package,
        "contract": request.contract,
        "modules": list(request.modules),
        "dataset": request.dataset,
        "position": request.position,
        "settings": {layer: dict(values) for layer, values in request.settings.items()},
        "secrets": dict(request.secrets),
        "block_cap": request.block_cap,
        "partition": None if request.partition is None else _spelled(request.partition),
        **_event_fields(request),
        **({"list_all": True} if request.list_all else {}),
        **_sign_in_field(request.sign_in),
    }


def _signed_in_ends(sign_in: Mapping[str, object] | None) -> frozenset[str]:
    """How a task that signs in with an access token may end besides; a key's, a password's or no sign-in's has no other end."""
    return _SIGNED_IN_ENDS if sign_in is not None and "scheme" in sign_in else frozenset()


def _sign_in_field(sign_in: Mapping[str, object] | None) -> dict[str, object]:
    """A task frame's `sign_in` field, for a connection that signs in; none for any other."""
    return {} if sign_in is None else {"sign_in": dict(sign_in)}


def _event_fields(request: ReadRequest) -> dict[str, object]:
    """An event seal's `read` frame fields: its events' keys, or its keys to fetch and their batch size; none for any other read."""
    if request.events is not None:
        return {"events": events_body(request.events)[0]}
    if request.fetch is not None:
        return {"fetch": list(request.fetch), "fetch_batch_size": request.fetch_batch_size}
    return {}


def _events_body(request: ReadRequest) -> bytes:
    """The `read` frame's body: an event seal's events' records as a crossing block, numbers exact; none for any other read."""
    return b"" if request.events is None else events_body(request.events)[1]


def _spelled(partition: Partition) -> dict[str, object]:
    """A partition as the host reads it back: its values, and its range in ISO 8601."""
    starts, ends = partition.starts_at, partition.ends_at
    return {
        "values": dict(partition.values),
        "starts_at": None if starts is None else starts.isoformat(),
        "ends_at": None if ends is None else ends.isoformat(),
    }


def _stopped(session: _Session, ending: ReadEnding) -> ReadEnding:
    """Tells the host to stop its task, with the ending's reason, and gives the ending; a host already gone is left."""
    try:
        session.send("stop", reason=ending.reason)
    except OSError:
        pass
    return ending


def _log_ending(claimed: ClaimedTask, request: ReadRequest, ending: ReadEnding) -> None:
    """One line per read task that ends, naming the tenant, task and dataset; never a secret or the claim's token."""
    _log.info(
        "read task %s of tenant %s, dataset %s, ended %s%s: %d blocks, %d records, %d set aside, %d calls",
        claimed.id,
        claimed.tenant_id,
        request.dataset,
        ending.outcome,
        "" if ending.crash is None else f" ({ending.crash.kind})",
        ending.blocks,
        ending.records,
        ending.set_aside_count,
        ending.calls,
    )


@dataclass(frozen=True)
class DeliverRequest:
    """What the host is handed for each block of a deliver task: the package, the route, the settings and secrets.

    `route` is the route's name in the package; `reverse` says the delivery is being reversed.
    `send_within`, when given, is the seconds its task has left to send: each `deliver` frame carries
    the end of that time on the machine's steady clock, which the host shares, and none is sent once
    no time is left (#255, #202 group 1 B).
    """

    package: str
    contract: int
    modules: tuple[str, ...]
    route: str
    reverse: bool = False
    settings: Mapping[str, Mapping[str, object]] = field(default_factory=dict[str, Mapping[str, object]])
    secrets: Mapping[str, str] = field(default_factory=dict[str, str], repr=False)
    block_cap: int = BLOCK_CAP
    sign_in: Mapping[str, object] | None = None  # a connection that signs in: how, base origin, plain http allowed
    send_within: Callable[[], float] | None = field(default=None, repr=False, compare=False)

    def hidden_values(self) -> list[str]:
        """Every text to mask in what the task leaves behind: its secrets, and a password as it is sent."""
        return hidden_values(self.sign_in, self.secrets)


type DeliverOutcome = Literal["done", "passing", "lasting", "crashed", "token_rejected", "waiting"]
_BLOCK_ENDS = frozenset({"passing", "lasting"})  # how a host may say a block could not be sent
_STATUSES = frozenset(get_args(Status.__value__))


@dataclass(frozen=True)
class DeliverEnding:
    """How one block's delivery ended: done with the destination's outcomes by change id and the pieces sent, or why not.

    `pieces` are what the route's transforms made of the block, as the host sent them, masked;
    `undeleted` the source keys deleted that got nothing, as the destination skips deletes;
    `retry_after` is the wait a passing end asked for; `crash` says how a host that ended without
    saying so ended.
    """

    outcome: DeliverOutcome
    outcomes: Outcomes = field(default_factory=Outcomes)
    pieces: tuple[SentPiece, ...] = ()
    undeleted: tuple[str, ...] = ()
    reason: str | None = None
    retry_after: timedelta | None = None
    crash: Crash | None = None
    waited: MustWait | None = None  # the wait the supervisor answered, for a block ended waiting for its budget


def check_unsent(keys: set[str], answered: set[str], unsent: Sequence[str]) -> None:
    """Refuses a block's answer unless each source key has a piece or is listed once as `unsent`, not both.

    A key is unsent when the route's transforms skipped it or the destination skips its delete.
    Raises `ProtocolError` naming the first key that breaks it, and for an unsent key the block does not have.
    It catches a host that leaves source keys neither answered nor skipped; what the host says it
    skipped is taken as said, since no check can make a hostile host run the transforms.
    """
    seen: set[str] = set()
    for key in unsent:
        if key not in keys:
            raise ProtocolError(f"the skipped key {key} is not one the block has")
        if key in answered:
            raise ProtocolError(f"the source key {key} was answered and skipped")
        if key in seen:
            raise ProtocolError(f"the source key {key} was skipped twice")
        seen.add(key)
    if unanswered := sorted(keys - answered - seen):
        raise ProtocolError(f"the source key {unanswered[0]} was neither answered nor skipped")


def _checked_outcomes(answer: BlockAnswer, redactor: Redactor) -> Outcomes:
    """The host's outcomes by change id, each piece answered once, destination ids and reasons masked again and cut.

    Package code could bypass the host's own masking. Raises `ProtocolError` otherwise.
    """
    answered = Outcomes()
    for each in answer.outcomes:
        if each.change_id in answered:
            raise ProtocolError(f"the piece {each.change_id} was answered twice")
        if each.status not in _STATUSES:
            raise ProtocolError(f"a piece cannot be {each.status}")
        answered[each.change_id] = sdk.Outcome(
            cast(Status, each.status),
            None if each.dest_id is None else _storable(redactor.text(each.dest_id)),
            reason=None if each.reason is None else _storable(redactor.text(each.reason)),
        )
    return answered


def _masked_piece(piece: SentPiece | CrossingOutcome, redactor: Redactor) -> SentPiece:
    """The piece for the ledger, its key and record masked, its key cut."""
    record = None if piece.record is None else masked(redactor, piece.record)
    return SentPiece(piece.change_id, piece.op, _storable(redactor.text(piece.key)), record)


def _shaped_and_sent(block: ChangeBlock, answer: BlockAnswer, redactor: Redactor) -> DeliverEnding:
    """The ending of a block of source changes, when each piece is of a source key the block holds, answered once.

    Every source key has a piece, or the host lists it as sent nothing (`check_unsent`). Raises
    `ProtocolError` otherwise.
    """
    keys = {change.key for change in block.changes}
    for each in answer.outcomes:
        if key_of(each.change_id) not in keys:
            raise ProtocolError(f"the piece {each.change_id} is of a key the block does not have")
    outcomes = _checked_outcomes(answer, redactor)
    check_unsent(keys, {key_of(change_id) for change_id in outcomes}, answer.skipped + answer.undeleted)
    pieces = tuple(_masked_piece(each, redactor) for each in answer.outcomes)
    return DeliverEnding("done", outcomes, pieces, tuple(answer.undeleted))


def _sent_as_it_is(block: ChangeBlock, answer: BlockAnswer, redactor: Redactor) -> DeliverEnding:
    """The ending of a block of pieces the host sends as they are, when each is answered once and nothing else is.

    What was sent is the block's own pieces, masked: what the host says of them is not read.
    Raises `ProtocolError` for an answer that doesn't fit them.
    """
    asked = [change.change_id for change in block.changes]
    if answer.skipped or answer.undeleted:
        raise ProtocolError("a block sent as it is has nothing to skip")
    outcomes = _checked_outcomes(answer, redactor)
    if unknown := sorted(outcomes.keys() - set(asked)):
        raise ProtocolError(f"the piece {unknown[0]} is not one the block has")
    if unanswered := [change_id for change_id in asked if change_id not in outcomes]:
        raise ProtocolError(f"the piece {unanswered[0]} was not answered")
    return DeliverEnding("done", outcomes, tuple(_masked_piece(as_kept(piece), redactor) for piece in block.changes))


def block_fields(request: DeliverRequest, block: ChangeBlock) -> dict[str, object]:
    """The fields of a frame about a block: the request's, and the block's description."""
    return {
        "package": request.package,
        "contract": request.contract,
        "modules": list(request.modules),
        "route": request.route,
        "settings": {layer: dict(values) for layer, values in request.settings.items()},
        "secrets": dict(request.secrets),
        "block_cap": request.block_cap,
        "delivery_id": block.delivery_id,
        "block_no": block.block_no,
        "partition": _spelled(block.partition),
        "kind": block.kind,
        "block_key": block.block_key,
        "reverse": request.reverse,
        **_sign_in_field(request.sign_in),
    }


@dataclass(frozen=True)
class BlockQuestion[Answer]:
    """What a host is asked about one block, in one frame, and how its answer is read.

    `kind` is the frame's type, `fields` its header's others, and `body` the block's changes.
    `read` gives the answer a frame holds, or None for a frame of a type that is no answer; it
    raises `ProtocolError` for an answer that doesn't fit the block.
    """

    kind: str
    fields: Mapping[str, object]
    body: bytes = field(repr=False)
    read: Callable[[Frame, Redactor], Answer | None]


def _block_ended(frame: Frame, request: DeliverRequest, redactor: Redactor, calls: Calls | None) -> DeliverEnding:
    """How the host says a block could not be sent, its block of calls settled; raises `ProtocolError` for an end it may not say.

    A block ended `waiting` waits for the wait the supervisor answered, whatever the host says of it.
    """
    ends = _BLOCK_ENDS | _signed_in_ends(request.sign_in)
    said = _said_end(frame, ends | (_BUDGETED_ENDS if calls is not None else frozenset[str]()), "block", redactor)
    if calls is None:
        return DeliverEnding(cast(DeliverOutcome, said.outcome), reason=said.reason, retry_after=said.retry_after)
    waited = calls.waiting() if said.outcome == "waiting" else None
    calls.settle_reported(frame.header.get("calls"))
    reason = said.reason if waited is None else _waiting_reason(waited)
    return DeliverEnding(cast(DeliverOutcome, said.outcome), reason=reason, retry_after=said.retry_after, waited=waited)


def _answer[Answer](  # noqa: PLR0913  # the host and its question, and what logs and answers the host's lines, lookups and asks
    host: Host,
    request: DeliverRequest,
    question: BlockQuestion[Answer],
    package_log: PackageLog,
    lookups: Lookups | None,
    calls: Calls | None,
) -> Answer | DeliverEnding:
    """Answers the host's log lines, lookups and asks for calls until it answers the question, or says why it can't.

    Either end gives back what the task's block of calls did not spend. Raises `ProtocolError` for
    anything else it sends (a lookup too, without `lookups`; an ask for calls without `calls`), and
    `_Lasting` for a lookup's answer over the block cap.
    """
    while (frame := _next_frame(host, request.block_cap)) is not None:
        match frame.type:
            case "log":
                package_log.log(frame)
            case "lookup" if lookups is not None:
                kind, body, fields = lookup_answer(lookups, frame, request.block_cap)
                write_frame(host.outgoing, {"type": kind, **fields}, body, request.block_cap)
            case "calls":
                _answer_calls(host, calls, frame, request.block_cap)
            case "end":
                return _block_ended(frame, request, package_log.redactor, calls)
            case "crash":
                return DeliverEnding("crashed", crash=host.ended())
            case other:
                answer = question.read(frame, package_log.redactor)
                if answer is None:
                    raise ProtocolError(f"the host sent {other}")
                if calls is not None:
                    calls.settle_reported(frame.header.get("calls"))
                return answer
    return DeliverEnding("crashed", crash=host.ended())


def ask_host[Answer](  # noqa: PLR0913  # the question and its task, and what logs and answers the host's lines, lookups and asks
    host: Host,
    claimed: ClaimedTask,
    request: DeliverRequest,
    question: BlockQuestion[Answer],
    package_log: PackageLog | None = None,
    lookups: Lookups | None = None,
    calls: Calls | None = None,
) -> Answer | DeliverEnding:
    """Asks the host about a block of the claimed deliver task and gives its answer, or the ending that says why there is none.

    `package_log` logs the package's lines; give the task's one for each frame, so its cap counts
    across them. Without one, the frame gets its own. `lookups` answers the route's transforms'
    lookups; without it, a lookup breaks the protocol. `calls`, for a route that names a budget,
    names it in the frame and answers the host's asks for calls, as a read's are (`run_read`); give
    the task's one for each frame. A host that breaks the protocol is stopped
    and the block ends lasting, as it does for a lookup's answer over the block cap; one that went
    has crashed. How long the host may take is the caller's to hold it to (`hosts.stopped_past`).
    An ending's reason is cut and masked of the request's secrets.
    """
    redactor = Redactor(request.hidden_values())
    host.redactor = host.redactor.joined(request.hidden_values())
    header = {"type": question.kind, **question.fields, **_budget_field(calls)}
    if question.kind == "deliver" and request.send_within is not None:
        asked_at = time.monotonic()  # read first, so a pause while the time left is measured counts
        left = request.send_within()
        if left <= 0:  # the task is given up: another worker sends the block
            return DeliverEnding("passing", reason=TOO_LATE)
        header["send_by"] = asked_at + left
    try:
        write_frame(host.outgoing, header, question.body, request.block_cap)
        return _answer(host, request, question, package_log or PackageLog(claimed, redactor), lookups, calls)
    except _Lasting as err:
        host.stop("protocol")  # it waits for an answer that will not come
        return DeliverEnding("lasting", reason=_storable(redactor.text(str(err))))
    except ProtocolError as err:
        host.stop("protocol")
        reason = _storable(redactor.text(f"the package host broke the protocol: {err}"))
        return DeliverEnding("lasting", reason=reason)
    except OSError:  # the host went while the supervisor was talking to it (a broken pipe; on Windows, errno 22)
        return DeliverEnding("crashed", crash=host.ended())


def _sending(request: DeliverRequest, block: ChangeBlock, *, ready: bool) -> BlockQuestion[DeliverEnding]:
    """The `deliver` frame that sends the block, its pieces marked `ready` or its changes to shape, and how its outcomes are checked."""

    def read(frame: Frame, redactor: Redactor) -> DeliverEnding | None:
        """The block's ending, from the frame of its outcomes."""
        if frame.type != "outcomes":
            return None
        answer = decode_outcomes(frame.body, DECODED_PER_BODY * request.block_cap)
        goes_as_it_is = ready or request.reverse
        return (_sent_as_it_is if goes_as_it_is else _shaped_and_sent)(block, answer, redactor)

    marks = {"ready": True} if ready else {}
    return BlockQuestion("deliver", block_fields(request, block) | marks, encode_changes(block.changes), read)


def _progressed(request: DeliverRequest, calls: Calls | None, ending: DeliverEnding) -> DeliverEnding:
    """The ending, a done block's counted as progress its budget's waits keep: it is never sent again; a reverse resends them all."""
    if calls is not None and ending.outcome == "done" and not request.reverse:
        calls.progressed()
    return ending


def run_deliver(  # noqa: PLR0913  # the block and its task, and what logs and answers the host's lines, lookups and asks
    host: Host,
    claimed: ClaimedTask,
    request: DeliverRequest,
    block: ChangeBlock,
    package_log: PackageLog | None = None,
    lookups: Lookups | None = None,
    calls: Calls | None = None,
) -> DeliverEnding:
    """Sends one block of the claimed deliver task through `host`, and gives how it ended (`ask_host`).

    The block goes in one `deliver` frame; the host runs the route's transforms, or reverses the
    pieces the ledger recorded, and answers with the destination's outcomes, checked against the
    block, or an `end` saying why it could not. `lookups` are the delivery's pinned ones. Reasons,
    destination ids and the pieces sent are masked of the request's secrets, texts cut.
    """
    question = _sending(request, block, ready=False)
    return _progressed(request, calls, ask_host(host, claimed, request, question, package_log, lookups, calls))


def run_ready(  # noqa: PLR0913  # as `run_deliver`
    host: Host,
    claimed: ClaimedTask,
    request: DeliverRequest,
    block: ChangeBlock,
    package_log: PackageLog | None = None,
    lookups: Lookups | None = None,
    calls: Calls | None = None,
) -> DeliverEnding:
    """Sends one block of pieces already shaped through `host`, written as they are, and gives how it ended.

    As `run_deliver`, but the route's transforms never run (approval-gate, decision 1): each piece
    goes with its own change id, key, idempotency key and record, a delete too, and a complete
    block with none clears its slice. Each is to be answered, and nothing else. The block's pieces
    may hold the task's secrets, as `judging.run_shape` gives them; the ending's are masked, for
    the ledger.
    """
    question = _sending(request, block, ready=True)
    return _progressed(request, calls, ask_host(host, claimed, request, question, package_log, lookups, calls))


TEST_TIME_LIMIT_S = 60.0  # a connection's test: past it the host is stopped (connection-secrets decision 6)
type TestOutcome = Literal["ok", "failed", "no_test"]
_TEST_ENDS = frozenset(get_args(TestOutcome.__value__))


@dataclass(frozen=True)
class ConnectionTestRequest:
    """What the host is handed for a connection's test: the package, the entry whose connector it tests, the values.

    `kind` is "dataset" (its source) or "route" (its destination); `name` is the entry's name in
    the package; `connection` names the connection, for the log; `slice` the row of a dataset
    read from a table whose source is tested (#94), None for the dataset's own source.
    """

    package: str
    contract: int
    modules: tuple[str, ...]
    kind: str
    name: str
    connection: str
    settings: Mapping[str, Mapping[str, object]] = field(default_factory=dict[str, Mapping[str, object]])
    secrets: Mapping[str, str] = field(default_factory=dict[str, str], repr=False)
    slice: Mapping[str, str] | None = None


@dataclass(frozen=True)
class ConnectionTestEnding:
    """How a connection's test ended: ok, failed with the reason (masked), or no test in the connector.

    `lines` are a self-check's, one per side, stream and operation, masked; none for a connector's test.
    """

    outcome: TestOutcome
    reason: str | None = None
    lines: tuple[CheckLine, ...] = ()


def _test_fields(request: ConnectionTestRequest) -> dict[str, object]:
    """The `test` frame's fields for the request."""
    return {
        "package": request.package,
        "contract": request.contract,
        "modules": list(request.modules),
        "kind": request.kind,
        "name": request.name,
        "settings": {layer: dict(values) for layer, values in request.settings.items()},
        "secrets": dict(request.secrets),
        "slice": None if request.slice is None else dict(request.slice),
    }


def _ended_without_an_answer(host: Host, time_limit_s: float) -> ConnectionTestEnding:
    """The test's end when the host went before answering: stopped past the time limit, or ended on its own."""
    crash = host.ended()
    if crash.kind == "time_limit":
        return ConnectionTestEnding("failed", f"no answer within {time_limit_s:g} s")
    return ConnectionTestEnding("failed", f"the package host ended without an answer ({crash.kind})")


type _Ends = Callable[[Frame, Redactor], ConnectionTestEnding]


def _test_answer(host: Host, label: str, ends: _Ends, redactor: Redactor) -> ConnectionTestEnding | None:
    """Logs the host's lines, masked, as `label`'s, until it says how the test ended (`ends`); None when it went first.

    Raises `ProtocolError` for anything else it sends.
    """
    while (frame := _next_frame(host, BLOCK_CAP)) is not None:
        match frame.type:
            case "log":
                level = logging.getLevelNamesMapping().get(str(frame.header.get("level")), logging.WARNING)
                _log.log(level, "%s: %s", label, redactor.text(str(frame.header.get("message"))))
            case "end":
                return ends(frame, redactor)
            case "crash":
                return None
            case other:
                raise ProtocolError(f"the host sent {other}")
    return None


def _tested(  # noqa: PLR0913  # the host, the frame, its secrets, the log's label, how it ends, the time limit
    host: Host, header: dict[str, object], secrets: Sequence[str], label: str, ends: _Ends, time_limit_s: float
) -> ConnectionTestEnding:
    """Sends a `test` or `check` frame through `host` and gives how it ended, within `time_limit_s`."""
    redactor = Redactor(secrets)
    host.redactor = host.redactor.joined(secrets)
    timer = threading.Timer(time_limit_s, lambda: host.stop("time_limit"))
    timer.start()
    try:
        write_frame(host.outgoing, header, b"", BLOCK_CAP)
        ending = _test_answer(host, label, ends, redactor)
    except ProtocolError as err:
        host.stop("protocol")
        ending = ConnectionTestEnding("failed", _storable(redactor.text(f"the package host broke the protocol: {err}")))
    except OSError:  # the host went while the supervisor was talking to it
        ending = None
    finally:
        timer.cancel()
        timer.join()
    return ending if ending is not None else _ended_without_an_answer(host, time_limit_s)


def _test_ended(frame: Frame, redactor: Redactor) -> ConnectionTestEnding:
    """How a connector's test ended, as its `end` frame says."""
    said = _said_end(frame, _TEST_ENDS, "test", redactor)
    return ConnectionTestEnding(cast(TestOutcome, said.outcome), said.reason)


def run_test(
    host: Host, request: ConnectionTestRequest, time_limit_s: float = TEST_TIME_LIMIT_S
) -> ConnectionTestEnding:
    """Runs a connection's test through `host` and gives how it ended.

    Past `time_limit_s` the host is stopped and the test failed ("no answer within 60 s"); a host
    that breaks the protocol is stopped, and one that goes before answering failed it. The
    reason is masked of the request's secrets.
    """
    header = {"type": "test", **_test_fields(request)}
    label = f"test of {request.connection}, {request.name}"
    return _tested(host, header, list(request.secrets.values()), label, _test_ended, time_limit_s)


_CHECK_ENDS = frozenset({"ok", "failed"})
_HOST_PARTS: frozenset[Part] = frozenset({"side", "stream", "operation", "dataset"})  # a warning is the server's own
_HOST_OUTCOMES: frozenset[LineOutcome] = frozenset({"ok", "failed", "not_tried", "not_configured"})
_WARNS: frozenset[Part] = frozenset({"dataset"})  # the parts whose line the host may give as a warning
MOST_CHECK_LINES = 500  # lines a self-check may give: a side each, and a package's streams and operations
_LONGEST_PART_NAME = 64  # a stream's or operation's name, as the catalog checks it


@dataclass(frozen=True)
class SelfCheckRequest:
    """What the host is handed for a connector package's self-check: the flow package, the connector package, the sides.

    `connector_package` is the distribution's name as the catalog records it; `sides` maps
    "read" and "write" to what each side is given, values the server keeps for that side only.
    `modules` are the flow package's, `datasets` its datasets that use the connection, by name.
    """

    package: str
    contract: int
    connector_package: str
    connection: str
    sides: Mapping[str, SideValues]
    modules: tuple[str, ...] = ()
    datasets: tuple[str, ...] = ()

    def hidden_values(self) -> list[str]:
        """Every text of both sides for the redactors: their secrets, and a password as it is sent."""
        return [value for side in self.sides.values() for value in hidden_values(side.sign_in, side.secrets)]


def _check_line(said: object, redactor: Redactor) -> CheckLine:
    """One line the host gave, checked, its reason masked and cut; raises `ProtocolError` for one it cannot give."""
    line = cast(dict[str, object], said) if isinstance(said, dict) else {}
    part, name, outcome, reason = (line.get(field) for field in ("part", "name", "outcome", "reason"))
    if (
        not isinstance(part, str)
        or not isinstance(outcome, str)
        or part not in _HOST_PARTS
        or not (outcome in _HOST_OUTCOMES or (outcome == "warning" and part in _WARNS))
    ):
        # Never repeated: a secret in it, escaped by repr, would get past the redactor.
        raise ProtocolError("a self-check gave a line whose part or outcome it cannot give")
    if not isinstance(name, str) or not 0 < len(name) <= _LONGEST_PART_NAME or not isinstance(reason, str | None):
        raise ProtocolError("a self-check's line needs a name and a text or no reason")
    masked_reason = None if reason is None else _storable(redactor.text(reason))
    return CheckLine(part, redactor.text(name), outcome, masked_reason)


def _check_ended(frame: Frame, redactor: Redactor) -> ConnectionTestEnding:
    """How a self-check ended, as its `end` frame says, with its lines; raises `ProtocolError` for lines it cannot give."""
    said = _said_end(frame, _CHECK_ENDS, "check", redactor)
    given = frame.header.get("lines")
    if not isinstance(given, list) or len(given) > MOST_CHECK_LINES:
        raise ProtocolError(f"a self-check gives a list of at most {MOST_CHECK_LINES} lines")
    lines = tuple(_check_line(each, redactor) for each in cast(list[object], given))
    return ConnectionTestEnding(cast(TestOutcome, said.outcome), said.reason, lines)


def run_self_check(
    host: Host, request: SelfCheckRequest, time_limit_s: float = TEST_TIME_LIMIT_S
) -> ConnectionTestEnding:
    """Runs a connector package's self-check through `host` and gives how it ended, with its lines.

    As `run_test`: past `time_limit_s` the host is stopped and the check failed, with no line; a
    host that breaks the protocol is stopped. Reasons are masked of both sides' secrets.
    """
    header: dict[str, object] = {
        "type": "check",
        "package": request.package,
        "contract": request.contract,
        "connector_package": request.connector_package,
        "connection": request.connection,
        "sides": {side: values.as_json() for side, values in request.sides.items()},
        "modules": list(request.modules),
        "datasets": list(request.datasets),
    }
    label = f"self-check of {request.connection}"
    return _tested(host, header, request.hidden_values(), label, _check_ended, time_limit_s)
