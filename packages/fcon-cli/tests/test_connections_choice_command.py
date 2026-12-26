"""`fcon connections` for a side whose operator chooses how it signs in, one value at a time (spec: sign-in-choice).

`show` says for each side where its sign-in stands; `set` and `clear` refuse a plain http address
for a side that signs in, unless FCON_SIGN_IN_ALLOW_HTTP is true.
"""

import io
import sys
from collections.abc import Callable
from pathlib import Path

import psycopg
import pytest
from choice_kit import ADDRESS, SHOP_API, SHOP_KEY, shop_api
from connections_kit import KEY_TEXT

from fcon_server.catalog.recording import record
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

REASON = ("--reason", "first setup")


@pytest.fixture(autouse=True)
def recorded(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A database of the test's own where shop-flows 1.0 is recorded, the settings of the command line pointing at it."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    monkeypatch.setenv("FCON_ENCRYPTION_KEY", KEY_TEXT)
    monkeypatch.delenv("FCON_SIGN_IN_ALLOW_HTTP", raising=False)
    store = Store(OneConnectionEach(empty_database_url, "fcon-test"), SystemClock(), new_id)
    record(store, Caller(Context("default", "system:test", "test-1"), Role.OPERATOR), shop_api())


def sign_in_lines(fcon: Fcon) -> list[str]:
    return [line for line in fcon("connections", "show", SHOP_API)[1].splitlines() if line.startswith("Sign-in")]


def test_show_says_where_each_side_stands_as_its_values_are_set(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    fcon("connections", "set", SHOP_API, "read.sign_in", "api_key", *REASON)
    fcon("connections", "set", SHOP_API, "read.base_url", ADDRESS, *REASON)
    lacking = sign_in_lines(fcon)

    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{SHOP_KEY}\n"))
    fcon("connections", "set-secret", SHOP_API, "read.api-key", *REASON)

    assert (lacking, sign_in_lines(fcon)) == (
        ["Sign-in (read side): the API key isn't set", "Sign-in (write side): not chosen yet"],
        ["Sign-in (read side): ready", "Sign-in (write side): not chosen yet"],
    )


def test_show_says_a_key_set_for_another_address_must_be_set_again(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, empty_database_url: str
):
    fcon("connections", "set", SHOP_API, "read.sign_in", "api_key", *REASON)
    fcon("connections", "set", SHOP_API, "read.base_url", ADDRESS, *REASON)
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{SHOP_KEY}\n"))
    fcon("connections", "set-secret", SHOP_API, "read.api-key", *REASON)
    with psycopg.connect(empty_database_url) as connection:  # past the edits, which clear the key
        connection.execute("UPDATE fcon.connection_secret SET addresses_fingerprint = 'another'")

    assert sign_in_lines(fcon)[0] == "Sign-in (read side): the API key must be set again: its address changed"


def test_a_plain_http_address_is_a_problem_for_a_side_that_signs_in(fcon: Fcon):
    fcon("connections", "set", SHOP_API, "read.sign_in", "api_key", *REASON)

    code, output = fcon("connections", "set", SHOP_API, "read.base_url", "http://127.0.0.1:8000", *REASON)

    assert (code != 0, "the address must start with https" in output) == (True, True)


def test_the_development_setting_lets_a_side_take_and_clear_values_at_a_plain_http_address(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FCON_SIGN_IN_ALLOW_HTTP", "true")
    fcon("connections", "set", SHOP_API, "read.sign_in", "api_key", *REASON)
    fcon("connections", "set", SHOP_API, "read.base_url", "http://127.0.0.1:8000", *REASON)
    fcon("connections", "set", SHOP_API, "read.header", "X-Key", *REASON)

    code, output = fcon("connections", "clear", SHOP_API, "read.header", *REASON)

    assert (code, "cleared the read.header" in output) == (0, True)


def test_a_side_that_signs_in_with_oauth2_says_so_in_the_pages_words(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    values = {"sign_in": "client_details", "base_url": ADDRESS, "token_url": "https://login.shop.example/token"}
    for name, value in {**values, "client_id": "feather"}.items():
        fcon("connections", "set", SHOP_API, f"read.{name}", value, *REASON)
    monkeypatch.setattr(sys, "stdin", io.StringIO("cl13nt-s3cr3t\n"))
    fcon("connections", "set-secret", SHOP_API, "read.client-secret", *REASON)

    assert sign_in_lines(fcon)[0] == "Sign-in (read side): not signed in yet"
