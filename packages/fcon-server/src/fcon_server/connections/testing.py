"""Testing a connection: its connector's `test`, or its connector package's self-check, run in a package host.

The caller gives the package version's code (checked against the catalog first, as a worker
checks it). Its entries that use the connection are tried in order, datasets then routes, each
by name, a table dataset once per row whose source uses it (#94), the row's slice handed so
the host tests that row's source: each gets the connection's values its connector's schema names (`task_values`), and
the first whose connector has a test is the test (connection-secrets decision 6).

A connection that an entry reaches through a connector package's stream or operation is tested
by the package's self-check instead (connector-packages, design decision 5): the host is handed
both sides' values, this test alone, and gives a line per side, stream and operation; a warning
is added when both sides share their credentials. When the package signs in with OAuth2, each
set side gets its token through the shared token service before the host starts, as a task's
does (leaving the side's token row), and the host is handed only the access token and the side's
sign-in; a side not set (no value handed, none of its sign-in's stored) is skipped before any
call, and a side whose sign-in failed or must wait is handed only why, which its line says. Both sides signing in with one client id, compared
here, are warned about (oauth2-tokens, design decision 10; issue 88, A14). It logs one line on
`fcon.connectors`: the tenant, the connection and each line's outcome, never a value.

The host is started here and closed after; one with no answer within the time limit is
stopped. The outcome is recorded as the connection's last test, with a self-check's lines
(`record_test`, which logs it on `fcon.connections`); its reason is masked of the secrets
handed. For `fcon connections test` and `fcon connectors check`, and a worker's run of a test
asked for on a page.
"""

import logging
from dataclasses import dataclass, replace
from typing import Any, cast

from fcon_sdk.boundary.self_check import SideValues
from fcon_sdk.kit.sides import is_side_set
from fcon_sdk.kit.sign_in import ACCESS_TOKEN
from fcon_server.connections.changing import record_test
from fcon_server.connections.for_tasks import TaskValues, task_values
from fcon_server.connections.named import SIDES, Use, connection_of, connector_of, connector_package_of, uses
from fcon_server.connections.refusals import NoTestError, NotUsedByPackageError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.self_check import SAME_CLIENT_ID, SHARED_CREDENTIALS, shared_credentials, summary
from fcon_server.connections.sign_in_values import SideSignIn, is_sign_in_stored, read_side_values, side_sign_in
from fcon_server.connections.tokens import SignInFailed, SignInKit, WaitForSignIn, get_side_token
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


def _signed_in(test: _Test, signing_in: SideSignIn) -> SideValues:
    """A set side as the host is handed it once signed in through the token service: its values but the sign-in's, its token.

    A side whose sign-in failed, or must wait, is handed only why.
    """
    context = test.caller.context
    token = get_side_token(test.store, context, signing_in, test.kit)
    if isinstance(token, SignInFailed):
        return SideValues({}, sign_in_failed=token.message)
    if isinstance(token, WaitForSignIn):
        return SideValues({}, sign_in_failed=f"{MUST_WAIT}: test again in {int(token.wait.total_seconds())} s")
    schema = signing_in.schema
    worker_only = signing_in.declaration.worker_only()
    handed = task_values(test.store, context, test.connection, schema, test.key, signing_in.side, worker_only)
    sign_in = {"scheme": token.scheme, "origin": token.origin, "allow_http": test.kit.allow_http}
    return SideValues(handed.settings, {**handed.secrets, ACCESS_TOKEN: token.access_token}, sign_in)


def _same_client_id(test: _Test, signing_in: SideSignIn) -> bool:
    """Whether both sides sign in with one client id, compared in this trusted process (A14)."""
    context = test.caller.context
    with test.store.transaction(context) as tx:
        ids = [
            read_side_values(tx, context, replace(signing_in, side=side), test.key).parts.get("client_id")
            for side in SIDES
        ]
    return ids[0] is not None and ids[0] == ids[1]


def _is_signing_in_set(test: _Test, signing_in: SideSignIn, values: TaskValues) -> bool:
    """Whether a side that signs in is set: any value handed for it, or any of its sign-in's values stored (A14)."""
    if is_side_set(values.settings, values.secrets):
        return True
    with test.store.transaction(test.caller.context) as tx:
        return is_sign_in_stored(tx, signing_in)


def _sides(test: _Test, connector: dict[str, Any]) -> tuple[dict[str, SideValues], bool]:
    """What each side is handed, and whether to warn that writes are not separated from reads.

    A connection that signs in with OAuth2 signs each set side in first (`_signed_in`); its
    sign-in's fields are left out of what is read here, so none is warned about as left out.
    """
    schema = cast(dict[str, Any] | None, connector.get("settings_schema"))
    context = test.caller.context
    signing_in = side_sign_in(connector)
    worker_only = frozenset[str]() if signing_in is None else signing_in.declaration.worker_only()
    values = {
        side: task_values(test.store, context, test.connection, schema, test.key, side, worker_only) for side in SIDES
    }
    shared = shared_credentials(values["read"].secrets, values["write"].secrets)
    if signing_in is None:
        return {side: SideValues(each.settings, each.secrets) for side, each in values.items()}, shared
    each_side = {side: replace(signing_in, side=side) for side in SIDES}
    is_set = {side: _is_signing_in_set(test, each_side[side], each) for side, each in values.items()}
    sides = {side: _signed_in(test, each_side[side]) if is_set[side] else SideValues({}) for side in SIDES}
    return sides, shared or (all(is_set.values()) and _same_client_id(test, signing_in))


def _self_check(test: _Test, connector: dict[str, Any], package: str) -> ConnectionTestEnding:
    """The connector package's self-check, handed both sides' values; warned when they share credentials; logged."""
    context = test.caller.context
    sides, shared = _sides(test, connector)
    request = SelfCheckRequest(test.code.hosted.package, test.code.contract, package, test.connection, sides)
    host = start_host(test.code, test.setup)
    try:
        ending = run_self_check(host.process, request, test.time_limit_s)
    finally:
        host.close()
    if shared:
        warning = SAME_CLIENT_ID if side_sign_in(connector) is not None else SHARED_CREDENTIALS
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
    ending = _connectors_test(test, entries) if packaged is None else _self_check(test, *packaged)
    failed = None if ending.outcome == "ok" else ending.reason or "the test failed without a reason"
    record_test(store, caller, connection, failed, ending.lines)
    return ending
