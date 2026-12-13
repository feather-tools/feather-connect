"""The scheduler's leader (scheduler design decisions 1 and 2; ADR 0035): who may schedule, and whose writes count.

Every server tries a session advisory lock (class 44) on a connection of its own, not the pool's.
The one that gets it raises the term in `fcon.scheduler_leader` and names itself there; every
transaction the scheduler writes in first checks that term (`check_term`), so a leader frozen
past a takeover writes nothing. The lock decides who may try to take over; the term, who may
write (#42 round 3). A leader whose lock connection breaks stops leading at once. The row
belongs to no tenant and is written here only, in plain SQL, without an audit record.
"""

import logging
import os
import socket
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from fcon_server.store.clock import Clock
from fcon_server.store.pool import OPTIONS
from fcon_server.store.transaction import Transaction

logger = logging.getLogger("fcon.scheduler")

LEADER_LOCK_CLASS = 44  # the advisory lock class of the scheduler's leader (issue 44); sealing's is 35
APPLICATION_NAME = "fcon-scheduler"
SCHEDULER = "system:scheduler"  # who the leader row's changes are by
# A leader's host that vanishes without closing its connection must lose the lock in seconds, not
# the two hours TCP takes by default; and its own check must not hang: both ends probe the line.
_LIVENESS = "-c tcp_keepalives_idle=10 -c tcp_keepalives_interval=5 -c tcp_keepalives_count=3 -c tcp_user_timeout=15000"
_CLIENT_LIVENESS: dict[str, Any] = {
    "keepalives": 1,
    "keepalives_idle": 10,
    "keepalives_interval": 5,
    "keepalives_count": 3,
    "tcp_user_timeout": 15000,
}
CONNECT_TIMEOUT_S = 5  # well inside a tick, so a database out of reach never holds the loop up for long

_TRY_LOCK = "SELECT pg_try_advisory_lock(%(lock_class)s, 0)"

_RAISE_TERM = """
    UPDATE fcon.scheduler_leader
    SET term = term + 1, server = %(server)s, since = %(now)s,
        updated_at = %(now)s, updated_by = %(by)s, row_version = row_version + 1
    WHERE id = 1
    RETURNING term
"""

# Read in every decision's transaction before it writes; FOR SHARE, so a takeover's raise of the
# term waits for decisions already under way, and decisions after it find no row.
_TERM_IN_FORCE = "SELECT term FROM fcon.scheduler_leader WHERE id = 1 AND term = %(term)s FOR SHARE"

# The leader row, while a session in this database holds the leader lock: otherwise no server schedules.
_SCHEDULING = """
    SELECT server, since, term FROM fcon.scheduler_leader
    WHERE id = 1 AND term > 0 AND EXISTS (
        SELECT FROM pg_locks
        WHERE locktype = 'advisory' AND classid = %(lock_class)s::oid AND objid = 0 AND objsubid = 2 AND granted
            AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
    )
"""


class LostLeadershipError(Exception):
    """Another server has taken over since this one's term began: the transaction writes nothing."""


@dataclass(frozen=True)
class Scheduling:
    """The server scheduling (`host:pid`), since when, and its term: for `fcon workers`."""

    server: str
    since: datetime
    term: int


@dataclass(frozen=True)
class _Term:
    """The leader row's term, as a check reads it."""

    term: int


def server_name() -> str:
    """This server as the leader row names it: its host name and process id."""
    return f"{socket.gethostname()}:{os.getpid()}"


def lock_connection(url: str) -> psycopg.Connection[Any]:
    """A new connection for the leader lock: autocommit, with the product's limits, and both ends probing the line."""
    return psycopg.connect(
        url,
        autocommit=True,
        options=f"{OPTIONS} {_LIVENESS}",
        application_name=APPLICATION_NAME,
        connect_timeout=CONNECT_TIMEOUT_S,
        **_CLIENT_LIVENESS,
    )


def check_term(tx: Transaction, term: int) -> None:
    """Raises `LostLeadershipError` unless `term` is still the leader's; first in every scheduler's transaction."""
    if tx.fetch_one(_Term, _TERM_IN_FORCE, {"term": term}) is None:
        raise LostLeadershipError(f"term {term} has passed: another server schedules")


def scheduling(tx: Transaction) -> Scheduling | None:
    """The server scheduling now, or None when no server holds the leader lock."""
    return tx.fetch_one(Scheduling, _SCHEDULING, {"lock_class": LEADER_LOCK_CLASS})


class Leadership:
    """One server's try at leading, on a connection of its own to `url`: `hold` each tick, `step_down` to stop."""

    def __init__(self, url: str, server: str, clock: Clock) -> None:
        self._url = url
        self._server = server
        self._clock = clock
        self._connection: psycopg.Connection[Any] | None = None
        self._term: int | None = None
        self._said_unreachable = False  # said once while the database is out of reach, again after it came back

    def hold(self) -> int | None:
        """The term this server leads in, after trying to take over if it follows; None while it follows.

        A broken lock connection ends a term at once; a database out of reach leaves the server
        following, to try again next time.
        """
        try:
            if self._term is not None:
                self._session().execute("SELECT 1")
            else:
                self._take_over()
        except psycopg.Error as err:
            if self._term is None:
                if not self._said_unreachable:
                    logger.warning("%s cannot try to schedule: %s", self._server, type(err).__name__)
                    self._said_unreachable = True
            else:
                logger.warning(
                    "term %d lost by %s: lock connection broke: %s", self._term, self._server, type(err).__name__
                )
            self._term = None
            self._close()
            return None
        self._said_unreachable = False  # a whole try went through: the next failure is news
        return self._term

    def step_down(self) -> None:
        """Stops leading, if it leads, and closes the lock connection, which frees the lock."""
        if self._term is not None:
            logger.info("term %d lost by %s: stepped down", self._term, self._server)
            self._term = None
        self._close()

    def _close(self) -> None:
        """Closes the lock connection, if open; it is dropped first, so it is gone even if closing fails."""
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()

    def _take_over(self) -> None:
        """Takes the lock if it is free, then raises the term and names this server."""
        session = self._session()
        locked = session.execute(_TRY_LOCK, {"lock_class": LEADER_LOCK_CLASS}).fetchone()
        if locked is None or not locked[0]:
            return
        params = {"server": self._server, "now": self._clock.now(), "by": SCHEDULER}
        raised = session.execute(_RAISE_TERM, params).fetchone()
        if raised is None:  # pragma: no cover - the migration made the one row, never deleted
            raise psycopg.DataError("the scheduler's leader row is missing")
        self._term = int(raised[0])
        logger.info("term %d taken by %s", self._term, self._server)

    def _session(self) -> psycopg.Connection[Any]:
        """The lock connection, opened when there is none (`lock_connection`)."""
        if self._connection is None:
            self._connection = lock_connection(self._url)
        return self._connection
