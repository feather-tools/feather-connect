"""A connector package's self-check, as the server keeps and shows it (connector-packages, design decision 5; R13.1).

The host gives a line per side, stream, operation and dataset (`fcon_sdk.boundary.self_check`); the server
adds a warning when both sides share their credentials (`shared_credentials`), or, for sides that
sign in with OAuth2, their client id (`SAME_CLIENT_ID`; issue 88, A14), keeps the lines
with the connection's test as JSON (`as_json`, `from_json`), and says each in words for the
command line and the pages (`line_text`): "read side: ok, signed in", "operation stock: not tried,
it can't be checked without writing", "warning: writes are not separated from reads: ...".
`summary` is the one log line's account of a self-check: each line's part, name and outcome,
never a reason or a value.
"""

from collections.abc import Iterable, Mapping, Sequence
from typing import cast

from fcon_sdk.boundary.self_check import LINE_OUTCOMES, PARTS, CheckLine

SHARED_CREDENTIALS = CheckLine(
    "warning",
    "shared-credentials",
    "warning",
    "writes are not separated from reads: both sides use the same credentials",
)

SAME_CLIENT_ID = CheckLine(
    "warning",
    "same-client-id",
    "warning",
    "writes are not separated from reads: both sides sign in with the same client id",
)

# What an OK line says it did, by its part.
_DONE = {
    "side": "signed in",
    "stream": "read one block",
    "operation": "checked without writing",
    "dataset": "read as its flow reads it",
}


def shared_credentials(read: Mapping[str, str], write: Mapping[str, str]) -> bool:
    """Whether both sides are given secrets and every one has the same value on both (design decision 5)."""
    return bool(read) and read == write


def _what(line: CheckLine) -> str:
    """What a line is about, as people read it: "read side", "stream invoices", "operation prices"."""
    return f"{line.name} side" if line.part == "side" else f"{line.part} {line.name}"


def line_text(line: CheckLine) -> str:
    """The line in words: "<what>: <outcome>[, <detail>]", or "warning: <text>" for a warning."""
    if line.part == "warning":
        return f"warning: {line.reason}"
    detail = line.reason or (_DONE[line.part] if line.outcome == "ok" else None)
    said = f"{_what(line)}: {line.outcome.replace('_', ' ')}"
    return said if detail is None else f"{said}, {detail}"


def as_json(lines: Iterable[CheckLine]) -> list[dict[str, object]] | None:
    """The lines as a connection's test keeps them; None for a test with none."""
    kept = [cast(dict[str, object], line.as_json()) for line in lines]
    return kept or None


def from_json(stored: object) -> tuple[CheckLine, ...]:
    """The lines a connection's test kept; none for a test without lines, or a line this version cannot read."""
    if not isinstance(stored, list):
        return ()
    lines: list[CheckLine] = []
    for each in cast(list[object], stored):
        line = cast(dict[str, object], each) if isinstance(each, dict) else {}
        part, name, outcome, reason = (line.get(field) for field in ("part", "name", "outcome", "reason"))
        if part in PARTS and outcome in LINE_OUTCOMES and isinstance(name, str) and isinstance(reason, str | None):
            lines.append(CheckLine(part, name, outcome, reason))
    return tuple(lines)


def summary(lines: Sequence[CheckLine]) -> str:
    """The lines' parts, names and outcomes for the log: "read side ok, stream invoices ok"; never a reason."""
    return ", ".join(f"{_what(line)} {line.outcome}" for line in lines) or "no line"
