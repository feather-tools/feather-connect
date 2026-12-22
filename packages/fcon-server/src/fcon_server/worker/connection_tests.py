"""A worker's run of the connection tests asked for on the pages (run-actions, design decision 3).

The supervisor, when it has room, claims the oldest request of its own tenant for a package
version it hosts: queued, or claimed by a worker whose lease ran out (`claim_test`, the store's
`connection_test_claim`). Never another tenant's: two tenants may hold the same package and
number with other code (package-switch, decision 2). It runs it on a thread of its own (`run_test_request`): the connector's
test through #105's `run_connection_test`, in a host of its own, as the person who asked (the
request's `created_by`, so the last test names them), with the worker's key for secrets. A test
that cannot run (no connector with a test, the package not using the connection) is recorded as
a failed test with its reason: an outcome, not a crash. Either way `record_test` logs one line
under `fcon.connections`. The request is then marked done at the version its claim gave it; one
claimed again meanwhile, its lease run out, is left to its new worker.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from uuid import UUID

from fcon_server.connections.changing import record_test
from fcon_server.connections.refusals import ConnectionRefusedError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.testing import run_connection_test
from fcon_server.hosting.process import AS_THE_WORKER, HostSetup
from fcon_server.hosting.session import TEST_TIME_LIMIT_S
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CONNECTION_TEST_REQUEST
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import HostedCode

log = logging.getLogger("fcon.worker")

# A test is stopped past its time limit; its host's start comes first. Past this, another worker claims it.
LEASE = timedelta(seconds=TEST_TIME_LIMIT_S + 60)


@dataclass(frozen=True)
class ClaimedTest:
    """A test request as its claim gives it: whose it is, the connection, the package version, who asked, its version."""

    tenant_id: str
    id: UUID
    connection: str
    package: str
    version: str
    created_by: str
    row_version: int

    @property
    def hosted(self) -> Hosted:
        """The package version that runs the test."""
        return Hosted(self.package, self.version)


def claim_test(store: Store, context: Context, hosted: Sequence[Hosted]) -> ClaimedTest | None:
    """The next test request of the worker's tenant (`context`'s) of a package version in `hosted`, claimed.

    None when there is none or the database is out of reach.
    """
    if not hosted:
        return None
    params = {
        "packages": [each.package for each in hosted],
        "versions": [each.version for each in hosted],
        "hosted_tenant": context.tenant_id,
        "claim_token": new_id(),
        "lease": LEASE,
        "now": store.clock.now(),
        "actor": context.actor,
    }
    try:
        with store.transaction(context) as tx:
            claimed = tx.fetch_across_tenants(ClaimedTest, "connection_test_claim", params)
    except StoreError as err:
        log.warning("a test's claim failed, tried again later: %s", err)
        return None
    return claimed[0] if claimed else None


def run_test_request(  # noqa: PLR0913  # the store and worker, the claim, the code, the key, how its host starts, http
    store: Store,
    context: Context,
    claimed: ClaimedTest,
    code: HostedCode,
    key: EncryptionKey | None,
    setup: HostSetup = AS_THE_WORKER,
    *,
    allow_http: bool = False,
) -> None:
    """Runs the claimed test as the person who asked, in a host started as `setup` says, records its outcome, and marks the request done.

    `allow_http` is the worker's FCON_SIGN_IN_ALLOW_HTTP, for a connection that signs in with OAuth2.

    A store error (the database out of reach, the request claimed again meanwhile) gives it up:
    its lease runs out and a worker claims it again, or its new worker ends it.
    """
    in_tenant = replace(context, tenant_id=claimed.tenant_id)
    asker = Caller(replace(in_tenant, actor=claimed.created_by), Role.OPERATOR)
    try:
        try:
            run_connection_test(store, asker, claimed.connection, code, key, setup=setup, allow_http=allow_http)
        except ConnectionRefusedError as cannot_run:
            record_test(store, asker, claimed.connection, str(cannot_run))
        with store.transaction(in_tenant) as tx:
            done = {"state": "done", "claim_token": None, "lease_ends_at": None}
            tx.update(CONNECTION_TEST_REQUEST, {"id": claimed.id}, done, claimed.row_version)
    except StoreError as err:
        log.warning("test request %s: given up: %s", claimed.id, err)
