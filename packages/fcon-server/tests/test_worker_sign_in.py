"""A read or deliver task of a connection that signs in with OAuth2, run by a worker (spec: oauth2-sign-in).

oauth2-tokens design decisions 5 and 6. The flow package reads the POS package's stream
"invoices" and writes its operation "prices" through the connection `shop-pos`; the POS
package, installed beside it, signs in by refresh token and makes only signed-in calls to the
POS's web API, a local server here, noting what its task was given of each sign-in field. The
worker gets the side's token from the shared token service, at a stub token address, before the
host starts: the host is handed the access token, never the sign-in's secrets; a failed sign-in
fails the task, lasting; a sign-in to wait for puts the task off, spending no try.
"""

import json
import secrets
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from uuid import UUID

import psycopg
import pytest
from connections_kit import KEY_TEXT, REASON
from token_address_kit import TokenAddress

from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.operators import retry_task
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
POS = "shop-pos"
CLIENT_SECRET = "cl13nt-s3cr3t"
REFRESH_TOKEN = "r3fr3sh-t0k3n"
ACCESS_TOKEN = "acc3ss-t0k3n"

POS_PACKAGE = """
import json
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Operation, Stream

NOTES = Path(%(notes)r)


class PosConnection(fc.Settings):
    token_url: str = "https://pos.example.test/oauth/token"
    base_url: str = "https://pos.example.test/api"
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


def _noted(ctx):
    given = {}
    for each in type(ctx.settings).setting_fields:
        value = getattr(ctx.settings, each.name, None)
        if isinstance(value, fc.Secret):
            try:
                value = value.reveal()
            except fc.FlowCodeError:
                value = None
        given[each.name] = value
    NOTES.write_text(json.dumps(given), encoding="utf-8")


class Invoices(fc.Source):
    def read(self, ctx, pos, partition=None):
        _noted(ctx)
        answer = ctx.http.signed_in("GET", ctx.settings.base_url + "/invoices")
        yield fc.Block([{"invoice_id": "1", "sku": "SKU-1", "status": answer.status}], last=True)


class Prices(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        ctx.http.signed_in("PUT", ctx.settings.base_url + "/items/" + change.key, body=b"{}")
        return fc.Outcome("applied")


package = ConnectorPackage(
    "fcon-connector-pos",
    system="POS",
    connection=PosConnection,
    capabilities=Capabilities(read_modes=("full",), repeat_safe="update_by_key"),
    streams=[Stream("invoices", Invoices, key="invoice_id", change=fc.Full())],
    operations=[Operation("prices", Prices, key="sku")],
    sign_in=OAuth2(
        grant="refresh_token",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        refresh_token="refresh_token",
        base_url="base_url",
        auth_scheme="Shop-oauthtoken",
    ),
)
"""

FLOWS = """
import fcon_sdk as fc
from %(pos)s import package as pos

invoices = fc.Dataset("invoices", source=pos.stream("invoices", connection="shop-pos"))
flow = fc.Flow("invoices-to-pos", invoices, to=[pos.operation("prices", connection="shop-pos")])
"""


class _Api(ThreadingHTTPServer):
    """The POS's web API: it keeps each call's Authorization header, and answers 401 to the next `rejects` calls."""

    authorizations: list[str | None]
    rejects: int = 0


class _Answers(BaseHTTPRequestHandler):
    """Answers every call 200, or 401 while the API has calls left to reject."""

    def _answer(self) -> None:
        server = cast(_Api, self.server)
        server.authorizations.append(self.headers.get("Authorization"))
        rejected = server.rejects > 0
        server.rejects -= rejected
        self.send_response(401 if rejected else 200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def do_PUT(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture(scope="module")
def api_server() -> Iterator[_Api]:
    """The POS's web API, for the module's tests."""
    server = _Api(("127.0.0.1", 0), _Answers)
    server.authorizations = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def api(api_server: _Api) -> _Api:
    """The POS's web API, accepting tokens, called by no one yet."""
    api_server.authorizations.clear()
    api_server.rejects = 0
    return api_server


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class Task:
    state: str
    tries_spent: int
    error_message: str | None


@dataclass(frozen=True)
class Attempt:
    state: str
    is_chargeable: bool


@dataclass(frozen=True)
class Delivery:
    state: str
    attempts: int


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_TASK = """
    SELECT task.state, task.tries_spent, (
        SELECT error_message FROM fcon.task_attempt AS attempt
        WHERE attempt.tenant_id = %(tenant_id)s AND attempt.task_id = task.id ORDER BY attempt.attempt DESC LIMIT 1
    ) AS error_message
    FROM fcon.task AS task WHERE task.tenant_id = %(tenant_id)s AND task.id = %(id)s
"""
_ATTEMPTS = """
    SELECT state, is_chargeable FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY number
"""
_DELIVERY = """
    SELECT delivery.state, (
        SELECT count(*) FROM fcon.delivery_attempt AS attempt
        WHERE attempt.tenant_id = %(tenant_id)s AND attempt.delivery_id = delivery.id
    ) AS attempts
    FROM fcon.delivery AS delivery WHERE delivery.tenant_id = %(tenant_id)s AND delivery.id = %(id)s
"""


@dataclass
class Shop:
    """The flow package recorded with the POS package beside it, its host, and what the tests do with them."""

    store: Store
    tenant: Context
    code: HostedCode
    host: Host
    notes: Path

    def entry(self, name: str) -> UUID:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Id, _ENTRY, {"name": f"{self.code.hosted.package}.{name}"})
        assert found is not None
        return found.id

    def operator(self) -> Caller:
        return Caller(replace(self.tenant, reason=REASON), Role.OPERATOR)

    def signs_in(self, token_address: TokenAddress, api: _Api, *, secrets_set: bool = True) -> None:
        """Sets both sides of shop-pos to sign in at the stub token address, each with its own refresh token, and call the POS's web API."""
        for side in ("read", "write"):
            set_setting(self.store, self.operator(), Target(POS, f"{side}.token_url"), token_address.url)
            set_setting(self.store, self.operator(), Target(POS, f"{side}.base_url"), address(api))
            set_setting(self.store, self.operator(), Target(POS, f"{side}.client_id"), "shop-client")
            if secrets_set:
                for name, value in (("client-secret", CLIENT_SECRET), ("refresh-token", f"{REFRESH_TOKEN}-{side}")):
                    set_secret(self.store, self.operator(), Target(POS, f"{side}.{name}"), value, key=KEY)

    def read(self) -> ClaimedTask:
        with self.store.transaction(self.tenant) as tx:
            partition = ensure_partition(tx, self.entry("invoices"), parse_scheme(""), {})
            run_id = add_run(tx, NewRun(flow_id=self.entry("invoices-to-pos"), started_by="backfill"))
            assert run_id is not None
            start_run(tx, run_id)
            add_task(
                tx, NewTask("read", self.entry("invoices-to-pos"), "1.0", run_id=run_id, partition_id=partition.id)
            )
            claimed = claim(tx, default_settings())
        assert claimed is not None
        run_read(self.store, self.tenant, running(claimed), self.host, self.code)
        return claimed

    def read_again(self) -> ClaimedTask:
        """Claims the read task queued again, at once, and runs it."""
        with self.store.transaction(self.tenant) as tx:
            claimed = claim(tx, default_settings())
        assert claimed is not None
        run_read(self.store, self.tenant, running(claimed), self.host, self.code)
        return claimed

    def deliver(self) -> ClaimedTask:
        read = start_read(self.store, self.tenant, Dataset(self.entry("invoices"), "invoice_id"))
        read.add([{"invoice_id": "1", "sku": "SKU-1"}])
        read.seal()
        with self.store.transaction(self.tenant) as tx:
            claimed = claim(tx, default_settings(), hosted=[(self.code.hosted.package, "1.0")], kinds=["deliver"])
        assert claimed is not None
        run_deliver(self.store, self.tenant, running(claimed), self.host, self.code)
        return claimed

    def deliver_again(self) -> ClaimedTask:
        """Claims the deliver task queued again, at once, and runs it."""
        with self.store.transaction(self.tenant) as tx:
            claimed = claim(tx, default_settings(), hosted=[(self.code.hosted.package, "1.0")], kinds=["deliver"])
        assert claimed is not None
        run_deliver(self.store, self.tenant, running(claimed), self.host, self.code)
        return claimed

    def attempts(self, claimed: ClaimedTask) -> list[tuple[str, bool]]:
        """Each of the delivery's attempts: its state, and whether it spent a try."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.delivery_id})
        return [(each.state, each.is_chargeable) for each in found]

    def task(self, task_id: UUID) -> Task:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Task, _TASK, {"id": task_id})
        assert found is not None
        return found

    def delivery(self, claimed: ClaimedTask) -> Delivery:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Delivery, _DELIVERY, {"id": claimed.delivery_id})
        assert found is not None
        return found

    def given(self) -> dict[str, object]:
        return json.loads(self.notes.read_text(encoding="utf-8"))


def address(api: _Api) -> str:
    return f"http://127.0.0.1:{api.server_address[1]}"


def running(claimed: ClaimedTask) -> RunningTask:
    return RunningTask(claimed, default_settings(), key=KEY, allow_http=True)


@pytest.fixture
def shop(store: Store, tenant: Context, record_package: Callable[[str], HostedCode], tmp_path: Path) -> Iterator[Shop]:
    pos = f"pos_{secrets.token_hex(4)}"
    notes = tmp_path / "given.json"
    (tmp_path / f"{pos}.py").write_text(POS_PACKAGE % {"notes": str(notes)}, encoding="utf-8")
    info = tmp_path / "fcon_connector_pos-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: fcon-connector-pos\nVersion: 1.0\n", encoding="utf-8")
    (info / "entry_points.txt").write_text(f"[fcon.connectors]\npos = {pos}:package\n", encoding="utf-8")
    code = record_package(FLOWS % {"pos": pos})
    host = start_host(code)
    yield Shop(store, tenant, code, host, notes)
    host.close()


A_TOKEN = {"access_token": ACCESS_TOKEN, "expires_in": 3600}
NOT_SET = "sign-in failed: the client secret and refresh token aren't set. Fix the connection's secrets"
REJECTED = "the system turned down the access token"
PAUSED = "the system refused the sign-in: check the connection's client details"


def test_a_read_signs_in_with_the_sides_access_token(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)

    claimed = shop.read()

    assert (shop.task(claimed.id).state, api.authorizations) == ("done", [f"Shop-oauthtoken {ACCESS_TOKEN}"])


def test_a_read_is_never_handed_the_sign_ins_secrets(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)

    shop.read()

    assert shop.given() == {
        "token_url": "https://pos.example.test/oauth/token",  # the code's own, never the operator's
        "base_url": address(api),
        "client_id": None,
        "client_secret": None,
        "refresh_token": None,
    }


def test_a_failed_sign_in_fails_the_read_saying_why(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.signs_in(token_address, api, secrets_set=False)

    claimed = shop.read()

    assert shop.task(claimed.id) == Task("failed", 0, NOT_SET)
    assert (token_address.received, api.authorizations) == ([], [])


def test_a_read_waiting_for_its_sign_in_is_put_off_spending_no_try(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.signs_in(token_address, api)
    token_address.answers(503, {})

    claimed = shop.read()

    assert shop.task(claimed.id) == Task("queued", 0, "waiting for the connection's sign-in")
    assert api.authorizations == []


def test_a_read_whose_token_is_turned_down_runs_again_at_once_spending_no_try(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)
    api.rejects = 1

    claimed = shop.read()

    assert shop.task(claimed.id) == Task("queued", 0, REJECTED)


def test_a_read_run_again_after_its_token_was_turned_down_signs_in_anew(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)
    api.rejects = 1
    shop.read()

    again = shop.read_again()

    assert (shop.task(again.id).state, len(token_address.received)) == ("done", 2)


def test_a_read_whose_new_token_is_turned_down_too_fails(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)
    api.rejects = 2
    shop.read()

    again = shop.read_again()

    assert shop.task(again.id) == Task("failed", 0, PAUSED)


def test_a_read_after_a_second_rejection_fails_at_once_without_calling(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)
    api.rejects = 2
    shop.read()
    shop.read_again()
    calls = (len(token_address.received), len(api.authorizations))

    claimed = shop.read()

    assert shop.task(claimed.id) == Task("failed", 0, PAUSED)
    assert (len(token_address.received), len(api.authorizations)) == calls


def test_a_delivery_signs_in_with_the_sides_access_token(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)

    claimed = shop.deliver()

    assert (shop.delivery(claimed).state, api.authorizations) == ("applied", [f"Shop-oauthtoken {ACCESS_TOKEN}"])


def test_a_failed_sign_in_fails_the_delivery_sending_nothing(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.signs_in(token_address, api, secrets_set=False)

    claimed = shop.deliver()

    assert (shop.task(claimed.id), shop.delivery(claimed).state, api.authorizations) == (
        Task("failed", 0, NOT_SET),
        "failed",
        [],
    )


def test_a_delivery_waiting_for_its_sign_in_is_queued_without_an_attempt(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    shop.signs_in(token_address, api)
    token_address.answers(503, {})

    claimed = shop.deliver()

    assert (shop.task(claimed.id), shop.delivery(claimed)) == (
        Task("queued", 0, "waiting for the connection's sign-in"),
        Delivery("waiting", 0),
    )


def test_a_delivery_whose_token_is_turned_down_runs_again_at_once_spending_no_try(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)
    api.rejects = 1

    claimed = shop.deliver()

    assert (shop.task(claimed.id), shop.delivery(claimed).state) == (Task("queued", 0, REJECTED), "applying")


def test_a_delivery_attempt_whose_token_is_turned_down_is_kept_spending_no_try(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)
    api.rejects = 1

    claimed = shop.deliver()

    assert shop.attempts(claimed) == [("retried", False)]


def test_a_delivery_run_again_after_its_token_was_turned_down_is_applied(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)
    api.rejects = 1
    shop.deliver()

    again = shop.deliver_again()

    assert (shop.delivery(again).state, shop.attempts(again)) == (
        "applied",
        [("retried", False), ("succeeded", True)],
    )


def test_a_delivery_whose_new_token_is_turned_down_too_fails(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)
    api.rejects = 2
    shop.deliver()

    again = shop.deliver_again()

    assert (shop.task(again.id), shop.delivery(again).state) == (Task("failed", 0, PAUSED), "failed")


REFUSED = "sign-in failed: the refresh token or grant is not accepted. Fix the connection's secrets"


def test_a_delivery_whose_sign_in_is_refused_after_its_token_was_turned_down_fails(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    """Codex review: the delivery, applying after the rejection, fails too, so its slice does not wait behind it."""
    shop.signs_in(token_address, api)
    token_address.answers(body=A_TOKEN)
    api.rejects = 1
    shop.deliver()
    token_address.answers(400, {"error": "invalid_grant"})

    again = shop.deliver_again()

    assert (shop.task(again.id), shop.delivery(again).state, shop.attempts(again)) == (
        Task("failed", 0, REFUSED),
        "failed",
        [("retried", False), ("failed", True)],
    )


@dataclass(frozen=True)
class Version:
    row_version: int


def retried_by_hand(shop: Shop, task_id: UUID) -> None:
    """The operator retries the failed task, as `fcon retry` does."""
    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            Version,
            "SELECT row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
        assert found is not None
        retry_task(tx, task_id, found.row_version)


def test_a_delivery_retried_by_hand_that_waits_for_its_sign_in_is_applied_once_signed_in(
    shop: Shop, token_address: TokenAddress, api: _Api, database_url: str
):
    """Codex review round 2: the wait for the sign-in does not lose the operator's retry."""
    shop.signs_in(token_address, api, secrets_set=False)
    failed = shop.deliver()
    retried_by_hand(shop, failed.id)
    shop.signs_in(token_address, api)
    token_address.answers(503, {})
    shop.deliver_again()
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.task SET not_before = now() WHERE id = %(id)s", {"id": failed.id})
        connection.execute(
            "UPDATE fcon.connection_token SET next_attempt_at = NULL WHERE connection = %(c)s", {"c": POS}
        )
    token_address.answers(body=A_TOKEN)

    again = shop.deliver_again()

    assert (shop.task(again.id).state, shop.delivery(again).state) == ("done", "applied")


@dataclass(frozen=True)
class Wait:
    wait: timedelta


def put_off_by(shop: Shop, task_id: UUID) -> timedelta:
    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            Wait,
            "SELECT not_before - statement_timestamp() AS wait FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert found is not None
    return found.wait


def test_a_read_waiting_for_its_sign_in_waits_the_token_services_wait_alone(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    """Codex review round 3: not the engine's retry back-off, which would make 5 seconds half a minute."""
    shop.signs_in(token_address, api)
    token_address.answers(503, {})

    claimed = shop.read()

    assert put_off_by(shop, claimed.id) <= timedelta(seconds=5)


def test_a_delivery_waiting_for_its_sign_in_waits_the_token_services_wait_alone(
    shop: Shop, token_address: TokenAddress, api: _Api
):
    shop.signs_in(token_address, api)
    token_address.answers(503, {})

    claimed = shop.deliver()

    assert put_off_by(shop, claimed.id) <= timedelta(seconds=5)
