"""What the tests of a connection whose operator chooses its sign-in share (spec: sign-in-choice; ADR 0057).

`shop_api` gives "shop-flows": its orders read on the read side of `SHOP_API`, its prices written on
the write side, both bound from a package whose connection offers the five kinds `CHOICE` names.
"""

from typing import Any, Literal

import fcon_sdk as fc
from fcon_sdk.kit import ApiKey, NoSignIn, OAuth2, SignInChoice, UserPassword
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions

SHOP_API = "shop-api"
ORDERS = "shop-flows.orders"
PRICES_TO_SHOP = "shop-flows.prices-to-shop"
ADDRESS = "https://api.shop.example/v2"
OTHER_ADDRESS = "https://api.other-shop.example/v2"
TOKEN_ADDRESS = "https://login.shop.example/token"
SHOP_KEY = "k3y-0f-the-sh0p"
SHOP_PASSWORD = "p4ssw0rd-0f-the-sh0p"
CLIENT_SECRET = "cl13nt-s3cr3t"
REFRESH_TOKEN = "r3fr3sh-t0k3n"


class HttpSettings(fc.Settings):
    """A web API's address, how a side signs in to it, and what each kind needs."""

    sign_in: Literal["none", "api_key", "password", "client_details", "refresh_token"]
    base_url: str
    header: str = "X-Api-Key"
    api_key: fc.Secret = fc.Secret("api-key")
    user: str | None = None
    password: fc.Secret = fc.Secret("password")
    token_url: str | None = None
    client_id: str | None = None
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")
    scope: str | None = None
    client_auth: Literal["basic", "body"] = "basic"


class PagedSettings(HttpSettings):
    """The same, with a setting that is no part of the sign-in."""

    page_size: int | None = None


BY_CLIENT_DETAILS = OAuth2(
    grant="client_credentials",
    token_url="token_url",
    client_id="client_id",
    client_secret="client_secret",
    scope="scope",
    base_url="base_url",
    client_auth_from="client_auth",
)
BY_REFRESH_TOKEN = OAuth2(
    grant="refresh_token",
    token_url="token_url",
    client_id="client_id",
    client_secret="client_secret",
    refresh_token="refresh_token",
    scope="scope",
    base_url="base_url",
    client_auth_from="client_auth",
)
CHOICE = SignInChoice(
    kinds={
        "none": NoSignIn(),
        "api_key": ApiKey(),
        "password": UserPassword(),
        "client_details": BY_CLIENT_DETAILS,
        "refresh_token": BY_REFRESH_TOKEN,
    }
)


def connector(side: str, settings: type[fc.Settings] = HttpSettings, choice: SignInChoice = CHOICE) -> dict[str, Any]:
    """The HTTP package's part on `side` of `SHOP_API`, as the kit writes it."""
    return {
        "class": "http.Records",
        "described": {},
        "settings_schema": choice.marked(settings.schema()),
        "connection": SHOP_API,
        "side": side,
        "sign_in": choice.as_json(),
    }


class NewerSettings(fc.Settings):
    """The API in a later version of the package, which offers only no sign-in or a key."""

    sign_in: Literal["none", "api_key"]
    base_url: str
    header: str = "X-Api-Key"
    api_key: fc.Secret = fc.Secret("api-key")


NEWER_CHOICE = SignInChoice(kinds={"none": NoSignIn(), "api_key": ApiKey()})


def shop_api(
    settings: type[fc.Settings] = HttpSettings, version: str = "1.0", choice: SignInChoice = CHOICE
) -> PackageDefinitions:
    """shop-flows at `version`: orders read, and prices delivered, through `SHOP_API`."""
    route = {"name": PRICES_TO_SHOP, "dataset": ORDERS, "destination": connector("write", settings, choice)}
    return read_definitions(
        {
            "package": "shop-flows",
            "version": version,
            "flows": [{"name": "shop-flows.daily"}],
            "datasets": [{"name": ORDERS, "key": ["id"], "source": connector("read", settings, choice)}],
            "routes": [route],
        }
    )
