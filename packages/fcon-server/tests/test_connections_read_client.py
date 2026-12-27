"""The write side's client from the read side's, in the worker's snapshot (spec: sap-s4-cpi-connector; issue 218).

write-side-read-client design decisions 1 and 2. Each test records a package version whose
connection signs in by client credentials, its write side using the read side's client unless the
operator sets its own, sets the read side's values, and reads the write side's sign-in in one
snapshot (`read_side_values`): an unset client id and client secret are the read side's, the
secret only while it was saved for the write side's addresses, and a token got with the read
side's old secret is not used.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import psycopg
import pytest
from connections_kit import KEY_TEXT, operator, recorder, viewer

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Changed, Target, clear_secret, set_secret, set_setting
from fcon_server.connections.refusals import NeedsAReasonError, SecretNotClearableError, UnknownSecretError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_values import SideSignIn, SideValues, read_side_values, side_sign_in
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import NotAllowedError

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
ERP = "shop-erp"
TOKEN_URL = "https://erp.example.test/oauth/token"
OTHER_TOKEN_URL = "https://other.example.test/oauth/token"
BASE_URL = "https://erp.example.test/api"
READ_CLIENT = "erp-client"
READ_SECRET = "r34d-cl13nt-s3cr3t"
WRITE_CLIENT = "erp-poster"
WRITE_SECRET = "wr1t3-cl13nt-s3cr3t"


class ErpConnection(fc.Settings):
    """What an operator sets for a side of the ERP: its addresses and its client, none given by the code."""

    token_url: str | None = None
    base_url: str | None = None
    client_id: str | None = None
    client_secret: fc.Secret = fc.Secret("client-secret")


class ErpWithClient(ErpConnection):
    """The ERP's connection whose code gives a client id."""

    client_id: str | None = "code-client"


def declared(*, write_uses_read_client: bool = True) -> OAuth2:
    return OAuth2(
        grant="client_credentials",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        base_url="base_url",
        write_uses_read_client=write_uses_read_client,
    )


def connector(sign_in: OAuth2, connection: type[fc.Settings]) -> dict[str, Any]:
    """The ERP package's sales operation on the write side of "shop-erp", as the kit writes it."""
    return {
        "class": "erp.PostSales",
        "described": {},
        "settings_schema": sign_in.marked(connection.schema()),
        "connection": ERP,
        "side": "write",
        "sign_in": sign_in.as_json(),
    }


def shop(sign_in: OAuth2, connection: type[fc.Settings]) -> PackageDefinitions:
    """shop-flows, whose sales are posted through the ERP package's operation."""
    return read_definitions(
        {
            "package": "shop-flows",
            "version": "1.0",
            "routes": [{"name": "shop-flows.post-sales", "destination": connector(sign_in, connection)}],
        }
    )


def write_side(sign_in: OAuth2, connection: type[fc.Settings] = ErpConnection) -> SideSignIn:
    found = side_sign_in(connector(sign_in, connection))
    assert found is not None
    return found


def set_value(store: Store, context: Context, name: str, value: str) -> None:
    set_setting(store, operator(context), Target(ERP, name), value)


def set_secret_value(store: Store, context: Context, name: str, value: str) -> None:
    set_secret(store, operator(context), Target(ERP, name), value, key=KEY)


def set_addresses(store: Store, context: Context, side: str, token_url: str = TOKEN_URL) -> None:
    set_value(store, context, f"{side}.token_url", token_url)
    set_value(store, context, f"{side}.base_url", BASE_URL)


def given_erp(
    store: Store, context: Context, sign_in: OAuth2 | None = None, connection: type[fc.Settings] = ErpConnection
) -> None:
    """Records shop-flows and sets the read side in full and the write side's addresses only."""
    record(store, recorder(context), shop(sign_in or declared(), connection))
    set_addresses(store, context, "read")
    set_value(store, context, "read.client_id", READ_CLIENT)
    set_secret_value(store, context, "read.client-secret", READ_SECRET)
    set_addresses(store, context, "write")


def values(store: Store, context: Context, side: SideSignIn | None = None) -> SideValues:
    with store.transaction(context) as tx:
        return read_side_values(tx, context, side or write_side(declared()), KEY)


@dataclass(frozen=True)
class _Generation:
    generation: int


def write_generation(store: Store, context: Context) -> int:
    """The write side's token row's generation, which every edit of its sign-in moves on."""
    query = "SELECT generation FROM fcon.connection_token WHERE tenant_id = %(tenant_id)s AND connection = %(c)s AND side = 'write'"
    with store.transaction(context) as tx:
        found = tx.fetch_one(_Generation, query, {"c": ERP})
    assert found is not None
    return found.generation


def test_a_write_side_without_its_own_client_id_takes_the_read_sides(store: Store, tenant: Context):
    given_erp(store, tenant)

    assert values(store, tenant).parts["client_id"] == READ_CLIENT


def test_a_write_side_without_its_own_client_secret_takes_the_read_sides(store: Store, tenant: Context):
    given_erp(store, tenant)

    assert values(store, tenant).parts["client_secret"] == READ_SECRET


def test_the_write_sides_own_client_id_wins(store: Store, tenant: Context):
    given_erp(store, tenant)
    set_value(store, tenant, "write.client_id", WRITE_CLIENT)

    assert values(store, tenant).parts["client_id"] == WRITE_CLIENT


def test_the_write_sides_own_client_secret_wins(store: Store, tenant: Context):
    given_erp(store, tenant)
    set_secret_value(store, tenant, "write.client-secret", WRITE_SECRET)

    assert values(store, tenant).parts["client_secret"] == WRITE_SECRET


def test_a_client_id_the_code_gives_wins_over_the_read_sides(store: Store, tenant: Context):
    given_erp(store, tenant, connection=ErpWithClient)

    assert values(store, tenant, write_side(declared(), ErpWithClient)).parts["client_id"] == "code-client"


def test_a_write_side_at_another_token_address_has_no_client_secret(store: Store, tenant: Context):
    given_erp(store, tenant)
    set_value(store, tenant, "write.token_url", OTHER_TOKEN_URL)

    assert values(store, tenant).parts["client_secret"] is None


def test_a_read_side_secret_not_used_is_no_secret_saved_for_other_addresses(store: Store, tenant: Context):
    given_erp(store, tenant)
    set_value(store, tenant, "write.token_url", OTHER_TOKEN_URL)

    assert not values(store, tenant).saved_for_other_addresses


def test_a_new_read_side_secret_changes_the_write_sides_fingerprint(store: Store, tenant: Context):
    given_erp(store, tenant)
    before = values(store, tenant).fingerprint

    set_secret_value(store, tenant, "read.client-secret", "n3w-r34d-s3cr3t")

    assert values(store, tenant).fingerprint != before


def test_a_write_side_whose_package_keeps_the_sides_apart_takes_nothing_from_the_read_side(
    store: Store, tenant: Context
):
    apart = declared(write_uses_read_client=False)
    given_erp(store, tenant, apart)

    parts = values(store, tenant, write_side(apart)).parts

    assert (parts["client_id"], parts["client_secret"]) == (None, None)


def test_the_read_side_takes_nothing_from_the_write_side(store: Store, tenant: Context):
    record(store, recorder(tenant), shop(declared(), ErpConnection))
    set_value(store, tenant, "write.client_id", WRITE_CLIENT)

    assert values(store, tenant, replace(write_side(declared()), side="read")).parts["client_id"] is None


@pytest.mark.parametrize(
    "edit",
    [
        lambda store, context: set_value(store, context, "read.client_id", "n3w-erp-client"),
        lambda store, context: set_secret_value(store, context, "read.client-secret", "n3w-r34d-s3cr3t"),
    ],
    ids=["client-id", "client-secret"],
)
def test_a_new_read_side_client_starts_the_write_side_afresh(
    store: Store, tenant: Context, edit: Callable[[Store, Context], None]
):
    given_erp(store, tenant)
    before = write_generation(store, tenant)

    edit(store, tenant)

    assert write_generation(store, tenant) == before + 1


def test_a_new_read_side_address_leaves_the_write_side_as_it_was(store: Store, tenant: Context):
    given_erp(store, tenant)
    before = write_generation(store, tenant)

    set_value(store, tenant, "read.base_url", "https://erp.example.test/api/v2")

    assert write_generation(store, tenant) == before


def test_a_new_read_side_client_leaves_alone_a_write_side_that_keeps_its_own(store: Store, tenant: Context):
    given_erp(store, tenant, declared(write_uses_read_client=False))
    before = write_generation(store, tenant)

    set_secret_value(store, tenant, "read.client-secret", "n3w-r34d-s3cr3t")

    assert write_generation(store, tenant) == before


# -- clearing the write side's own client secret -----------------------------------------------

ONE_CLIENT = "one client again"


def clear(
    store: Store, context: Context, name: str = "write.client-secret", reason: str | None = ONE_CLIENT
) -> Changed:
    return clear_secret(store, operator(context, reason), Target(ERP, name))


def given_own_secret(store: Store, context: Context, sign_in: OAuth2 | None = None) -> None:
    given_erp(store, context, sign_in)
    set_secret_value(store, context, "write.client-secret", WRITE_SECRET)


def audit(database_url: str, context: Context) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT action, row_key, reason FROM fcon.audit"
            " WHERE tenant_id = %s AND table_name = 'fcon.connection_secret' ORDER BY created_at, id",
            (context.tenant_id,),
        ).fetchall()


def test_clearing_the_write_sides_own_client_secret_brings_back_the_read_sides(store: Store, tenant: Context):
    given_own_secret(store, tenant)

    clear(store, tenant)

    assert values(store, tenant).parts["client_secret"] == READ_SECRET


def test_a_cleared_secret_has_no_version(store: Store, tenant: Context):
    given_own_secret(store, tenant)

    assert clear(store, tenant) == Changed(ERP, "write.client-secret", 0)


def test_clearing_a_secret_not_set_changes_nothing(store: Store, tenant: Context, database_url: str):
    given_erp(store, tenant)
    before = audit(database_url, tenant)

    assert (clear(store, tenant), audit(database_url, tenant)) == (Changed(ERP, "write.client-secret", 0), before)


def test_clearing_a_secret_is_audited_with_its_reason(store: Store, tenant: Context, database_url: str):
    given_own_secret(store, tenant)

    clear(store, tenant)

    assert audit(database_url, tenant)[-1][::2] == ("delete", ONE_CLIENT)


def test_clearing_the_write_sides_own_client_secret_starts_the_write_side_afresh(store: Store, tenant: Context):
    given_own_secret(store, tenant)
    before = write_generation(store, tenant)

    clear(store, tenant)

    assert write_generation(store, tenant) == before + 1


def test_clearing_the_read_sides_client_secret_is_refused(store: Store, tenant: Context):
    given_erp(store, tenant)

    with pytest.raises(SecretNotClearableError) as refused:
        clear(store, tenant, "read.client-secret")

    assert str(refused.value) == (
        "only the write side's client secret can be cleared: the write side then uses the read side's"
    )


def test_clearing_a_write_side_secret_its_package_keeps_apart_is_refused(store: Store, tenant: Context):
    given_own_secret(store, tenant, declared(write_uses_read_client=False))

    with pytest.raises(SecretNotClearableError):
        clear(store, tenant)


def test_a_refused_clear_is_audited(store: Store, tenant: Context, database_url: str):
    given_erp(store, tenant)

    with pytest.raises(SecretNotClearableError):
        clear(store, tenant, "read.client-secret")

    assert audit(database_url, tenant)[-1][:2] == ("refused", f"{ERP}/read.client-secret")


def test_a_clear_without_a_reason_is_refused(store: Store, tenant: Context):
    given_own_secret(store, tenant)

    with pytest.raises(NeedsAReasonError):
        clear(store, tenant, reason=None)


def test_a_viewer_cannot_clear_a_secret(store: Store, tenant: Context):
    given_own_secret(store, tenant)

    with pytest.raises(NotAllowedError):
        clear_secret(store, viewer(tenant), Target(ERP, "write.client-secret"))


def test_clearing_a_secret_the_connection_lacks_is_audited_without_its_name(
    store: Store, tenant: Context, database_url: str
):
    given_erp(store, tenant)

    with pytest.raises(UnknownSecretError):
        clear(store, tenant, "write.typed-in-place")

    assert audit(database_url, tenant)[-1][:2] == ("refused", f"{ERP}/(an unknown secret)")
