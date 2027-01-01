"""The scheduler's leader (scheduler design decisions 1 and 2; ADR 0035): who may schedule, and whose writes count.

The leader's turn is a lease in `fcon.scheduler_leader`, by the database's clock (#257, #202 group 1
C). A server takes it when it has ended, raising the term and naming itself, and renews it at each
tick at its term; stepping down ends it at once. Every transaction the scheduler writes in first checks
that its term is in force and its lease has not ended (`check_term`), so a leader frozen past its lease
writes nothing, and another server takes over within `LEASE`, frozen or gone alike. The row belongs to
no tenant and is written here only, in plain SQL, without an audit record.
"""

import logging
import os
import socket
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import psycopg

from fcon_server.store.clock import Clock
from fcon_server.store.pool import CLIENT_LIVENESS, OPTIONS
from fcon_server.store.transaction import Transaction

logger = logging.getLogger("fcon.scheduler")

APPLICATION_NAME = "fcon-scheduler"
SCHEDULER = "system:scheduler"  # who the leader row's changes are by
LEASE = timedelta(seconds=60)  # twelve ticks (the owner, ADR 0070): a leader that misses a few still leads
STALLED_AFTER = timedelta(minutes=3)  # nothing scheduled for this long is logged as an error

# Taken only once the lease has ended, or none was ever held, so two servers never both lead.
_TAKE_OVER = """
    UPDATE fcon.scheduler_leader
    SET term = term + 1, server = %(server)s, since = %(now)s, lease_ends_at = statement_timestamp() + %(lease)s,
        updated_at = %(now)s, updated_by = %(by)s, row_version = row_version + 1
    WHERE id = 1 AND (lease_ends_at IS NULL OR lease_ends_at <= statement_timestamp())
    RETURNING term
"""

# Only the lease's end moves, as a task's renewal (convention 13): no edit a person makes.
_RENEW = """
    UPDATE fcon.scheduler_leader SET lease_ends_at = statement_timestamp() + %(lease)s
    WHERE id = 1 AND term = %(term)s AND lease_ends_at > statement_timestamp()
    RETURNING term
"""
_END = "UPDATE fcon.scheduler_leader SET lease_ends_at = NULL WHERE id = 1 AND term = %(term)s"

# Run in every decision's transaction before it writes, and renewing the lease, so a step that takes
# longer than the lease while it makes progress keeps its turn. The row stays locked to the end of the
# decision, so a takeover's raise of the term waits for decisions already under way, and decisions
# after it find no row.
_TERM_IN_FORCE = """
    UPDATE fcon.scheduler_leader SET lease_ends_at = statement_timestamp() + %(lease)s
    WHERE id = 1 AND term = %(term)s AND lease_ends_at > statement_timestamp()
    RETURNING term
"""

# The leader row, while its lease lasts: otherwise no server schedules.
_SCHEDULING = """
    SELECT server, since, term FROM fcon.scheduler_leader
    WHERE id = 1 AND term > 0 AND lease_ends_at > statement_timestamp()
"""

# Since when nothing has been scheduled, once that is `STALLED_AFTER` or more; none while a server leads.
_STALLED = """
    SELECT coalesce(lease_ends_at, since) AS since FROM fcon.scheduler_leader
    WHERE id = 1 AND term > 0 AND coalesce(lease_ends_at, since) <= statement_timestamp() - %(after)s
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
    """A new connection for the leader's lease: autocommit, with the product's limits, and both ends probing the line."""
    return psycopg.connect(
        url,
        autocommit=True,
        options=OPTIONS,
        application_name=APPLICATION_NAME,
        **CLIENT_LIVENESS,
    )


def check_term(tx: Transaction, term: int) -> None:
    """Raises `LostLeadershipError` unless `term` is still the leader's, renewing its lease; first in every scheduler's transaction."""
    if tx.fetch_one(_Term, _TERM_IN_FORCE, {"term": term, "lease": LEASE}) is None:
        raise LostLeadershipError(f"term {term} has passed: another server schedules")


def scheduling(tx: Transaction) -> Scheduling | None:
    """The server scheduling now, or None when no server's lease lasts."""
    return tx.fetch_one(Scheduling, _SCHEDULING)


@dataclass(frozen=True)
class _Since:
    """Since when nothing has been scheduled."""

    since: datetime


def stalled_since(tx: Transaction) -> datetime | None:
    """Since when nothing has been scheduled, once that is `STALLED_AFTER` or more; None while a server leads."""
    found = tx.fetch_one(_Since, _STALLED, {"after": STALLED_AFTER})
    return None if found is None else found.since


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
        """The term this server leads in, its lease renewed, after trying to take over if it follows; None while it follows.

        A lease found taken over, or a broken connection, ends a term at once; a database out of reach
        leaves the server following, to try again next time.
        """
        try:
            if self._term is not None:
                self._renew()
            else:
                self._take_over()
        except psycopg.Error as err:
            if self._term is None:
                if not self._said_unreachable:
                    logger.warning("%s cannot try to schedule: %s", self._server, type(err).__name__)
                    self._said_unreachable = True
            else:
                logger.warning(
                    "term %d lost by %s: its connection broke: %s", self._term, self._server, type(err).__name__
                )
            self._term = None
            self._close()
            return None
        self._said_unreachable = False  # a whole try went through: the next failure is news
        return self._term

    def step_down(self) -> None:
        """Stops leading, if it leads, ending its lease at once so another server takes over, and closes its connection."""
        if self._term is not None:
            logger.info("term %d lost by %s: stepped down", self._term, self._server)
            term, self._term = self._term, None
            try:
                self._session().execute(_END, {"term": term})
            except psycopg.Error as err:  # its lease then ends by itself
                logger.warning("%s could not end its lease: %s", self._server, type(err).__name__)
        self._close()

    def _close(self) -> None:
        """Closes the lock connection, if open; it is dropped first, so it is gone even if closing fails."""
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()

    def _take_over(self) -> None:
        """Takes the lease if it has ended, raising the term and naming this server."""
        params = {"server": self._server, "now": self._clock.now(), "by": SCHEDULER, "lease": LEASE}
        raised = self._session().execute(_TAKE_OVER, params).fetchone()
        if raised is None:  # another server's lease lasts
            return
        self._term = int(raised[0])
        logger.info("term %d taken by %s", self._term, self._server)

    def _renew(self) -> None:
        """Renews this server's lease at its term; a term taken over since, or whose lease ran out, ends here."""
        renewed = self._session().execute(_RENEW, {"term": self._term, "lease": LEASE}).fetchone()
        if renewed is None:
            logger.warning(
                "term %s lost by %s: its lease ran out, or another server took over", self._term, self._server
            )
            self._term = None

    def _session(self) -> psycopg.Connection[Any]:
        """The lock connection, opened when there is none (`lock_connection`)."""
        if self._connection is None:
            self._connection = lock_connection(self._url)
        return self._connection
