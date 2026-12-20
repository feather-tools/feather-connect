"""The Postgres connector package as a flow package's host finds it (spec: postgres-connector; ADR 0041; design decision 6).

The `fcon.connectors` entry point gives the package object, shown as "Connector for Postgres";
its connection's settings say what an operator sets for each side.
"""

import fcon_sdk as fc
from fcon_connector_postgres import PostgresSettings, package
from fcon_sdk.boundary.self_check import installed_package


def test_the_entry_point_gives_the_connector_for_postgres():
    found = installed_package("fcon-connector-postgres")

    assert (found, found.display_name) == (package, "Connector for Postgres")


def test_a_side_given_its_address_and_user_checks_the_certificate_and_keeps_its_changes_in_fcon_change():
    side = PostgresSettings.resolve(
        environment={"host": "db.example.test", "database": "shop", "user": "reader"},
        secrets={"password": "a-password"},
    ).values

    assert isinstance(side, PostgresSettings)
    assert (side.port, side.tls_mode, side.change_table) == (5432, "verify-full", "public.fcon_change")
    assert isinstance(side.password, fc.Secret) and side.password.reveal() == "a-password"
