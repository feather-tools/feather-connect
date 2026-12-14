"""A connection's test asked for on its page (run-actions, design decisions 3 and 4).

The server has no package code, so it does not test: it queues a request in
`fcon.connection_test_request`, naming a package version that uses the connection and that a
live worker hosts (heard from within the workers list's `GONE_AFTER`, by the database's clock).
That worker claims it and runs the test (`fcon_server.worker.connection_tests`). With no such
worker the request is refused at once and nothing is queued. A connection has at most one open
request: the unique index on open requests, written `ON CONFLICT DO NOTHING`, makes a second
press queue none, while a live worker hosts the version it names. An open request whose version
no live worker hosts any more (its last worker stopped, the others host another version) would
never run and would block every later test: a new request closes it (done, audited, with a line
on `fcon.connections` saying why) and is queued for a live host. A request refused here changes
nothing, so, as a test that cannot run, it is not audited. A connection is shown as being tested
only while its open request's version has a live host (`is_testing`, by the same rule,
`_live_hosts`), so a page whose request no worker can run offers Test connection again.
"""

import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fcon_server.connections.named import connection_of, named_connections, uses
from fcon_server.connections.refusals import ConnectionRefusedError, NoSuchConnectionError
from fcon_server.store.tables import CONNECTION_TEST_REQUEST
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.listing import GONE_AFTER

logger = logging.getLogger("fcon.connections")


class NoLiveWorkerError(ConnectionRefusedError):
    """No live worker hosts a package version that uses the connection: no one would run its test."""

    def __init__(self, connection: str) -> None:
        super().__init__(
            f"no running worker hosts a package that uses {connection}: start a worker with such a package, then test"
        )


# The package versions the tenant's live workers host, in order.
_LIVE_HOSTS = """
    SELECT DISTINCT host ->> 'package' AS package, host ->> 'version' AS version
    FROM fcon.worker AS worker, jsonb_array_elements(worker.hosts) AS host
    WHERE worker.tenant_id = %(tenant_id)s AND worker.stopped_at IS NULL
        AND worker.last_heard_at >= statement_timestamp() - %(gone_after)s
    ORDER BY 1, 2
"""


@dataclass(frozen=True)
class _Definition:
    """A dataset's or route's definition in a package version."""

    package: str
    version: str
    definition: dict[str, Any]


# The datasets' and routes' definitions of the package versions given as two lists of equal length.
_DEFINITIONS = """
    SELECT version.package, version.version, definition.definition
    FROM fcon.package_version AS version
    JOIN fcon.catalog_definition AS definition
        ON definition.tenant_id = version.tenant_id AND definition.package_version_id = version.id
    JOIN fcon.catalog_entry AS entry ON entry.tenant_id = definition.tenant_id AND entry.id = definition.entry_id
    WHERE version.tenant_id = %(tenant_id)s AND definition.tenant_id = %(tenant_id)s AND entry.tenant_id = %(tenant_id)s
        AND entry.kind IN ('dataset', 'route')
        AND (version.package, version.version) IN (SELECT * FROM unnest(%(packages)s::text[], %(versions)s::text[]))
"""


@dataclass(frozen=True)
class _OpenRequest:
    """The connection's open request: the package version it names, and its row version."""

    id: UUID
    package: str
    version: str
    row_version: int


# Locked, so a worker's claim of it and its closing here happen one after the other.
_OPEN_REQUEST = """
    SELECT id, package, version, row_version FROM fcon.connection_test_request
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND state <> 'done'
    FOR UPDATE
"""

# The same, read only, for the page.
_OPEN_REQUEST_SEEN = """
    SELECT id, package, version, row_version FROM fcon.connection_test_request
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND state <> 'done'
"""


def _live_hosts(tx: Transaction) -> list[Hosted]:
    """The package versions the tenant's live workers host: not stopped, heard from within `GONE_AFTER`."""
    return tx.fetch_all(Hosted, _LIVE_HOSTS, {"gone_after": GONE_AFTER})


def _hosted_using(tx: Transaction, connection: str, hosted: list[Hosted]) -> Hosted | None:
    """The first package version, by name, of those live workers host (`hosted`), whose datasets or routes use `connection`."""
    params = {"packages": [each.package for each in hosted], "versions": [each.version for each in hosted]}
    using = {
        Hosted(row.package, row.version)
        for row in tx.fetch_all(_Definition, _DEFINITIONS, params)
        if any(connection_of(use.definition) == connection for use in uses("", row.definition))
    }
    return next((each for each in hosted if each in using), None)


def request_test(store: Store, caller: Caller, connection: str) -> bool:
    """Queues a test of `connection` for a worker to run; gives False when one is open already, so none is queued.

    For a caller who may test connections; raises `NotAllowedError` otherwise,
    `NoSuchConnectionError` for a connection the code does not name, and `NoLiveWorkerError`
    when no live worker hosts a package version that uses it.
    """
    require(store, caller, Action.TEST_CONNECTIONS)
    with store.transaction(caller.context) as tx:
        if connection not in named_connections(tx):
            raise NoSuchConnectionError(connection)
        live = _live_hosts(tx)
        hosted = _hosted_using(tx, connection, live)
        if hosted is None:
            raise NoLiveWorkerError(connection)
        open_request = tx.fetch_one(_OpenRequest, _OPEN_REQUEST, {"connection": connection})
        if open_request is not None:
            if Hosted(open_request.package, open_request.version) in live:
                return False
            _close(tx, caller, connection, open_request)
        values = {"connection": connection, "package": hosted.package, "version": hosted.version, "state": "queued"}
        return tx.insert_if_absent(CONNECTION_TEST_REQUEST, values) is not None


def _close(tx: Transaction, caller: Caller, connection: str, stale: _OpenRequest) -> None:
    """Closes an open request no live worker can run, so a new one takes its place; says why in the log."""
    done = {"state": "done", "claim_token": None, "lease_ends_at": None}
    tx.update(CONNECTION_TEST_REQUEST, {"id": stale.id}, done, stale.row_version)
    logger.info(
        "tenant %s: %s closed the open test of %s: no live worker hosts %s %s",
        caller.context.tenant_id,
        caller.context.actor,
        connection,
        stale.package,
        stale.version,
    )


def is_testing(tx: Transaction, connection: str) -> bool:
    """Whether a test of `connection` is asked for, not done yet, and a live worker hosts the version it names.

    An open request no live worker can run is not shown as a test under way: the page offers Test
    connection again, and a press replaces it (`request_test`).
    """
    found = tx.fetch_one(_OpenRequest, _OPEN_REQUEST_SEEN, {"connection": connection})
    return found is not None and Hosted(found.package, found.version) in _live_hosts(tx)
