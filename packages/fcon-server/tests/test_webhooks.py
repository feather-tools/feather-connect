"""The webhook receiver, `POST /hooks/<dataset>` (webhooks decisions 1, 2, 4 and 5; ADR 0043).

A request is checked against its `X-Fcon-Signature`, an HMAC-SHA256 of its exact body under the
dataset's webhook secret, before anything is read from it; every refusal before a good signature
is the same 401, its reason in the log. A signed request's events are stored through the inbox in
one transaction. The receiver works in the tenant `default`; each test's dataset is its own.
"""

import hashlib
import hmac
import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest
from connections_kit import KEY_TEXT, OTHER_KEY_TEXT, operator
from fastapi.testclient import TestClient
from server_kit import PushedCatalog, a_catalog, a_pushed_catalog

from fcon_server.app import create_app
from fcon_server.connections.changing import Target, set_secret
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.events.webhooks import LARGEST_REQUEST
from fcon_server.signing import SecretKeys
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
DEFAULT = Context(request_tenant(), "system:test", "test-webhooks")
WEBHOOK = "shop_webhook"
SECRET = "s1gn1ng-s3cret-0f-the-shop"
EVENT = {"id": "evt-1", "record": {"order_id": 1001, "status": "paid"}}


def client_with(database_url: str, key: EncryptionKey | None) -> TestClient:
    return TestClient(create_app(database_url, keys=KEYS, pool_size=1, encryption_key=key))


@pytest.fixture
def hooks(database_url: str) -> Iterator[TestClient]:
    """A client of the whole app, holding the key the webhook secrets are sealed under."""
    with client_with(database_url, EncryptionKey(KEY_TEXT)) as client:
        yield client


def a_webhook(store: Store, *, secret: str | None = SECRET, **more: Any) -> PushedCatalog:
    """A dataset of the tenant `default` sent by a webhook, its secret set to `secret` unless None.

    `more` goes to `a_pushed_catalog`, such as a polled dataset's other triggers.
    """
    catalog = a_pushed_catalog(store, DEFAULT, webhook=WEBHOOK, **more)
    if secret is not None:
        target = Target(catalog.connection, WEBHOOK)
        set_secret(store, operator(DEFAULT), target, secret, key=EncryptionKey(KEY_TEXT))
    return catalog


@pytest.fixture
def webhook(store: Store) -> PushedCatalog:
    return a_webhook(store)


def signed(body: bytes, secret: str = SECRET) -> dict[str, str]:
    return {"X-Fcon-Signature": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}


def send(client: TestClient, dataset: str, payload: object, secret: str = SECRET):
    body = json.dumps(payload).encode()
    return client.post(f"/hooks/{dataset}", content=body, headers=signed(body, secret))


@dataclass(frozen=True)
class _Count:
    count: int


def waiting(store: Store, catalog: PushedCatalog) -> int:
    with store.transaction(DEFAULT) as tx:
        found = tx.fetch_one(
            _Count,
            "SELECT count(*) FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": catalog.dataset_id},
        )
    assert found is not None
    return found.count


def refusals(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == "fcon.webhooks"]


# -- signed requests ----------------------------------------------------------------------------------


def test_a_signed_event_is_taken(hooks: TestClient, webhook: PushedCatalog):
    answer = send(hooks, webhook.dataset, EVENT)

    assert (answer.status_code, answer.json()) == (202, {"taken": 1, "repeated": 0})


def test_a_signed_event_waits_in_the_inbox(hooks: TestClient, store: Store, webhook: PushedCatalog):
    send(hooks, webhook.dataset, EVENT)

    assert waiting(store, webhook) == 1


def test_a_list_of_signed_events_is_taken_whole(hooks: TestClient, webhook: PushedCatalog):
    second = {"id": "evt-2", "record": {"order_id": 1002, "status": "paid"}}

    assert send(hooks, webhook.dataset, [EVENT, second]).json() == {"taken": 2, "repeated": 0}


def test_a_request_sent_twice_is_counted_as_a_repeat(hooks: TestClient, webhook: PushedCatalog):
    send(hooks, webhook.dataset, EVENT)

    assert send(hooks, webhook.dataset, EVENT).json() == {"taken": 0, "repeated": 1}


def test_a_taken_request_is_logged_with_its_counts(
    hooks: TestClient, webhook: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        send(hooks, webhook.dataset, EVENT)

    [line] = refusals(caplog)
    assert f"took a webhook request to {webhook.dataset!r}" in line
    assert line.endswith("1 taken, 0 repeated")


# -- refused before a good signature ------------------------------------------------------------------


def test_a_request_signed_with_another_secret_is_refused(hooks: TestClient, webhook: PushedCatalog):
    answer = send(hooks, webhook.dataset, EVENT, secret="an0ther-s3cret-0f-someone")

    assert (answer.status_code, answer.json()) == (401, {"error": "not-signed"})


def test_a_request_refused_keeps_nothing(hooks: TestClient, store: Store, webhook: PushedCatalog):
    send(hooks, webhook.dataset, EVENT, secret="an0ther-s3cret-0f-someone")

    assert waiting(store, webhook) == 0


def test_an_unsigned_request_is_refused(hooks: TestClient, webhook: PushedCatalog):
    answer = hooks.post(f"/hooks/{webhook.dataset}", json=EVENT)

    assert (answer.status_code, answer.json()) == (401, {"error": "not-signed"})


def test_a_signature_without_its_scheme_is_refused(hooks: TestClient, webhook: PushedCatalog):
    body = json.dumps(EVENT).encode()
    bare = signed(body)["X-Fcon-Signature"].removeprefix("sha256=")

    answer = hooks.post(f"/hooks/{webhook.dataset}", content=body, headers={"X-Fcon-Signature": bare})

    assert answer.status_code == 401


def test_a_signature_of_another_body_is_refused(hooks: TestClient, webhook: PushedCatalog):
    body = json.dumps(EVENT).encode()

    answer = hooks.post(f"/hooks/{webhook.dataset}", content=body + b" ", headers=signed(body))

    assert answer.status_code == 401


def test_a_refusal_is_logged_with_its_reason_never_the_signature(
    hooks: TestClient, webhook: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    body = json.dumps(EVENT).encode()
    signature = signed(body, "an0ther-s3cret-0f-someone")
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        hooks.post(f"/hooks/{webhook.dataset}", content=body, headers=signature)

    [line] = refusals(caplog)
    assert f"refused a webhook request to {webhook.dataset!r}" in line
    assert line.endswith("its signature is missing or wrong")
    assert signature["X-Fcon-Signature"] not in line
    assert "1001" not in line


@pytest.mark.parametrize(
    ("name", "reason"),
    [("shop-nowhere.orders", "the catalog has no such dataset"), ("bad name", "the catalog has no such dataset")],
    ids=["unknown", "not-a-name"],
)
def test_a_dataset_the_catalog_does_not_have_is_refused_alike(
    hooks: TestClient, caplog: pytest.LogCaptureFixture, name: str, reason: str
):
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        answer = send(hooks, name, EVENT)

    assert (answer.status_code, answer.json()) == (401, {"error": "not-signed"})
    assert refusals(caplog)[0].endswith(reason)


@dataclass(frozen=True)
class _Name:
    name: str


def test_a_dataset_not_fed_by_events_is_refused_alike(
    hooks: TestClient, store: Store, caplog: pytest.LogCaptureFixture
):
    dataset_id, _ = a_catalog(store, DEFAULT, {})
    with store.transaction(DEFAULT) as tx:
        read = tx.fetch_one(
            _Name,
            "SELECT name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": dataset_id},
        )
    assert read is not None
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        answer = send(hooks, read.name, EVENT)

    assert answer.status_code == 401
    assert refusals(caplog)[0].endswith("the dataset is not fed by events")


def test_a_dataset_taken_out_of_the_code_is_refused_alike(
    hooks: TestClient, database_url: str, webhook: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    with psycopg.connect(database_url) as connection:  # as recording a version without it retires it
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", (webhook.dataset_id,))
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        answer = send(hooks, webhook.dataset, EVENT)

    assert (answer.status_code, answer.json()) == (401, {"error": "not-signed"})
    assert refusals(caplog)[0].endswith("the dataset is no longer in the code")


def test_a_pushed_dataset_whose_code_names_no_webhook_secret_is_refused_alike(
    hooks: TestClient, store: Store, caplog: pytest.LogCaptureFixture
):
    pushed = a_pushed_catalog(store, DEFAULT)
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        answer = send(hooks, pushed.dataset, EVENT)

    assert answer.status_code == 401
    assert refusals(caplog)[0].endswith("its code names no webhook secret")


def test_a_signed_event_to_a_polled_dataset_that_takes_pushes_is_taken(hooks: TestClient, store: Store):
    polled = a_webhook(store, event_kind="trigger", polled_with="pushes")

    answer = send(hooks, polled.dataset, EVENT)

    assert (answer.status_code, answer.json()) == (202, {"taken": 1, "repeated": 0})


def test_a_polled_dataset_compared_without_pushes_is_refused_alike(
    hooks: TestClient, store: Store, caplog: pytest.LogCaptureFixture
):
    compared = a_webhook(store, secret=None, event_kind="trigger", polled_with="compare")
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        answer = send(hooks, compared.dataset, EVENT)

    assert answer.status_code == 401
    assert refusals(caplog)[0].endswith("its code names no webhook secret")


def test_a_webhook_whose_secret_is_not_set_is_refused_saying_so(
    hooks: TestClient, store: Store, caplog: pytest.LogCaptureFixture
):
    unset = a_webhook(store, secret=None)
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        answer = send(hooks, unset.dataset, EVENT)

    assert answer.status_code == 401
    assert refusals(caplog)[0].endswith(f"the webhook's secret {WEBHOOK} is not set")


def test_a_secret_sealed_under_another_key_is_refused_alike(
    database_url: str, webhook: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    with (
        client_with(database_url, EncryptionKey(OTHER_KEY_TEXT)) as other,
        caplog.at_level(logging.INFO, "fcon.webhooks"),
    ):
        answer = send(other, webhook.dataset, EVENT)

    assert answer.status_code == 401
    assert f"the webhook's secret {WEBHOOK} cannot be opened" in refusals(caplog)[0]


def test_a_server_without_an_encryption_key_refuses_alike(
    database_url: str, webhook: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    with client_with(database_url, None) as keyless, caplog.at_level(logging.INFO, "fcon.webhooks"):
        answer = send(keyless, webhook.dataset, EVENT)

    assert answer.status_code == 401
    assert refusals(caplog)[0].endswith("the server has no FCON_ENCRYPTION_KEY to open the webhook's secret")


# -- too large ----------------------------------------------------------------------------------------


def test_a_request_whose_length_is_over_the_cap_is_refused(hooks: TestClient, webhook: PushedCatalog):
    body = b" " * (LARGEST_REQUEST + 1)

    answer = hooks.post(f"/hooks/{webhook.dataset}", content=body, headers=signed(body))

    assert (answer.status_code, answer.json()) == (413, {"error": "too-large"})


def test_a_chunked_request_over_the_cap_is_refused(hooks: TestClient, webhook: PushedCatalog):
    chunk = b" " * (LARGEST_REQUEST // 2 + 1)

    answer = hooks.post(f"/hooks/{webhook.dataset}", content=iter([chunk, chunk]))

    assert answer.status_code == 413


def test_a_request_at_the_cap_is_read(hooks: TestClient, webhook: PushedCatalog):
    body = json.dumps(EVENT).encode().ljust(LARGEST_REQUEST)

    assert hooks.post(f"/hooks/{webhook.dataset}", content=body, headers=signed(body)).status_code == 202


# -- refused after a good signature -------------------------------------------------------------------


def test_an_event_the_hub_cannot_take_refuses_the_request_by_its_place(hooks: TestClient, webhook: PushedCatalog):
    answer = send(hooks, webhook.dataset, [EVENT, {"record": {"order_id": 1002}}])

    assert (answer.status_code, answer.json()) == (
        400,
        {"error": "event-refused", "message": "event 2: an event needs its id, a text"},
    )


def test_an_event_refused_keeps_none_of_the_request(hooks: TestClient, store: Store, webhook: PushedCatalog):
    send(hooks, webhook.dataset, [EVENT, {"id": "evt-2", "record": {"amount": 5}}])

    assert waiting(store, webhook) == 0


def test_a_signed_body_that_is_not_json_is_refused(hooks: TestClient, webhook: PushedCatalog):
    body = b"order 1001 paid"

    answer = hooks.post(f"/hooks/{webhook.dataset}", content=body, headers=signed(body))

    assert (answer.status_code, answer.json()["error"]) == (400, "event-refused")


def test_an_event_refused_is_logged_by_its_place_never_with_what_the_sender_wrote(
    hooks: TestClient, webhook: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        answer = send(hooks, webhook.dataset, [EVENT, {"id": "evt-2", "card_number\nforged": "4111"}])

    [line] = refusals(caplog)
    assert line.endswith("event 2 was refused")
    assert "card_number" not in line
    assert "card_number" in answer.json()["message"]  # the sender is told what is wrong


def test_a_body_that_is_not_json_is_logged_as_such(
    hooks: TestClient, webhook: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    body = b"order 1001 paid"
    with caplog.at_level(logging.INFO, logger="fcon.webhooks"):
        hooks.post(f"/hooks/{webhook.dataset}", content=body, headers=signed(body))

    assert refusals(caplog)[0].endswith("its body is not an event object or a list of them")


def test_a_signed_request_naming_another_sites_origin_is_taken(hooks: TestClient, webhook: PushedCatalog):
    body = json.dumps(EVENT).encode()

    answer = hooks.post(
        f"/hooks/{webhook.dataset}", content=body, headers=signed(body) | {"Origin": "https://shop.example.test"}
    )

    assert answer.status_code == 202
