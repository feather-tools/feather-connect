"""What Postgres said, as Feather Connect passes it on: `Retry`, `Fail`, a refused row's reason, one log line (design 3).

A passing problem (the connection lost or timed out, a serialization failure, the server shutting
down) is `Retry`; a lasting one (a refused sign-in, no TLS, a certificate not checked, a right the
side lacks, a key without a unique index) is `Fail`, naming the side and the table. A row Postgres refuses for its data is
that row's reason (`message`). Only Postgres's primary message, which names the constraint or
column, is passed on: never its detail line, which can hold a row's values, never a value a data
error quotes (masked as `"…"`), never a password (Threats). Called by the reading and writing modules through
`reported`; never connects itself.
"""

import logging
import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

import psycopg

from fcon_connector_postgres.settings import PostgresSettings
from fcon_sdk.changes import Fail, Retry
from fcon_sdk.connectors import Context

type Side = Literal["read", "write"]

# Postgres's codes for a problem that passes: serialization failure, deadlock, the server shutting
# down or not yet up, a statement cancelled by a timeout, a lock not available, too many connections.
PASSING = frozenset({"40001", "40P01", "57P01", "57P02", "57P03", "57014", "55P03", "53300"})
NOT_ALLOWED = "42501"  # insufficient privilege
NO_UNIQUE_INDEX = "42P10"  # no unique or exclusion constraint matching the ON CONFLICT specification
# The double-quoted part of Postgres's message, from its first quote to its last: a data error's
# value, whose own quotes Postgres does not escape, so it is masked whole.
QUOTED = re.compile(r'".*"')
# What libpq says when a sign-in itself is refused, as opposed to a server it could not reach.
_REFUSED_SIGN_IN = ("authentication failed", "does not exist", "no pg_hba.conf entry", "SSL error")


@dataclass(frozen=True)
class Where:
    """What a call works on, for its reasons and its log line: the side, its settings, the table (None for a query) and key.

    `about` names what a call works on that is neither a table nor a query, such as a check's.
    """

    side: Side | None
    settings: PostgresSettings
    table: str | None
    key: str | None = None
    about: str | None = None

    @property
    def subject(self) -> str:
        """What the call works on, as a reason names it: "the table orders", "the query", or what `about` says."""
        if self.about is not None:
            return self.about
        return "the query" if self.table is None else f"the table {self.table}"

    @property
    def server(self) -> str:
        """The database's address, as a reason names it: "db.example.test:5432"."""
        return f"{self.settings.host}:{self.settings.port}"


def message(err: psycopg.Error) -> str:
    """Postgres's primary message, each value a data error quotes masked as `"…"`; libpq's own line when it has none."""
    primary = err.diag.message_primary
    if primary is None:
        return _libpq_line(err)
    if (err.sqlstate or "").startswith("22"):  # a data error quotes the value it refused: `value "99999999999" is ...`
        return QUOTED.sub('"…"', primary)
    return primary


def _libpq_line(err: psycopg.Error) -> str:
    """Libpq's own words for a problem before Postgres answered: the last part of its first line, without "FATAL:"."""
    lines = str(err).splitlines() or [type(err).__name__]
    return lines[0].rsplit(" failed: ", 1)[-1].replace("FATAL:", "").strip()


def mapped(err: psycopg.Error, where: Where) -> Retry | Fail:
    """What a Postgres error means for the call: `Retry` for a passing problem, else `Fail` with its reason."""
    state = err.sqlstate
    if state is None:
        return _before_postgres_answered(err, where)
    if state in PASSING or state.startswith("08"):
        return Retry(reason=f"{where.subject}: {message(err)}")
    if state == NOT_ALLOWED:
        return Fail(_not_allowed(where, message(err)))
    if state == NO_UNIQUE_INDEX:
        return Fail(f"{where.subject} needs a unique index on its key {where.key}: the upsert writes by it")
    return Fail(f"{where.subject}: {message(err)}")


def _before_postgres_answered(err: psycopg.Error, where: Where) -> Retry | Fail:
    """A problem libpq or psycopg met itself: no TLS, a certificate not checked or a refused sign-in fails.

    A server not reached is tried again.
    """
    said = _libpq_line(err)
    if not isinstance(err, psycopg.OperationalError):
        return Fail(f"{where.subject}: {said}")
    if "does not support SSL" in said:
        return Fail(
            f"the database at {where.server} offers no TLS, and the tls_mode {where.settings.tls_mode} needs it"
        )
    if "certificate" in said:
        return Fail(f"the database's certificate could not be checked: {said}")
    if any(words in said for words in _REFUSED_SIGN_IN):
        return Fail(f"the database at {where.server} refused the sign-in: {said}")
    return Retry(reason=f"the database at {where.server} could not be reached: {said}")


def _not_allowed(where: Where, said: str) -> str:
    """The reason a side may not do what it tried: read or write the table, or write the record of changes."""
    change_table = where.settings.change_table
    if where.side == "write" and said.endswith(change_table.rsplit(".", 1)[-1]):
        return f"the write side may not write the record of changes {change_table}"
    side = where.side or "read"
    return f"the {side} side may not {side} {where.subject}"


@contextmanager
def reported(ctx: Context, where: Where) -> Generator[None]:
    """Turns a Postgres error inside the block into `Retry` or `Fail`, logging one line for every failed call.

    The line names the database's host and name, what the call works on and Postgres's message:
    never a value or a password.
    """
    try:
        yield
    except psycopg.Error as err:
        _log(ctx.log, where, message(err))
        raise mapped(err, where) from None
    except (Retry, Fail) as err:
        _log(ctx.log, where, err.reason)
        raise


def _log(log: logging.Logger, where: Where, said: str) -> None:
    """The failed call's one log line."""
    log.warning("Postgres at %s/%s, %s: %s", where.settings.host, where.settings.database, where.subject, said)
