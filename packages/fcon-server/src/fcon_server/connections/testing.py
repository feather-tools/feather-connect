"""Testing a connection: its connector's `test`, run in a package host (connection-secrets decision 6).

The caller gives the package version's code (checked against the catalog first, as a worker
checks it). Its entries that use the connection are tried in order, datasets then routes, each
by name, a table dataset once per row whose source uses it (#94), the row's slice handed so
the host tests that row's source: each gets the connection's values its connector's schema names (`task_values`), and
the first whose connector has a test is the test. The host is started here and closed after;
one with no answer within the time limit is stopped. The outcome is recorded as the
connection's last test (`record_test`, which logs it on `fcon.connections`); its reason is
masked of the secrets handed. For `fcon connections test` now; the pages (#87) need a task.
"""

from dataclasses import dataclass
from typing import Any, cast

from fcon_server.connections.changing import record_test
from fcon_server.connections.for_tasks import task_values
from fcon_server.connections.named import Use, connection_of, connector_of, uses
from fcon_server.connections.refusals import NoTestError, NotUsedByPackageError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.hosting.session import (
    TEST_TIME_LIMIT_S,
    ConnectionTestEnding,
    ConnectionTestRequest,
    run_test,
)
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require
from fcon_server.worker.hosts import HostedCode, start_host

_KINDS = ("dataset", "route")  # the order entries are tried in


@dataclass(frozen=True)
class _Entry:
    """A dataset or route of the package version, and its definition there."""

    kind: str
    name: str
    definition: dict[str, Any]


_ENTRIES = """
    SELECT entry.kind, entry.name, definition.definition
    FROM fcon.package_version AS version
    JOIN fcon.catalog_definition AS definition
        ON definition.tenant_id = version.tenant_id AND definition.package_version_id = version.id
    JOIN fcon.catalog_entry AS entry ON entry.tenant_id = definition.tenant_id AND entry.id = definition.entry_id
    WHERE version.tenant_id = %(tenant_id)s AND definition.tenant_id = %(tenant_id)s AND entry.tenant_id = %(tenant_id)s
        AND version.package = %(package)s AND version.version = %(version)s AND entry.kind IN ('dataset', 'route')
"""


def _entries_using(store: Store, caller: Caller, connection: str, code: HostedCode) -> list[tuple[_Entry, Use]]:
    """The package version's datasets, then routes, by name, each with its connector's use of `connection`."""
    params = {"package": code.hosted.package, "version": code.hosted.version}
    with store.transaction(caller.context) as tx:
        entries = tx.fetch_all(_Entry, _ENTRIES, params)
    using = [
        (entry, use)
        for entry in entries
        for use in uses(entry.name, entry.definition)
        if connection_of(use.definition) == connection
    ]
    return sorted(using, key=lambda found: (_KINDS.index(found[0].kind), found[1].user))


def _request(  # noqa: PLR0913  # the store and caller, the connection, its entry, its code, and the key
    store: Store,
    caller: Caller,
    connection: str,
    found: tuple[_Entry, Use],
    code: HostedCode,
    key: EncryptionKey | None,
) -> ConnectionTestRequest:
    """What the host is handed to test the entry's connector (its row's, for a slice): the values its schema names."""
    entry, use = found
    connector = connector_of(use.definition) or {}
    schema = cast(dict[str, Any] | None, connector.get("settings_schema"))
    values = task_values(store, caller.context, connection, schema, key)
    return ConnectionTestRequest(
        package=code.hosted.package,
        contract=code.contract,
        modules=(code.module,),
        kind=entry.kind,
        name=entry.name.removeprefix(f"{code.hosted.package}."),
        connection=connection,
        settings=values.settings,
        secrets=values.secrets,
        slice=use.slice,
    )


def run_connection_test(  # noqa: PLR0913  # the store and caller, the connection, the code, the key, the time limit
    store: Store,
    caller: Caller,
    connection: str,
    code: HostedCode,
    key: EncryptionKey | None,
    time_limit_s: float = TEST_TIME_LIMIT_S,
) -> ConnectionTestEnding:
    """Tests `connection` with the package version's `code`, records the outcome as its last test, and gives it.

    For a caller who may test connections; raises `NotAllowedError` otherwise, before any code
    runs. Raises `NotUsedByPackageError` when no dataset or route of the package version uses
    the connection, and `NoTestError` when none of their connectors has a test.
    """
    require(store, caller, Action.TEST_CONNECTIONS)
    entries = _entries_using(store, caller, connection, code)
    if not entries:
        raise NotUsedByPackageError(connection, code.hosted.package, code.hosted.version)
    host = start_host(code)
    try:
        for entry in entries:
            ending = run_test(host.process, _request(store, caller, connection, entry, code, key), time_limit_s)
            if ending.outcome != "no_test":
                break
        else:
            raise NoTestError(connection)
    finally:
        host.close()
    failed = None if ending.outcome == "ok" else ending.reason or "the test failed without a reason"
    record_test(store, caller, connection, failed)
    return ending
