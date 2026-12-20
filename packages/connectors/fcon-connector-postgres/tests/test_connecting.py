"""Connecting to a side's database: TLS by mode, timeouts, and a refusal said plainly (connector-postgres, design 3 and 6).

Spec: postgres-connector, "The connection uses TLS unless the operator turns it off". The repo's
Postgres container offers no TLS, so it stands for "a database without TLS".
"""

import logging
import ssl
import sys
from pathlib import Path

import pytest
from psycopg import sql

from fcon_connector_postgres import PostgresSettings, connecting
from fcon_connector_postgres.connecting import connected, connection_options, identifier
from fcon_connector_postgres.errors import Where
from fcon_sdk.changes import Fail, Retry

from .conftest import MakeContext, Shop


def _side(tls_mode: str) -> PostgresSettings:
    resolved = PostgresSettings.resolve(
        environment={"host": "db.example.test", "database": "shop", "user": "reader", "tls_mode": tls_mode},
        secrets={"password": "a-password"},
    ).values
    assert isinstance(resolved, PostgresSettings)
    return resolved


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps its authorities in a store, not a file")
def test_verify_full_checks_the_certificate_against_a_file_of_the_machines_authorities():
    options = connection_options(_side("verify-full"))

    assert {name: value for name, value in options.items() if name not in ("password", "sslrootcert")} == {
        "host": "db.example.test",
        "port": 5432,
        "dbname": "shop",
        "user": "reader",
        "sslmode": "verify-full",
        "connect_timeout": 10,
        "application_name": "fcon",
    }
    assert Path(str(options["sslrootcert"])).is_file()


def test_the_authorities_named_by_ssl_cert_file_come_first(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    bundle = tmp_path / "authorities.pem"
    bundle.write_text("")
    monkeypatch.setenv("SSL_CERT_FILE", str(bundle))

    assert connection_options(_side("verify-full"))["sslrootcert"] == str(bundle)


def test_a_machine_without_trusted_authorities_fails_before_connecting(monkeypatch: pytest.MonkeyPatch):
    nowhere = ssl.DefaultVerifyPaths(
        "/nowhere/cert.pem", "/nowhere", "SSL_CERT_FILE", "/nowhere/cert.pem", "SSL_CERT_DIR", "/nowhere"
    )
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: nowhere)
    monkeypatch.setattr(connecting, "SYSTEM_AUTHORITIES", ("/nowhere/ca-certificates.crt",))

    with pytest.raises(Fail) as failed:
        connection_options(_side("verify-full"))

    assert failed.value.reason == (
        "no trusted certificate authorities on this machine: install the system's CA certificates, "
        "or set SSL_CERT_FILE to a file of them, or set tls_mode to require"
    )


@pytest.mark.parametrize("tls_mode", ["require", "disable"])
def test_a_mode_without_the_check_names_no_authority(tls_mode: str):
    options = connection_options(_side(tls_mode))

    assert (options["sslmode"], "sslrootcert" in options) == (tls_mode, False)


def test_the_password_is_revealed_for_the_connection():
    assert connection_options(_side("require"))["password"] == "a-password"


@pytest.mark.database
def test_a_side_signs_in(shop: Shop, context: MakeContext):
    settings = shop.settings()

    with connected(context(settings), Where("read", settings, "orders")) as connection:
        assert connection.execute("SELECT 1").fetchone() == (1,)


@pytest.mark.database
def test_a_read_sides_connection_only_reads(shop: Shop, context: MakeContext):
    settings = shop.settings()
    shop.execute("CREATE TABLE orders (order_id int)")

    with (
        pytest.raises(Fail, match="read-only transaction"),
        connected(context(settings), Where("read", settings, "orders")) as connection,
    ):
        connection.execute(sql.SQL("INSERT INTO {} VALUES (1)").format(identifier(shop.table("orders"))))


@pytest.mark.database
@pytest.mark.parametrize("tls_mode", ["require", "verify-full"])
def test_a_database_without_tls_is_refused_when_tls_is_asked_for(shop: Shop, context: MakeContext, tls_mode: str):
    settings = shop.settings(tls_mode=tls_mode)

    with (
        pytest.raises(Fail, match="the database at .* offers no TLS"),
        connected(context(settings), Where("read", settings, "orders")),
    ):
        pass


@pytest.mark.database
def test_a_refused_sign_in_names_the_user_never_the_password(shop: Shop, context: MakeContext):
    settings = shop.settings(user="nobody_here", password="a-wrong-password")

    with pytest.raises(Fail) as refused, connected(context(settings), Where("read", settings, "orders")):
        pass

    assert "nobody_here" in refused.value.reason and "a-wrong-password" not in refused.value.reason


@pytest.mark.database
def test_a_database_that_cannot_be_reached_is_tried_again(shop: Shop, context: MakeContext, free_port: int):
    settings = shop.settings(host="127.0.0.1", port=str(free_port))

    with (
        pytest.raises(Retry, match="could not be reached"),
        connected(context(settings), Where("read", settings, "orders")),
    ):
        pass


@pytest.mark.database
def test_a_failed_call_logs_the_connection_the_table_and_postgress_message(
    shop: Shop, context: MakeContext, caplog: pytest.LogCaptureFixture
):
    settings = shop.settings()

    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(Fail),
        connected(context(settings), Where("read", settings, "orders")) as connection,
    ):
        connection.execute("SELECT * FROM missing_here")

    assert [record.getMessage() for record in caplog.records] == [
        f'Postgres at {settings.host}/{settings.database}, the table orders: relation "missing_here" does not exist'
    ]


@pytest.mark.database
def test_the_connection_is_closed_after_the_call(shop: Shop, context: MakeContext):
    settings = shop.settings()

    with connected(context(settings), Where("read", settings, "orders")) as connection:
        pass

    assert connection.closed
