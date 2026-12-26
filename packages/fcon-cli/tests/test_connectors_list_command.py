"""Tests of `fcon connectors list` (connector-packages, design decision 6).

It prints the connector packages the recorded code uses now, a block each: the package shown as
"Connector for <System>" with its version, its distribution's name and the flow packages that use
it, then a line each for its connections, flows, limits, reads, writes, streams and operations. With
none in use it says so. Everything is read from the catalog in the request's tenant.
"""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from connector_packages_kit import TILL_ITEM, shop

from fcon_server.catalog.recording import record
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)


@pytest.fixture
def store(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Store]:
    """An upgraded database of the test's own, named by FCON_DATABASE_URL; its store, to record with."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    yield Store(OneConnectionEach(empty_database_url, "fcon-test"), SystemClock(), new_id)


def recorder() -> Caller:
    return Caller(Context(request_tenant(), "system:test", "test-1"), Role.OPERATOR)


def test_the_list_prints_each_package_in_use_with_what_it_can_do(store: Store, fcon: Fcon) -> None:
    record(store, recorder(), shop())

    code, output = fcon("connectors", "list")

    assert code == 0
    assert output.splitlines() == [
        "Connector for Till 1.2 (fcon-connector-till), used by shop-flows 1.0",
        "  connection: shop-till",
        "  flows: shop-flows.prices-out",
        "  limits: 100 calls a minute",
        "  reads by: changes since a time",
        "  writes: safe to repeat because it updates by key; deletes applied",
        "  stream invoices: key invoice_id, read by changes since a time, by updated_at",
        "  operation prices: key sku, safe to repeat because it updates by key",
        "  operation stock: key sku, not said how it is safe to repeat",
    ]


def test_two_packages_in_use_are_apart_by_a_blank_line(store: Store, fcon: Fcon) -> None:
    record(store, recorder(), shop(package="shop-flows"))
    record(store, recorder(), shop(package="back-office", till={**TILL_ITEM, "version": "1.3"}))

    _, output = fcon("connectors", "list")

    blocks = output.split("\n\n")
    assert [block.splitlines()[0] for block in blocks] == [
        "Connector for Till 1.2 (fcon-connector-till), used by shop-flows 1.0",
        "Connector for Till 1.3 (fcon-connector-till), used by back-office 1.0",
    ]


def test_a_package_that_says_little_prints_what_it_lacks(store: Store, fcon: Fcon) -> None:
    record(store, recorder(), shop(till={"name": "fcon-connector-till", "version": "1.2"}))

    _, output = fcon("connectors", "list")

    assert output.splitlines()[1:6] == [
        "  connection: shop-till",
        "  flows: shop-flows.prices-out",
        "  limits: none given",
        "  reads by: not said",
        "  writes: nothing",
    ]


def test_a_general_stream_or_operation_prints_its_key_as_given_by_the_flow(store: Store, fcon: Fcon) -> None:
    general = {"key": None, "general": True, "needs": ["table", "key"]}
    till = TILL_ITEM | {
        "streams": [{"name": "table", "change": None} | general],
        "operations": [{"name": "upsert", "repeat_safe": "update_by_key"} | general],
    }
    record(store, recorder(), shop(till=till))

    _, output = fcon("connectors", "list")

    assert output.splitlines()[6:] == [
        "  stream table: key given by the flow, read by the flow's choice",
        "  operation upsert: key given by the flow, safe to repeat because it updates by key",
    ]


def test_an_operation_that_leaves_its_repeats_to_the_flow_says_so(store: Store, fcon: Fcon) -> None:
    records = {"name": "records", "key": None, "repeat_safe": None, "general": True, "needs": ["key", "repeat"]}
    till = {"name": "fcon-connector-till", "version": "1.2", "operations": [records]}
    record(store, recorder(), shop(till=till))

    _, output = fcon("connectors", "list")

    assert output.splitlines()[5:] == [
        "  writes: the flow says how a repeat does no harm; deletes not said",
        "  operation records: key given by the flow, the flow says how a repeat does no harm",
    ]


def test_with_none_in_use_it_says_so(store: Store, fcon: Fcon) -> None:
    record(store, recorder(), shop(till=None))

    assert fcon("connectors", "list") == (0, "no connector package is in use: none of the recorded code uses one.\n")
