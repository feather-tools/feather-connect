"""Frames: the messages between a package host and its supervisor (host-boundary design decision 1).

A frame is the header's length (4 bytes, big-endian), the header (a UTF-8 JSON object with a
`type`), the body's length and the body (an Arrow IPC stream, or nothing). Each length is checked
against its cap before a byte of what it measures is read, so the other side can't make the
reader hold more than the cap. Nothing in a frame is ever unpickled.
"""

import json
import struct
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import IO, cast

from fcon_sdk.values import JsonValue

HEADER_CAP = 65_536  # bytes: a header is a few fields, a log line or a reason
BLOCK_CAP = 32 * 1024 * 1024  # bytes: a body's cap unless the supervisor sets another
# Bytes of deleted keys in a block's header, spelled as `json.dumps` spells their list: room is left for its other
# fields. A source that reports many deletes splits them by it (the HTTP connector's list does).
DELETED_KEYS_CAP = HEADER_CAP // 2
_LENGTH = struct.Struct(">I")


class ProtocolError(BaseException):
    """What the other side sent, or is about to send, breaks the protocol: a cap passed, a frame cut short or malformed.

    A `BaseException`, so package code's own `except Exception` (in a transform, say) cannot
    swallow it and carry on talking out of turn.
    """


class StreamEndedError(ProtocolError):
    """The stream ended inside a frame: the other side went away mid-message."""


@dataclass(frozen=True)
class Frame:
    """One message: its header (a JSON object with a `type`) and its body (empty when it has none)."""

    header: dict[str, JsonValue]
    body: bytes = field(default=b"", repr=False)

    @property
    def type(self) -> str:
        """What the message is: "read", "block", "ack", "end"..."""
        return cast(str, self.header["type"])


def _checked_length(what: str, length: int, cap: int) -> int:
    """`length`, when it is within `cap`; raises `ProtocolError` naming `what` otherwise."""
    if length > cap:
        raise ProtocolError(f"a frame's {what} of {length} bytes is over the cap of {cap}")
    return length


def write_frame(stream: IO[bytes], header: Mapping[str, object], body: bytes = b"", body_cap: int = BLOCK_CAP) -> None:
    """Writes one frame and flushes it.

    Raises `ProtocolError` when the header or the body is over its cap, before anything is
    written, and `ValueError` for a header JSON cannot hold.
    """
    spelled = json.dumps(header, separators=(",", ":"), allow_nan=False).encode()
    _checked_length("header", len(spelled), HEADER_CAP)
    _checked_length("body", len(body), body_cap)
    stream.write(_LENGTH.pack(len(spelled)) + spelled + _LENGTH.pack(len(body)) + body)
    stream.flush()


def _exactly(stream: IO[bytes], size: int) -> bytes:
    """`size` bytes from the stream, read in as many pieces as a pipe gives; raises `ProtocolError` at an early end."""
    pieces: list[bytes] = []
    left = size
    while left:
        piece = stream.read(left)
        if not piece:
            raise StreamEndedError("the stream ended inside a frame")
        pieces.append(piece)
        left -= len(piece)
    return b"".join(pieces)


def _length(stream: IO[bytes], what: str, cap: int) -> int:
    """The next length on the stream, checked against `cap`."""
    (length,) = _LENGTH.unpack(_exactly(stream, _LENGTH.size))
    return _checked_length(what, length, cap)


def _refuse_constant(name: str) -> object:
    """Refuses NaN and the infinities, which Python's JSON reader takes and no other side writes."""
    raise ValueError(name)


def _header(spelled: bytes) -> dict[str, JsonValue]:
    """A header read back; raises `ProtocolError` for one that is not a JSON object with a text `type`."""
    try:
        header = json.loads(spelled, parse_constant=_refuse_constant)
    except ValueError, RecursionError:  # not UTF-8, not JSON, NaN or infinity, or nested past Python's limit
        header = None
    if not isinstance(header, dict) or not isinstance(cast(dict[str, object], header).get("type"), str):
        raise ProtocolError("a frame's header must be a JSON object with a type")
    return cast(dict[str, JsonValue], header)


def read_frame(stream: IO[bytes], body_cap: int = BLOCK_CAP) -> Frame | None:
    """The next frame, or None when the stream ends cleanly before one starts.

    Raises `ProtocolError` for a length over its cap (before reading what it measures), a stream
    that ends inside a frame, or a header that is not a JSON object with a `type`.
    """
    first = stream.read(1)
    if not first:
        return None
    rest = _exactly(stream, _LENGTH.size - 1)
    (size,) = _LENGTH.unpack(first + rest)
    header = _header(_exactly(stream, _checked_length("header", size, HEADER_CAP)))
    body = _exactly(stream, _length(stream, "body", body_cap))
    return Frame(header, body)
