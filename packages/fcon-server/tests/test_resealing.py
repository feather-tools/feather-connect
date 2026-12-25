"""Sealing every stored secret again under a new key (spec: secrets-key; reseal-secrets design decisions 2 to 5).

Each test keeps values under the old key, then reseals with the new one, the old one as previous.
A run covers every tenant, so each test starts with the three tables that hold sealed values empty.
Every key and secret here is made by the tests.
"""

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.rows import dict_row

from fcon_server import resealing
from fcon_server.connections.refusals import NoEncryptionKeyError
from fcon_server.connections.sealing import EncryptionKey, Place, new_key_text
from fcon_server.connections.tokens import REFRESH_HASH, access_place, refresh_place
from fcon_server.registry.administration import NewIndex, add_index, indexes_to_ask
from fcon_server.resealing import KEY_ID_COLUMNS, Resealed, reseal
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CONNECTION_SECRET, CONNECTION_TOKEN
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

OLD_TEXT, NEW_TEXT = new_key_text(), new_key_text()
OLD = EncryptionKey(OLD_TEXT)
KEY = EncryptionKey(NEW_TEXT, OLD_TEXT)  # as the server runs while the key is changed
ONLY_NEW = EncryptionKey(NEW_TEXT)  # as it runs once the previous key is removed
LOST = EncryptionKey(new_key_text())
ERP = "erp-prices"
API_KEY = "erp-api-key"
VALUE = "k3y-0f-the-trial"
POS = "shop-pos"
ACCESS, PASTED, ROTATED = "acc3ss-t0k3n", "p4st3d-r3fr3sh", "r0tat3d-r3fr3sh"
INDEX = "https://packages.example.com/simple/"
PASSWORD = "1nd3x-passw0rd"

type Rows = Callable[..., list[dict[str, Any]]]


@pytest.fixture
def rows(database_url: str) -> Rows:
    """Runs one statement on the test database outside the store, giving its rows."""

    def run(query: str, *params: object) -> list[dict[str, Any]]:
        with psycopg.connect(database_url, autocommit=True) as connection:
            cursor = connection.cursor(row_factory=dict_row)
            cursor.execute(query, params)  # pyright: ignore[reportArgumentType, reportCallIssue] - the test's own SQL
            return cursor.fetchall() if cursor.description else []

    return run


@pytest.fixture(autouse=True)
def nothing_sealed(rows: Rows) -> None:
    """No sealed value of another test: a run finds every tenant's."""
    for table in KEY_ID_COLUMNS:
        rows(f"DELETE FROM fcon.{table}")  # noqa: S608  # the tables' own names


def wait_until(condition: Callable[[], bool], within_s: float = 10) -> None:
    """Looks every 20 ms until `condition` holds; fails the test when it does not in time."""
    ends = time.monotonic() + within_s
    while not condition():
        assert time.monotonic() < ends, "it never happened"
        time.sleep(0.02)


def admin(context: Context, reason: str | None = None) -> Caller:
    return Caller(replace(context, actor="system:fcon-secrets", reason=reason), Role.ADMINISTRATOR)


def keep_secret(
    store: Store, context: Context, name: str = API_KEY, value: str = VALUE, key: EncryptionKey = OLD, of: str = ERP
) -> UUID:
    """Keeps a connection's secret sealed under `key`; gives its row's id."""
    values = {"connection": of, "secret": name, "key_id": key.key_id}
    sealed = key.seal(value, Place(context.tenant_id, of, name))
    with store.transaction(context) as tx:
        return UUID(str(tx.insert(CONNECTION_SECRET, {**values, "sealed": sealed})["id"]))


def keep_tokens(store: Store, context: Context, side: str = "read", **columns: Any) -> UUID:
    """Keeps a side's token row of `POS` with `columns`; gives its id."""
    with store.transaction(context) as tx:
        return UUID(str(tx.insert(CONNECTION_TOKEN, {"connection": POS, "side": side, **columns})["id"]))


def access(context: Context, key: EncryptionKey = OLD) -> dict[str, Any]:
    """The columns of an access token sealed under `key`."""
    sealed = key.seal(ACCESS, access_place(context.tenant_id, POS, "read"))
    expires = "2027-01-01T00:00:00Z"
    return {"token_id": new_id(), "access_sealed": sealed, "access_key_id": key.key_id, "expires_at": expires}


def refresh(context: Context, key: EncryptionKey = OLD) -> dict[str, Any]:
    """The columns of a refresh token the system gave, sealed under `key`, without its hash."""
    sealed = key.seal(ROTATED, refresh_place(context.tenant_id, POS, "read"))
    return {"refresh_sealed": sealed, "refresh_key_id": key.key_id}


def hash_of(value: str, key: EncryptionKey = OLD) -> dict[str, Any]:
    """The columns of a refresh token's keyed hash under `key`."""
    return {"refresh_hash": key.keyed_hash(value, REFRESH_HASH), "refresh_hash_key_id": key.key_id}


def row_of(rows: Rows, table: str, row_id: UUID) -> dict[str, Any]:
    [row] = rows(f"SELECT * FROM fcon.{table} WHERE id = %s", row_id)  # noqa: S608  # the test's own
    return row


def secret_now(rows: Rows, context: Context, row_id: UUID, key: EncryptionKey = ONLY_NEW) -> str:
    """The secret's value, opened with the new key alone."""
    row = row_of(rows, "connection_secret", row_id)
    return key.open(bytes(row["sealed"]), row["key_id"], Place(context.tenant_id, row["connection"], row["secret"]))


def audited(rows: Rows, context: Context) -> list[dict[str, Any]]:
    """The tenant's audit records of runs."""
    return rows(
        "SELECT * FROM fcon.audit WHERE tenant_id = %s AND table_name = 'fcon.encryption_key' ORDER BY id",
        context.tenant_id,
    )


# -- what is covered -----------------------------------------------------------------------------


def test_every_column_of_the_schema_that_names_a_key_is_covered(rows: Rows):
    found = rows(
        "SELECT table_name, column_name FROM information_schema.columns"
        " WHERE table_schema = 'fcon' AND column_name LIKE '%%key_id'"
    )

    assert {(row["table_name"], row["column_name"]) for row in found} == {
        (table, column) for table, columns in KEY_ID_COLUMNS.items() for column in columns
    }


def test_a_connections_secret_opens_with_the_new_key_alone(store: Store, tenant: Context, rows: Rows):
    secret = keep_secret(store, tenant)

    assert reseal(store, admin(tenant), KEY) == Resealed(1, (), 0)
    assert secret_now(rows, tenant, secret) == VALUE


def test_a_package_indexs_password_opens_with_the_new_key_alone(store: Store, tenant: Context):
    add_index(store, admin(tenant), NewIndex(INDEX, "team", PASSWORD), OLD)

    assert reseal(store, admin(tenant), KEY).count == 1

    with store.transaction(tenant) as tx:
        assert [index.password for index in indexes_to_ask(tx, ONLY_NEW)] == [PASSWORD]


def test_a_sides_tokens_open_with_the_new_key_alone(store: Store, tenant: Context, rows: Rows):
    side = keep_tokens(store, tenant, **access(tenant), **refresh(tenant), **hash_of(ROTATED))

    assert reseal(store, admin(tenant), KEY) == Resealed(2, (), 0)

    row = row_of(rows, "connection_token", side)
    opened = [
        ONLY_NEW.open(bytes(row["access_sealed"]), row["access_key_id"], access_place(tenant.tenant_id, POS, "read")),
        ONLY_NEW.open(
            bytes(row["refresh_sealed"]), row["refresh_key_id"], refresh_place(tenant.tenant_id, POS, "read")
        ),
    ]
    assert opened == [ACCESS, ROTATED]
    assert row["refresh_hash"] == ONLY_NEW.keyed_hash(ROTATED, REFRESH_HASH)


def test_every_tenants_secrets_are_sealed_again_each_audited_in_its_own(
    store: Store, new_tenant: Callable[[], Context], rows: Rows
):
    mine, theirs = new_tenant(), new_tenant()
    keep_secret(store, mine)
    first = keep_secret(store, theirs)
    keep_secret(store, theirs, "erp-client-secret")

    assert reseal(store, admin(mine), KEY).count == 3

    assert secret_now(rows, theirs, first) == VALUE
    assert [record["after"]["secrets_sealed_again"] for each in (mine, theirs) for record in audited(rows, each)] == [
        1,
        2,
    ]


# -- what stays as it was ------------------------------------------------------------------------


def test_a_moved_row_keeps_its_version_and_who_changed_it_and_when(store: Store, tenant: Context, rows: Rows):
    ids = {
        "connection_secret": keep_secret(store, tenant),
        "connection_token": keep_tokens(store, tenant, **access(tenant)),
    }
    add_index(store, admin(tenant), NewIndex(INDEX, "team", PASSWORD), OLD)
    ids["package_index"] = rows("SELECT id FROM fcon.package_index")[0]["id"]
    kept = ("row_version", "updated_at", "updated_by")
    before = {table: [row_of(rows, table, row_id)[column] for column in kept] for table, row_id in ids.items()}

    reseal(store, admin(tenant), KEY)

    assert {table: [row_of(rows, table, row_id)[column] for column in kept] for table, row_id in ids.items()} == before


def test_a_value_under_the_new_key_already_is_left_alone(store: Store, tenant: Context, rows: Rows):
    secret = keep_secret(store, tenant, key=KEY)
    before = row_of(rows, "connection_secret", secret)

    assert reseal(store, admin(tenant), KEY) == Resealed(0, (), 0)
    assert row_of(rows, "connection_secret", secret) == before


# -- while the server and the workers run --------------------------------------------------------


def before_each_move(monkeypatch: pytest.MonkeyPatch, kind: str, act: Callable[[], object]) -> None:
    """Has `act` run after the run listed its rows and before it moves one of `kind`."""
    moves = dict(resealing._MOVES)  # pyright: ignore[reportPrivateUsage] - the moment between the two reads

    def acted(tx: Any, row_id: UUID, key: EncryptionKey) -> Any:
        act()
        return moves[kind](tx, row_id, key)

    monkeypatch.setattr(resealing, "_MOVES", {**moves, kind: acted})


def replace_secret(rows: Rows, context: Context, row_id: UUID, value: str, key: EncryptionKey) -> None:
    """An operator's new value of the secret, sealed under `key`."""
    sealed = key.seal(value, Place(context.tenant_id, ERP, API_KEY))
    rows("UPDATE fcon.connection_secret SET sealed = %s, key_id = %s WHERE id = %s", sealed, key.key_id, row_id)


@pytest.mark.parametrize("sealed_under", [KEY, OLD], ids=["a server with the new key", "one with the old key"])
def test_a_secret_replaced_meanwhile_keeps_its_new_value(
    store: Store, tenant: Context, rows: Rows, monkeypatch: pytest.MonkeyPatch, sealed_under: EncryptionKey
):
    secret = keep_secret(store, tenant)
    before_each_move(
        monkeypatch, "connection_secret", lambda: replace_secret(rows, tenant, secret, "n3w-value", sealed_under)
    )

    reseal(store, admin(tenant), KEY)

    assert secret_now(rows, tenant, secret) == "n3w-value"


def test_a_change_not_yet_committed_is_waited_for_and_kept(
    store: Store, tenant: Context, rows: Rows, database_url: str
):
    """The operator's change holds the row's lock when the move reaches it."""
    secret = keep_secret(store, tenant)
    sealed = KEY.seal("n3w-value", Place(tenant.tenant_id, ERP, API_KEY))
    waiting = "SELECT 1 FROM pg_locks WHERE NOT granted AND pid <> pg_backend_pid()"
    waiting += " AND pid IN (SELECT pid FROM pg_stat_activity WHERE datname = current_database())"
    with ThreadPoolExecutor(1) as another, psycopg.connect(database_url) as operator:
        operator.execute(
            "UPDATE fcon.connection_secret SET sealed = %s, key_id = %s WHERE id = %s", (sealed, KEY.key_id, secret)
        )
        run = another.submit(reseal, store, admin(tenant), KEY)
        wait_until(lambda: bool(rows(waiting)))
        operator.commit()

        assert run.result(timeout=10) == Resealed(0, (), 0)

    assert secret_now(rows, tenant, secret) == "n3w-value"


@pytest.mark.parametrize("kind", KEY_ID_COLUMNS)
def test_a_row_removed_meanwhile_is_passed_over(
    store: Store, tenant: Context, rows: Rows, monkeypatch: pytest.MonkeyPatch, kind: str
):
    keep_secret(store, tenant)
    keep_tokens(store, tenant, **access(tenant))
    add_index(store, admin(tenant), NewIndex(INDEX, "team", PASSWORD), OLD)
    before_each_move(monkeypatch, kind, lambda: rows(f"DELETE FROM fcon.{kind}"))  # noqa: S608

    assert reseal(store, admin(tenant), KEY) == Resealed(2, (), 0)


def before_the_last_look(monkeypatch: pytest.MonkeyPatch, act: Callable[[], object]) -> None:
    """Has `act` run once every row was moved, before the rows are listed again."""
    look = resealing._under_another_key  # pyright: ignore[reportPrivateUsage] - the moment before the last look
    looks: list[int] = []

    def acted(*args: Any) -> Any:
        looks.append(1)
        if len(looks) == 2:
            act()
        return look(*args)

    monkeypatch.setattr(resealing, "_under_another_key", acted)


def test_a_secret_sealed_under_the_old_key_after_its_move_keeps_the_previous_key_needed(
    store: Store, tenant: Context, rows: Rows, monkeypatch: pytest.MonkeyPatch
):
    """A server not restarted yet: it still seals under the old key as its own."""
    secret = keep_secret(store, tenant)
    before_the_last_look(monkeypatch, lambda: replace_secret(rows, tenant, secret, "s3aled-late", OLD))

    assert reseal(store, admin(tenant), KEY) == Resealed(1, (), 1)


def test_a_token_sealed_under_the_old_key_beside_one_that_does_not_open_keeps_the_previous_key_needed(
    store: Store, tenant: Context, rows: Rows, monkeypatch: pytest.MonkeyPatch
):
    side = keep_tokens(store, tenant, **access(tenant, LOST))
    late = refresh(tenant)
    before_the_last_look(
        monkeypatch,
        lambda: rows(
            "UPDATE fcon.connection_token SET refresh_sealed = %s, refresh_key_id = %s WHERE id = %s",
            *late.values(),
            side,
        ),
    )

    done = reseal(store, admin(tenant), KEY)

    assert (done.count, len(done.not_opened), done.left) == (1, 1, 1)
    assert row_of(rows, "connection_token", side)["refresh_key_id"] == KEY.key_id


def test_a_secret_no_key_opened_set_again_meanwhile_is_no_longer_named(
    store: Store, tenant: Context, rows: Rows, monkeypatch: pytest.MonkeyPatch
):
    secret = keep_secret(store, tenant, key=LOST)
    before_the_last_look(monkeypatch, lambda: replace_secret(rows, tenant, secret, "s3t-again", KEY))

    assert reseal(store, admin(tenant), KEY) == Resealed(0, (), 0)


def test_a_run_stopped_at_its_last_look_is_not_audited_as_complete(
    store: Store, tenant: Context, rows: Rows, monkeypatch: pytest.MonkeyPatch
):
    def stop() -> None:
        raise KeyboardInterrupt

    keep_secret(store, tenant)
    before_the_last_look(monkeypatch, stop)

    with pytest.raises(KeyboardInterrupt):
        reseal(store, admin(tenant), KEY)

    assert [record["after"]["is_complete"] for record in audited(rows, tenant)] == [False]


def test_a_run_stopped_half_way_is_audited_and_the_next_moves_the_rest(
    store: Store, tenant: Context, rows: Rows, monkeypatch: pytest.MonkeyPatch
):
    secrets = [keep_secret(store, tenant, name) for name in ("first", "second", "third")]
    calls: list[int] = []

    def stopped_at_the_second() -> None:
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        before_each_move(patched, "connection_secret", stopped_at_the_second)
        with pytest.raises(KeyboardInterrupt):
            reseal(store, admin(tenant), KEY)

    assert reseal(store, admin(tenant), KEY) == Resealed(2, (), 0)
    assert [secret_now(rows, tenant, secret) for secret in secrets] == [VALUE] * 3
    assert [
        (record["after"]["secrets_sealed_again"], record["after"]["is_complete"]) for record in audited(rows, tenant)
    ] == [(1, False), (2, True)]


# -- what neither key opens ----------------------------------------------------------------------


def test_a_secret_under_a_lost_key_is_named_with_what_to_do_and_the_rest_are_moved(
    store: Store, tenant: Context, rows: Rows
):
    lost = keep_secret(store, tenant, key=LOST)
    other = keep_secret(store, tenant, "erp-client-secret")
    before = row_of(rows, "connection_secret", lost)

    done = reseal(store, admin(tenant), KEY)

    [named] = done.not_opened
    assert (done.count, done.left, named.what) == (1, 0, f"the secret {API_KEY} of {ERP}")
    assert "neither the current nor the previous" in named.why
    assert f"fcon connections set-secret {ERP} {API_KEY}" in named.fix
    assert secret_now(rows, tenant, other) == VALUE
    assert row_of(rows, "connection_secret", lost) == before


def test_a_value_copied_from_another_secret_is_not_made_valid(store: Store, tenant: Context, rows: Rows):
    source = row_of(rows, "connection_secret", keep_secret(store, tenant, "erp-client-secret"))
    copied = keep_secret(store, tenant)
    rows("UPDATE fcon.connection_secret SET sealed = %s WHERE id = %s", source["sealed"], copied)

    done = reseal(store, admin(tenant), KEY)

    assert [(value.what, value.why) for value in done.not_opened] == [(f"the secret {API_KEY} of {ERP}", "is broken")]
    assert row_of(rows, "connection_secret", copied)["key_id"] == OLD.key_id


def test_an_indexs_password_under_a_lost_key_is_named(store: Store, tenant: Context):
    add_index(store, admin(tenant), NewIndex(INDEX, "team", PASSWORD), LOST)

    done = reseal(store, admin(tenant), KEY)

    assert [value.what for value in done.not_opened] == [f"the password of the package index {INDEX}"]


def test_a_sides_tokens_under_a_lost_key_are_named_and_only_the_refresh_token_needs_a_person(
    store: Store, tenant: Context
):
    keep_tokens(store, tenant, **access(tenant, LOST), **refresh(tenant, LOST), **hash_of(ROTATED, LOST))

    done = reseal(store, admin(tenant), KEY)

    assert [(value.what, value.needs_a_person) for value in done.not_opened] == [
        ("the access token of the read side of shop-pos", False),
        ("the refresh token the system gave the read side of shop-pos", True),
    ]
    assert (done.count, done.left) == (0, 0)
    assert "fcon connections set-secret shop-pos read.<name> --reason" in done.not_opened[1].fix


# -- the refresh token's hash --------------------------------------------------------------------


def test_the_hash_of_a_refresh_token_an_operator_set_moves_with_it(store: Store, tenant: Context, rows: Rows):
    keep_secret(store, tenant, "read.client-secret", "cl13nt-s3cr3t", of=POS)
    keep_secret(store, tenant, "read.refresh-token", PASTED, of=POS)
    side = keep_tokens(store, tenant, **hash_of(PASTED))

    assert reseal(store, admin(tenant), KEY) == Resealed(2, (), 0)
    row = row_of(rows, "connection_token", side)
    assert (row["refresh_hash"], row["refresh_hash_key_id"]) == tuple(hash_of(PASTED, KEY).values())


def test_a_hash_moves_with_a_refresh_token_already_under_the_new_key(store: Store, tenant: Context, rows: Rows):
    side = keep_tokens(store, tenant, **refresh(tenant, KEY), **hash_of(ROTATED))

    assert reseal(store, admin(tenant), KEY) == Resealed(0, (), 0)
    assert row_of(rows, "connection_token", side)["refresh_hash_key_id"] == KEY.key_id


def test_a_hash_whose_refresh_token_is_not_found_stays_and_does_not_keep_the_previous_key(
    store: Store, tenant: Context, rows: Rows
):
    keep_secret(store, tenant, "read.refresh-token", PASTED, LOST, POS)
    side = keep_tokens(store, tenant, **hash_of(PASTED))

    done = reseal(store, admin(tenant), KEY)

    assert (len(done.not_opened), done.left) == (1, 0)
    assert row_of(rows, "connection_token", side)["refresh_hash_key_id"] == OLD.key_id


def test_a_refresh_token_another_side_took_after_the_key_changed_keeps_no_hash(
    store: Store, tenant: Context, rows: Rows
):
    keep_secret(store, tenant, "read.refresh-token", PASTED, of=POS)
    side = keep_tokens(store, tenant, **access(tenant), **hash_of(PASTED))
    keep_tokens(store, tenant, "write", **hash_of(PASTED, KEY))

    assert reseal(store, admin(tenant), KEY) == Resealed(2, (), 0)
    row = row_of(rows, "connection_token", side)
    assert (row["refresh_hash"], row["access_key_id"]) == (None, KEY.key_id)


# -- who may, and what is recorded ---------------------------------------------------------------


def test_an_operator_is_refused(store: Store, tenant: Context, rows: Rows):
    secret = keep_secret(store, tenant)

    with pytest.raises(NotAllowedError):
        reseal(store, replace(admin(tenant), role=Role.OPERATOR), KEY)

    assert row_of(rows, "connection_secret", secret)["key_id"] == OLD.key_id


def test_without_a_key_it_is_refused(store: Store, tenant: Context):
    with pytest.raises(NoEncryptionKeyError):
        reseal(store, admin(tenant), None)


def test_a_run_is_audited_once_with_its_counts_who_and_why(store: Store, tenant: Context, rows: Rows):
    keep_secret(store, tenant)
    keep_secret(store, tenant, "erp-client-secret")
    keep_secret(store, tenant, "erp-old-key", key=LOST)
    before = len(rows("SELECT id FROM fcon.audit WHERE tenant_id = %s", tenant.tenant_id))

    reseal(store, admin(tenant, "a colleague left"), KEY)

    [record] = audited(rows, tenant)
    assert (record["created_by"], record["reason"]) == ("system:fcon-secrets", "a colleague left")
    assert record["after"] == {"secrets_sealed_again": 2, "secrets_not_opened": 1, "is_complete": True}
    assert len(rows("SELECT id FROM fcon.audit WHERE tenant_id = %s", tenant.tenant_id)) == before + 1


def test_no_secret_and_no_key_is_audited_logged_or_returned(
    store: Store, tenant: Context, rows: Rows, caplog: pytest.LogCaptureFixture
):
    caplog.set_level("DEBUG")
    keep_secret(store, tenant)
    keep_secret(store, tenant, "erp-old-key", key=LOST)
    keep_tokens(store, tenant, **access(tenant), **refresh(tenant), **hash_of(ROTATED))

    done = reseal(store, admin(tenant), KEY)

    records = rows("SELECT * FROM fcon.audit WHERE tenant_id = %s", tenant.tenant_id)
    written = json.dumps(records, default=str) + caplog.text + repr(done)
    assert [each for each in (VALUE, ACCESS, ROTATED, OLD_TEXT, NEW_TEXT) if each in written] == []
