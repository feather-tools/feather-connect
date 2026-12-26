"""`fcon run` and `fcon data deliver` of a package whose operator chooses the sign-in (spec: sign-in-choice).

The project's local file chooses the kind, as an operator does on the server; the command line
signs the connector in by it, and stops before any call when a value is missing. The package and
its web API are the server tests' (`choice_host_kit`).
"""

import secrets
import threading
from base64 import b64encode
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from choice_host_kit import FLOWS, WebApi, given, install, serving
from token_address_kit import TokenAddress, TokenHandler, TokenServer

from fcon_cli import delivering
from fcon_cli.problems import ProblemError

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

SHOP_KEY = "k3y-0f-the-sh0p"
SHOP_PASSWORD = "p4ssw0rd-0f-the-sh0p"
BASIC = b64encode(f"feather:{SHOP_PASSWORD}".encode()).decode()
ALLOW_HTTP = {"FCON_SIGN_IN_ALLOW_HTTP": "true"}
FLOW_MODULE = "src/shop_flows/orders_sync.py"
LOCAL_FLOW = """
from fcon_sdk.testing import MemoryDestination

copied = fc.Flow("orders-in", orders, to=[MemoryDestination("copies")])
"""


@pytest.fixture
def api() -> Iterator[WebApi]:
    yield from serving()


@pytest.fixture
def token_address() -> Iterator[TokenAddress]:
    server = TokenServer(("127.0.0.1", 0), TokenHandler)
    server.reset()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield TokenAddress(server)
    server.shutdown()
    server.server_close()


@pytest.fixture
def notes(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The project reading and writing through the shop's package; the file its read notes what it was given in."""
    module = f"shop_{secrets.token_hex(4)}"
    found = install(project / "src", module)
    (project / FLOW_MODULE).write_text(FLOWS % {"module": module} + LOCAL_FLOW, encoding="utf-8")
    monkeypatch.setenv("FCON_SIGN_IN_ALLOW_HTTP", "true")
    return found


def chooses(folder: Path, side: dict[str, str], **kept: str) -> None:
    """The local file: the side's settings, for the read and the write, and the secrets."""
    settings = "".join(f'{name} = "{value}"\n' for name, value in side.items())
    sealed = "".join(f'{name.replace("_", "-")} = "{value}"\n' for name, value in kept.items())
    text = f"[settings.orders]\n{settings}\n[settings.prices]\n{settings}\n[secrets]\n{sealed}"
    (folder / "fcon.local.toml").write_text(text, encoding="utf-8")


def test_a_local_run_sends_the_local_key(project: Path, notes: Path, api: WebApi, fcon: Fcon):
    chooses(project, {"sign_in": "api_key", "base_url": api.url, "header": "X-Shop-Key"}, api_key=SHOP_KEY)

    code, output = fcon("run", "orders-in")

    assert (code, [call.get("x-shop-key") for call in api.calls]) == (0, [SHOP_KEY]), output


def test_a_local_run_never_gives_its_code_the_key(project: Path, notes: Path, api: WebApi, fcon: Fcon):
    chooses(project, {"sign_in": "api_key", "base_url": api.url}, api_key=SHOP_KEY)

    fcon("run", "orders-in")

    assert (given(notes)["base_url"], given(notes)["api_key"]) == (api.url, None)


def test_a_local_run_with_no_sign_in_sends_nothing_of_one(project: Path, notes: Path, api: WebApi, fcon: Fcon):
    chooses(project, {"sign_in": "none", "base_url": api.url})

    code, output = fcon("run", "orders-in")

    assert (code, ["authorization" in call for call in api.calls]) == (0, [False]), output


def test_a_local_run_by_client_details_sends_the_access_token(
    project: Path, notes: Path, api: WebApi, token_address: TokenAddress, fcon: Fcon
):
    token_address.answers(body={"access_token": "acc3ss-t0k3n", "expires_in": 3600})
    client = {"sign_in": "client_details", "base_url": api.url, "token_url": token_address.url, "client_id": "feather"}
    chooses(project, client, client_secret="cl13nt-s3cr3t")

    code, output = fcon("run", "orders-in")

    assert (code, [call.get("authorization") for call in api.calls]) == (0, ["Bearer acc3ss-t0k3n"]), output


@pytest.mark.parametrize(
    ("side", "said"),
    [
        ({"base_url": "https://api.shop.example"}, "isn't chosen"),
        ({"sign_in": "api_key", "base_url": "https://api.shop.example"}, "the API key isn't set"),
        ({"sign_in": "password"}, "the address, user and password aren't set"),
        ({"sign_in": "none", "base_url": "api.shop.example"}, "give the address of the API"),
    ],
)
def test_a_side_that_cannot_sign_in_stops_the_run_before_it_reads(
    project: Path, notes: Path, fcon: Fcon, side: dict[str, str], said: str
):
    chooses(project, side)

    code, output = fcon("run", "orders-in")

    assert (code, said in output, notes.exists()) == (1, True, False), output


def test_a_delivery_signs_in_as_the_local_user(project: Path, notes: Path, api: WebApi):
    chooses(project, {"sign_in": "password", "base_url": api.url, "user": "feather"}, password=SHOP_PASSWORD)

    sender = delivering.load_sender(project, "shop-flows.prices", ALLOW_HTTP)
    sender.ctx.http.signed_in("GET", f"{api.url}/prices")

    assert [call.get("authorization") for call in api.calls] == [f"Basic {BASIC}"]


def test_a_deliverys_sender_masks_the_password_as_it_is_sent(project: Path, notes: Path, api: WebApi):
    chooses(project, {"sign_in": "password", "base_url": api.url, "user": "feather"}, password=SHOP_PASSWORD)

    sender = delivering.load_sender(project, "shop-flows.prices", ALLOW_HTTP)

    assert BASIC.rstrip("=") not in sender.mask.text(f"the shop refused Basic {BASIC}")


def test_a_deliverys_sender_masks_a_key_without_the_word_typed_before_it(project: Path, notes: Path, api: WebApi):
    side = {"sign_in": "api_key", "base_url": api.url, "header": "Authorization"}
    chooses(project, side, api_key=f"Bearer {SHOP_KEY}")

    sender = delivering.load_sender(project, "shop-flows.prices", ALLOW_HTTP)

    assert SHOP_KEY not in sender.mask.text(f"the shop does not know the key {SHOP_KEY}")


def test_a_delivery_whose_side_lacks_a_value_is_a_problem(project: Path, notes: Path, api: WebApi):
    chooses(project, {"sign_in": "api_key", "base_url": api.url})

    with pytest.raises(ProblemError, match="the API key isn't set"):
        delivering.load_sender(project, "shop-flows.prices", ALLOW_HTTP)
