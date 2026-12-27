"""How a connector package's connection signs in: the `OAuth2` declaration (oauth2-tokens design decision 1; issue 88).

`OAuth2` names, for each part of an OAuth2 sign-in, the field of the package's connection
`Settings` class that holds it: the token address, the client details, the refresh token, the
scope and the base address. Each side of a connection signs in with its own values of those
fields. The hub's worker signs in, never the package's code: the fields named here stay in the
worker, and the package's host is handed only the access token, as the secret `access_token`,
which a connection that signs in may therefore not declare (issue 88, A1).

The rules are checked on the connection's JSON Schema (`check_fields`), the same one the catalog
keeps, so the server checks a recorded declaration (`from_json`) by the same rules. The catalog
keeps the declaration as names only (`as_json`) and marks the named fields in the connection's
schema (`marked`). A package whose operator chooses how a side signs in declares a
`SignInChoice` (`fcon_sdk.kit.sign_in_choice`), whose ways may be an `OAuth2` each. Never imports
the server or the command line.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, cast

from fcon_sdk.errors import FlowCodeError

type Grant = Literal["client_credentials", "refresh_token"]
type ClientAuth = Literal["basic", "body"]
type Schema = Mapping[str, Any]

GRANTS: tuple[Grant, ...] = ("client_credentials", "refresh_token")  # the grants of M1 (issue 88, point 1)
CLIENT_AUTHS: tuple[ClientAuth, ...] = ("basic", "body")  # the client's details in a basic header, or in the form
# The secret the worker hands a host, which a connection that signs in may not declare (A1).
ACCESS_TOKEN = "access_token"  # noqa: S105  # a secret's name, not its value
SIGN_IN_MARK = "x-fcon-sign-in"  # marks a field of the connection's schema that only the worker is given
_SCHEME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")  # an HTTP token (RFC 9110 § 5.6.2), as an auth scheme is spelled

# Each part a sign-in names a field for, in the declaration's order, as people read it; the
# token service names a part that is not set by these words.
PARTS = {
    "token_url": "token address",
    "client_id": "client id",
    "client_secret": "client secret",
    "refresh_token": "refresh token",
    "scope": "scope",
    "base_url": "base address",
}
# The parts of the other ways a choice offers (`sign_in_choice`), as people read them.
CHOICE_PARTS = {"header": "header", "key": "API key", "user": "user", "password": "password"}
_WORDS = PARTS | CHOICE_PARTS
_SECRET_PARTS = ("client_secret", "refresh_token", "key", "password")  # parts kept only as a secret
_OPTIONAL_PARTS = ("refresh_token", "scope")  # parts a sign-in may leave out
_WHERE = "OAuth2"
_WRITE_USES_READ_CLIENT = "write_uses_read_client"  # the catalog's key, kept only when true (issue 218)


@dataclass(frozen=True)
class ConnectionField:
    """One field of a connection's schema as a sign-in sees it: its name, whether it is text, a secret's name, a choice's options."""

    name: str
    is_text: bool
    secret: str | None
    options: tuple[object, ...] = ()


def fields_of_schema(schema: object) -> dict[str, ConnectionField]:
    """The fields a connection's JSON Schema (`Settings.schema()`) describes, by name; none it cannot read.

    Reads a schema from a definitions file too, which the code that wrote it may have spelled
    wrong: a property that is not an object is no field.
    """
    properties = cast(Schema, schema).get("properties") if isinstance(schema, Mapping) else None
    if not isinstance(properties, Mapping):
        return {}
    fields: dict[str, ConnectionField] = {}
    for name, given in cast(Schema, properties).items():
        if isinstance(given, Mapping):
            described = cast(Schema, given)
            secret = described.get("x-fcon-secret")
            is_text = described.get("type") in ("string", ["string", "null"]) and secret is None
            fields[str(name)] = ConnectionField(
                str(name), is_text, secret if isinstance(secret, str) else None, _options(described.get("enum"))
            )
    return fields


def _options(enum: object) -> tuple[object, ...]:
    """The options a choice's schema gives, None (not set) left out; none for a field that is no choice."""
    return tuple(each for each in cast(list[object], enum) if each is not None) if isinstance(enum, list) else ()


def field_named(name: object, words: str, fields: Mapping[str, ConnectionField], where: str) -> ConnectionField:
    """The connection's field of that `name`; `words` say what of the sign-in it holds.

    Raises `FlowCodeError` (`sign-in-field-unknown`) when the connection has none, or the name is no text.
    """
    field = fields.get(name) if isinstance(name, str) else None  # the code that gave it is not type-checked
    if field is None:
        raise FlowCodeError(
            "sign-in-field-unknown",
            where,
            f"the {words} of the sign-in is {name!r}, which is no field of the connection",
            f"Name one of its fields: {', '.join(fields) or 'it has none'}.",
        )
    return field


def check_parts(parts: Mapping[str, str], fields: Mapping[str, ConnectionField], where: str) -> None:
    """Refuses a sign-in one of whose `parts` (a part and its field's name) is no field, or one of the wrong kind."""
    for part, name in parts.items():
        _check_kind(part, field_named(name, _WORDS[part], fields, where), where)


def check_reserved(fields: Mapping[str, ConnectionField], reserved: str, words: str, where: str) -> None:
    """Refuses a connection with a field or secret named `reserved`, the secret (`words`) the hub gives a host."""
    for each in fields.values():
        if reserved in (each.name, each.secret):
            raise FlowCodeError(
                f"{words.replace(' ', '-')}-reserved",
                where,
                f"the {words} is the hub's to give and can't be declared, and the connection declares {each.name}",
                f"Remove {each.name}: a signed-in call sends the {words} the hub gives.",
            )


def marked_schema(schema: Schema, named: frozenset[str]) -> dict[str, Any]:
    """The connection's JSON Schema with each `named` field marked `x-fcon-sign-in`, the worker's only."""
    properties = cast(Schema, schema["properties"])
    return {
        **schema,
        "properties": {
            name: {**described, SIGN_IN_MARK: True} if name in named else described
            for name, described in properties.items()
        },
    }


@dataclass(frozen=True, kw_only=True)
class OAuth2:
    """A connection that signs in with OAuth2: the `grant`, and the connection's field that holds each part.

    `token_url`, `client_id`, `client_secret`, `refresh_token` (needed by the refresh-token grant),
    `scope` and `base_url` each name a field of the package's connection; `base_url` is the field
    of the side's base address, the only origin a signed-in call may go to. `client_auth` says
    whether the client's details go in a basic header or in the form; `auth_scheme` is the word
    the access token is sent after in the `Authorization` header. Inside a `SignInChoice` only,
    `client_auth_from` may name the setting the operator chooses the client authentication with,
    `client_auth` standing until it is set. Outside a choice only, `write_uses_read_client` says
    the write side signs in with the read side's client id and client secret while the operator
    has not set its own (issue 218). Raises `FlowCodeError` when
    made with a grant, client authentication or scheme the hub does not know, or a refresh-token
    grant without a refresh token.
    """

    grant: Grant
    token_url: str
    client_id: str
    client_secret: str
    base_url: str
    refresh_token: str | None = None
    scope: str | None = None
    client_auth: ClientAuth = "basic"
    auth_scheme: str = "Bearer"
    client_auth_from: str | None = None
    write_uses_read_client: bool = False

    def __post_init__(self) -> None:
        if self.grant not in GRANTS:
            raise FlowCodeError(
                "bad-sign-in-grant", _WHERE, f"the grant {self.grant!r} is unknown", f"Give {' or '.join(GRANTS)}."
            )
        if self.client_auth not in CLIENT_AUTHS:
            raise FlowCodeError(
                "bad-client-auth",
                _WHERE,
                f"client_auth is {self.client_auth!r}",
                f"Give {' or '.join(CLIENT_AUTHS)}: the client's details in a basic header, or in the form.",
            )
        scheme = cast(object, self.auth_scheme)  # the code that made it is not type-checked
        if not isinstance(scheme, str) or not _SCHEME.fullmatch(scheme):
            raise FlowCodeError(
                "bad-auth-scheme",
                _WHERE,
                f"the auth scheme {scheme!r} cannot start an Authorization header",
                'Give one word, such as "Bearer" or the one the system asks for.',
            )
        sharing = cast(object, self.write_uses_read_client)  # likewise: "false" must not read as true
        if not isinstance(sharing, bool):
            raise FlowCodeError(
                "bad-write-uses-read-client",
                _WHERE,
                f"write_uses_read_client is {sharing!r}",
                "Give True or False: whether the write side takes the read side's client where it has none.",
            )
        if self.grant == "refresh_token" and self.refresh_token is None:
            raise FlowCodeError(
                "sign-in-without-refresh-token",
                _WHERE,
                "the refresh-token grant names no refresh token",
                'Name the secret that holds it, such as refresh_token="refresh_token".',
            )

    @classmethod
    def from_json(cls, spelled: object, where: str) -> OAuth2:
        """The declaration a catalog's `sign_in` spells (`as_json`), checked as when it is made; `where` names its owner.

        A definitions file is written by code that is not trusted: raises `FlowCodeError`
        (`bad-sign-in`) for one that is not an object of the declaration's keys, each a text, or
        None for an optional part, `write_uses_read_client` true or false; and as `OAuth2` does.
        """
        given: Schema = cast(Schema, spelled) if isinstance(spelled, Mapping) else {}
        optional_keys = {"client_auth_from", _WRITE_USES_READ_CLIENT} & set(given)
        keys = {"grant", *PARTS, "client_auth", "auth_scheme"} | optional_keys
        is_spelled = all(_is_spelled(key, value) for key, value in given.items())
        if set(given) != keys or not is_spelled:
            raise FlowCodeError(
                "bad-sign-in",
                where,
                "its sign-in is not one the hub can read",
                f"Record definitions written by the kit: a sign_in has {', '.join(sorted(keys))}, each a text.",
            )
        return cls(**given)

    def fields(self) -> dict[str, str]:
        """Each part of the sign-in that is given, by its name in the declaration, and the field that holds it."""
        named = {part: cast(object, getattr(self, part)) for part in PARTS}
        return {part: cast(str, field) for part, field in named.items() if field is not None}

    def named_fields(self) -> frozenset[str]:
        """Every field of the connection the sign-in names."""
        setting = () if self.client_auth_from is None else (self.client_auth_from,)
        return frozenset([*self.fields().values(), *setting])

    def worker_only(self) -> frozenset[str]:
        """The connection's fields only the worker is given: every one the sign-in names but the base address.

        A package's code builds its calls' addresses on the base address, so its host is given it.
        """
        return self.named_fields() - {self.base_url}

    def in_force(self, settings: Mapping[str, object]) -> OAuth2:
        """This sign-in with its client authentication as the side's `settings` (by field name) choose it."""
        if self.client_auth_from is None:
            return self
        chosen = settings.get(self.client_auth_from) or self.client_auth
        return replace(self, client_auth=cast(ClientAuth, chosen), client_auth_from=None)

    def check_fields(self, schema: Schema, where: str) -> None:
        """Refuses a sign-in that does not fit the connection whose JSON Schema is `schema`; `where` names the package.

        Raises `FlowCodeError` when the connection declares the access token, or when a name is
        not one of its fields, a client secret or refresh token is not a secret, or another part
        is not a plain text setting (a client id may be either).
        """
        if self.client_auth_from is not None:
            raise FlowCodeError(
                "client-auth-outside-choice",
                where,
                "client_auth_from names a setting, and the sign-in is no choice",
                "Give client_auth, or offer the sign-in in a SignInChoice.",
            )
        fields = fields_of_schema(schema)
        check_reserved(fields, ACCESS_TOKEN, "access token", where)
        check_parts(self.fields(), fields, where)

    def as_json(self) -> dict[str, object]:
        """The declaration as the catalog keeps it: the grant, how the client and the token are sent, and the names.

        `write_uses_read_client` is kept only when true.
        """
        setting = {} if self.client_auth_from is None else {"client_auth_from": self.client_auth_from}
        # Kept only when true, so every declaration recorded before keeps its JSON (issue 218).
        fallback = {_WRITE_USES_READ_CLIENT: True} if self.write_uses_read_client else {}
        return {
            "grant": self.grant,
            **{part: getattr(self, part) for part in PARTS},
            "client_auth": self.client_auth,
            "auth_scheme": self.auth_scheme,
            **setting,
            **fallback,
        }

    def marked(self, schema: Schema) -> dict[str, Any]:
        """The connection's JSON Schema with each field the sign-in names marked `x-fcon-sign-in`, the worker's only."""
        return marked_schema(schema, self.named_fields())


def _is_spelled(key: str, value: object) -> bool:
    """Whether a catalog's `sign_in` spells the value of `key` as the kit writes it."""
    if key == _WRITE_USES_READ_CLIENT:
        return isinstance(value, bool)
    return isinstance(value, str) or (value is None and key in _OPTIONAL_PARTS)


def _check_kind(part: str, field: ConnectionField, where: str) -> None:
    """Refuses a field of the wrong kind for its part: `_SECRET_PARTS` are secrets, any other part text.

    A client id may be a secret as well.
    """
    if part in _SECRET_PARTS:
        if field.secret is None:
            raise FlowCodeError(
                "sign-in-secret-not-secret",
                where,
                f"the {_WORDS[part]} of the sign-in must be a secret, and {field.name} is a plain setting",
                f'Declare it as a secret, such as {field.name}: Secret = Secret("{field.name}").',
            )
        return
    if field.is_text or (part == "client_id" and field.secret is not None):
        return
    raise FlowCodeError(
        "sign-in-field-not-text",
        where,
        f"the {_WORDS[part]} of the sign-in is {field.name}, which is not a text setting",
        f"Declare {field.name} as a str setting.",
    )
