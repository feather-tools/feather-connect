"""Signing a side in for the host that runs its connector: what a task, or a self-check, is handed (oauth2-tokens design decisions 5 and 6; http-connector design decisions 1 and 2).

`sign_side_in` takes a connector as the catalog describes it. For one whose package signs in with
OAuth2, it gets the side's access token from the shared token service. For one whose operator
chooses how a side signs in, it reads the kind in force: an OAuth2 kind goes through the same
service, a key or a password is opened here, and no sign-in hands only the side's address. The
host gets `HostSignIn`: the request's `sign_in` and the one secret, under its reserved name, that
its web client sends; never among the settings the package's code reads. A side part set, or
whose secret was saved for another address, fails here, before any call, saying what to set.

`worker_only` names the connection's fields only the worker is given. `identity` is what a side
signs in as, for the self-check's warning. Called by the worker's tasks (`worker.handing`) and a
connection's test (`testing`). Never logs a value.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from fcon_sdk.boundary.web import origin_of
from fcon_sdk.kit.sign_in import ACCESS_TOKEN, OAuth2
from fcon_sdk.kit.sign_in_choice import SIGN_IN_SECRET, ApiKey, NoSignIn, UserPassword, sign_in_from_json
from fcon_server.connections.sealing import EncryptionKey, Place
from fcon_server.connections.sign_in_choices import (
    ChoiceSide,
    ChoiceValues,
    addresses_for,
    choice_side,
    missing,
    option_of,
    read_choice,
)
from fcon_server.connections.sign_in_values import SideSignIn, listed, opened, read_side_values, side_sign_in
from fcon_server.connections.tokens import HandedToken, SignInFailed, SignInKit, Token, WaitForSignIn, get_side_token
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

type Schema = Mapping[str, Any]


@dataclass(frozen=True)
class HostSignIn:
    """What a host is handed to sign a side's calls in: the request's `sign_in`, the one secret it sends, the token handed."""

    sign_in: dict[str, object]
    secrets: dict[str, str] = field(repr=False)
    handed: HandedToken | None = None


type SignedIn = HostSignIn | SignInFailed | WaitForSignIn


def worker_only(connector: Schema) -> frozenset[str]:
    """The fields of the connector's connection only the worker is given; none for one that signs in no way."""
    spelled = connector.get("sign_in")
    return frozenset() if spelled is None else sign_in_from_json(spelled, "the connection").worker_only()


def sign_side_in(store: Store, context: Context, connector: Schema, kit: SignInKit) -> SignedIn | None:
    """What the connector's host is handed to sign in, or why the sign-in failed, or how long to wait for it.

    None for a connector that signs in no way, and for a side whose operator chooses the sign-in and
    that was given no value yet: the host itself says that side is not configured.
    """
    fixed = side_sign_in(connector)
    if fixed is not None:
        return _with_token(store, context, fixed, kit)
    side = choice_side(connector)
    if side is None:
        return None
    with store.transaction(context) as tx:
        held = read_choice(tx, side)
    return _by_choice(store, context, (side, held), kit) if held.has_values else None


def _with_token(store: Store, context: Context, side: SideSignIn, kit: SignInKit) -> SignedIn:
    """The side's access token, from the shared token service."""
    token = get_side_token(store, context, side, kit)
    if not isinstance(token, Token):
        return token
    sign_in: dict[str, object] = {"scheme": token.scheme, "origin": token.origin, "allow_http": kit.allow_http}
    handed = HandedToken(side.connection, side.side, token.token_id)
    return HostSignIn(sign_in, {ACCESS_TOKEN: token.access_token}, handed)


def not_ready(side: ChoiceSide, held: ChoiceValues) -> str | None:
    """Why a side can't sign in by what it holds: nothing chosen, a value not set, a secret saved for another address; None when it can."""
    of_the_side = f"of the {side.side} side of {side.connection}"
    option = option_of(side.choice, held.settings)
    if option is None:
        return f"how the {side.side} side of {side.connection} signs in isn't chosen"
    lacks = missing(side.choice, option, lambda name: bool(held.settings.get(name)) or name in held.secrets)
    if lacks:
        return f"the {listed(lacks)} {of_the_side} {'isn' if len(lacks) == 1 else 'aren'}'t set"
    needed = side.choice.needed(option)
    elsewhere = [
        words
        for name, words in needed.items()
        if name in held.secrets and held.secrets[name].addresses_fingerprint != addresses_for(side, held.settings, name)
    ]
    return f"the {listed(elsewhere)} {of_the_side} must be set again: its address changed" if elsewhere else None


def _by_choice(store: Store, context: Context, chosen: tuple[ChoiceSide, ChoiceValues], kit: SignInKit) -> SignedIn:
    """The side signed in by the kind its operator chose; or why it can't be."""
    side, held = chosen
    if (why := not_ready(side, held)) is not None:
        return SignInFailed(why)
    way = side.choice.in_force(held.settings)
    if isinstance(way, OAuth2):
        return _with_token(store, context, SideSignIn(side.connection, side.side, way, side.schema), kit)
    base_url = cast(str, held.settings[side.choice.base_url])  # set, as every value the kind needs
    where = {"side": side.side, "connection": side.connection}
    spelled: dict[str, object] = {"origin": origin_of(base_url), "allow_http": kit.allow_http, **where}
    if isinstance(way, ApiKey):
        spelled |= {"kind": way.way, "header": held.settings[way.header]}
        secret, words = way.key, "API key"
    elif isinstance(way, UserPassword):
        spelled |= {"kind": way.way, "user": held.settings[way.user]}
        secret, words = way.password, "password"
    else:
        return HostSignIn(spelled | {"kind": NoSignIn.way}, {})
    value = _opened(context, side, (secret, held), kit.key)
    if value is None:  # the worker's log says why it does not open
        return SignInFailed(f"the {words} of the {side.side} side of {side.connection} isn't set")
    return HostSignIn(spelled, {SIGN_IN_SECRET: value})


def _opened(
    context: Context, side: ChoiceSide, kept: tuple[str, ChoiceValues], key: EncryptionKey | None
) -> str | None:
    """The value of the secret field named, as the side holds it; None when it holds none, or it does not open."""
    name, held = kept
    row = held.secrets.get(name)
    place = Place(context.tenant_id, side.connection, side.stored(name))
    return None if row is None else opened(place, row.sealed, row.key_id, key)


@dataclass(frozen=True)
class Identity:
    """What a side signs in as: its client id, its API key or its user (`what`), and that value."""

    what: str
    value: str = field(repr=False)


def identity(store: Store, context: Context, connector: Schema, key: EncryptionKey | None) -> Identity | None:
    """What the connector's side signs in as; None for one that signs in no way, or whose value isn't set."""
    fixed, side = side_sign_in(connector), choice_side(connector)
    what, value = "client id", None
    with store.transaction(context) as tx:
        if side is not None:
            held = read_choice(tx, side)
            way = side.choice.in_force(held.settings)
            if isinstance(way, ApiKey):
                what, value = "API key", _opened(context, side, (way.key, held), key)
            elif isinstance(way, UserPassword):
                what, value = "user", held.settings[way.user]
            elif isinstance(way, OAuth2):
                fixed = SideSignIn(side.connection, side.side, way, side.schema)
        if fixed is not None:
            value = read_side_values(tx, context, fixed, key).parts["client_id"]
    return None if not value else Identity(what, value)
