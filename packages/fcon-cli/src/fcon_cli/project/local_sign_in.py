"""Signing a local run's connectors in with OAuth2, in the command line's own process (oauth2-tokens design decision 10; issue 88, C7).

`fcon run` and `fcon data deliver` run a project's connectors on the developer's machine. A
connector bound from a connector package that signs in with OAuth2 is signed in here before it
is called, once per run, through the worker's own OAuth2 client (`fcon_server.connections.oauth2`),
with no token table and nothing shared: the sign-in's values are the connector's local settings
(over its code's defaults) and the run's secrets. A part not set, a token address that isn't
https (unless FCON_SIGN_IN_ALLOW_HTTP is true), a refusal or a token address that can't answer
now stops the run before anything is read or sent, as `FlowCodeError` (`sign-in-failed`). The
connector is then handed only the access token, as a `SignIn`; the in-memory engine and the
delivering context keep the sign-in's other fields from it. Never logs or prints a token or a
secret.
"""

from collections.abc import Mapping
from typing import cast

from fcon_sdk import Destination, FlowCodeError, Source
from fcon_sdk.boundary.web import SignIn, origin_of
from fcon_sdk.kit import OAuth2
from fcon_sdk.settings import Secret, Settings
from fcon_server.connections import oauth2
from fcon_server.connections.oauth2 import Passing, Refused
from fcon_server.connections.sign_in_values import NotReady, SideValues, failed_message, ready

BUSY = "sign-in failed: the token address could not give a token now"
FIX = (
    "Set the sign-in's settings in fcon.local.toml's [settings.<dataset or route>] and its secrets in its "
    "[secrets] (or as FCON_SECRET_<NAME>), then run again."
)


def _parts(
    settings: type[Settings], declaration: OAuth2, values: Mapping[str, object], secrets: Mapping[str, str]
) -> SideValues:
    """Each part of the sign-in as the run gives it: a setting's local value or code default, a secret's value."""
    fields = {each.name: each for each in settings.setting_fields}
    parts: dict[str, str | None] = {}
    secret_parts: set[str] = set()
    for part, name in declaration.fields().items():
        field = fields[name]
        if field.kind == "secret":
            secret_parts.add(part)
            parts[part] = secrets.get(cast(Secret, field.default).name)
            continue
        value = values.get(name, field.default if field.has_default else None)
        parts[part] = None if value is None else str(value)
    # A local run keeps no token, so no fingerprint is compared, and no secret was saved for other addresses.
    return SideValues(parts, frozenset(secret_parts), fingerprint="", saved_for_other_addresses=False)


def sign_in(
    connector: Source | Destination, values: Mapping[str, object], secrets: Mapping[str, str], *, allow_http: bool
) -> SignIn | None:
    """The sign-in of a connector whose package signs in with OAuth2, got now; None for one that signs in no way.

    `values` are the connector's local settings and `secrets` the run's; `allow_http` is
    FCON_SIGN_IN_ALLOW_HTTP. Calls the token address at most once. Raises `FlowCodeError`
    (`sign-in-failed`), naming the connection, when the sign-in fails.
    """
    binding = connector.binding
    declaration = None if binding is None else binding.package.sign_in
    if declaration is None:
        return None
    side = _parts(cast(type[Settings], connector.settings), declaration, values, secrets)
    where = f"connection {connector.connection}"
    signing_in = ready(side, declaration, allow_http=allow_http)
    if isinstance(signing_in, NotReady):
        raise FlowCodeError("sign-in-failed", where, signing_in.message, FIX)
    answer = oauth2.get_token(declaration, signing_in, allow_http=allow_http)
    if isinstance(answer, Refused):
        raise FlowCodeError("sign-in-failed", where, failed_message(answer.code), FIX)
    if isinstance(answer, Passing):
        raise FlowCodeError("sign-in-failed", where, BUSY, "Run again later.")
    origin = origin_of(side.parts["base_url"] or "")
    return SignIn(answer.access_token, declaration.auth_scheme, origin, allow_http)
