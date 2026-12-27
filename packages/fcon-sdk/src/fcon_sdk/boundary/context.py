"""The `ctx` a host hands a connector's call (#49 round 1's table): a client of the supervisor, which holds the database.

`Wire` is the host's end of the frames. `HostContext` carries the task's settings in force
(resolved from the values read at the claim and the secrets handed over), a logger whose lines
go to the supervisor with the secrets stripped, the clock, `cancelled`, `lookup(name)` and the
shared web client. A lookup asks the supervisor once per batch of keys it has not seen in this
block, and keeps every answer until the block boundary (#49 round 2). A task whose frame names a
budget has a web client that asks the supervisor for calls the same way (`web_client`, `ask_calls`;
call-budgets, design decision 6).
"""

import logging
import threading
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from typing import IO, Self, cast

from fcon_sdk.boundary.blocks import CrossingRecord, decode_block
from fcon_sdk.boundary.frames import BLOCK_CAP, Frame, ProtocolError, read_frame, write_frame
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.boundary.signing_in import TaskSignIn
from fcon_sdk.boundary.web import Ask, BudgetNeverFits, BudgetWait, CallMeter, Grant, WebClient
from fcon_sdk.settings import Settings
from fcon_sdk.values import JsonValue, is_count

type Record = Mapping[str, object]

LONGEST_TEXT = 8_192  # characters of a log line or a reason sent: a header must stay under its cap


def cut(text: str) -> str:
    """`text` cut to `LONGEST_TEXT` characters, so a long message never makes its frame too large to send."""
    return text[:LONGEST_TEXT]


class Wire:
    """The host's end of the frames: what it sends goes out with secrets stripped from the header's texts.

    A frame is written whole before another starts, so a self-check line's thread logging as the
    host sends a frame never interleaves the two.
    """

    def __init__(self, incoming: IO[bytes], outgoing: IO[bytes], body_cap: int = BLOCK_CAP) -> None:
        self.incoming = incoming
        self.outgoing = outgoing
        self.body_cap = body_cap
        self.redactor = Redactor()
        self.meter = CallMeter()  # the task's calls, counted by its web client, reported by the host
        self._sending = threading.Lock()

    def send(self, kind: str, body: bytes = b"", /, **fields: object) -> None:
        """Sends one frame of type `kind` with `fields`, every text in them masked where it holds a secret.

        Raises `ProtocolError` for a body over the cap.
        """
        header = {"type": kind, **masked(self.redactor, fields)}
        with self._sending:
            write_frame(self.outgoing, header, body, self.body_cap)

    def send_block(self, body: bytes, /, **fields: object) -> None:
        """Sends a `block` frame reporting the calls counted since the last report (`calls`).

        It says its host keeps each key's last answer (`last_answers`): a dataset whose source
        fetches refuses a block of an earlier fcon-sdk's host, which says nothing of it.

        A block that cannot be sent (a field no frame can spell, say) puts them back, for the
        task's end to report: else the supervisor gives back calls already made (adversarial
        rounds 7 and 8).
        """
        calls = self.meter.take()
        try:
            self.send("block", body, calls=calls, last_answers=True, **fields)
        except BaseException:
            self.meter.add(calls)
            raise

    def receive(self) -> Frame:
        """The supervisor's next frame; raises `ProtocolError` when it has closed the wire."""
        frame = read_frame(self.incoming, self.body_cap)
        if frame is None:
            raise ProtocolError("the supervisor closed the wire")
        return frame


def web_client(wire: Wire, sign_in: TaskSignIn | None = None, budget: str | None = None) -> WebClient:
    """A task's web client: signed in when its connection signs in, asking the supervisor for calls when it has a budget."""
    return WebClient(sign_in, None if budget is None else partial(ask_calls, wire), wire.meter)


def ask_calls(wire: Wire, ask: Ask) -> Grant:
    """Asks the supervisor for a block of calls of the task's budget, and gives the grant.

    Sends `{"type": "calls", "want": n, "cost": c, "calls": spent}` and reads the answer. Raises
    `BudgetWait` or `BudgetNeverFits` when it says to wait or that the calls never fit, and
    `ProtocolError` for any other frame or an answer spelled wrong.
    """
    wire.send("calls", want=ask.want, cost=ask.cost, calls=ask.calls)
    answer = wire.receive()
    if answer.type != "calls":
        raise ProtocolError(f"calls were answered with {answer.type}")
    header = answer.header
    if "wait" in header:
        raise BudgetWait(_waited_budget(header), _until(header.get("until")))
    if "never" in header:
        reason = header["never"]
        if not isinstance(reason, str):
            raise ProtocolError("a calls answer's never is a reason")
        raise BudgetNeverFits(reason)
    return _grant(header)


def _grant(header: Mapping[str, JsonValue]) -> Grant:
    """The calls a `calls` answer grants and their seconds; raises `ProtocolError` for neither a count nor seconds."""
    calls, for_s = header.get("granted"), header.get("for_s")
    if not is_count(calls, 0) or not isinstance(for_s, int | float) or isinstance(for_s, bool) or for_s < 0:
        raise ProtocolError("a calls answer grants a count of calls for a number of seconds, or waits, or never fits")
    return Grant(cast(int, calls), float(for_s))


def _waited_budget(header: Mapping[str, JsonValue]) -> str:
    """The budget a `calls` answer says to wait for; raises `ProtocolError` for one that is not a text."""
    budget = header["wait"]
    if not isinstance(budget, str):
        raise ProtocolError("a calls answer's wait names a budget")
    return budget


def _until(spelled: JsonValue) -> datetime:
    """The time a wait lasts until, from ISO 8601 with its offset; raises `ProtocolError` for any other."""
    try:
        until = datetime.fromisoformat(spelled) if isinstance(spelled, str) else None
    except ValueError:
        until = None
    if until is None or until.tzinfo is None:
        raise ProtocolError("a calls answer's wait lasts until a time in ISO 8601 with its offset")
    return until


class _ToSupervisor(logging.Handler):
    """Sends each log line of a task's connector to the supervisor, as a `log` frame."""

    def __init__(self, wire: Wire) -> None:
        super().__init__()
        self._wire = wire

    def emit(self, record: logging.LogRecord) -> None:
        """Sends the line; the wire strips the secrets."""
        self._wire.send("log", level=record.levelname, logger=cut(record.name), message=cut(record.getMessage()))


class Lookup:
    """Another dataset's records by key, as the supervisor holds them, cached in the host until the block boundary."""

    def __init__(self, name: str, wire: Wire, cache: dict[tuple[str, str], Record | None]) -> None:
        self._name = name
        self._wire = wire
        self._cache = cache

    def get(self, key: str) -> Record | None:
        """The record of `key`, or None when the dataset has none."""
        return self.get_many([key])[key]

    def get_many(self, keys: Sequence[str]) -> dict[str, Record | None]:
        """The records of `keys`, None for each the dataset has none of: one question to the supervisor for those not seen yet.

        Raises `KeyError`, a programming error of the transform, when the supervisor cannot answer
        (a dataset the package has none of), with its reason, as the in-memory engine does; and
        `ProtocolError` when it answers with anything but the lookup's records or that refusal.
        """
        missing = [key for key in dict.fromkeys(keys) if (self._name, key) not in self._cache]
        if missing:
            self._wire.send("lookup", dataset=self._name, keys=missing)
            answer = self._wire.receive()
            if answer.type == "lookup_failed":
                raise KeyError(str(answer.header.get("reason")))
            if answer.type != "lookup_result":
                raise ProtocolError(f"a lookup was answered with {answer.type}")
            found: dict[str, CrossingRecord] = {each.source_key: each for each in decode_block(answer.body)}
            for key in missing:
                self._cache[self._name, key] = found[key].record if key in found else None
        return {key: self._cache[self._name, key] for key in keys}


class HostContext:
    """The `ctx` of one task in the host: its settings, logger, clock, cancel flag, lookups and web client.

    `http` is the task's web client (`web_client`): a plain one when none is given.
    """

    def __init__(self, settings: Settings | None, name: str, wire: Wire, http: WebClient | None = None) -> None:
        self.settings = settings
        self.cancelled = False
        self.http = WebClient() if http is None else http
        self.log = logging.getLogger(f"fcon.flow.{name}")
        self._handler = _ToSupervisor(wire)
        self._wire = wire
        self._looked_up: dict[tuple[str, str], Record | None] = {}

    def __enter__(self) -> Self:
        self.log.addHandler(self._handler)
        self.log.setLevel(logging.INFO)  # the supervisor's own logger decides what it keeps
        self.log.propagate = False  # the supervisor logs it; it never reaches the host's own output
        return self

    def __exit__(self, *_: object) -> None:
        self.log.removeHandler(self._handler)

    def clock(self) -> datetime:
        """The time now, in UTC."""
        return datetime.now(UTC)

    def lookup(self, name: str) -> Lookup:
        """The dataset `name`'s records by key, as the supervisor serves them."""
        return Lookup(name, self._wire, self._looked_up)

    def next_block(self) -> None:
        """Forgets what was looked up: called at each block boundary."""
        self._looked_up.clear()


def masked_record(redactor: Redactor, crossing: CrossingRecord) -> CrossingRecord:
    """A crossing record with every secret value masked: its fields, its source key and its reason."""
    invalid = None if crossing.invalid is None else redactor.text(crossing.invalid)
    return CrossingRecord(redactor.text(crossing.source_key), masked(redactor, crossing.record), invalid)


def masked(redactor: Redactor, mapping: Mapping[str, object]) -> dict[str, object]:
    """The mapping with every secret value in it masked, field names too (#49 round 1: never in a log, an error or a payload)."""
    return {redactor.text(key): redactor.value(value) for key, value in mapping.items()}
