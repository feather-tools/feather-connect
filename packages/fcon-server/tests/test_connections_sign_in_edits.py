"""An operator's edit of a side's sign-in, and what it does to the side's shared token (spec: oauth2-sign-in).

oauth2-tokens design decision 9 (issue 88: A4, B1, B3, B5, C1, C3). The package "shop-flows" reads
invoices on the read side of "shop-pos" and writes prices on its write side, both signing in by
refresh token. In the transaction that changes a side's sign-in setting or secret, the side's
row moves to a new generation, its token, failure, pause and lease cleared; a new refresh token
also clears the one the system gave and is refused when another side already holds it; a new
token or base address clears the side's client secret and refresh token; and a sign-in secret
keeps the fingerprint of the addresses it was saved under, which the token service checks.
"""

import threading
import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from connections_kit import KEY_TEXT, operator, recorder
from psycopg.rows import dict_row

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, clear_setting, set_secret, set_setting
from fcon_server.connections.refusals import ChangedSinceReadError, RefreshTokenInUseError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_values import addresses_fingerprint, side_sign_in
from fcon_server.connections.tokens import REFRESH_HASH, SignInFailed, SignInKit, get_side_token
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
POS = "shop-pos"
TOKEN_URL = "https://pos.example.test/oauth/token"
BASE_URL = "https://pos.example.test/api"
EU_TOKEN_URL = "https://eu.pos.example.test/oauth/token"
CLIENT_SECRET = "cl13nt-s3cr3t"
REFRESH_TOKEN = "r3fr3sh-t0k3n"
ADDRESS_CHANGED = "the address changed"


class PosConnection(fc.Settings):
    """What an operator sets for a side of a POS: its addresses, its client details, its refresh token."""

    token_url: str = TOKEN_URL
    base_url: str = BASE_URL
    client_id: str = "shop-client"
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")
    page_size: int = 100


DECLARED = OAuth2(
    grant="refresh_token",
    token_url="token_url",
    client_id="client_id",
    client_secret="client_secret",
    refresh_token="refresh_token",
    base_url="base_url",
)


def connector(side: str) -> dict[str, Any]:
    """The POS package's part on `side` of "shop-pos", as the kit writes it."""
    return {
        "class": "pos.Part",
        "described": {},
        "settings_schema": DECLARED.marked(PosConnection.schema()),
        "connection": POS,
        "side": side,
        "sign_in": DECLARED.as_json(),
    }


def shop() -> PackageDefinitions:
    """shop-flows: invoices read on the read side of "shop-pos", prices written on its write side."""
    return read_definitions(
        {
            "package": "shop-flows",
            "version": "1.0",
            "flows": [{"name": "shop-flows.daily"}],
            "datasets": [{"name": "shop-flows.invoices", "key": ["id"], "source": connector("read")}],
            "routes": [
                {"name": "shop-flows.prices", "dataset": "shop-flows.invoices", "destination": connector("write")}
            ],
        }
    )


type Database = Callable[..., list[dict[str, Any]]]


@pytest.fixture
def database(database_url: str) -> Database:
    """Runs one statement on the test database outside the store, giving its rows: to read or set a row by hand."""

    def run(query: str, **params: object) -> list[dict[str, Any]]:
        with psycopg.connect(database_url, autocommit=True) as connection:
            cursor = connection.cursor(row_factory=dict_row)
            cursor.execute(query, params)  # pyright: ignore[reportArgumentType, reportCallIssue] - the test's own SQL
            return cursor.fetchall() if cursor.description else []

    return run


@pytest.fixture
def pos(store: Store, tenant: Context) -> Context:
    """A tenant whose read side of "shop-pos" has its client secret and refresh token set."""
    record(store, recorder(tenant), shop())
    set_secret_value(store, tenant, "read.client-secret", CLIENT_SECRET)
    set_secret_value(store, tenant, "read.refresh-token", REFRESH_TOKEN)
    return tenant


def set_value(store: Store, context: Context, name: str, value: str, reason: str = "an edit") -> None:
    set_setting(store, operator(context, reason), Target(POS, name), value)


def set_secret_value(store: Store, context: Context, name: str, value: str) -> None:
    set_secret(store, operator(context), Target(POS, name), value, key=KEY)


def token_row(database: Database, context: Context, side: str = "read") -> dict[str, Any]:
    [row] = database(
        "SELECT * FROM fcon.connection_token WHERE tenant_id = %(t)s AND connection = %(c)s AND side = %(s)s",
        t=context.tenant_id,
        c=POS,
        s=side,
    )
    return row


def set_row(database: Database, context: Context, sets: str) -> None:
    database(
        f"UPDATE fcon.connection_token SET {sets} WHERE tenant_id = %(t)s AND connection = %(c)s AND side = 'read'",  # noqa: S608  # the test's own
        t=context.tenant_id,
        c=POS,
    )


def secrets_of(database: Database, context: Context) -> dict[str, str | None]:
    """Each secret of "shop-pos" kept, by name, with the addresses fingerprint it was saved under."""
    rows = database(
        "SELECT secret, addresses_fingerprint FROM fcon.connection_secret WHERE tenant_id = %(t)s AND connection = %(c)s",
        t=context.tenant_id,
        c=POS,
    )
    return {row["secret"]: row["addresses_fingerprint"] for row in rows}


A_TOKEN = """
    token_id = gen_random_uuid(), access_sealed = 'sealed', access_key_id = 'key',
    expires_at = statement_timestamp() + interval '1 hour', fingerprint = 'f'
"""


# -- the side starts afresh (B5) ---------------------------------------------------------------


def test_a_sign_in_setting_changed_moves_the_side_to_a_new_generation(store: Store, pos: Context, database: Database):
    before = token_row(database, pos)["generation"]

    set_value(store, pos, "read.client_id", "another-client")

    assert token_row(database, pos)["generation"] == before + 1


def test_a_sign_in_secret_changed_moves_the_side_to_a_new_generation(store: Store, pos: Context, database: Database):
    before = token_row(database, pos)["generation"]

    set_secret_value(store, pos, "read.client-secret", "n3w-cl13nt-s3cr3t")

    assert token_row(database, pos)["generation"] == before + 1


def test_a_sign_in_setting_cleared_moves_the_side_to_a_new_generation(store: Store, pos: Context, database: Database):
    set_value(store, pos, "read.client_id", "another-client")
    before = token_row(database, pos)["generation"]

    clear_setting(store, operator(pos), Target(POS, "read.client_id"))

    assert token_row(database, pos)["generation"] == before + 1


def test_an_edit_clears_the_sides_access_token(store: Store, pos: Context, database: Database):
    set_row(database, pos, A_TOKEN)

    set_value(store, pos, "read.client_id", "another-client")
    row = token_row(database, pos)

    assert (row["token_id"], row["access_sealed"], row["expires_at"], row["fingerprint"]) == (None, None, None, None)


def test_an_edit_ends_the_sides_failed_sign_in(store: Store, pos: Context, database: Database):
    set_row(
        database,
        pos,
        "failed_at = statement_timestamp(), failure = 'invalid_client',"
        " next_attempt_at = statement_timestamp() + interval '5 minutes', backoff_s = 4",
    )

    set_secret_value(store, pos, "read.client-secret", "n3w-cl13nt-s3cr3t")
    row = token_row(database, pos)

    assert (row["failed_at"], row["failure"], row["next_attempt_at"], row["backoff_s"]) == (None, None, None, None)


def test_an_edit_ends_the_sides_pause(store: Store, pos: Context, database: Database):
    set_row(database, pos, A_TOKEN)
    set_row(
        database,
        pos,
        "stale_token_id = token_id, paused_token_id = token_id, paused_until = statement_timestamp() + interval '5 minutes'",
    )

    set_secret_value(store, pos, "read.client-secret", "n3w-cl13nt-s3cr3t")
    row = token_row(database, pos)

    assert (row["paused_until"], row["paused_token_id"], row["stale_token_id"]) == (None, None, None)


def test_an_edit_ends_a_lease_held_on_the_side(store: Store, pos: Context, database: Database):
    set_row(database, pos, "lease_id = gen_random_uuid(), lease_until = statement_timestamp() + interval '30 seconds'")

    set_value(store, pos, "read.client_id", "another-client")
    row = token_row(database, pos)

    assert (row["lease_id"], row["lease_until"]) == (None, None)


def test_an_edit_keeps_the_sides_recent_calls(store: Store, pos: Context, database: Database):
    set_row(database, pos, "recent_calls = ARRAY[statement_timestamp()]")

    set_value(store, pos, "read.client_id", "another-client")

    assert len(token_row(database, pos)["recent_calls"]) == 1


def test_an_edit_of_one_side_leaves_the_other_as_it_was(store: Store, pos: Context, database: Database):
    set_secret_value(store, pos, "write.client-secret", CLIENT_SECRET)
    before = token_row(database, pos, "write")["generation"]

    set_value(store, pos, "read.client_id", "another-client")

    assert token_row(database, pos, "write")["generation"] == before


def test_a_plain_setting_changed_leaves_the_side_as_it_was(store: Store, pos: Context, database: Database):
    before = token_row(database, pos)["generation"]

    set_value(store, pos, "read.page_size", "50")

    assert token_row(database, pos)["generation"] == before


def test_clearing_the_sides_token_is_audited_with_the_edits_reason(store: Store, pos: Context, database: Database):
    set_value(store, pos, "read.client_id", "another-client", reason="the new client")

    [record_] = database(
        "SELECT reason, after FROM fcon.audit WHERE tenant_id = %(t)s AND table_name = 'fcon.connection_token'"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        t=pos.tenant_id,
    )

    assert (record_["reason"], record_["after"]["side"]) == ("the new client", "read")


# -- the refresh token given by the system (A4) ------------------------------------------------


def test_a_new_client_secret_keeps_the_refresh_token_the_system_gave(store: Store, pos: Context, database: Database):
    set_row(database, pos, "refresh_sealed = 'sealed', refresh_key_id = 'key'")

    set_secret_value(store, pos, "read.client-secret", "n3w-cl13nt-s3cr3t")

    assert token_row(database, pos)["refresh_key_id"] == "key"


def test_a_new_refresh_token_clears_the_one_the_system_gave(store: Store, pos: Context, database: Database):
    set_row(database, pos, "refresh_sealed = 'sealed', refresh_key_id = 'key'")

    set_secret_value(store, pos, "read.refresh-token", "n3w-r3fr3sh-t0k3n")
    row = token_row(database, pos)

    assert (row["refresh_sealed"], row["refresh_key_id"]) == (None, None)


def test_a_new_refresh_token_is_kept_as_its_keyed_hash(store: Store, pos: Context, database: Database):
    set_secret_value(store, pos, "read.refresh-token", "n3w-r3fr3sh-t0k3n")
    row = token_row(database, pos)

    assert (row["refresh_hash"], row["refresh_hash_key_id"]) == (
        KEY.keyed_hash("n3w-r3fr3sh-t0k3n", REFRESH_HASH),
        KEY.key_id,
    )


# -- one refresh token serves one side (B3, C3) --------------------------------------------------


def test_the_same_refresh_token_on_the_write_side_is_refused(store: Store, pos: Context):
    with pytest.raises(RefreshTokenInUseError, match=r"already used by the read side of shop-pos"):
        set_secret_value(store, pos, "write.refresh-token", REFRESH_TOKEN)


def test_the_same_refresh_token_set_on_both_sides_at_once_is_refused_on_the_second(
    store: Store, pos: Context, database_url: str
):
    """The write side's edit is held open past the read side's check, as two operators pasting at once would."""
    pasted = "p4st3d-tw1c3"
    with psycopg.connect(database_url) as first:
        first.execute(  # the write side's edit, not yet committed: the read side's check cannot see it
            "INSERT INTO fcon.connection_token (tenant_id, id, connection, side, refresh_hash, refresh_hash_key_id,"
            " created_at, created_by, updated_at, updated_by, row_version)"
            " VALUES (%(t)s, gen_random_uuid(), %(c)s, 'write', %(h)s, %(k)s, now(), 'test', now(), 'test', 1)",
            {"t": pos.tenant_id, "c": POS, "h": KEY.keyed_hash(pasted, REFRESH_HASH), "k": KEY.key_id},
        )
        second: list[BaseException] = []

        def paste_on_the_read_side() -> None:
            try:
                set_secret_value(store, pos, "read.refresh-token", pasted)
            except Exception as refused:  # noqa: BLE001  # kept for the test to look at
                second.append(refused)

        pasting = threading.Thread(target=paste_on_the_read_side)
        pasting.start()
        waits_for_the_first(database_url)
        first.commit()
        pasting.join(timeout=10)

    assert [type(each) for each in second] == [RefreshTokenInUseError]


def waits_for_the_first(database_url: str) -> None:
    """Returns once a statement on the test database waits for a lock: the second paste, on the first's row."""
    deadline = time.monotonic() + 10
    with psycopg.connect(database_url, autocommit=True) as watching:
        while time.monotonic() < deadline:
            row = watching.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            ).fetchone()
            if row is not None and row[0] > 0:
                return
            watching.execute("SELECT pg_sleep(0.02)")
    raise AssertionError("the second paste never waited for the first")


def test_a_refused_refresh_token_is_not_kept(store: Store, pos: Context, database: Database):
    with pytest.raises(RefreshTokenInUseError):
        set_secret_value(store, pos, "write.refresh-token", REFRESH_TOKEN)

    assert "write.refresh-token" not in secrets_of(database, pos)


def test_the_same_refresh_token_set_again_on_its_own_side_is_taken(store: Store, pos: Context, database: Database):
    set_secret_value(store, pos, "read.refresh-token", REFRESH_TOKEN)

    assert token_row(database, pos)["refresh_hash"] == KEY.keyed_hash(REFRESH_TOKEN, REFRESH_HASH)


def test_a_refused_refresh_token_is_audited_naming_the_secret(store: Store, pos: Context, database: Database):
    with pytest.raises(RefreshTokenInUseError):
        set_secret_value(store, pos, "write.refresh-token", REFRESH_TOKEN)

    [record_] = database(
        "SELECT action, row_key FROM fcon.audit WHERE tenant_id = %(t)s AND action = 'refused'",
        t=pos.tenant_id,
    )

    assert record_ == {"action": "refused", "row_key": f"{POS}/write.refresh-token"}


# -- a new address asks for the secrets again (B1) ----------------------------------------------


def test_a_new_token_address_clears_the_sides_client_secret_and_refresh_token(
    store: Store, pos: Context, database: Database
):
    set_value(store, pos, "read.token_url", EU_TOKEN_URL)

    assert set(secrets_of(database, pos)) == set()


def test_a_new_base_address_clears_the_sides_client_secret_and_refresh_token(
    store: Store, pos: Context, database: Database
):
    set_value(store, pos, "read.base_url", "https://eu.pos.example.test/api")

    assert set(secrets_of(database, pos)) == set()


def test_a_new_address_leaves_the_other_sides_secrets(store: Store, pos: Context, database: Database):
    set_secret_value(store, pos, "write.client-secret", CLIENT_SECRET)

    set_value(store, pos, "read.token_url", EU_TOKEN_URL)

    assert set(secrets_of(database, pos)) == {"write.client-secret"}


def test_the_address_set_to_its_value_in_force_keeps_the_secrets(store: Store, pos: Context, database: Database):
    set_value(store, pos, "read.token_url", TOKEN_URL)

    assert set(secrets_of(database, pos)) == {"read.client-secret", "read.refresh-token"}


def test_a_token_address_cleared_back_to_the_codes_clears_the_secrets(store: Store, pos: Context, database: Database):
    set_value(store, pos, "read.token_url", EU_TOKEN_URL)
    set_secret_value(store, pos, "read.client-secret", CLIENT_SECRET)

    clear_setting(store, operator(pos), Target(POS, "read.token_url"))

    assert set(secrets_of(database, pos)) == set()


def test_a_new_address_clears_the_refresh_token_the_system_gave(store: Store, pos: Context, database: Database):
    set_row(database, pos, "refresh_sealed = 'sealed', refresh_key_id = 'key'")

    set_value(store, pos, "read.token_url", EU_TOKEN_URL)
    row = token_row(database, pos)

    assert (row["refresh_sealed"], row["refresh_hash"]) == (None, None)


def test_the_secrets_cleared_by_a_new_address_are_audited_saying_why(store: Store, pos: Context, database: Database):
    set_value(store, pos, "read.token_url", EU_TOKEN_URL, reason="moved to the EU accounts server")

    records = database(
        "SELECT row_key, reason FROM fcon.audit WHERE tenant_id = %(t)s AND table_name = 'fcon.connection_secret'"
        " AND action = 'delete'",
        t=pos.tenant_id,
    )

    assert [record_["reason"] for record_ in records] == [ADDRESS_CHANGED, ADDRESS_CHANGED]


def test_a_new_address_then_a_run_fails_before_any_call_saying_the_secrets_arent_set(store: Store, pos: Context):
    set_value(store, pos, "read.token_url", EU_TOKEN_URL)
    side = side_sign_in(connector("read"))
    assert side is not None

    assert get_side_token(store, pos, side, SignInKit(KEY)) == SignInFailed(
        "sign-in failed: the client secret and refresh token aren't set. Fix the connection's secrets"
    )


# -- the addresses a secret was saved under (C1) -------------------------------------------------


def test_a_sign_in_secret_keeps_the_addresses_it_was_saved_under(store: Store, pos: Context, database: Database):
    assert secrets_of(database, pos)["read.client-secret"] == addresses_fingerprint(TOKEN_URL, BASE_URL)


def test_a_sign_in_secret_keeps_the_addresses_the_operator_set(store: Store, pos: Context, database: Database):
    set_value(store, pos, "read.token_url", EU_TOKEN_URL)

    set_secret_value(store, pos, "read.client-secret", CLIENT_SECRET)

    assert secrets_of(database, pos)["read.client-secret"] == addresses_fingerprint(EU_TOKEN_URL, BASE_URL)


def test_a_secret_entered_for_addresses_changed_since_is_refused(store: Store, pos: Context, database: Database):
    seen = addresses_fingerprint(TOKEN_URL, BASE_URL)
    set_value(store, pos, "read.token_url", EU_TOKEN_URL)

    with pytest.raises(ChangedSinceReadError, match="the addresses of shop-pos's read side were changed"):
        set_secret(
            store, operator(pos), Target(POS, "read.client-secret", 0, seen_addresses=seen), CLIENT_SECRET, key=KEY
        )

    assert "read.client-secret" not in secrets_of(database, pos)


def test_a_secret_no_sign_in_names_keeps_no_addresses(store: Store, tenant: Context, database: Database):
    class Plain(fc.Settings):
        """A connection that signs in no way."""

        api_key: fc.Secret = fc.Secret("api-key")

    plain = {"class": "pos.Plain", "described": {}, "settings_schema": Plain.schema(), "connection": POS}
    definitions = read_definitions(
        {
            "package": "shop-flows",
            "version": "1.0",
            "datasets": [{"name": "shop-flows.invoices", "key": ["id"], "source": plain}],
        }
    )
    record(store, recorder(tenant), definitions)

    set_secret_value(store, tenant, "api-key", "an-4p1-k3y-v4lue")

    assert secrets_of(database, tenant) == {"api-key": None}
