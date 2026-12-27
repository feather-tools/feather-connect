"""Testing a connection: its connector's `test`, or its connector package's self-check, run in a package host.

The caller gives the package version's code (checked against the catalog first, as a worker
checks it). Its entries that use the connection are tried in order, datasets then routes, each
by name, a table dataset once per row whose source uses it (#94), the row's slice handed so
the host tests that row's source: each gets the connection's values its connector's schema names (`task_values`), and
the first whose connector has a test is the test (connection-secrets decision 6).

A connection that an entry reaches through a connector package's stream or operation is tested
by the package's self-check instead (connector-packages, design decision 5): the host is handed
both sides' values, this test alone, and gives a line per side, stream and operation; a warning
is added when both sides share their credentials. The host is also named the package's datasets
that use the connection, and tries each whose source checks its own reads. When the connection signs in, each set side is
signed in before the host starts, as a task's is (`signing_in`; an OAuth2 side leaves its token
row), and the host is handed only what its calls send; a side not set (no value handed, none of
its sign-in's stored) is skipped before any call, and a side whose sign-in failed or must wait is
handed only why, which its line says. Both sides signing in with one client id, one key or as one
user, compared here, are warned about (oauth2-tokens, design decision 10; issue 88, A14), except one
client id where the package has the write side take the read side's client (issue 218). It logs one line on
`fcon.connectors`: the tenant, the connection and each line's outcome, never a value.

The host is started here and closed after; one with no answer within the time limit is
stopped. The outcome is recorded as the connection's last test, with a self-check's lines
(`record_test`, which logs it on `fcon.connections`); its reason is masked of the secrets
handed. For `fcon connections test` and `fcon connectors check`, and a worker's run of a test
asked for on a page.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, cast

from fcon_sdk.boundary.self_check import CheckLine, SideValues
from fcon_sdk.kit.sides import is_side_set
from fcon_server.connections.changing import record_test
from fcon_server.connections.for_tasks import TaskValues, task_values
from fcon_server.connections.named import SIDES, Use, connection_of, connector_of, connector_package_of, uses
from fcon_server.connections.read_client import takes_read_client
from fcon_server.connections.refusals import NoTestError, NotUsedByPackageError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.self_check import SAME_CLIENT_ID, SHARED_CREDENTIALS, shared_credentials, summary
from fcon_server.connections.sign_in_values import is_sign_in_stored, side_sign_in
from fcon_server.connections.signing_in import identity, sign_side_in, worker_only
from fcon_server.connections.tokens import SignInFailed, SignInKit, WaitForSignIn
from fcon_server.hosting.process import AS_THE_WORKER, HostSetup
from fcon_server.hosting.session import (
    TEST_TIME_LIMIT_S,
    ConnectionTestEnding,
    ConnectionTestRequest,
    SelfCheckRequest,
    run_self_check,
    run_test,
)
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require
from fcon_server.worker.hosts import HostedCode, start_host

_KINDS = ("dataset", "route")  # the order entries are tried in
MUST_WAIT = "the token address can't give a token now"  # a side whose sign-in must wait, which its line says

log = logging.getLogger("fcon.connectors")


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


@dataclass(frozen=True)
class _Test:
    """One test's inputs: the store and caller, the connection, the package version's code, the sign-in's kit, the time limit, how its host starts.

    The kit holds the key that opens the connection's secrets and the development setting.
    """

    store: Store
    caller: Caller
    connection: str
    code: HostedCode
    kit: SignInKit
    time_limit_s: float
    setup: HostSetup

    @property
    def key(self) -> EncryptionKey | None:
        """The key that opens the connection's secrets."""
        return self.kit.key


def _connectors_test(test: _Test, entries: list[tuple[_Entry, Use]]) -> ConnectionTestEnding:
    """The first entry's connector's test that has one; raises `NoTestError` when none has."""
    host = start_host(test.code, test.setup)
    try:
        for entry in entries:
            request = _request(test.store, test.caller, test.connection, entry, test.code, test.key)
            ending = run_test(host.process, request, test.time_limit_s)
            if ending.outcome != "no_test":
                return ending
        raise NoTestError(test.connection)
    finally:
        host.close()


def _signed_in(test: _Test, connector: Mapping[str, Any], values: TaskValues) -> SideValues:
    """A side of a connection that signs in as the host is handed it: its `values`, and what its calls sign in with.

    A side not set is handed nothing, before any call; one whose sign-in failed, or must wait, only why.
    """
    if not _is_signing_in_set(test, connector, values):
        return SideValues({})
    signed = sign_side_in(test.store, test.caller.context, connector, test.kit)
    if isinstance(signed, SignInFailed):
        return SideValues({}, sign_in_failed=signed.message)
    if isinstance(signed, WaitForSignIn):
        return SideValues({}, sign_in_failed=f"{MUST_WAIT}: test again in {int(signed.wait.total_seconds())} s")
    if signed is None:
        return SideValues({})
    return SideValues(values.settings, {**values.secrets, **signed.secrets}, signed.sign_in)


def _is_signing_in_set(test: _Test, connector: Mapping[str, Any], values: TaskValues) -> bool:
    """Whether a side that signs in is set: any value handed for it, or any of its sign-in's values stored (A14).

    A side whose operator chooses its sign-in is asked by `sign_side_in` itself.
    """
    fixed = side_sign_in(connector)
    if fixed is None or is_side_set(values.settings, values.secrets):
        return True
    with test.store.transaction(test.caller.context) as tx:
        return is_sign_in_stored(tx, fixed)


def _shared_warning(test: _Test, sides: Mapping[str, Mapping[str, Any]]) -> CheckLine | None:
    """The warning that writes are not separated from reads: both set sides sign in as one client, with one key, or as one user (A14).

    None for one client id where the package has the write side take the read side's client by
    design (issue 218).
    """
    context = test.caller.context
    read, write = (identity(test.store, context, sides[side], test.key) for side in SIDES)
    if read is None or read != write:
        return None
    if read.what != "client id":
        return SHARED_CREDENTIALS
    fixed = side_sign_in(sides["write"])
    return None if fixed is not None and takes_read_client("write", fixed.declaration) else SAME_CLIENT_ID


def _sides(test: _Test, connector: Mapping[str, Any]) -> tuple[dict[str, SideValues], CheckLine | None]:
    """What each side is handed, and the warning, if any, that writes are not separated from reads.

    A connection that signs in signs each set side in first (`_signed_in`); its sign-in's fields
    are left out of what is read here, so none is warned about as left out.
    """
    schema = cast(dict[str, Any] | None, connector.get("settings_schema"))
    context, fields = test.caller.context, worker_only(connector)
    values = {side: task_values(test.store, context, test.connection, schema, test.key, side, fields) for side in SIDES}
    shared = SHARED_CREDENTIALS if shared_credentials(values["read"].secrets, values["write"].secrets) else None
    if connector.get("sign_in") is None:
        return {side: SideValues(each.settings, each.secrets) for side, each in values.items()}, shared
    each_side = {side: {**connector, "side": side} for side in SIDES}
    sides = {side: _signed_in(test, each_side[side], each) for side, each in values.items()}
    if any(each == SideValues({}) for each in sides.values()):  # a side not set shares nothing
        return sides, None
    return sides, _shared_warning(test, each_side) or shared


def _self_check(
    test: _Test, connector: dict[str, Any], package: str, datasets: tuple[str, ...]
) -> ConnectionTestEnding:
    """The connector package's self-check, handed both sides' values and the `datasets` that use the connection.

    Warned when both sides share credentials; logged.
    """
    context = test.caller.context
    sides, warning = _sides(test, connector)
    code = test.code
    request = SelfCheckRequest(
        code.hosted.package, code.contract, package, test.connection, sides, (code.module,), datasets
    )
    host = start_host(test.code, test.setup)
    try:
        ending = run_self_check(host.process, request, test.time_limit_s)
    finally:
        host.close()
    if warning is not None:
        ending = replace(ending, lines=(*ending.lines, warning))
    log.info(
        "tenant %s: %s self-checked %s with %s: %s: %s",
        context.tenant_id,
        context.actor,
        test.connection,
        package,
        ending.outcome,
        summary(ending.lines),
    )
    return ending


def _datasets_of(entries: list[tuple[_Entry, Use]], code: HostedCode) -> tuple[str, ...]:
    """The names of the entries' datasets, each once, as the package declares them: the self-check tries each."""
    names = (entry.name.removeprefix(f"{code.hosted.package}.") for entry, _use in entries if entry.kind == "dataset")
    return tuple(dict.fromkeys(names))


def _packaged(entries: list[tuple[_Entry, Use]]) -> tuple[dict[str, Any], str] | None:
    """The first connector bound from a connector package among the entries', and the package's name; None when none is."""
    for _entry, use in entries:
        connector = cast(dict[str, Any], connector_of(use.definition) or {})
        if (package := connector_package_of(connector)) is not None:
            return connector, package
    return None


def run_connection_test(  # noqa: PLR0913  # the store and caller, the connection, the code, the key, the time limit, the setup, http
    store: Store,
    caller: Caller,
    connection: str,
    code: HostedCode,
    key: EncryptionKey | None,
    time_limit_s: float = TEST_TIME_LIMIT_S,
    setup: HostSetup = AS_THE_WORKER,
    *,
    allow_http: bool = False,
) -> ConnectionTestEnding:
    """Tests `connection` with the package version's `code`, records the outcome as its last test, and gives it.

    Its host starts as a worker's `setup` says (host-isolation, decision 3).

    A connection reached through a connector package is tested by the package's self-check; one
    that signs in with OAuth2 signs in at its token address first, which `allow_http`, the
    development setting FCON_SIGN_IN_ALLOW_HTTP, lets be plain http.
    For a caller who may test connections; raises `NotAllowedError` otherwise, before any code
    runs. Raises `NotUsedByPackageError` when no dataset or route of the package version uses
    the connection, and `NoTestError` when none of their connectors has a test.
    """
    require(store, caller, Action.TEST_CONNECTIONS)
    entries = _entries_using(store, caller, connection, code)
    if not entries:
        raise NotUsedByPackageError(connection, code.hosted.package, code.hosted.version)
    test = _Test(store, caller, connection, code, SignInKit(key, allow_http=allow_http), time_limit_s, setup)
    packaged = _packaged(entries)
    if packaged is None:
        ending = _connectors_test(test, entries)
    else:
        ending = _self_check(test, *packaged, _datasets_of(entries, code))
    failed = None if ending.outcome == "ok" else ending.reason or "the test failed without a reason"
    record_test(store, caller, connection, failed, ending.lines)
    return ending
