"""A read or deliver task of a side whose operator chose how it signs in, run by a worker (spec: sign-in-choice, connections).

The host is handed the side's one secret for its web client alone, never among the settings the
package's code reads; a side part set fails before any call, saying what to set; one with no
value at all is not configured, as before.
"""

import secrets
from base64 import b64encode
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import UUID

import pytest
from choice_host_kit import FLOWS, WebApi, given, install, serving
from choice_kit import CLIENT_SECRET, SHOP_API, SHOP_KEY, SHOP_PASSWORD
from connections_kit import KEY_TEXT, OTHER_KEY_TEXT, REASON
from token_address_kit import TokenAddress

from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.claims import claim
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.deliveries import run_deliver
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.reads import RunningTask, run_read

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

KEY = EncryptionKey(KEY_TEXT)
BASIC = "Basic " + b64encode(f"feather:{SHOP_PASSWORD}".encode()).decode()


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class Ended:
    """How a task ended: its state, and its last attempt's error."""

    state: str
    error: str | None


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_ENDED = """
    SELECT task.state, attempt.error_message AS error
    FROM fcon.task AS task JOIN fcon.task_attempt AS attempt
        ON attempt.tenant_id = %(tenant_id)s AND attempt.task_id = task.id
    WHERE task.tenant_id = %(tenant_id)s AND task.id = %(id)s ORDER BY attempt.attempt DESC LIMIT 1
"""


@dataclass
class Shop:
    """The flow package recorded with the shop's connector package beside it, its host, and what the tests do with them."""

    store: Store
    tenant: Context
    code: HostedCode
    host: Host
    notes: Path
    key: EncryptionKey = KEY

    def operator(self) -> Caller:
        return Caller(replace(self.tenant, reason=REASON), Role.OPERATOR)

    def sets(self, side: str, **values: str) -> None:
        for name, value in values.items():
            set_setting(self.store, self.operator(), Target(SHOP_API, f"{side}.{name}"), value, allow_http=True)

    def seals(self, side: str, name: str, value: str) -> None:
        set_secret(self.store, self.operator(), Target(SHOP_API, f"{side}.{name}"), value, key=KEY)

    def entry(self, name: str) -> UUID:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Id, _ENTRY, {"name": f"{self.code.hosted.package}.{name}"})
        assert found is not None
        return found.id

    def read(self) -> Ended:
        with self.store.transaction(self.tenant) as tx:
            partition = ensure_partition(tx, self.entry("orders"), parse_scheme(""), {})
            flow = self.entry("orders-to-shop")
            run_id = add_run(tx, NewRun(flow_id=flow, started_by="backfill"))
            assert run_id is not None
            start_run(tx, run_id)
            add_task(tx, NewTask("read", flow, "1.0", run_id=run_id, partition_id=partition.id))
            claimed = claim(tx, default_settings())
        assert claimed is not None
        task = RunningTask(claimed, default_settings(), key=self.key, allow_http=True)
        run_read(self.store, self.tenant, task, self.host, self.code)
        return self.ended(claimed.id)

    def deliver(self) -> Ended:
        read = start_read(self.store, self.tenant, Dataset(self.entry("orders"), "id"))
        read.add([{"id": "1001", "sku": "SKU-1"}])
        read.seal()
        with self.store.transaction(self.tenant) as tx:
            claimed = claim(tx, default_settings(), hosted=[(self.code.hosted.package, "1.0")], kinds=["deliver"])
        assert claimed is not None
        task = RunningTask(claimed, default_settings(), key=KEY, allow_http=True)
        run_deliver(self.store, self.tenant, task, self.host, self.code)
        return self.ended(claimed.id)

    def ended(self, task_id: UUID) -> Ended:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Ended, _ENDED, {"id": task_id})
        assert found is not None
        return found


@pytest.fixture
def api() -> Iterator[WebApi]:
    yield from serving()


@pytest.fixture
def shop(store: Store, tenant: Context, record_package: Callable[[str], HostedCode], tmp_path: Path) -> Iterator[Shop]:
    module = f"shop_{secrets.token_hex(4)}"
    notes = install(tmp_path, module)
    code = record_package(FLOWS % {"module": module})
    host = start_host(code)
    yield Shop(store, tenant, code, host, notes)
    host.close()


def test_a_read_sends_the_key_in_the_header_the_operator_named(shop: Shop, api: WebApi):
    shop.sets("read", sign_in="api_key", base_url=api.url, header="X-Shop-Key")
    shop.seals("read", "api-key", SHOP_KEY)

    ended = shop.read()

    assert (ended.state, [call.get("x-shop-key") for call in api.calls]) == ("done", [SHOP_KEY])


def test_a_read_is_given_the_address_alone_of_the_sign_ins_fields(shop: Shop, api: WebApi):
    shop.sets("read", sign_in="api_key", base_url=api.url, page_size="50")
    shop.seals("read", "api-key", SHOP_KEY)

    shop.read()

    given_ = given(shop.notes)
    assert (given_["base_url"], given_["page_size"]) == (api.url, 50)
    assert [given_[name] for name in ("sign_in", "api_key", "password", "client_secret")] == [None] * 4


def test_a_delivery_signs_in_with_the_write_sides_user_and_password(shop: Shop, api: WebApi):
    shop.sets("write", sign_in="password", base_url=api.url, user="feather")
    shop.seals("write", "password", SHOP_PASSWORD)

    ended = shop.deliver()

    assert (ended.state, [call.get("authorization") for call in api.calls]) == ("done", [BASIC])


def test_a_read_with_no_sign_in_sends_nothing_of_one(shop: Shop, api: WebApi):
    shop.sets("read", sign_in="none", base_url=api.url)

    ended = shop.read()

    assert (ended.state, ["authorization" in call for call in api.calls]) == ("done", [False])


def test_a_read_by_client_details_sends_the_access_token(shop: Shop, api: WebApi, token_address: TokenAddress):
    shop.sets("read", sign_in="client_details", base_url=api.url, token_url=token_address.url, client_id="feather")
    shop.seals("read", "client-secret", CLIENT_SECRET)
    token_address.answers(body={"access_token": "acc3ss-t0k3n", "expires_in": 3600})

    ended = shop.read()

    assert (ended.state, [call.get("authorization") for call in api.calls]) == ("done", ["Bearer acc3ss-t0k3n"])


def test_a_client_refused_fails_the_read_as_any_oauth2_side(shop: Shop, api: WebApi, token_address: TokenAddress):
    shop.sets("read", sign_in="client_details", base_url=api.url, token_url=token_address.url, client_id="feather")
    shop.seals("read", "client-secret", CLIENT_SECRET)
    token_address.answers(400, {"error": "invalid_client"})

    said = "sign-in failed: the client is not accepted. Fix the connection's secrets"
    assert (shop.read(), api.calls) == (Ended("failed", said), [])


def test_a_key_the_system_refuses_fails_the_read_for_good(shop: Shop, api: WebApi):
    shop.sets("read", sign_in="api_key", base_url=api.url)
    shop.seals("read", "api-key", SHOP_KEY)
    api.refuses()

    ended = shop.read()

    said = "shop-api's system refused the API key of the read side: check the connection's sign-in"
    assert (ended.state, said in str(ended.error)) == ("failed", True)


# -- a side that can't sign in fails before any call ------------------------------------------------


def test_a_side_with_no_value_is_not_configured(shop: Shop, api: WebApi):
    ended = shop.read()

    assert (ended.state, "read not configured" in str(ended.error)) == ("failed", True)


def test_a_side_with_values_and_no_kind_says_none_is_chosen(shop: Shop, api: WebApi):
    shop.sets("read", base_url=api.url)

    assert shop.read() == Ended("failed", "how the read side of shop-api signs in isn't chosen")


def test_a_key_not_set_fails_the_read_before_any_call(shop: Shop, api: WebApi):
    shop.sets("read", sign_in="api_key", base_url=api.url)

    assert (shop.read(), api.calls) == (Ended("failed", "the API key of the read side of shop-api isn't set"), [])


def test_every_value_not_set_is_named(shop: Shop):
    shop.sets("write", sign_in="password")

    said = "the address, user and password of the write side of shop-api aren't set"
    assert shop.deliver() == Ended("failed", said)


def test_a_key_the_worker_cannot_open_is_as_one_not_set(shop: Shop, api: WebApi):
    shop.sets("read", sign_in="api_key", base_url=api.url)
    shop.seals("read", "api-key", SHOP_KEY)
    shop.key = EncryptionKey(OTHER_KEY_TEXT)

    assert (shop.read(), api.calls) == (Ended("failed", "the API key of the read side of shop-api isn't set"), [])


_MOVED = """
    UPDATE fcon.connection_setting SET value = %(value)s
    WHERE tenant_id = %(tenant_id)s AND connection = 'shop-api' AND setting = 'read.base_url'
"""


def test_a_key_saved_for_another_address_is_never_sent(shop: Shop, api: WebApi):
    shop.sets("read", sign_in="api_key", base_url="https://api.shop.example")
    shop.seals("read", "api-key", SHOP_KEY)
    with shop.store.transaction(shop.tenant) as tx:  # past the edits, which clear the key
        tx.execute(_MOVED, {"value": api.url})

    said = "the API key of the read side of shop-api must be set again: its address changed"
    assert (shop.read(), api.calls) == (Ended("failed", said), [])
