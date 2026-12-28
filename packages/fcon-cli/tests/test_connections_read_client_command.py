"""`fcon connections` for a connection whose write side takes the read side's client (spec: sap-s4-cpi-connector; issue 218).

write-side-read-client design decisions 1, 2 and 4. "shop-flows" posts its sales through
"shop-erp", its read side set in full and its write side's addresses only (`read_client_kit`):
`clear-secret` clears the write side's own client secret, so it takes the read side's again, and
refuses any other secret through the error helper; `show` gives the write side's client id the
source "read side", its client secret "Set (the read side's)" or "Not set (the read side's is for
other addresses)", and its Sign-in line "same client as the read side".
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from read_client_kit import ERP, OTHER_TOKEN_URL, READ_CLIENT, WRITE_SECRET, given_erp, set_secret_value, set_value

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


def show_row(output: str, name: str) -> list[str]:
    """The cells of the row of `name` in `show`'s table, split on runs of two spaces or more."""
    line = next(each for each in output.splitlines() if each.startswith(f"{name} "))
    return [cell.strip() for cell in line.split("  ") if cell.strip()]


def test_show_gives_the_write_sides_client_id_the_read_side_as_its_source(store: Store, fcon: Fcon):
    _, output = fcon("connections", "show", ERP)

    assert show_row(output, "write.client_id")[1:3] == [READ_CLIENT, "read side"]


def test_show_gives_the_write_sides_client_secret_as_the_read_sides(store: Store, fcon: Fcon):
    _, output = fcon("connections", "show", ERP)

    assert show_row(output, "write.client-secret")[1] == "Set (the read side's)"


def test_show_gives_the_write_sides_client_secret_not_set_at_another_token_address(store: Store, fcon: Fcon):
    set_value(store, DEFAULT, "write.token_url", OTHER_TOKEN_URL)

    _, output = fcon("connections", "show", ERP)

    assert show_row(output, "write.client-secret")[1] == "Not set (the read side's is for other addresses)"


def test_show_says_the_write_side_signs_in_with_the_same_client(store: Store, fcon: Fcon):
    _, output = fcon("connections", "show", ERP)

    assert "Sign-in (write side): not signed in yet, same client as the read side" in output.splitlines()
