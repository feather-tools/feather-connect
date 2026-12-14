"""A connection's test asked for on its page (run-actions, design decisions 3 and 4).

A request is queued only while a live worker hosts a package version that uses the connection,
and names that version; a connection has at most one open request, so a second press queues
none. While one is open the connection is shown as being tested. "shop-flows 1.0" is recorded in
a tenant of each test's own, its dataset reading through "erp-prices".
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from connections_kit import ERP, developer, operator, shop, viewer

from fcon_server.catalog.recording import record
from fcon_server.connections.refusals import NoSuchConnectionError
from fcon_server.connections.test_requests import NoLiveWorkerError, request_test
from fcon_server.connections.viewing import show_connection
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import NotAllowedError
from fcon_server.worker.heartbeats import Hosted, start_worker, stop_worker

pytestmark = pytest.mark.database

SHOP_FLOWS = Hosted("shop-flows", "1.0")


@dataclass(frozen=True)
class Request:
    connection: str
    package: str
    version: str
    state: str
    created_by: str


_REQUESTS = """
    SELECT connection, package, version, state, created_by FROM fcon.connection_test_request
    WHERE tenant_id = %(tenant_id)s ORDER BY created_at, id
"""


@pytest.fixture
def recorded(store: Store, tenant: Context) -> Context:
    record(store, developer(tenant), shop())
    return tenant


def requests(store: Store, tenant: Context) -> list[Request]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Request, _REQUESTS)


def test_a_request_names_the_package_version_a_live_worker_hosts(store: Store, recorded: Context):
    start_worker(store, recorded, "1.0", (Hosted("other", "2.0"), SHOP_FLOWS))

    assert request_test(store, operator(recorded), ERP) is True

    assert requests(store, recorded) == [Request(ERP, "shop-flows", "1.0", "queued", recorded.actor)]


def test_a_second_request_while_one_is_open_queues_none(store: Store, recorded: Context):
    start_worker(store, recorded, "1.0", (SHOP_FLOWS,))
    request_test(store, operator(recorded), ERP)

    assert request_test(store, operator(recorded), ERP) is False

    assert len(requests(store, recorded)) == 1


def test_with_no_worker_the_request_is_refused_and_nothing_queued(store: Store, recorded: Context):
    with pytest.raises(NoLiveWorkerError, match=f"no running worker hosts a package that uses {ERP}"):
        request_test(store, operator(recorded), ERP)

    assert requests(store, recorded) == []


def test_a_worker_gone_silent_is_no_live_worker(store: Store, recorded: Context, force_worker: Callable[..., None]):
    worker_id = start_worker(store, recorded, "1.0", (SHOP_FLOWS,))
    force_worker(recorded, worker_id, last_heard_at=datetime.now(UTC) - timedelta(minutes=5))

    with pytest.raises(NoLiveWorkerError):
        request_test(store, operator(recorded), ERP)


def test_a_stopped_worker_is_no_live_worker(store: Store, recorded: Context):
    stop_worker(store, recorded, start_worker(store, recorded, "1.0", (SHOP_FLOWS,)))

    with pytest.raises(NoLiveWorkerError):
        request_test(store, operator(recorded), ERP)


def test_a_worker_hosting_only_packages_that_do_not_use_it_is_no_live_worker(store: Store, recorded: Context):
    start_worker(store, recorded, "1.0", (Hosted("other-flows", "1.0"),))

    with pytest.raises(NoLiveWorkerError):
        request_test(store, operator(recorded), ERP)


def test_a_connection_the_code_does_not_name_is_not_found(store: Store, recorded: Context):
    start_worker(store, recorded, "1.0", (SHOP_FLOWS,))

    with pytest.raises(NoSuchConnectionError):
        request_test(store, operator(recorded), "erp-nowhere")


def test_a_viewer_may_not_ask_for_a_test(store: Store, recorded: Context):
    start_worker(store, recorded, "1.0", (SHOP_FLOWS,))

    with pytest.raises(NotAllowedError):
        request_test(store, viewer(recorded), ERP)


def test_a_connection_is_shown_as_being_tested_while_its_request_is_open(store: Store, recorded: Context):
    start_worker(store, recorded, "1.0", (SHOP_FLOWS,))
    assert show_connection(store, operator(recorded), ERP).is_testing is False

    request_test(store, operator(recorded), ERP)

    assert show_connection(store, operator(recorded), ERP).is_testing is True


def test_a_request_no_live_worker_can_run_is_closed_for_a_new_one_a_live_worker_can(store: Store, recorded: Context):
    """Version 1.0's last worker stopped while its test was open; a worker hosting 2.0, which also uses it, runs."""
    record(store, developer(recorded), shop("2.0"))
    old = start_worker(store, recorded, "1.0", (SHOP_FLOWS,))
    request_test(store, operator(recorded), ERP)
    stop_worker(store, recorded, old)
    start_worker(store, recorded, "1.0", (Hosted("shop-flows", "2.0"),))

    assert request_test(store, operator(recorded), ERP) is True

    assert [(each.version, each.state) for each in requests(store, recorded)] == [("1.0", "done"), ("2.0", "queued")]


def test_a_request_a_live_worker_can_still_run_is_kept(store: Store, recorded: Context):
    record(store, developer(recorded), shop("2.0"))
    start_worker(store, recorded, "1.0", (SHOP_FLOWS,))
    request_test(store, operator(recorded), ERP)
    start_worker(store, recorded, "1.0", (Hosted("shop-flows", "2.0"),))

    assert request_test(store, operator(recorded), ERP) is False

    assert [(each.version, each.state) for each in requests(store, recorded)] == [("1.0", "queued")]


def test_a_connection_is_not_shown_as_being_tested_once_no_live_worker_hosts_its_request_s_version(
    store: Store, recorded: Context
):
    worker_id = start_worker(store, recorded, "1.0", (SHOP_FLOWS,))
    request_test(store, operator(recorded), ERP)

    stop_worker(store, recorded, worker_id)

    assert show_connection(store, operator(recorded), ERP).is_testing is False
