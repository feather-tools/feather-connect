"""The shared token service: one sign-in per side of a connection, for every worker (spec: oauth2-sign-in).

oauth2-tokens design decisions 4 and 5. Each test records a package version whose connector signs
in to a POS through "shop-pos", sets the read side's values, and asks for the side's token against
a stub token address: the row is made once, a token with more than 5 minutes left is used, one
worker claims the right to call and writes what came back fenced by its lease and the side's
generation, at most 5 calls are made in 10 minutes, and a failure stops the side's work without
calling. Times are the database's; a test moves a row's times back as time passing would.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from connections_kit import KEY_TEXT, OTHER_KEY_TEXT, developer, operator
from psycopg.rows import dict_row
from token_address_kit import TokenAddress

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey, Place
from fcon_server.connections.sign_in_values import (
    SideSignIn,
    addresses_fingerprint,
    read_side_values,
    ready,
    side_sign_in,
)
from fcon_server.connections.tokens import (
    REFRESH_HASH,
    HandedToken,
    SignInFailed,
    SignInKit,
    Token,
    WaitForSignIn,
    get_side_token,
    turned_down,
)
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
POS = "shop-pos"
BASE_URL = "https://pos.example.test/api"
CLIENT_SECRET = "cl13nt-s3cr3t"
REFRESH_TOKEN = "r3fr3sh-t0k3n"
ACCESS_TOKEN = "acc3ss-t0k3n"
NEW_ACCESS_TOKEN = "n3w-acc3ss-t0k3n"
ROTATED = "r0tat3d-r3fr3sh"
A_TOKEN = {"access_token": ACCESS_TOKEN, "expires_in": 3600}
REFUSED_CLIENT = "sign-in failed: the client is not accepted. Fix the connection's secrets"


class PosConnection(fc.Settings):
    """What an operator sets for a side of a POS: its addresses, its client details, its refresh token."""

    token_url: str = "https://pos.example.test/oauth/token"
    base_url: str = BASE_URL
    client_id: str = "shop-client"
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")
    page_size: int = 100


def declared(grant: str = "refresh_token") -> OAuth2:
    return OAuth2(
        grant=grant,  # pyright: ignore[reportArgumentType] - one of the grants
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        refresh_token="refresh_token" if grant == "refresh_token" else None,
        base_url="base_url",
        auth_scheme="Zoho-oauthtoken",
    )


def connector(sign_in: OAuth2 | None = None) -> dict[str, Any]:
    """The POS package's invoices on the read side of "shop-pos", as the kit writes it, signing in by `sign_in`."""
    declaration = sign_in or declared()
    return {
        "class": "pos.Invoices",
        "described": {},
        "settings_schema": declaration.marked(PosConnection.schema()),
        "connection": POS,
        "side": "read",
        "sign_in": declaration.as_json(),
    }


def shop(sign_in: OAuth2 | None = None) -> PackageDefinitions:
    """shop-flows, whose invoices are read through the POS package's connector."""
    source = connector(sign_in)
    return read_definitions(
        {
            "package": "shop-flows",
            "version": "1.0",
            "datasets": [{"name": "shop-flows.invoices", "key": ["id"], "source": source}],
        }
    )


def side(sign_in: OAuth2 | None = None) -> SideSignIn:
    found = side_sign_in(connector(sign_in))
    assert found is not None
    return found


def set_value(store: Store, context: Context, name: str, value: str) -> None:
    set_setting(store, operator(context), Target(POS, f"read.{name}"), value)


def set_secret_value(store: Store, context: Context, name: str, value: str) -> None:
    set_secret(store, operator(context), Target(POS, f"read.{name}"), value, key=KEY)


@pytest.fixture
def pos(store: Store, tenant: Context, token_address: TokenAddress) -> Context:
    """A tenant whose read side of "shop-pos" signs in at the stub token address with its client details and refresh token."""
    record(store, developer(tenant), shop())
    set_value(store, tenant, "token_url", token_address.url)
    set_secret_value(store, tenant, "client-secret", CLIENT_SECRET)
    set_secret_value(store, tenant, "refresh-token", REFRESH_TOKEN)
    return tenant


def kit(**changed: Any) -> SignInKit:
    return replace(SignInKit(KEY, allow_http=True, poll_for_s=0.0), **changed)


def get(store: Store, context: Context, sign_in: OAuth2 | None = None, **changed: Any):
    return get_side_token(store, context, side(sign_in), kit(**changed))


@pytest.fixture
def database(database_url: str) -> Callable[..., list[dict[str, Any]]]:
    """Runs one statement on the test database outside the store, giving its rows: to read or set a row by hand."""

    def run(query: str, **params: object) -> list[dict[str, Any]]:
        with psycopg.connect(database_url, autocommit=True) as connection:
            cursor = connection.cursor(row_factory=dict_row)
            cursor.execute(query, params)  # pyright: ignore[reportArgumentType, reportCallIssue] - the test's own SQL
            return cursor.fetchall() if cursor.description else []

    return run


type Database = Callable[..., list[dict[str, Any]]]


def token_row(database: Database, context: Context) -> dict[str, Any]:
    rows = database(
        "SELECT * FROM fcon.connection_token WHERE tenant_id = %(t)s AND connection = %(c)s AND side = 'read'",
        t=context.tenant_id,
        c=POS,
    )
    assert len(rows) == 1
    return rows[0]


def set_row(database: Database, context: Context, sets: str, **params: object) -> None:
    database(
        f"UPDATE fcon.connection_token SET {sets} WHERE tenant_id = %(t)s AND connection = %(c)s",  # noqa: S608  # the test's own
        t=context.tenant_id,
        c=POS,
        **params,
    )


def signed_in(store: Store, context: Context, token_address: TokenAddress, answer: object = A_TOKEN) -> Token:
    token_address.answers(body=answer)
    token = get(store, context)
    assert isinstance(token, Token)
    return token


# -- a token, shared -------------------------------------------------------------------------


def test_a_side_signs_in_with_the_token_its_token_address_gives(
    store: Store, pos: Context, token_address: TokenAddress
):
    token = signed_in(store, pos, token_address)

    assert (token.access_token, token.scheme, token.origin) == (
        ACCESS_TOKEN,
        "Zoho-oauthtoken",
        "https://pos.example.test",
    )


def test_the_sign_in_sends_the_sides_secrets(store: Store, pos: Context, token_address: TokenAddress):
    signed_in(store, pos, token_address)

    assert token_address.received[0].form["refresh_token"] == [REFRESH_TOKEN]


def test_the_token_is_kept_sealed_for_its_tenant_connection_and_side(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    signed_in(store, pos, token_address)
    row = token_row(database, pos)

    opened = KEY.open(bytes(row["access_sealed"]), row["access_key_id"], Place(pos.tenant_id, POS, "read.#access"))

    assert opened == ACCESS_TOKEN


def test_a_second_task_shares_the_token_without_calling(store: Store, pos: Context, token_address: TokenAddress):
    first = signed_in(store, pos, token_address)

    second = get(store, pos)

    assert (second, len(token_address.received)) == (first, 1)


def test_a_token_with_5_minutes_or_less_left_is_renewed_first(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    signed_in(store, pos, token_address)
    set_row(database, pos, "expires_at = statement_timestamp() + interval '4 minutes'")
    token_address.answers(body={"access_token": NEW_ACCESS_TOKEN, "expires_in": 3600})

    renewed = get(store, pos)

    assert isinstance(renewed, Token)
    assert renewed.access_token == NEW_ACCESS_TOKEN


def test_a_token_marked_stale_is_renewed(store: Store, pos: Context, token_address: TokenAddress, database: Database):
    signed_in(store, pos, token_address)
    set_row(database, pos, "stale_token_id = token_id")
    token_address.answers(body={"access_token": NEW_ACCESS_TOKEN, "expires_in": 3600})

    renewed = get(store, pos)

    assert isinstance(renewed, Token)
    assert renewed.access_token == NEW_ACCESS_TOKEN


def test_a_token_got_with_other_settings_is_renewed(store: Store, pos: Context, token_address: TokenAddress):
    signed_in(store, pos, token_address)
    set_value(store, pos, "client_id", "another-client")
    token_address.answers(body={"access_token": NEW_ACCESS_TOKEN, "expires_in": 3600})

    renewed = get(store, pos)

    assert isinstance(renewed, Token)
    assert renewed.access_token == NEW_ACCESS_TOKEN


def test_a_new_token_clears_the_sides_last_failure(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(401, {"error": "invalid_client"})
    get(store, pos)
    set_row(database, pos, "next_attempt_at = statement_timestamp() - interval '1 second'")

    signed_in(store, pos, token_address)

    assert (token_row(database, pos)["failure"], token_row(database, pos)["failed_at"]) == (None, None)


def test_a_token_sealed_under_another_key_is_renewed(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    signed_in(store, pos, token_address)
    set_row(database, pos, "access_key_id = 'another-key'")
    token_address.answers(body={"access_token": NEW_ACCESS_TOKEN, "expires_in": 3600})

    renewed = get(store, pos)

    assert isinstance(renewed, Token)
    assert renewed.access_token == NEW_ACCESS_TOKEN


def test_another_tenants_side_signs_in_on_its_own(
    store: Store, pos: Context, token_address: TokenAddress, new_tenant: Callable[[], Context]
):
    signed_in(store, pos, token_address)
    other = new_tenant()
    record(store, developer(other), shop())
    set_value(store, other, "token_url", token_address.url)
    set_secret_value(store, other, "client-secret", CLIENT_SECRET)
    set_secret_value(store, other, "refresh-token", REFRESH_TOKEN)

    signed_in(store, other, token_address)

    assert len(token_address.received) == 2


def test_a_client_credentials_grant_signs_in_without_a_refresh_token(
    store: Store, tenant: Context, token_address: TokenAddress
):
    by_client = declared("client_credentials")
    record(store, developer(tenant), shop(by_client))
    set_value(store, tenant, "token_url", token_address.url)
    set_secret_value(store, tenant, "client-secret", CLIENT_SECRET)
    token_address.answers(body=A_TOKEN)

    assert isinstance(get(store, tenant, by_client), Token)


# -- a new refresh token ---------------------------------------------------------------------


def test_a_new_refresh_token_is_signed_in_with_next_time(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    signed_in(store, pos, token_address, {**A_TOKEN, "refresh_token": ROTATED})
    set_row(database, pos, "expires_at = statement_timestamp() + interval '1 minute'")

    signed_in(store, pos, token_address)

    assert token_address.received[1].form["refresh_token"] == [ROTATED]


def test_a_new_refresh_token_is_kept_while_a_version_signs_in_by_client_credentials(
    store: Store, pos: Context, token_address: TokenAddress
):
    signed_in(store, pos, token_address, {**A_TOKEN, "refresh_token": ROTATED})
    token_address.answers(body=A_TOKEN)
    assert isinstance(get(store, pos, declared("client_credentials")), Token)  # a later version's grant

    assert isinstance(get(store, pos), Token)  # and the refresh-token grant again, in the version after
    assert token_address.received[2].form["refresh_token"] == [ROTATED]


def given_under_client_credentials(store: Store, context: Context, token_address: TokenAddress) -> None:
    """A version signing in by client credentials is given a refresh token, then the refresh-token grant is declared."""
    token_address.answers(body={**A_TOKEN, "refresh_token": ROTATED})
    assert isinstance(get(store, context, declared("client_credentials")), Token)
    token_address.answers(body=A_TOKEN)


def test_a_refresh_token_given_under_client_credentials_is_dropped_once_the_refresh_token_grant_is_declared(
    store: Store, pos: Context, token_address: TokenAddress
):
    given_under_client_credentials(store, pos, token_address)

    assert isinstance(get(store, pos), Token)
    assert token_address.received[1].form["refresh_token"] == [REFRESH_TOKEN]


def test_a_dropped_refresh_tokens_hash_goes_back_to_the_operators(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    given_under_client_credentials(store, pos, token_address)

    get(store, pos)

    assert token_row(database, pos)["refresh_hash"] == KEY.keyed_hash(REFRESH_TOKEN, b"fcon refresh token hash")


def test_a_dropped_refresh_token_leaves_no_hash_while_the_operator_has_pasted_none(
    store: Store, tenant: Context, token_address: TokenAddress, database: Database
):
    record(store, developer(tenant), shop(declared("client_credentials")))
    set_value(store, tenant, "token_url", token_address.url)
    set_secret_value(store, tenant, "client-secret", CLIENT_SECRET)
    given_under_client_credentials(store, tenant, token_address)

    get(store, tenant)

    assert token_row(database, tenant)["refresh_hash"] is None


def test_a_dropped_refresh_tokens_hash_is_not_kept_while_another_side_holds_the_operators(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    given_under_client_credentials(store, pos, token_address)
    database(
        "INSERT INTO fcon.connection_token (tenant_id, id, connection, side, refresh_hash, refresh_hash_key_id, "
        "created_at, created_by, updated_at, updated_by, row_version) "
        "VALUES (%(t)s, %(i)s, 'shop-pos', 'write', %(h)s, %(k)s, %(at)s, 'system:test', %(at)s, 'system:test', 1)",
        t=pos.tenant_id,
        i=new_id(),
        h=KEY.keyed_hash(REFRESH_TOKEN, b"fcon refresh token hash"),
        k=KEY.key_id,
        at=datetime.now(UTC),
    )

    get(store, pos)

    assert token_row(database, pos)["refresh_hash"] is None


def test_a_refresh_token_kept_under_the_refresh_token_grant_after_the_side_was_read_is_not_dropped(
    store: Store, pos: Context, token_address: TokenAddress, database: Database, monkeypatch: pytest.MonkeyPatch
):
    given_under_client_credentials(store, pos, token_address)
    newer = KEY.seal("n3w3r-r3fr3sh", Place(pos.tenant_id, POS, "read.#refresh"))

    def read_then_kept(*args: Any) -> object:
        found = read_side_values(*args)
        set_row(database, pos, "refresh_sealed = %(s)s, refresh_grant = 'refresh_token'", s=newer)  # another worker
        return found

    monkeypatch.setattr("fcon_server.connections.tokens.read_side_values", read_then_kept)

    get(store, pos)

    assert token_address.received[1].form["refresh_token"] == ["n3w3r-r3fr3sh"]


def test_a_new_refresh_token_is_kept_sealed_with_its_keyed_hash(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    signed_in(store, pos, token_address, {**A_TOKEN, "refresh_token": ROTATED})
    row = token_row(database, pos)

    opened = KEY.open(bytes(row["refresh_sealed"]), row["refresh_key_id"], Place(pos.tenant_id, POS, "read.#refresh"))

    assert opened == ROTATED
    assert (row["refresh_hash"], row["refresh_hash_key_id"]) == (
        KEY.keyed_hash(ROTATED, b"fcon refresh token hash"),
        KEY.key_id,
    )


def test_a_new_refresh_token_given_with_a_short_lived_token_is_kept(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(body={"access_token": ACCESS_TOKEN, "expires_in": 300, "refresh_token": ROTATED})
    get(store, pos)
    row = token_row(database, pos)

    assert (
        KEY.open(bytes(row["refresh_sealed"]), row["refresh_key_id"], Place(pos.tenant_id, POS, "read.#refresh"))
        == ROTATED
    )


def test_a_short_lived_token_fails_the_sign_in(store: Store, pos: Context, token_address: TokenAddress):
    token_address.answers(body={"access_token": ACCESS_TOKEN, "expires_in": 300})

    assert get(store, pos) == SignInFailed(
        "sign-in failed: the system's tokens last 5 minutes or less, which isn't supported. Fix the connection's secrets"
    )


# -- refused ---------------------------------------------------------------------------------


def test_a_refused_sign_in_fails_naming_the_reason(store: Store, pos: Context, token_address: TokenAddress):
    token_address.answers(401, {"error": "invalid_client"})

    assert get(store, pos) == SignInFailed(REFUSED_CLIENT)


def test_a_refused_sign_in_is_recorded_on_the_sides_row(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(400, {"error": "invalid_grant"})
    get(store, pos)
    row = token_row(database, pos)

    assert row["failure"] == "invalid_grant"
    assert row["next_attempt_at"] - row["failed_at"] == timedelta(minutes=5)


def test_a_failed_sign_in_in_force_fails_at_once_without_calling(
    store: Store, pos: Context, token_address: TokenAddress
):
    token_address.answers(401, {"error": "invalid_client"})
    get(store, pos)

    again = get(store, pos)

    assert (again, len(token_address.received)) == (SignInFailed(REFUSED_CLIENT), 1)


def test_a_failed_sign_in_is_tried_again_once_its_5_minutes_have_passed(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(401, {"error": "invalid_client"})
    get(store, pos)
    set_row(database, pos, "next_attempt_at = statement_timestamp() - interval '1 second'")

    signed_in(store, pos, token_address)

    assert len(token_address.received) == 2


def test_a_busy_answer_after_a_refusal_has_passed_puts_the_task_off(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    """Codex review: a refusal whose 5 minutes have passed is not taken as in force again by a busy answer's wait."""
    token_address.answers(401, {"error": "invalid_client"})
    get(store, pos)
    set_row(
        database,
        pos,
        "failed_at = statement_timestamp() - interval '6 minutes', next_attempt_at = statement_timestamp() - interval '1 minute'",
    )
    token_address.answers(503, {})

    assert (get(store, pos), get(store, pos)) == (
        WaitForSignIn(timedelta(seconds=5)),
        WaitForSignIn(timedelta(seconds=5)),
    )


def test_a_paused_side_fails_at_once_without_calling(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    signed_in(store, pos, token_address)
    set_row(
        database,
        pos,
        "stale_token_id = token_id, paused_until = statement_timestamp() + interval '5 minutes', paused_token_id = token_id",
    )

    paused = get(store, pos)

    assert (paused, len(token_address.received)) == (
        SignInFailed("the system refused the sign-in: check the connection's client details"),
        1,
    )


def test_a_refused_token_address_redirect_says_to_fix_the_settings(
    store: Store, pos: Context, token_address: TokenAddress
):
    token_address.answers(302, {}, Location="https://elsewhere.example.test/token")

    assert get(store, pos) == SignInFailed(
        "sign-in failed: the token address must use https and answer without redirecting. Fix the connection's settings"
    )


# -- found before any call -------------------------------------------------------------------


def test_a_side_without_its_secrets_fails_before_any_call(store: Store, tenant: Context, token_address: TokenAddress):
    record(store, developer(tenant), shop())
    set_value(store, tenant, "token_url", token_address.url)

    failed = get(store, tenant)

    assert (failed, token_address.received) == (
        SignInFailed("sign-in failed: the client secret and refresh token aren't set. Fix the connection's secrets"),
        [],
    )


def test_a_side_without_its_refresh_token_names_it(store: Store, tenant: Context, token_address: TokenAddress):
    record(store, developer(tenant), shop())
    set_value(store, tenant, "token_url", token_address.url)
    set_secret_value(store, tenant, "client-secret", CLIENT_SECRET)

    assert get(store, tenant) == SignInFailed(
        "sign-in failed: the refresh token isn't set. Fix the connection's secrets"
    )


def test_a_side_without_its_token_address_says_to_fix_the_settings(
    store: Store, tenant: Context, token_address: TokenAddress
):
    class NoAddress(fc.Settings):
        """A POS connection whose token address has no default."""

        token_url: str
        base_url: str = BASE_URL
        client_id: str = "shop-client"
        client_secret: fc.Secret = fc.Secret("client-secret")
        refresh_token: fc.Secret = fc.Secret("refresh-token")

    source = connector() | {"settings_schema": declared().marked(NoAddress.schema())}
    definitions = read_definitions(
        {
            "package": "shop-flows",
            "version": "1.0",
            "datasets": [{"name": "shop-flows.invoices", "key": ["id"], "source": source}],
        }
    )
    record(store, developer(tenant), definitions)
    set_secret_value(store, tenant, "client-secret", CLIENT_SECRET)
    set_secret_value(store, tenant, "refresh-token", REFRESH_TOKEN)
    found = side_sign_in(source)
    assert found is not None

    assert get_side_token(store, tenant, found, kit()) == SignInFailed(
        "sign-in failed: the token address isn't set. Fix the connection's settings"
    )


def test_a_side_without_its_secrets_is_recorded_as_not_set(
    store: Store, tenant: Context, token_address: TokenAddress, database: Database
):
    record(store, developer(tenant), shop())
    get(store, tenant)

    assert token_row(database, tenant)["failure"] == "not_set"


def test_a_failure_found_again_is_not_recorded_again(store: Store, tenant: Context, database: Database):
    record(store, developer(tenant), shop())
    get(store, tenant)
    first = token_row(database, tenant)

    get(store, tenant)

    assert token_row(database, tenant)["row_version"] == first["row_version"]


def test_a_worker_without_the_key_cannot_open_the_secrets(store: Store, pos: Context, token_address: TokenAddress):
    failed = get(store, pos, key=None)

    assert (failed, token_address.received) == (
        SignInFailed("sign-in failed: the client secret and refresh token aren't set. Fix the connection's secrets"),
        [],
    )


def test_a_plain_http_token_address_fails_before_any_call(store: Store, pos: Context, token_address: TokenAddress):
    failed = get(store, pos, allow_http=False)

    assert (failed, token_address.received) == (
        SignInFailed("sign-in failed: the token address must use https. Fix the connection's settings"),
        [],
    )


def test_a_secret_saved_for_other_addresses_fails_before_any_call(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    database(
        "UPDATE fcon.connection_secret SET addresses_fingerprint = %(f)s WHERE tenant_id = %(t)s AND secret = 'read.client-secret'",
        f=addresses_fingerprint("https://old.example.test/oauth/token", BASE_URL),
        t=pos.tenant_id,
    )

    failed = get(store, pos)

    assert (failed, token_address.received) == (
        SignInFailed(
            "sign-in failed: the sign-in's secrets were not saved for its token and base addresses, so they must be set again. Fix the connection's secrets"
        ),
        [],
    )


def test_a_secret_saved_before_its_addresses_were_kept_fails_before_any_call(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    database(
        "UPDATE fcon.connection_secret SET addresses_fingerprint = NULL WHERE tenant_id = %(t)s AND secret = 'read.refresh-token'",
        t=pos.tenant_id,
    )

    failed = get(store, pos)

    assert (failed, token_address.received) == (
        SignInFailed(
            "sign-in failed: the sign-in's secrets were not saved for its token and base addresses, so they must be set again. Fix the connection's secrets"
        ),
        [],
    )


def test_a_secret_saved_for_the_sides_own_addresses_signs_in(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    database(
        "UPDATE fcon.connection_secret SET addresses_fingerprint = %(f)s WHERE tenant_id = %(t)s AND secret = 'read.client-secret'",
        f=addresses_fingerprint(token_address.url, BASE_URL),
        t=pos.tenant_id,
    )

    assert isinstance(signed_in(store, pos, token_address), Token)


# -- passing, and the call budget ------------------------------------------------------------


def test_a_busy_token_address_leaves_the_held_token_in_use(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    held = signed_in(store, pos, token_address)
    set_row(database, pos, "expires_at = statement_timestamp() + interval '4 minutes'")
    token_address.answers(503, {})

    assert get(store, pos) == held
    assert token_row(database, pos)["failure"] is None


def test_a_busy_token_address_with_no_token_held_puts_the_task_off(
    store: Store, pos: Context, token_address: TokenAddress
):
    token_address.answers(503, {})

    assert get(store, pos) == WaitForSignIn(timedelta(seconds=5))


def test_a_busy_token_address_is_called_again_after_its_wait(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(429, {}, **{"Retry-After": "30"})
    get(store, pos)
    row = token_row(database, pos)

    assert timedelta(seconds=29) < row["next_attempt_at"] - row["updated_at"] <= timedelta(seconds=31)


def test_the_wait_after_a_busy_answer_doubles(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(503, {})
    get(store, pos)
    first = token_row(database, pos)["backoff_s"]
    set_row(database, pos, "next_attempt_at = statement_timestamp() - interval '1 second'")

    get(store, pos)

    assert (first, token_row(database, pos)["backoff_s"]) == (2, 4)


def test_the_wait_after_a_busy_answer_is_at_most_5_minutes(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(503, {})
    get(store, pos)
    set_row(database, pos, "backoff_s = 300, next_attempt_at = statement_timestamp() - interval '1 second'")

    get(store, pos)

    assert token_row(database, pos)["backoff_s"] == 300


def test_a_task_waiting_for_the_next_call_is_put_off_until_then(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(429, {}, **{"Retry-After": "60"})
    get(store, pos)

    waiting = get(store, pos)

    assert isinstance(waiting, WaitForSignIn)
    assert timedelta(seconds=55) < waiting.wait <= timedelta(seconds=60)
    assert len(token_address.received) == 1


def test_a_call_is_counted_among_the_sides_recent_calls(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    signed_in(store, pos, token_address)

    assert len(token_row(database, pos)["recent_calls"]) == 1


def test_a_sixth_call_in_10_minutes_waits_for_the_oldest_to_be_10_minutes_old(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    get(store, pos, allow_http=False)  # makes the row, calling nothing
    set_row(
        database,
        pos,
        "recent_calls = ARRAY(SELECT statement_timestamp() - make_interval(mins => ago) FROM unnest(ARRAY[5, 4, 3, 2, 1]) AS ago)",
    )

    waiting = get(store, pos)

    assert isinstance(waiting, WaitForSignIn)
    assert timedelta(minutes=4, seconds=55) < waiting.wait <= timedelta(minutes=5)
    assert token_address.received == []


def test_calls_older_than_10_minutes_leave_the_budget(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    get(store, pos, allow_http=False)
    set_row(
        database,
        pos,
        "recent_calls = ARRAY(SELECT statement_timestamp() - make_interval(mins => ago) FROM unnest(ARRAY[14, 13, 12, 11, 10]) AS ago)",
    )

    signed_in(store, pos, token_address)

    assert len(token_row(database, pos)["recent_calls"]) == 5


# -- one worker calls; the others wait -------------------------------------------------------


def test_a_side_another_worker_is_signing_in_puts_the_task_off(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    get(store, pos, allow_http=False)
    set_row(database, pos, "lease_id = %(l)s, lease_until = statement_timestamp() + interval '30 seconds'", l=new_id())

    assert (get(store, pos), token_address.received) == (WaitForSignIn(timedelta(seconds=5)), [])


def test_a_worker_waiting_uses_a_token_still_good(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    held = signed_in(store, pos, token_address)
    set_row(
        database,
        pos,
        "expires_at = statement_timestamp() + interval '4 minutes', lease_id = %(l)s, "
        "lease_until = statement_timestamp() + interval '30 seconds'",
        l=new_id(),
    )

    assert get(store, pos) == held


def test_a_worker_waiting_takes_the_token_another_worker_wrote(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    held = signed_in(store, pos, token_address)
    set_row(
        database,
        pos,
        "expires_at = statement_timestamp() - interval '1 second', lease_id = %(l)s, "
        "lease_until = statement_timestamp() + interval '30 seconds'",
        l=new_id(),
    )

    def another_worker_writes(_seconds: float) -> None:
        set_row(database, pos, "expires_at = statement_timestamp() + interval '1 hour'")

    assert get(store, pos, poll_for_s=3.0, sleep=another_worker_writes) == held


def test_a_worker_waiting_fails_when_another_worker_records_a_failure(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    get(store, pos, allow_http=False)
    set_row(database, pos, "lease_id = %(l)s, lease_until = statement_timestamp() + interval '30 seconds'", l=new_id())

    def another_worker_is_refused(_seconds: float) -> None:
        set_row(
            database,
            pos,
            "failed_at = statement_timestamp(), failure = 'invalid_client', "
            "next_attempt_at = statement_timestamp() + interval '5 minutes'",
        )

    assert get(store, pos, poll_for_s=3.0, sleep=another_worker_is_refused) == SignInFailed(REFUSED_CLIENT)


def meanwhile(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    """Runs `change` once the worker has read the side, before it claims: as another worker's write meanwhile would."""

    def ready_then_changed(*args: Any, **kwargs: Any) -> object:
        found = ready(*args, **kwargs)
        change()
        return found

    monkeypatch.setattr("fcon_server.connections.tokens.ready", ready_then_changed)


def test_a_worker_whose_side_was_renewed_after_it_read_takes_that_token_without_calling(
    store: Store, pos: Context, token_address: TokenAddress, database: Database, monkeypatch: pytest.MonkeyPatch
):
    held = signed_in(store, pos, token_address)
    set_row(database, pos, "expires_at = statement_timestamp() - interval '1 second'")
    meanwhile(monkeypatch, lambda: set_row(database, pos, "expires_at = statement_timestamp() + interval '1 hour'"))

    assert (get(store, pos), len(token_address.received)) == (held, 1)


def test_a_claim_signs_in_with_the_refresh_token_the_side_holds_when_claimed(
    store: Store, pos: Context, token_address: TokenAddress, database: Database, monkeypatch: pytest.MonkeyPatch
):
    signed_in(store, pos, token_address, {**A_TOKEN, "refresh_token": ROTATED})
    set_row(database, pos, "expires_at = statement_timestamp() - interval '1 second'")
    newer = KEY.seal("n3w3r-r3fr3sh", Place(pos.tenant_id, POS, "read.#refresh"))
    meanwhile(monkeypatch, lambda: set_row(database, pos, "refresh_sealed = %(s)s", s=newer))

    signed_in(store, pos, token_address)

    assert token_address.received[1].form["refresh_token"] == ["n3w3r-r3fr3sh"]


def test_an_edit_after_the_side_was_read_never_has_the_old_refresh_token_signed_in_with(
    store: Store, pos: Context, token_address: TokenAddress, monkeypatch: pytest.MonkeyPatch
):
    def read_then_edited(*args: Any) -> object:
        found = read_side_values(*args)
        set_secret_value(store, pos, "refresh-token", "p4st3d-4g41n")  # an operator's edit, committed meanwhile
        return found

    monkeypatch.setattr("fcon_server.connections.tokens.read_side_values", read_then_edited)
    token_address.answers(body=A_TOKEN)

    get(store, pos)

    assert [each.form["refresh_token"] for each in token_address.received] != [[REFRESH_TOKEN]]


def test_a_lease_left_by_a_worker_that_stopped_is_taken(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    get(store, pos, allow_http=False)
    set_row(database, pos, "lease_id = %(l)s, lease_until = statement_timestamp() - interval '1 second'", l=new_id())

    assert isinstance(signed_in(store, pos, token_address), Token)


def test_a_refresh_token_given_before_another_key_is_left_for_the_operators(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    signed_in(store, pos, token_address, {**A_TOKEN, "refresh_token": ROTATED})
    set_row(database, pos, "refresh_key_id = 'another-key', expires_at = statement_timestamp()")

    signed_in(store, pos, token_address)

    assert token_address.received[1].form["refresh_token"] == [REFRESH_TOKEN]


def test_a_secret_sealed_under_another_key_is_not_set(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    database(
        "UPDATE fcon.connection_secret SET key_id = 'another-key' WHERE tenant_id = %(t)s AND secret = 'read.refresh-token'",
        t=pos.tenant_id,
    )

    assert get(store, pos) == SignInFailed("sign-in failed: the refresh token isn't set. Fix the connection's secrets")


def test_a_token_got_after_another_worker_took_the_lease_is_dropped(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(body=A_TOKEN)
    token_address.server.before_answer = lambda: set_row(database, pos, "lease_id = %(l)s", l=new_id())

    get(store, pos)

    assert token_row(database, pos)["token_id"] is None


def test_a_token_got_after_the_side_was_edited_is_dropped(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(body=A_TOKEN)
    token_address.server.before_answer = lambda: set_row(database, pos, "generation = generation + 1")

    assert get(store, pos) == WaitForSignIn(timedelta(seconds=5))
    assert token_row(database, pos)["token_id"] is None


def test_a_refusal_got_after_the_side_was_edited_is_dropped(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(401, {"error": "invalid_client"})
    token_address.server.before_answer = lambda: set_row(database, pos, "generation = generation + 1")

    get(store, pos)

    assert token_row(database, pos)["failure"] is None


def test_a_busy_answer_got_after_the_side_was_edited_is_dropped(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(503, {})
    token_address.server.before_answer = lambda: set_row(database, pos, "generation = generation + 1")

    get(store, pos)

    assert token_row(database, pos)["backoff_s"] is None


def test_a_new_refresh_token_is_kept_when_another_worker_took_the_lease_meanwhile(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(body={**A_TOKEN, "refresh_token": ROTATED})
    token_address.server.before_answer = lambda: set_row(database, pos, "lease_id = %(l)s", l=new_id())

    get(store, pos)
    row = token_row(database, pos)

    assert row["token_id"] is None
    assert (
        KEY.open(bytes(row["refresh_sealed"]), row["refresh_key_id"], Place(pos.tenant_id, POS, "read.#refresh"))
        == ROTATED
    )


def test_a_new_refresh_token_is_dropped_when_another_worker_kept_its_own_meanwhile(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    """A call that outlasted its lease: the worker that took the lease signed in since, and its refresh token is the one in force."""
    theirs = KEY.seal("th31r-r3fr3sh", Place(pos.tenant_id, POS, "read.#refresh"))
    token_address.answers(body={**A_TOKEN, "refresh_token": ROTATED})
    token_address.server.before_answer = lambda: set_row(
        database,
        pos,
        "lease_id = %(l)s, refresh_sealed = %(s)s, refresh_key_id = %(k)s, refresh_hash = 'theirs', "
        "refresh_hash_key_id = %(k)s",
        l=new_id(),
        s=theirs,
        k=KEY.key_id,
    )

    get(store, pos)

    assert token_row(database, pos)["refresh_hash"] == "theirs"


def test_a_new_refresh_token_is_kept_when_the_secrets_were_sealed_again_meanwhile(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    """The key changed: the side's hash moved to the new key during the call, its refresh token the same (reseal-secrets)."""
    changed = EncryptionKey(OTHER_KEY_TEXT, KEY_TEXT)
    token_address.answers(body={**A_TOKEN, "refresh_token": ROTATED})
    token_address.server.before_answer = lambda: set_row(
        database,
        pos,
        "lease_id = %(l)s, refresh_hash = %(h)s, refresh_hash_key_id = %(k)s",
        l=new_id(),
        h=changed.keyed_hash(REFRESH_TOKEN, REFRESH_HASH),
        k=changed.key_id,
    )

    get(store, pos, key=changed)
    row = token_row(database, pos)

    assert row["refresh_hash"] == changed.keyed_hash(ROTATED, REFRESH_HASH)


# -- audited and logged, never a secret ------------------------------------------------------


def audit_records(database: Database, context: Context) -> list[dict[str, Any]]:
    return database(
        "SELECT action, row_key, after FROM fcon.audit WHERE tenant_id = %(t)s AND table_name = 'fcon.connection_token' "
        "ORDER BY created_at",
        t=context.tenant_id,
    )


def test_a_failed_sign_in_is_audited_naming_the_connection_side_and_failure(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token_address.answers(401, {"error": "invalid_client"})
    get(store, pos)

    after = audit_records(database, pos)[-1]["after"]

    assert (after["connection"], after["side"], after["failure"]) == (POS, "read", "invalid_client")


def test_a_new_token_is_audited_without_its_value(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    signed_in(store, pos, token_address, {**A_TOKEN, "refresh_token": ROTATED})

    shown = json.dumps(audit_records(database, pos), default=str)

    assert '"token_id"' in shown
    for secret in (ACCESS_TOKEN, ROTATED, CLIENT_SECRET, REFRESH_TOKEN):
        assert secret not in shown


def test_a_claim_is_not_audited(store: Store, pos: Context, token_address: TokenAddress, database: Database):
    token_address.answers(503, {})
    before = len(audit_records(database, pos))  # the row made, and the operator's edits

    get(store, pos)

    assert len(audit_records(database, pos)) == before


def test_each_token_call_is_logged_never_with_a_token(
    store: Store, pos: Context, token_address: TokenAddress, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO, logger="fcon.connections")
    token_address.answers(401, {"error": "invalid_client"})
    get(store, pos)

    lines = [record.getMessage() for record in caplog.records if record.name == "fcon.connections"]

    assert lines == [f"tenant {pos.tenant_id}: connection {POS}, read side: token call refused (invalid_client)"]


def test_an_issued_token_call_is_logged_without_its_token(
    store: Store, pos: Context, token_address: TokenAddress, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO, logger="fcon.connections")
    signed_in(store, pos, token_address)

    lines = [record.getMessage() for record in caplog.records if record.name == "fcon.connections"]

    assert lines == [f"tenant {pos.tenant_id}: connection {POS}, read side: token call issued"]


def test_a_token_never_prints_its_value(store: Store, pos: Context, token_address: TokenAddress):
    assert ACCESS_TOKEN not in repr(signed_in(store, pos, token_address))


# -- what signs in ---------------------------------------------------------------------------


def test_a_connector_bound_from_no_package_that_signs_in_has_no_side_sign_in():
    assert side_sign_in({"class": "erp.Prices", "described": {}, "settings_schema": None, "connection": "erp"}) is None


def test_a_connectors_side_sign_in_names_its_connection_side_and_declaration():
    found = side_sign_in(connector())

    assert found is not None
    assert (found.connection, found.side, found.declaration) == (POS, "read", declared())


def test_the_addresses_fingerprint_differs_for_another_token_address():
    assert addresses_fingerprint("https://a.example.test/t", BASE_URL) != addresses_fingerprint(
        "https://b.example.test/t", BASE_URL
    )


def test_a_token_id_is_kept_with_the_token(store: Store, pos: Context, token_address: TokenAddress, database: Database):
    token = signed_in(store, pos, token_address)

    assert isinstance(token.token_id, UUID)
    assert token.token_id == token_row(database, pos)["token_id"]


# -- a token turned down in a task (design decision 8) ----------------------------------------


def handed(token: Token) -> HandedToken:
    return HandedToken(POS, "read", token.token_id)


def turn_down(store: Store, context: Context, token: Token, *, rerun_used: bool = False) -> str:
    with store.transaction(context) as tx:
        return turned_down(tx, handed(token), rerun_used=rerun_used)


def test_a_token_turned_down_is_marked_stale(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token = signed_in(store, pos, token_address)

    turn_down(store, pos, token)

    assert token_row(database, pos)["stale_token_id"] == token.token_id


def test_a_task_whose_token_is_turned_down_first_is_run_again(store: Store, pos: Context, token_address: TokenAddress):
    token = signed_in(store, pos, token_address)

    assert turn_down(store, pos, token) == "rerun"


def test_a_token_turned_down_after_a_newer_one_was_got_leaves_the_newer_in_use(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    old = signed_in(store, pos, token_address)
    set_row(database, pos, "stale_token_id = token_id")
    newer = signed_in(store, pos, token_address)

    turn_down(store, pos, old)

    assert (token_row(database, pos)["token_id"], token_row(database, pos)["stale_token_id"]) == (
        newer.token_id,
        old.token_id,
    )


def test_a_newer_token_turned_down_again_pauses_the_side_for_5_minutes(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token = signed_in(store, pos, token_address)

    turn_down(store, pos, token, rerun_used=True)
    row = token_row(database, pos)

    assert row["paused_until"] - row["failed_at"] == timedelta(minutes=5)
    assert (row["paused_token_id"], row["next_attempt_at"], row["failure"]) == (
        token.token_id,
        row["paused_until"],
        "rejected",
    )


def test_a_task_whose_newer_token_is_turned_down_again_fails(store: Store, pos: Context, token_address: TokenAddress):
    token = signed_in(store, pos, token_address)

    assert turn_down(store, pos, token, rerun_used=True) == "paused"


def test_a_paused_side_has_its_token_marked_stale(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token = signed_in(store, pos, token_address)

    turn_down(store, pos, token, rerun_used=True)

    assert token_row(database, pos)["stale_token_id"] == token.token_id


def test_a_pause_is_audited(store: Store, pos: Context, token_address: TokenAddress, database: Database):
    token = signed_in(store, pos, token_address)

    turn_down(store, pos, token, rerun_used=True)
    after = audit_records(database, pos)[-1]["after"]

    assert (after["failure"], after["paused_token_id"]) == ("rejected", str(token.token_id))


def test_a_token_already_known_turned_down_runs_its_task_again(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token = signed_in(store, pos, token_address)
    turn_down(store, pos, token)

    assert turn_down(store, pos, token, rerun_used=True) == "rerun"
    assert token_row(database, pos)["paused_until"] is None


def test_a_token_no_longer_the_sides_runs_its_task_again(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    old = signed_in(store, pos, token_address)
    set_row(database, pos, "stale_token_id = token_id")
    signed_in(store, pos, token_address)

    assert turn_down(store, pos, old, rerun_used=True) == "rerun"
    assert token_row(database, pos)["paused_until"] is None


def test_marking_a_token_stale_is_not_audited(
    store: Store, pos: Context, token_address: TokenAddress, database: Database
):
    token = signed_in(store, pos, token_address)
    before = len(audit_records(database, pos))

    turn_down(store, pos, token)

    assert len(audit_records(database, pos)) == before
