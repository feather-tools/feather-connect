"""The upgrade that retires the developer role, against a real Postgres 18 (issue #190; ADR 0051).

Each test starts from a database upgraded by every file before
`20261225T1200Z_developers_become_operators.sql`, with users and tokens of two tenants, then
upgrades the rest. The rows are written with SQL: the code no longer gives the role.

The last tests are of a developer the version before writes after the rows were changed: they are
an operator wherever a role is read (design decision 5).
"""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from pages_kit import a_site, fact, page, row, signed_in, words
from psycopg.rows import dict_row

from fcon_server.store.clock import FixedClock
from fcon_server.store.migrate import MIGRATIONS, upgrade
from fcon_server.users.managing import list_users, set_role, show_user
from fcon_server.users.rights import Role
from fcon_server.users.tokens import NewToken, list_tokens, make_token, token_caller

pytestmark = pytest.mark.database

FILE = "20261225T1200Z_developers_become_operators.sql"
BEFORE = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
WHY = "the developer role is retired (#190)"
SECRETS = ("a-password-hash", "a-token-hash")


@pytest.fixture
def old_url(empty_database_url: str, tmp_path: Path) -> str:
    """A database from before the role was retired, with the tenants `default` and `other`."""
    folder = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS, folder, ignore=lambda _, names: [name for name in names if name >= FILE])
    upgrade(empty_database_url, FixedClock(BEFORE), directory=folder)
    with psycopg.connect(empty_database_url) as connection:
        connection.execute(
            """
            INSERT INTO fcon.tenant (tenant_id, kind, created_at, created_by, updated_at, updated_by, row_version)
            VALUES ('other', 'production', %(at)s, 'system:test', %(at)s, 'system:test', 1)
            """,
            {"at": BEFORE},
        )
    return empty_database_url


def add_user(url: str, tenant_id: str, name: str, role: str) -> UUID:
    """Adds a user, changed twice since it was made; gives its id."""
    user_id = uuid4()
    with psycopg.connect(url) as connection:
        connection.execute(
            """
            INSERT INTO fcon.user (tenant_id, id, name, role, state, password_hash, must_choose_password,
                created_at, created_by, updated_at, updated_by, row_version)
            VALUES (%s, %s, %s, %s, 'active', 'a-password-hash', false, %s, 'system:test', %s, 'system:test', 3)
            """,
            [tenant_id, user_id, name, role, BEFORE, BEFORE],
        )
    return user_id


def add_token(url: str, tenant_id: str, name: str, role: str) -> UUID:
    """Adds a token of no user, as one made before tokens had users; gives its id."""
    token_id = uuid4()
    with psycopg.connect(url) as connection:
        connection.execute(
            """
            INSERT INTO fcon.api_token (tenant_id, id, name, role, is_personal_data_allowed, token_hash, expires_at,
                created_at, created_by, updated_at, updated_by, row_version)
            VALUES (%s, %s, %s, %s, false, 'a-token-hash', '2099-01-01Z', %s, 'system:test', %s, 'system:test', 3)
            """,
            [tenant_id, token_id, name, role, BEFORE, BEFORE],
        )
    return token_id


def rows(url: str, query: str) -> list[dict[str, Any]]:
    """The query's rows, times in UTC as the upgrade writes them."""
    with psycopg.connect(url, options="-c TimeZone=UTC") as connection:
        return connection.cursor(row_factory=dict_row).execute(query.encode()).fetchall()


def kept(url: str, table: str) -> list[dict[str, Any]]:
    """The table's rows by tenant, each as the audit log would hold it but for its hash."""
    return [each["kept"] for each in rows(url, KEPT[table])]


KEPT = {
    "fcon.user": "SELECT to_jsonb(u) AS kept FROM fcon.user u ORDER BY tenant_id",
    "fcon.api_token": "SELECT to_jsonb(t) AS kept FROM fcon.api_token t ORDER BY tenant_id",
}
ADDERS = {"fcon.user": add_user, "fcon.api_token": add_token}
HASHES = {"fcon.user": "password_hash", "fcon.api_token": "token_hash"}


@pytest.mark.parametrize("table", ["fcon.user", "fcon.api_token"])
def test_a_developer_of_any_tenant_becomes_an_operator(old_url: str, table: str):
    for tenant_id in ("default", "other"):
        ADDERS[table](old_url, tenant_id, "dee", "developer")

    upgrade(old_url, FixedClock(NOW))

    said = [
        (each["tenant_id"], each["role"], each["row_version"], each["updated_at"], each["updated_by"])
        for each in kept(old_url, table)
    ]
    assert said == [
        (tenant_id, "operator", 4, "2026-12-26T09:00:00+00:00", "system:migration")
        for tenant_id in ("default", "other")
    ]


@pytest.mark.parametrize(
    ("table", "role"),
    [
        ("fcon.user", "viewer"),
        ("fcon.user", "operator"),
        ("fcon.user", "administrator"),
        ("fcon.api_token", "viewer"),
        ("fcon.api_token", "operator"),
    ],
)
def test_any_other_role_is_left_as_it_is(old_url: str, table: str, role: str):
    ADDERS[table](old_url, "default", "dee", role)
    before = kept(old_url, table)

    upgrade(old_url, FixedClock(NOW))

    assert (kept(old_url, table), rows(old_url, "SELECT * FROM fcon.audit")) == (before, [])


@pytest.mark.parametrize("table", ["fcon.user", "fcon.api_token"])
def test_each_change_is_audited_in_its_tenant_as_the_store_writes_one(old_url: str, table: str):
    ids = {tenant_id: ADDERS[table](old_url, tenant_id, "dee", "developer") for tenant_id in ("default", "other")}
    before = kept(old_url, table)

    upgrade(old_url, FixedClock(NOW))

    after = kept(old_url, table)
    records = rows(old_url, "SELECT * FROM fcon.audit ORDER BY tenant_id")
    for each in (*before, *after):
        del each[HASHES[table]]
    assert [{name: value for name, value in record.items() if name != "id"} for record in records] == [
        {
            "tenant_id": was["tenant_id"],
            "created_at": NOW,
            "created_by": "system:migration",
            "request_id": "migration",
            "table_name": table,
            "action": "update",
            "row_key": str(ids[was["tenant_id"]]),
            "before": was,
            "after": now,
            "reason": WHY,
        }
        for was, now in zip(before, after, strict=True)
    ]
    assert [record["id"].version for record in records] == [7, 7]


def test_no_audit_record_holds_a_hash(old_url: str):
    add_user(old_url, "default", "dee", "developer")
    add_token(old_url, "default", "dee-laptop", "developer")

    upgrade(old_url, FixedClock(NOW))

    log = str(rows(old_url, "SELECT audit::text AS record FROM fcon.audit AS audit"))
    assert [secret for secret in (*SECRETS, *HASHES.values()) if secret in log] == []


def test_a_new_database_has_no_audit_record_of_it(empty_database_url: str):
    upgrade(empty_database_url, FixedClock(NOW))

    assert rows(empty_database_url, "SELECT * FROM fcon.audit") == []


def test_the_audit_log_shows_an_administrator_each_change(old_url: str):
    add_user(old_url, "default", "dee", "developer")
    add_token(old_url, "default", "dee-laptop", "developer")

    site = a_site(old_url)
    set_role(site.store, site.as_role(Role.ADMINISTRATOR), "ann", Role.ADMINISTRATOR)

    with signed_in(site, "ann") as client:
        listed = page(client, "/audit?name=system:migration")
        shown = [
            page(client, str(link["href"]))
            for item in ("dee", "dee-laptop")
            for link in page(client, f"/audit?name=system:migration&item={item}").select("tbody a")
        ]

    assert sorted(words(line, "td")[1:4] for line in listed.select("tbody tr")) == [  # type: ignore[arg-type]
        ["changed", "API token dee-laptop", WHY],
        ["changed", "user dee", WHY],
    ]
    assert [(fact(each, "Who"), fact(each, "Reason"), row(each, "role")) for each in shown] == [
        ("system:migration", WHY, ["role", "developer", "operator"])
    ] * 2
    assert [len(each.select("tbody tr")) for each in shown] == [1, 1]


# -- a developer written after the rows were changed --------------------------------------------


def make_developers(url: str) -> None:
    """Gives olive and every token the retired role, as the version before still may."""
    with psycopg.connect(url) as connection:
        connection.execute("UPDATE fcon.user SET role = 'developer' WHERE name = 'olive'")
        connection.execute("UPDATE fcon.api_token SET role = 'developer'")


def test_a_developer_still_kept_signs_in_as_an_operator(empty_database_url: str):
    site = a_site(empty_database_url)
    make_developers(site.url)

    with signed_in(site, "olive") as client:
        answers = [client.get(path).status_code for path in ("/flows", "/users")]

    assert answers == [200, 403]


def test_a_developer_still_kept_is_listed_as_an_operator(empty_database_url: str):
    site = a_site(empty_database_url)
    make_developers(site.url)
    admin = site.as_role(Role.ADMINISTRATOR)

    listed = {user.name: user.role for user in list_users(site.store, admin)}

    assert (listed["olive"], show_user(site.store, admin, "olive").role) == (Role.OPERATOR, Role.OPERATOR)


def test_a_token_still_kept_as_a_developer_s_acts_as_an_operator_s(empty_database_url: str):
    site = a_site(empty_database_url)
    admin = site.as_role(Role.ADMINISTRATOR)
    token = make_token(site.store, admin, NewToken("ci", "olive", Role.OPERATOR)).token
    make_developers(site.url)

    caller = token_caller(site.store, site.context, token)

    assert caller is not None and caller.role is Role.OPERATOR
    assert [each.role for each in list_tokens(site.store, admin)] == [Role.OPERATOR]


def test_a_developer_still_kept_may_have_a_publishing_token(empty_database_url: str):
    site = a_site(empty_database_url)
    make_developers(site.url)

    made = make_token(
        site.store, site.as_role(Role.ADMINISTRATOR), NewToken("ci", "olive", Role.OPERATOR, may_only_publish=True)
    )

    assert made.role is Role.OPERATOR
