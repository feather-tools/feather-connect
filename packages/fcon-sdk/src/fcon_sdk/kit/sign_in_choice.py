"""The operator's choice of sign-in: `SignInChoice` and the ways it offers (http-connector design decision 1; ADR 0057).

A package whose system may be signed in to in different ways declares one `SignInChoice`. It
names the connection's setting that holds the operator's choice and the one that holds the side's
base address, and maps each option of the first to a way: `NoSignIn`, `ApiKey`, `UserPassword`
or `OAuth2`, each naming the fields that hold its parts. `in_force` gives the way a side's
settings choose; the server, the command line and the self-check all ask it.

Like `OAuth2`, a choice is checked on the connection's JSON Schema when the package is made, and
again when a version is recorded (`sign_in_from_json`, `check_fields`). The hub signs in: a
package's host is given of the fields named here only the base address, and the one secret of the
way in force under a reserved name, `ACCESS_TOKEN` or `SIGN_IN_SECRET`, for `ctx.http.signed_in`.
Never imports the server or the command line.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, cast

from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit.sign_in import (
    ACCESS_TOKEN,
    CHOICE_PARTS,
    CLIENT_AUTHS,
    PARTS,
    ConnectionField,
    OAuth2,
    Schema,
    check_parts,
    check_reserved,
    field_named,
    fields_of_schema,
    marked_schema,
)

type Way = NoSignIn | ApiKey | UserPassword | OAuth2
type WayName = Literal["none", "api_key", "password", "oauth2"]

# The secret the worker hands a host for a key or a password, which a connection may not declare.
SIGN_IN_SECRET = "sign_in_secret"  # noqa: S105  # a secret's name, not its value
_WHERE = "SignInChoice"
_OAUTH2: WayName = "oauth2"
_OPTIONAL_PARTS = ("scope",)  # a part a way names and a side may leave unset
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")  # an HTTP token (RFC 9110 § 5.6.2)
# Headers that say where a call goes and how long it is: a key in one would change the call itself.
_CALLS_OWN_HEADERS = frozenset({"host", "content-length", "transfer-encoding", "connection"})
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class NoSignIn:
    """A side that signs in with nothing: its calls still go only to its base address."""

    way: ClassVar[WayName] = "none"

    def fields(self) -> dict[str, str]:
        """Each part and the field that holds it: none."""
        return {}


@dataclass(frozen=True)
class ApiKey:
    """A side that sends a key in a header: the fields that hold the `header`'s name and the `key`, a secret."""

    header: str = "header"
    key: str = "api_key"
    way: ClassVar[WayName] = "api_key"

    def fields(self) -> dict[str, str]:
        """Each part and the field that holds it."""
        return {"header": self.header, "key": self.key}


@dataclass(frozen=True)
class UserPassword:
    """A side that signs in with a user and a password: the fields that hold the `user` and the `password`, a secret."""

    user: str = "user"
    password: str = "password"  # noqa: S105  # a field's name, not a value
    way: ClassVar[WayName] = "password"

    def fields(self) -> dict[str, str]:
        """Each part and the field that holds it."""
        return {"user": self.user, "password": self.password}


_PLAIN_WAYS: dict[object, type[NoSignIn | ApiKey | UserPassword]] = {
    each.way: each for each in (NoSignIn, ApiKey, UserPassword)
}


@dataclass(frozen=True, kw_only=True)
class SignInChoice:
    """The ways an operator may choose from for each side of a connection.

    `kind` names the connection's setting that holds the choice, a `Literal` whose options are
    exactly the keys of `kinds`; `base_url` the setting of the side's base address, the only
    origin a signed-in call may go to. Raises `FlowCodeError` when made with no way, something
    that is no way, an `OAuth2` naming another base address or using the read side's client for
    the write side, or two options an operator would read
    as the same: of one way, unless both are `OAuth2` of different grants.
    """

    kinds: Mapping[str, Way]
    kind: str = "sign_in"
    base_url: str = "base_url"

    def __post_init__(self) -> None:
        kinds = cast(object, self.kinds)  # the code that made it is not type-checked
        if not isinstance(kinds, Mapping) or not kinds:
            raise FlowCodeError(
                "sign-in-choice-without-kinds",
                _WHERE,
                "the choice offers no way to sign in",
                'Give kinds={"api_key": ApiKey(), ...}, a way for each option of the setting.',
            )
        for option, way in cast(Mapping[object, object], kinds).items():
            if not isinstance(way, NoSignIn | ApiKey | UserPassword | OAuth2):
                raise FlowCodeError(
                    "bad-sign-in-kind",
                    _WHERE,
                    f"the option {option!r} is given {way!r}",
                    "Give NoSignIn(), ApiKey(...), UserPassword(...) or OAuth2(...).",
                )
            if isinstance(way, OAuth2):
                self._check_oauth2(str(option), way)
        _refuse_alike(self.kinds)

    def _check_oauth2(self, option: str, way: OAuth2) -> None:
        """Refuses an `OAuth2` option naming another base address, or whose write side uses the read side's client.

        The read side's client is offered only for a sign-in declared alone (issue 218): each side
        of a choice may sign in another way.
        """
        if way.base_url != self.base_url:
            raise FlowCodeError(
                "sign-in-base-address-differs",
                _WHERE,
                f"the option {option!r} has the base address {way.base_url}, and the choice {self.base_url}",
                "Name one field for the base address: a side has one, whichever way it signs in.",
            )
        if way.write_uses_read_client:
            raise FlowCodeError(
                "write-read-client-in-choice",
                _WHERE,
                f"the option {option!r} has the write side use the read side's client, and a choice can't offer it",
                "Leave write_uses_read_client out, or declare the OAuth2 sign-in alone.",
            )

    @classmethod
    def from_json(cls, spelled: object, where: str) -> SignInChoice:
        """The choice a catalog's `sign_in` spells (`as_json`), checked as when it is made; `where` names its owner.

        Raises `FlowCodeError` (`bad-sign-in`) for one the kit would not write, and as `SignInChoice` does.
        """
        given: Schema = cast(Schema, spelled) if isinstance(spelled, Mapping) else {}
        kinds = given.get("kinds")
        is_named = isinstance(given.get("kind"), str) and isinstance(given.get("base_url"), str)
        if set(given) != {"kind", "base_url", "kinds"} or not is_named or not isinstance(kinds, Mapping):
            raise _unreadable(where)
        ways = {str(option): _way_from_json(way, where) for option, way in cast(Schema, kinds).items()}
        return cls(kind=given["kind"], base_url=given["base_url"], kinds=ways)

    def as_json(self) -> dict[str, object]:
        """The choice as the catalog keeps it: names only, each option with its way."""
        return {
            "kind": self.kind,
            "base_url": self.base_url,
            "kinds": {option: _way_json(way) for option, way in self.kinds.items()},
        }

    def in_force(self, settings: Mapping[str, object]) -> Way | None:
        """The way a side signs in, by its `settings` (field name to value, its defaults filled in).

        An `OAuth2` comes with its client authentication resolved, so it is as one declared alone.
        None when nothing is chosen, or an option the package no longer offers.
        """
        way = self.kinds.get(cast(str, settings.get(self.kind)))
        return way.in_force(settings) if isinstance(way, OAuth2) else way

    def needed(self, option: str) -> dict[str, str]:
        """The fields a side that chose `option` can't do without, each with its part as people read it, address first."""
        parts = {part: name for part, name in self.kinds[option].fields().items() if part != "base_url"}
        words = PARTS | CHOICE_PARTS
        return {self.base_url: "address"} | {
            name: words[part] for part, name in parts.items() if part not in _OPTIONAL_PARTS
        }

    def named_fields(self) -> frozenset[str]:
        """Every field of the connection the choice names, whichever way uses it."""
        named = {self.kind, self.base_url}
        for way in self.kinds.values():
            named |= way.named_fields() if isinstance(way, OAuth2) else set(way.fields().values())
        return frozenset(named)

    def worker_only(self) -> frozenset[str]:
        """The connection's fields only the worker is given: every one the choice names but the base address."""
        return self.named_fields() - {self.base_url}

    def marked(self, schema: Schema) -> dict[str, Any]:
        """The connection's JSON Schema with each field the choice names marked `x-fcon-sign-in`, the worker's only."""
        return marked_schema(schema, self.named_fields())

    def check_fields(self, schema: Schema, where: str) -> None:
        """Refuses a choice that does not fit the connection whose JSON Schema is `schema`; `where` names the package.

        Raises `FlowCodeError` when the connection declares a secret the hub gives, a name is no
        field of it, a key, password or token is not a secret, another part is not a text, or the
        kind's options are not the ways offered.
        """
        fields = fields_of_schema(schema)
        check_reserved(fields, ACCESS_TOKEN, "access token", where)
        check_reserved(fields, SIGN_IN_SECRET, "sign-in secret", where)
        check_parts({"base_url": self.base_url}, fields, where)
        self._check_kind_setting(field_named(self.kind, "kind", fields, where), where)
        for way in self.kinds.values():
            check_parts(way.fields(), fields, where)
            if isinstance(way, OAuth2) and way.client_auth_from is not None:
                _check_client_auth(field_named(way.client_auth_from, "client authentication", fields, where), where)

    def _check_kind_setting(self, kind: ConnectionField, where: str) -> None:
        """Refuses a kind's setting whose options are not exactly the ways offered."""
        if set(kind.options) != set(self.kinds):
            raise FlowCodeError(
                "sign-in-kinds-differ",
                where,
                f"{kind.name} offers {_listed(kind.options)}, and the choice {_listed(self.kinds)}",
                f"Declare {kind.name} as a Literal of the options the choice gives a way for.",
            )


def _refuse_alike(kinds: Mapping[str, Way]) -> None:
    """Refuses two options of one way: people are shown a way by what it is, never by the option's name."""
    seen: dict[tuple[str, str], str] = {}
    for option, way in kinds.items():
        what = (type(way).__name__, way.grant if isinstance(way, OAuth2) else "")
        if what in seen:
            raise FlowCodeError(
                "sign-in-kinds-alike",
                _WHERE,
                f"the options {seen[what]!r} and {option!r} both offer {what[0]}, so an operator can't tell them apart",
                "Offer each way once; OAuth2(...) once for each grant.",
            )
        seen[what] = option


def _check_client_auth(field: ConnectionField, where: str) -> None:
    """Refuses a client authentication's setting that is not a choice among those the hub knows."""
    if not field.options or not set(field.options) <= set(CLIENT_AUTHS):
        raise FlowCodeError(
            "bad-client-auth",
            where,
            f"{field.name} offers {_listed(field.options)} for how the client's details are sent",
            f"Declare it as a Literal of {' and '.join(CLIENT_AUTHS)}.",
        )


def _listed(options: Any) -> str:  # Any: a setting's options, texts or numbers
    """Options as a refusal names them."""
    return ", ".join(sorted(map(str, options))) or "none"


def _unreadable(where: str) -> FlowCodeError:
    """The refusal of a choice the kit would not have written."""
    return FlowCodeError(
        "bad-sign-in",
        where,
        "its sign-in is not one the hub can read",
        "Record definitions written by the kit: a choice has kind, base_url and kinds, each kind its way and names.",
    )


def _way_json(way: Way) -> dict[str, object]:
    """A way as the catalog keeps it: its name, and the fields' names."""
    return {"way": _OAUTH2, **way.as_json()} if isinstance(way, OAuth2) else {"way": way.way, **way.fields()}


def _way_from_json(spelled: object, where: str) -> Way:
    """The way `_way_json` spells; raises `FlowCodeError` (`bad-sign-in`) for any other."""
    given = dict(cast(Schema, spelled)) if isinstance(spelled, Mapping) else {}
    name = given.pop("way", None)
    if name == _OAUTH2:
        return OAuth2.from_json(given, where)
    made = _PLAIN_WAYS.get(name) if isinstance(name, str) else None
    if made is None or set(given) != set(made().fields()) or not all(isinstance(each, str) for each in given.values()):
        raise _unreadable(where)
    return made(**given)


def sign_in_from_json(spelled: object, where: str) -> OAuth2 | SignInChoice:
    """How a catalog's `sign_in` says a connection signs in: one `OAuth2`, or a choice; `where` names its owner.

    Raises `FlowCodeError` (`bad-sign-in`) for one the kit would not write.
    """
    given: Schema = cast(Schema, spelled) if isinstance(spelled, Mapping) else {}
    return SignInChoice.from_json(given, where) if "kinds" in given else OAuth2.from_json(given, where)


def is_header_name(name: str) -> bool:
    """Whether an API key can go in a header of that name: an HTTP token, and not a header the call itself needs."""
    return _HEADER_NAME.fullmatch(name) is not None and name.lower() not in _CALLS_OWN_HEADERS


def is_basic_user(user: str) -> bool:
    """Whether a user can sign in with a password: some text with no `:`, which ends it, and no control character."""
    return bool(user) and ":" not in user and _CONTROL.search(user) is None
