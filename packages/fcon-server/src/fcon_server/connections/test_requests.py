"""A connection's test asked for on its page (run-actions, design decisions 3 and 4).

The server has no package code, so it does not test: it queues a request in
`fcon.connection_test_request`, naming a package version that uses the connection and that a
live worker hosts (heard from within the workers list's `GONE_AFTER`, by the database's clock).
That worker claims it and runs the test (`fcon_server.worker.connection_tests`). With no such
worker the request is refused at once and nothing is queued. A connection has at most one open
request: the unique index on open requests, written `ON CONFLICT DO NOTHING`, makes a second
press queue none. A request refused here changes nothing, so, as a test that cannot run, it is
not audited.
"""

from dataclasses import dataclass
from typing import Any

from fcon_server.connections.named import connection_of, named_connections, uses
from fcon_server.connections.refusals import ConnectionRefusedError, NoSuchConnectionError
from fcon_server.store.tables import CONNECTION_TEST_REQUEST
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.listing import GONE_AFTER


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

_OPEN = """
    SELECT 1 AS found FROM fcon.connection_test_request
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND state <> 'done'
"""


@dataclass(frozen=True)
class _Found:
    """A row a query found."""

    found: int


def _hosted_using(tx: Transaction, connection: str) -> Hosted | None:
    """The first package version, by name, that a live worker hosts and whose datasets or routes use `connection`."""
    hosted = tx.fetch_all(Hosted, _LIVE_HOSTS, {"gone_after": GONE_AFTER})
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
        hosted = _hosted_using(tx, connection)
        if hosted is None:
            raise NoLiveWorkerError(connection)
        values = {"connection": connection, "package": hosted.package, "version": hosted.version, "state": "queued"}
        return tx.insert_if_absent(CONNECTION_TEST_REQUEST, values) is not None


def is_testing(tx: Transaction, connection: str) -> bool:
    """Whether a test of `connection` is asked for and not done yet, in the transaction's tenant."""
    return tx.fetch_one(_Found, _OPEN, {"connection": connection}) is not None
