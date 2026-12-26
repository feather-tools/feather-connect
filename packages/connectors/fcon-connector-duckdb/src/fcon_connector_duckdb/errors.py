"""What DuckDB said, as Feather Connect passes it on: `Retry`, `Fail`, a refused row's reason, one log line (design 3, 8).

A passing problem (a write that met another, MotherDuck not reached, a disk that failed) is
`Retry`; a lasting one (no such table, a file the worker's user may not open, no memory left) is
`Fail`, naming what the call works on. A row refused for its data is that row's reason (`message`).
Only the first line of DuckDB's message is passed on, each value it repeats masked as `…`, or the whole replaced: never a
row's value, never the token (Threats). Called by the other modules through `reported`; never
connects itself.
"""

import logging
import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import duckdb

from fcon_connector_duckdb.settings import DuckDBSettings
from fcon_sdk.changes import Fail, Retry
from fcon_sdk.connectors import Context

# DuckDB's errors about a row's data: a constraint it breaks, a value that can't be read or doesn't fit.
ROW_REFUSED = (duckdb.IntegrityError, duckdb.DataError)
# The errors whose message repeats a value, quoted or bare: a commit's too, when it meets a unique value.
_REPEATS_A_VALUE = (*ROW_REFUSED, duckdb.TransactionException)
# From the first quote to the last, since a value may hold quotes itself; the one in "can't" ends none.
_QUOTED = re.compile(r"\".*\"|'.*'(?!\w)", re.DOTALL)
# A bare number, which may be a value (`Overflow in multiplication of INT32 (98765 * 1000000)!`); not a type's digits.
_NUMBER = re.compile(r"(?P<type>\w+\(\d+(, ?\d+)?\))|(?<![\w.])-?\d[\w.+-]*")
_KIND = re.compile(r"^[A-Za-z ]+ Error: ")  # "Constraint Error: ", before DuckDB's own words
_THE_SQL = re.compile(r"\n\nLINE \d+: [^\n]*\n *\^+\s*\Z")  # the statement repeated, with a mark under the place
_ABOUT_A_RIGHT = "Cannot execute statement of type"  # a write to a database this side may only read
_NO_RIGHT = "Permission denied"
CLOSED_OFF = (
    "the worker's user may not open {path}: let every user that runs packages read and write the file and "
    "its folder (docs/deploy.md, A DuckDB file)"
)
# DuckDB's words for this repeat the value anywhere in them, unquoted.
INPUT_REFUSED = (
    "a function in the SQL was given a value it can't take (DuckDB's own words are left out: they repeat it)"
)
NO_MEMORY = (
    "{subject}: DuckDB ran out of memory: give fewer rows per block, a query that needs less, or the worker's "
    "hosts more memory (FCON_HOST_MEMORY_MB)"
)


@dataclass(frozen=True)
class Where:
    """What a call works on, for its reasons and its log line: the side's settings, and its subject ("the table orders")."""

    settings: DuckDBSettings
    subject: str


def about_table(settings: DuckDBSettings, table: str) -> Where:
    """A call that works on a table."""
    return Where(settings, f"the table {table}")


def message(err: duckdb.Error) -> str:
    """DuckDB's own words, their first line, without the kind of error in front; each value they repeat masked.

    A function's refusal of its input is replaced by our own words: it repeats the value anywhere, unquoted.
    """
    said = _KIND.sub("", _THE_SQL.sub("", str(err)))
    if isinstance(err, duckdb.InvalidInputException) and not said.startswith(_ABOUT_A_RIGHT):
        return INPUT_REFUSED
    if isinstance(err, _REPEATS_A_VALUE):
        said = _masked(said)
    return _first_line(said)


def not_signed_in(err: duckdb.InvalidInputException, token: str) -> Fail:
    """Why MotherDuck could not be opened, as DuckDB or MotherDuck says it: no row is read yet. The token never shows."""
    return Fail(f"MotherDuck could not be opened: {_first_line(_KIND.sub('', str(err)).replace(token, '…'))}")


def _masked(said: str) -> str:
    """The text without what may be a value: anything quoted, and any number that is no part of a type."""
    return _NUMBER.sub(lambda found: found["type"] or "…", _QUOTED.sub("…", said))


def _first_line(said: str) -> str:
    """The text's first line."""
    return said.strip().split("\n", 1)[0]


def mapped(err: duckdb.Error, where: Where) -> Retry | Fail:
    """What a DuckDB error means for the call: `Retry` for a passing problem, else `Fail`, with its reason."""
    said = message(err)
    if isinstance(err, duckdb.OutOfMemoryException):
        return Fail(NO_MEMORY.format(subject=where.subject))
    if _NO_RIGHT in said and not where.settings.is_motherduck and where.settings.database in said:
        return Fail(CLOSED_OFF.format(path=where.settings.database))
    if isinstance(err, duckdb.OperationalError):
        return Retry(reason=f"{where.subject}: {said}")
    return Fail(f"{where.subject}: {said}")


def not_opened(err: duckdb.Error, path: Path) -> Fail:
    """Why a file no other program holds could not be opened: the worker's user may not, or it is no DuckDB file."""
    if _NO_RIGHT in str(err):
        return Fail(CLOSED_OFF.format(path=path))
    return Fail(f"the file {path} can't be opened: {message(err)}")


@contextmanager
def reported(ctx: Context, where: Where) -> Generator[None]:
    """Turns a DuckDB error inside the block into `Retry` or `Fail`, logging one line for every failed call.

    The line names the database, what the call works on and DuckDB's message: never a value or the token.
    """
    try:
        yield
    except duckdb.Error as err:
        _log(ctx.log, where, message(err))
        raise mapped(err, where) from None
    except (Retry, Fail) as err:
        _log(ctx.log, where, err.reason)
        raise


def _log(log: logging.Logger, where: Where, said: str) -> None:
    """The failed call's one log line."""
    log.warning("DuckDB at %s, %s: %s", where.settings.database, where.subject, said)
