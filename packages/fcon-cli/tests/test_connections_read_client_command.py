"""`fcon connections` for a connection whose write side takes the read side's client (spec: sap-s4-cpi-connector; issue 218).

write-side-read-client design decisions 1, 2 and 4. "shop-flows" posts its sales through
"shop-erp", its read side set in full and its write side's addresses only (`read_client_kit`):
`clear-secret` clears the write side's own client secret, so it takes the read side's again, and
refuses any other secret through the error helper.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from read_client_kit import ERP, WRITE_SECRET, given_erp, set_secret_value

from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

DEFAULT = Context("default", "system:test", "test-1")
REASON = "one client again"


@pytest.fixture
def store(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Store:
    """An upgraded database of the test's own where shop-flows 1.0 posts its sales through "shop-erp"."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    store = Store(OneConnectionEach(empty_database_url, "fcon-test"), SystemClock(), new_id)
    given_erp(store, DEFAULT)
    return store


def test_clear_secret_clears_the_write_sides_own_client_secret(store: Store, fcon: Fcon):
    set_secret_value(store, DEFAULT, "write.client-secret", WRITE_SECRET)

    code, output = fcon("connections", "clear-secret", ERP, "write.client-secret", "--reason", REASON)

    assert (code, f"cleared the secret write.client-secret of {ERP}." in output.splitlines()) == (0, True)


def test_clear_secret_refuses_the_read_sides_client_secret(store: Store, fcon: Fcon):
    code, output = fcon("connections", "clear-secret", ERP, "read.client-secret", "--reason", REASON)

    assert code == 2
    assert "only the write side's client secret can be cleared" in output
