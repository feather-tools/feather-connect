"""Signing a local run's connectors in, in the command line's own process (oauth2-tokens design decision 10; issue 88, C7; ADR 0057).

`fcon run` and `fcon data deliver` run a project's connectors on the developer's machine. A
connector bound from a connector package that signs in is signed in here before it is called,
once per run: the sign-in's values are the connector's local settings (over its code's defaults)
and the run's secrets. One whose package offers a choice signs in by the kind those settings
choose. An OAuth2 sign-in goes through the worker's own client (`fcon_server.connections.oauth2`),
with no token table and nothing shared. A part not set, an address that isn't https (unless
FCON_SIGN_IN_ALLOW_HTTP is true), a refusal or a token address that can't answer now stops the
run before anything is read or sent, as `FlowCodeError` (`sign-in-failed`). The connector is then
handed only what its calls sign in with; the in-memory engine and the delivering context keep
the sign-in's other fields from it. Never logs or prints a token or a secret.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from fcon_sdk import Destination, FlowCodeError, Source
from fcon_sdk.boundary.signing_in import KeySignIn, OpenSide, PasswordSignIn, SignIn, TaskSignIn
from fcon_sdk.boundary.web import origin_of
from fcon_sdk.kit import ApiKey, OAuth2, SignInChoice, UserPassword
from fcon_sdk.settings import Secret, Settings
from fcon_server.connections import oauth2
from fcon_server.connections.oauth2 import Passing, Refused
from fcon_server.connections.sign_in_choices import missing, problem_with
from fcon_server.connections.sign_in_values import NotReady, SideValues, failed_message, listed, ready

BUSY = "sign-in failed: the token address could not give a token now"
FIX = (
    "Set the sign-in's settings in fcon.local.toml's [settings.<dataset or route>] and its secrets in its "
    "[secrets] (or as FCON_SECRET_<NAME>), then run again."
)


@dataclass(frozen=True)
class _Local:
    """What a run gives a connector's side: each field's value, a secret's too, by field; and which are secrets."""

    values: Mapping[str, str | None] = field(repr=False)
    secrets: frozenset[str]


def _local(settings: type[Settings], values: Mapping[str, object], secrets: Mapping[str, str]) -> _Local:
    """Each field as the run gives it: a setting's local value or code default, a secret's value."""
    found: dict[str, str | None] = {}
    for each in settings.setting_fields:
        if each.kind == "secret":
            found[each.name] = secrets.get(cast(Secret, each.default).name)
            continue
        value = values.get(each.name, each.default if each.has_default else None)
        found[each.name] = None if value is None else str(value)
    return _Local(found, frozenset(each.name for each in settings.setting_fields if each.kind == "secret"))


def _with_token(declaration: OAuth2, local: _Local, where: str, *, allow_http: bool) -> SignIn:
    """Signed in with OAuth2: the token address is called at most once."""
    fields = declaration.fields()
    parts = {part: local.values[name] for part, name in fields.items()}
    secret_parts = frozenset(part for part, name in fields.items() if name in local.secrets)
    # A local run keeps no token, so no fingerprint is compared, and no secret was saved for other addresses.
    side = SideValues(parts, secret_parts, fingerprint="", saved_for_other_addresses=False)
    signing_in = ready(side, declaration, allow_http=allow_http)
    if isinstance(signing_in, NotReady):
        raise FlowCodeError("sign-in-failed", where, signing_in.message, FIX)
    answer = oauth2.get_token(declaration, signing_in, allow_http=allow_http)
    if isinstance(answer, Refused):
        raise FlowCodeError("sign-in-failed", where, failed_message(answer.code), FIX)
    if isinstance(answer, Passing):
        raise FlowCodeError("sign-in-failed", where, BUSY, "Run again later.")
    return SignIn(answer.access_token, declaration.auth_scheme, origin_of(parts["base_url"] or ""), allow_http)


def _not_ready(choice: SignInChoice, local: _Local, *, allow_http: bool) -> str | None:
    """Why a side can't sign in by the kind its local settings choose; None when it can."""
    option = local.values[choice.kind]
    if option is None or option not in choice.kinds:
        return f"how it signs in isn't chosen: set {choice.kind} to one of {', '.join(choice.kinds)}"
    if lacks := missing(choice, option, lambda name: bool(local.values[name])):
        return f"the {listed(lacks)} {'isn' if len(lacks) == 1 else 'aren'}'t set"
    return problem_with(choice, local.values, allow_http=allow_http)


def _by_choice(choice: SignInChoice, local: _Local, whose: tuple[str, str], *, allow_http: bool) -> TaskSignIn:
    """Signed in by the kind the side's local settings choose; `whose` is the side and the connection."""
    side, connection = whose
    where = f"connection {connection}"
    if (why := _not_ready(choice, local, allow_http=allow_http)) is not None:
        raise FlowCodeError("sign-in-failed", where, f"sign-in failed: {why}", FIX)
    way = choice.in_force(local.values)
    if isinstance(way, OAuth2):
        return _with_token(way, local, where, allow_http=allow_http)
    values = cast(Mapping[str, str], local.values)  # every value the kind needs is set
    origin = origin_of(values[choice.base_url])
    if isinstance(way, ApiKey):
        key, header = values[way.key], values[way.header]
        return KeySignIn(
            secret=key, header=header, side=side, connection=connection, origin=origin, allow_http=allow_http
        )
    if isinstance(way, UserPassword):
        password, user = values[way.password], values[way.user]
        return PasswordSignIn(
            secret=password, user=user, side=side, connection=connection, origin=origin, allow_http=allow_http
        )
    return OpenSide(origin=origin)


def sign_in(
    connector: Source | Destination, values: Mapping[str, object], secrets: Mapping[str, str], *, allow_http: bool
) -> TaskSignIn | None:
    """How a connector whose package signs in does so, got now; None for one that signs in no way.

    `values` are the connector's local settings and `secrets` the run's; `allow_http` is
    FCON_SIGN_IN_ALLOW_HTTP. Calls the token address at most once. Raises `FlowCodeError`
    (`sign-in-failed`), naming the connection, when the sign-in fails.
    """
    binding = connector.binding
    declaration = None if binding is None else binding.package.sign_in
    if binding is None or declaration is None:
        return None
    local = _local(cast(type[Settings], connector.settings), values, secrets)
    if isinstance(declaration, SignInChoice):
        return _by_choice(declaration, local, (binding.side, str(connector.connection)), allow_http=allow_http)
    return _with_token(declaration, local, f"connection {connector.connection}", allow_http=allow_http)


def hidden_texts(signed: TaskSignIn | None) -> tuple[str, ...]:
    """What a sign-in sends, to mask in all a run prints: its access token, or its password as it is sent.

    A key and a password as typed are among the run's secrets, which are masked already.
    """
    if isinstance(signed, SignIn):
        return (signed.access_token,)
    return (signed.basic().rstrip("="),) if isinstance(signed, PasswordSignIn) else ()
