"""How a side signs in when its operator chooses: the kind in force and what it holds (http-connector design decisions 1 and 3; ADR 0057).

A connector bound from a package whose connection offers a `SignInChoice` names the fields of
every kind (`choice_side`). `read_choice` reads all that is stored for the side in one statement,
an unset setting taking the definition's default: the kind chosen, each field's value, and each
secret still sealed, with the addresses it was saved for (`ChoiceValues`). From those values
plain rules say which way is in force, what the side can't sign in without yet (`unmet`), the
addresses a secret goes to (`addresses_for`), and what is wrong with an address, a header or a user
(`problem_with`). The worker's sign-in (`signing_in`), an operator's edits (`choice_edits`,
`choosing`), the pages and `fcon connections show` (`sides_shown`) and the switch-on checks
(`registry.switch_checks`) all ask here, so what one calls ready is ready to all. Never writes,
never opens a secret.
"""

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urlsplit

from fcon_sdk.kit.sign_in import OAuth2
from fcon_sdk.kit.sign_in_choice import (
    ApiKey,
    NoSignIn,
    SignInChoice,
    UserPassword,
    Way,
    is_basic_user,
    is_header_name,
    sign_in_from_json,
)
from fcon_server.connections.named import as_text, side_name, side_of
from fcon_server.connections.sign_in_values import addresses_fingerprint, listed
from fcon_server.store.transaction import Transaction

type Schema = Mapping[str, Any]
type FieldValues = Mapping[str, str | None]  # a side's settings by the connection's field, None when not set

GIVE_THE_ADDRESS = "give the address of the API, such as https://api.shop.example/v2"
NEEDS_HTTPS = "the {} must start with https, because this side signs in there"
BAD_HEADER = "the header can't carry an API key: give a header's name, such as X-Api-Key"
BAD_USER = "the user can't have a colon or a line break"


@dataclass(frozen=True)
class ChoiceSide:
    """A side of a connection whose operator chooses how it signs in: the connection, the side, the choice, its schema."""

    connection: str
    side: str
    choice: SignInChoice
    schema: Schema

    def _described(self, name: str) -> Schema:
        """The connection's field `name` as its schema describes it."""
        return cast(Mapping[str, Schema], self.schema["properties"])[name]

    def is_secret(self, name: str) -> bool:
        """Whether the connection's field `name` is a secret."""
        return "x-fcon-secret" in self._described(name)

    def own_name(self, name: str) -> str:
        """The name the field `name` is set by, without its side: a setting's, or its secret's."""
        return str(self._described(name).get("x-fcon-secret", name))

    def stored(self, name: str) -> str:
        """The name the field `name` is stored by: `read.header`, `read.api-key`."""
        return side_name(self.side, self.own_name(name))

    def default(self, name: str) -> str | None:
        """The value the definition gives the setting `name`, as text; None when it gives none."""
        default = self._described(name).get("default")
        return None if default is None else as_text(default)

    def fields(self) -> list[str]:
        """Every field the choice names, whichever kind uses it, by name."""
        return sorted(self.choice.named_fields())

    def options(self) -> list[str]:
        """The kinds the side may choose from, in the order the connection's setting lists them: the catalog keeps no other."""
        offered = cast(list[str], self._described(self.choice.kind)["enum"])
        return [option for option in offered if option in self.choice.kinds]

    def secrets_of(self, option: str | None) -> frozenset[str]:
        """The secret fields the kind `option` signs in with; none for no kind, or one no longer offered."""
        way = self.choice.kinds.get(option or "")
        return frozenset() if way is None else frozenset(name for name in way.fields().values() if self.is_secret(name))


def choice_side(connector: Schema, side: str | None = None) -> ChoiceSide | None:
    """The side a catalog definition's connector uses, or `side`, when its operator chooses how it signs in; None for any other."""
    spelled, connection = connector.get("sign_in"), connector.get("connection")
    side = side or side_of(connector)
    if spelled is None or "kinds" not in spelled or side is None or not isinstance(connection, str):
        return None
    choice = cast(SignInChoice, sign_in_from_json(spelled, connection))
    return ChoiceSide(connection, side, choice, cast(Schema, connector["settings_schema"]))


@dataclass(frozen=True)
class KeptSecret:
    """A secret of the side as stored: sealed, the key id it was sealed under, and the addresses it was saved for."""

    sealed: bytes = field(repr=False)
    key_id: str
    addresses_fingerprint: str | None


@dataclass(frozen=True)
class ChoiceValues:
    """What a side holds: its settings and secrets by field, each stored name's version, and whether it has any value at all.

    `set_by_operator` are the settings an operator gave a value; the others have the definition's.
    `has_values` counts every value stored for the side, its settings that are no part of the
    sign-in too: a side with none is not configured.
    """

    settings: FieldValues
    secrets: Mapping[str, KeptSecret]
    versions: Mapping[str, int]
    has_values: bool
    set_by_operator: frozenset[str]

    @property
    def saved_for(self) -> Mapping[str, str | None]:
        """Each secret the side holds, by field, with the fingerprint of the addresses it was saved for."""
        return {name: kept.addresses_fingerprint for name, kept in self.secrets.items()}


@dataclass(frozen=True)
class _Row:
    """A setting's or a secret's row as the snapshot reads it."""

    name: str
    value: str | None
    sealed: bytes | None
    key_id: str | None
    addresses_fingerprint: str | None
    row_version: int


# Everything stored for the side, in one statement, so its kind, addresses and secrets are of one moment.
_SNAPSHOT = """
    SELECT setting AS name, value, NULL::bytea AS sealed, NULL AS key_id, NULL AS addresses_fingerprint, row_version
    FROM fcon.connection_setting
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND starts_with(setting, %(prefix)s)
    UNION ALL
    SELECT secret, NULL, sealed, key_id, addresses_fingerprint, row_version
    FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND starts_with(secret, %(prefix)s)
"""


def read_choice(tx: Transaction, side: ChoiceSide) -> ChoiceValues:
    """What the side holds now, the definition's defaults filling the settings no operator set."""
    query = {"connection": side.connection, "prefix": side_name(side.side, "")}
    rows = {row.name: row for row in tx.fetch_all(_Row, _SNAPSHOT, query)}
    settings: dict[str, str | None] = {}
    by_operator: set[str] = set()
    secrets: dict[str, KeptSecret] = {}
    for name in side.fields():
        row = rows.get(side.stored(name))
        if not side.is_secret(name):
            settings[name] = side.default(name)
            if row is not None and row.value is not None:
                settings[name] = row.value
                by_operator.add(name)
        elif row is not None:
            secrets[name] = KeptSecret(cast(bytes, row.sealed), cast(str, row.key_id), row.addresses_fingerprint)
    versions = {name: row.row_version for name, row in rows.items()}
    has_values = any(row.value is not None or row.sealed is not None for row in rows.values())
    return ChoiceValues(settings, secrets, versions, has_values, frozenset(by_operator))


def option_of(choice: SignInChoice, settings: FieldValues) -> str | None:
    """The kind the side's settings choose; None when nothing is chosen, or a kind the package no longer offers."""
    option = settings.get(choice.kind)
    return option if option in choice.kinds else None


def missing(choice: SignInChoice, option: str, is_set: Callable[[str], bool]) -> list[str]:
    """What a side that chose `option` still lacks, as people read it: "address", "API key"; `is_set` says whether a field is."""
    return [words for name, words in choice.needed(option).items() if not is_set(name)]


def addresses_for(side: ChoiceSide, settings: FieldValues, secret: str) -> str:
    """The fingerprint of the addresses the secret field `secret` goes to by `settings`: the side's, and its token address if any.

    The kind that names the secret says so: the one in force when it does, else the first that does.
    """
    chosen = side.choice.in_force(settings)
    ways = [chosen, *side.choice.kinds.values()]
    way = next(each for each in ways if each is not None and secret in each.fields().values())
    token_url = settings.get(way.token_url) if isinstance(way, OAuth2) else None
    return addresses_fingerprint(token_url or "", settings.get(side.choice.base_url) or "")


@dataclass(frozen=True)
class Unmet:
    """A field a side can't sign in without: its name, what people call it, and whether it is a secret set for another address."""

    name: str
    words: str
    is_for_another_address: bool = False


def unmet(side: ChoiceSide, settings: FieldValues, saved_for: Mapping[str, str | None]) -> tuple[Unmet, ...]:
    """What keeps the side from signing in by its `settings` and its secrets; none when it is ready.

    The kind itself while none is chosen, one no longer offered included; else each value the kind
    needs that isn't set, and each secret that was saved for other addresses than it would go to.
    `saved_for` are the secrets set, by field, with the fingerprint of the addresses each was saved for.
    """
    option = option_of(side.choice, settings)
    if option is None:
        return (Unmet(side.choice.kind, "kind of sign-in"),)
    found: list[Unmet] = []
    for name, words in side.choice.needed(option).items():
        if name in saved_for:
            if saved_for[name] != addresses_for(side, settings, name):
                found.append(Unmet(name, words, is_for_another_address=True))
        elif not settings.get(name):
            found.append(Unmet(name, words))
    return tuple(found)


def unmet_words(found: Collection[Unmet], whose: str = "") -> str:
    """Why a side with a kind chosen isn't ready, `whose` after the values: "the API key of the read side of shop-api isn't set".

    What isn't set comes first: a secret set again for its address needs the address.
    """
    lacks = [each.words for each in found if not each.is_for_another_address]
    if lacks:
        return f"the {listed(lacks)}{whose} {'isn' if len(lacks) == 1 else 'aren'}'t set"
    return f"the {listed([each.words for each in found])}{whose} must be set again: its address changed"


def _web_scheme(url: str, *, takes_query: bool) -> str | None:
    """Whether `url` is an http or an https address; None when it is neither, names no host, or holds a space or a line break.

    None too for a port that is no number, a part after "#", and, unless `takes_query`, a part after
    "?": a base address has each call's path put after it.
    """
    try:
        parts = urlsplit(url)
        _ = parts.port  # a port that is no number raises here
        is_web = parts.scheme in ("http", "https") and bool(parts.hostname) and url.isprintable() and " " not in url
    except ValueError:  # brackets that hold no address, or a port that is none
        return None
    has_extra = "#" in url or (not takes_query and "?" in url)
    return parts.scheme if is_web and not has_extra else None


def _address_problem(url: str | None, words: str, *, signs_in: bool, allow_http: bool) -> str | None:
    """What is wrong with an address (`words`: "address", "token address"), if anything; one not set is not wrong yet."""
    if not url:
        return None
    scheme = _web_scheme(url, takes_query=words != "address")
    if scheme is None:
        return GIVE_THE_ADDRESS if words == "address" else f"give the {words}, such as https://login.shop.example/token"
    return NEEDS_HTTPS.format(words) if signs_in and not allow_http and scheme != "https" else None


def problem_with(choice: SignInChoice, settings: FieldValues, *, allow_http: bool) -> str | None:
    """What the side's `settings` can't sign in with, said so an operator can fix it; None when nothing is wrong.

    An address that is none; one that isn't https for a side that signs in, unless `allow_http`,
    the development setting; a header that can't carry a key; a user the Basic form can't send.
    What is not set is not looked at (`missing`).
    """
    way = choice.in_force(settings)
    signs_in = way is not None and not isinstance(way, NoSignIn)
    checks = [_address_problem(settings.get(choice.base_url), "address", signs_in=signs_in, allow_http=allow_http)]
    if isinstance(way, OAuth2):
        token_url = settings.get(way.token_url)
        checks.append(_address_problem(token_url, "token address", signs_in=True, allow_http=allow_http))
    checks.append(_way_problem(way, settings))
    return next((each for each in checks if each is not None), None)


def _way_problem(way: Way | None, settings: FieldValues) -> str | None:
    """A header that can't carry a key, or a user the Basic form can't send."""
    if isinstance(way, ApiKey) and (header := settings.get(way.header)) and not is_header_name(header):
        return BAD_HEADER
    if isinstance(way, UserPassword) and (user := settings.get(way.user)) and not is_basic_user(user):
        return BAD_USER
    return None
