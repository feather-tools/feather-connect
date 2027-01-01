"""Testing a connection (connection-secrets decision 6): its connector's `test`, run in a package host.

The package version's first entry that uses the connection and whose connector has a test
(datasets, then routes, by name) is tested with the connection's values; the outcome is recorded
as the connection's last test. The package's dataset `notes` reads through `erp-prices` with no
test, `prices` through it with one that accepts one key; its route `a-route` writes through it
too, with a test that always fails; its dataset `stock` reads through `erp-stock`, with no test.
Its dataset `sales` is read from a table of stores (#94), each row through its own connection,
`store-01` and `store-02`, with a test that fails naming its store's address.
"""

import logging
from collections.abc import Callable
from dataclasses import replace

import pytest
from connections_kit import KEY_TEXT, REASON

from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.refusals import NoTestError, NotUsedByPackageError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.testing import run_connection_test
from fcon_server.connections.viewing import show_connection
from fcon_server.hosting.session import ConnectionTestEnding
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role
from fcon_server.worker.hosts import HostedCode

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
ACCEPTED = "k3y-0f-the-trial"
REFUSED = "wr0ng-key-0f-the-trial"

PACKAGE = """
import time

import fcon_sdk as fc
from fcon_sdk.testing import MemorySource


class ErpSettings(fc.Settings):
    base_address: str = "https://erp.example.test/api"
    api_key: fc.Secret = fc.Secret("erp-api-key")


class Notes(MemorySource):
    connection = "erp-prices"
    settings = ErpSettings


class Prices(MemorySource):
    connection = "erp-prices"
    settings = ErpSettings

    def test(self, ctx):
        if ctx.settings.base_address.endswith("/slow"):
            time.sleep(30)
        if ctx.settings.api_key.reveal() != %(accepted)r:
            raise fc.Fail("the ERP refused the key " + ctx.settings.api_key.reveal())


class Stock(MemorySource):
    connection = "erp-stock"


class Erp(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"
    connection = "erp-prices"
    settings = ErpSettings

    def write(self, ctx, block):
        return fc.Outcomes.all_applied(block)

    def test(self, ctx):
        raise fc.Fail("the route's destination was tested")


notes = fc.Dataset("notes", source=Notes([], key="id"), key="id", change=fc.Full())
prices = fc.Dataset("prices", source=Prices([], key="id"), key="id", change=fc.Full())
prices_flow = fc.Flow("prices-copy", prices, to=[Erp("a-route")])
stock = fc.Dataset("stock", source=Stock([], key="id"), key="id", change=fc.Full())


class StoreSettings(fc.Settings):
    base_address: str = "https://store.example.test/api"


class StoreSystem(MemorySource):
    settings = StoreSettings

    def test(self, ctx):
        raise fc.Fail("tested " + ctx.settings.base_address)


def store_system(connection):
    source = StoreSystem([], key="id")
    source.connection = connection
    return source


stores = fc.Slices(
    "store",
    [fc.Slice("store-01", source=store_system("store-01")), fc.Slice("store-02", source=store_system("store-02"))],
)
sales = fc.Dataset("sales", source=stores, key="id", change=fc.Full())
"""


@pytest.fixture
def code(record_package: Callable[[str], HostedCode]) -> HostedCode:
    return record_package(PACKAGE % {"accepted": ACCEPTED})


def operator(tenant: Context) -> Caller:
    return Caller(replace(tenant, reason=REASON), Role.OPERATOR)


def with_key(store: Store, tenant: Context, value: str) -> None:
    set_secret(store, operator(tenant), Target("erp-prices", "erp-api-key"), value, key=KEY)


def test_the_first_dataset_whose_connector_has_a_test_is_tested(store: Store, tenant: Context, code: HostedCode):
    with_key(store, tenant, ACCEPTED)

    assert run_connection_test(store, operator(tenant), "erp-prices", code, KEY) == ConnectionTestEnding("ok")


def test_a_failed_test_gives_its_reason_masked(store: Store, tenant: Context, code: HostedCode):
    with_key(store, tenant, REFUSED)

    ending = run_connection_test(store, operator(tenant), "erp-prices", code, KEY)

    assert ending == ConnectionTestEnding("failed", "the ERP refused the key ****")


def test_the_outcome_is_the_connections_last_test(store: Store, tenant: Context, code: HostedCode):
    with_key(store, tenant, REFUSED)

    run_connection_test(store, operator(tenant), "erp-prices", code, KEY)

    last = show_connection(store, operator(tenant), "erp-prices").last_test
    assert last is not None and (last.is_ok, last.reason) == (False, "the ERP refused the key ****")


def test_a_test_with_no_answer_within_the_time_limit_fails(store: Store, tenant: Context, code: HostedCode):
    with_key(store, tenant, ACCEPTED)
    set_setting(store, operator(tenant), Target("erp-prices", "base_address"), "https://erp.example.test/slow")

    ending = run_connection_test(store, operator(tenant), "erp-prices", code, KEY, time_limit_s=0.5)

    assert ending == ConnectionTestEnding("failed", "no answer within 0.5 s")


def test_a_stores_connection_tests_its_rows_source_with_its_values(store: Store, tenant: Context, code: HostedCode):
    set_setting(store, operator(tenant), Target("store-02", "base_address"), "https://store-02.example.test/api")

    ending = run_connection_test(store, operator(tenant), "store-02", code, KEY)

    assert ending == ConnectionTestEnding("failed", "tested https://store-02.example.test/api")


def test_a_connection_no_connector_of_which_has_a_test_is_refused(store: Store, tenant: Context, code: HostedCode):
    with pytest.raises(NoTestError, match="no connector of the package that uses erp-stock has a test"):
        run_connection_test(store, operator(tenant), "erp-stock", code, KEY)


def test_a_connection_the_package_does_not_use_is_refused(store: Store, tenant: Context, code: HostedCode):
    with pytest.raises(
        NotUsedByPackageError, match=f"no dataset or route of {code.hosted.package} 1.0 uses erp-orders"
    ):
        run_connection_test(store, operator(tenant), "erp-orders", code, KEY)


def test_a_viewer_may_not_test_a_connection(store: Store, tenant: Context, code: HostedCode):
    with pytest.raises(NotAllowedError):
        run_connection_test(store, Caller(tenant, Role.VIEWER), "erp-prices", code, KEY)


def test_the_tests_log_line_says_its_outcome_never_the_secret(
    store: Store, tenant: Context, code: HostedCode, caplog: pytest.LogCaptureFixture
):
    with_key(store, tenant, REFUSED)
    caplog.set_level(logging.INFO)

    run_connection_test(store, operator(tenant), "erp-prices", code, KEY)

    assert [record.getMessage() for record in caplog.records if record.name == "fcon.connections"][-1].endswith(
        "tested erp-prices: failed"
    )
    assert REFUSED not in caplog.text
