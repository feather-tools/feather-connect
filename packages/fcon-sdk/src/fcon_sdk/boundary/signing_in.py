"""How a task's calls sign in: what the worker hands a host, and the headers each way sends (oauth2-tokens design decision 7; http-connector design decision 2).

A task's `sign_in` field says how its side signs in, by its `kind`, and its secrets hold the one
value the way needs, under a reserved name:

- no `kind`, or `oauth2`: `scheme`; the secret `access_token` (`SignIn`);
- `api_key`: `header`, the header's name; the secret `sign_in_secret` (`KeySignIn`);
- `password`: `user`; the secret `sign_in_secret` (`PasswordSignIn`);
- `none`: no secret (`OpenSide`).

Each has `origin`, the side's base address's, the only one its calls may go to, and `allow_http`,
the development setting; a key and a password also have the `side` and the `connection`, for what
a failed call says. `ctx.http.signed_in` (`web`) keeps the rules of the origin and https, and asks
the sign-in here for its headers and for what a 401 means. `hidden_values` are the texts a wire
must mask: the secrets as typed, and the forms of them another system could repeat
(`other_forms`): the password as it is sent, and a key without the word typed before it.
"""

import re
from base64 import b64encode
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, cast

from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.changes import Fail
from fcon_sdk.kit.sign_in import ACCESS_TOKEN
from fcon_sdk.kit.sign_in_choice import SIGN_IN_SECRET, is_basic_user, is_header_name

type TaskSignIn = SignIn | KeySignIn | PasswordSignIn | OpenSide

# What a header can carry unchanged: visible ASCII, with spaces only inside.
_HEADER_VALUE = re.compile(r"[\x21-\x7e]([\x20-\x7e]*[\x21-\x7e])?")


class TokenRejected(Exception):
    """The other system turned down a signed-in call's access token (401): the task ends `token_rejected`."""

    def __init__(self) -> None:
        super().__init__("the system turned down the access token")


class SignInFail(Fail):
    """A side's key, or user and password, can't be sent or was refused: it fails the whole task, never one batch of it."""


@dataclass(frozen=True)
class SignIn:
    """A side signed in with OAuth2: the access token, the scheme it is sent after, the base address's origin, plain http allowed.

    `allow_http` is the development setting (FCON_SIGN_IN_ALLOW_HTTP), for simulated systems only.
    """

    access_token: str = field(repr=False)
    scheme: str
    origin: str
    allow_http: bool = False

    def headers(self) -> dict[str, str]:
        """The header that carries the token."""
        return {"Authorization": f"{self.scheme} {self.access_token}"}

    def refused(self) -> TokenRejected:
        """What a 401 means: the token was turned down."""
        return TokenRejected()


@dataclass(frozen=True, kw_only=True)
class OpenSide:
    """A side with no sign-in: its calls carry nothing of one, over plain http too, and stay at its base address's origin."""

    origin: str
    allow_http: ClassVar[bool] = True

    def headers(self) -> dict[str, str]:
        """No header."""
        return {}

    def refused(self) -> None:
        """A 401 is an answer as any other: there is nothing of the side's to refuse."""


@dataclass(frozen=True, kw_only=True)
class KeySignIn:
    """A side that sends its API key, `secret`, in the header `header`; `side` and `connection` are for what a failure says."""

    secret: str = field(repr=False)
    header: str
    side: str
    connection: str
    origin: str
    allow_http: bool = False

    def headers(self) -> dict[str, str]:
        """The header that carries the key; raises `SignInFail` for a key not set, or one no header can carry."""
        of_the_side = f"of the {self.side} side of {self.connection}"
        if not is_header_name(self.header):
            raise SignInFail(f"the header {of_the_side} can't carry an API key")
        if not self.secret:
            raise SignInFail(f"the API key {of_the_side} isn't set")
        if _HEADER_VALUE.fullmatch(self.secret) is None:
            raise SignInFail(f"the API key {of_the_side} holds a character no header can carry")
        return {self.header: self.secret}

    def refused(self) -> SignInFail:
        """What a 401 means: the key was refused."""
        return _refused(self.connection, "the API key", self.side)


@dataclass(frozen=True, kw_only=True)
class PasswordSignIn:
    """A side that signs in with `user` and its password, `secret`, in the Basic form (RFC 7617)."""

    secret: str = field(repr=False)
    user: str
    side: str
    connection: str
    origin: str
    allow_http: bool = False

    def basic(self) -> str:
        """The user and password as the Basic form sends them."""
        return b64encode(f"{self.user}:{self.secret}".encode()).decode()

    def headers(self) -> dict[str, str]:
        """The header that carries both; raises `SignInFail` for one not set, or a user the form can't send."""
        of_the_side = f"of the {self.side} side of {self.connection}"
        if not self.user:
            raise SignInFail(f"the user {of_the_side} isn't set")
        if not is_basic_user(self.user):
            raise SignInFail(f"the user {of_the_side} can't have a colon or a line break")
        if not self.secret:
            raise SignInFail(f"the password {of_the_side} isn't set")
        return {"Authorization": f"Basic {self.basic()}"}

    def refused(self) -> SignInFail:
        """What a 401 means: the user and password were refused."""
        return _refused(self.connection, "the user and password", self.side)


def _refused(connection: str, what: str, side: str) -> SignInFail:
    """The failure of a call whose sign-in the other system refused, saying what to check."""
    return SignInFail(f"{connection}'s system refused {what} of the {side} side: check the connection's sign-in")


def sign_in_of_task(spelled: object, secrets: Mapping[str, str]) -> TaskSignIn | None:
    """The sign-in a task's `sign_in` field spells, with its one secret; None for a task that signs in no way.

    Raises `ProtocolError` for a kind this host does not know.
    """
    if not isinstance(spelled, Mapping):
        return None
    given = cast(Mapping[str, Any], spelled)
    kind, origin, allow_http = given.get("kind", "oauth2"), str(given["origin"]), given.get("allow_http") is True
    if kind == "oauth2":
        return SignIn(secrets.get(ACCESS_TOKEN, ""), str(given["scheme"]), origin, allow_http)
    if kind == "none":
        return OpenSide(origin=origin)
    if kind not in ("api_key", "password"):
        raise ProtocolError(f"a task signs in by {kind}, which this host does not know")
    secret = secrets.get(SIGN_IN_SECRET, "")
    whose = {"side": str(given["side"]), "connection": str(given["connection"])}
    if kind == "api_key":
        return KeySignIn(secret=secret, header=str(given["header"]), origin=origin, allow_http=allow_http, **whose)
    return PasswordSignIn(secret=secret, user=str(given["user"]), origin=origin, allow_http=allow_http, **whose)


def other_forms(sign_in: TaskSignIn | None) -> list[str]:
    """The texts that give a secret away though they are not the secret as typed, to mask beside it.

    A password as the Basic form sends it: its `=` signs at the end say nothing, and are left off
    so it is found without them too. A key's part after its first space: in "Bearer k3y" the key is
    "k3y", which the other system may repeat alone.
    """
    if isinstance(sign_in, PasswordSignIn):
        return [sign_in.basic().rstrip("=")]
    after_the_word = sign_in.secret.partition(" ")[2].strip() if isinstance(sign_in, KeySignIn) else ""
    return [after_the_word] if after_the_word else []


def hidden_values(spelled: object, secrets: Mapping[str, str]) -> list[str]:
    """Every text to mask in what a task leaves behind: its secrets, and their `other_forms`."""
    return [*secrets.values(), *other_forms(sign_in_of_task(spelled, secrets))]
