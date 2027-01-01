"""The store's connections (design point 14): psycopg's pool, the same number kept open at all times.

Each is replaced after 30 minutes and checked before it is handed out, so one the database
dropped is replaced. Every connection starts with the product's limits and names itself, and both its
ends probe the line, with a time limit on connecting: a database that goes silent fails a call in
seconds, never holding a worker's task for ever (#256, #202 group 1 A).
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

DEFAULT_SIZE = 5
MAX_LIFETIME = 30 * 60  # seconds
APPLICATION_NAME = "fcon-server"
# A host that vanishes without closing its connection is noticed in seconds, not the two hours TCP
# takes by default; and a call on a line gone silent fails, as the database's own limits can't tell it.
_LIVENESS = "-c tcp_keepalives_idle=10 -c tcp_keepalives_interval=5 -c tcp_keepalives_count=3 -c tcp_user_timeout=15000"
OPTIONS = (
    "-c statement_timeout=30s -c lock_timeout=5s -c idle_in_transaction_session_timeout=60s -c TimeZone=UTC "
    + _LIVENESS
)
CONNECT_TIMEOUT_S = 15  # as long as a line may stay silent (tcp_user_timeout): a shorter silence is ridden out
CLIENT_LIVENESS: dict[str, Any] = {
    "connect_timeout": CONNECT_TIMEOUT_S,
    "keepalives": 1,
    "keepalives_idle": 10,
    "keepalives_interval": 5,
    "keepalives_count": 3,
    "tcp_user_timeout": 15000,
}

type Pool = ConnectionPool[psycopg.Connection[Any]]


def make_pool(url: str, size: int = DEFAULT_SIZE, *, prepare: bool = True) -> Pool:
    """Makes the server's pool of `size` connections to `url`, not open yet.

    The server opens it when it starts, without waiting for the database. `prepare=False` turns
    prepared statements off, for a connection pooler in front of Postgres.
    """
    kwargs: dict[str, Any] = {"options": OPTIONS, "application_name": APPLICATION_NAME, **CLIENT_LIVENESS}
    if not prepare:
        kwargs["prepare_threshold"] = None
    return ConnectionPool(
        url,
        min_size=size,
        max_size=size,
        max_lifetime=MAX_LIFETIME,
        kwargs=kwargs,
        check=ConnectionPool.check_connection,
        open=False,
    )


class OneConnectionEach:
    """A new connection for each transaction, with the pool's limits.

    For a command that runs a few transactions and ends (`fcon users`).
    """

    def __init__(self, url: str, application_name: str) -> None:
        self._url = url
        self._application_name = application_name

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[Any]]:
        """Opens a new connection with the product's limits, closed when the block ends."""
        with psycopg.connect(
            self._url, options=OPTIONS, application_name=self._application_name, **CLIENT_LIVENESS
        ) as connection:
            yield connection
