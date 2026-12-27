"""What an operator sets for a connection to a JSON web API, once for each side (design decision 1; ADR 0057).

`base_url` is the API's address, the only one a side's calls go to; every path a flow names is
under it. `sign_in` says how the side signs in, and the other fields hold what each way needs:
the hub keeps them from the package's code, which reads the address alone.
"""

from typing import Literal

import fcon_sdk as fc


class HttpSettings(fc.Settings):
    """A web API's address and how a side signs in to it: with nothing, a key, a user and password, or OAuth2."""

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
