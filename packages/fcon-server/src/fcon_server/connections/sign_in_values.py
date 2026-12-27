"""What a side of a connection signs in with, read at once, and what is wrong with it before any call (oauth2-tokens design decision 5, step 1).

A connector bound from a package whose connection signs in with OAuth2 names, through the
package's declaration, the fields of each sign-in part (`side_sign_in`). `read_side_values` reads
the side's sign-in settings and secrets in one statement, so its addresses and its secrets are of
one moment, an unset setting taking the pinned definition's default, and opens the secrets with
the worker's key (issue 88, C1); `is_sign_in_stored` says whether any of them is stored, none
opened, so the self-check knows a side is set (A14); `addresses_now` gives the fingerprint of the
addresses in force, which an operator's edit keeps with a sign-in secret (`sign_in_edits`). `ready` gives what to
sign in with, or the failure found before any call: a part not set, a secret not saved under the
side's token and base addresses (under others, or before they were kept), a token address that
isn't https without the development setting. Used by the token service (`tokens`) and the edits;
never writes, never logs a value.
"""

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast
from urllib.parse import urlsplit

from fcon_sdk.kit.sign_in import PARTS, OAuth2
from fcon_server.connections import oauth2
from fcon_server.connections.named import side_name, side_of
from fcon_server.connections.oauth2 import Failure, SignInValues
from fcon_server.connections.read_client import CLIENT_PARTS, takes_read_client, takes_read_secret, takes_read_setting
from fcon_server.connections.sealing import CannotOpenError, EncryptionKey, Place
from fcon_server.store.context import Context
from fcon_server.store.transaction import Transaction

log = logging.getLogger("fcon.connections")

type Schema = Mapping[str, Any]

_FIX_SETTINGS = frozenset({"address"})  # failures fixed in the connection's settings, the others in its secrets
NOT_HTTPS = "sign-in failed: the token address must use https. Fix the connection's settings"  # the spec's words


@dataclass(frozen=True)
class SideSignIn:
    """A side of a connection that signs in: the connection, the side, the package's declaration, the connector's schema.

    The schema is the pinned definition's, whose defaults stand for a setting the operator left unset.
    """

    connection: str
    side: str
    declaration: OAuth2
    schema: Schema


def side_sign_in(connector: Schema) -> SideSignIn | None:
    """The side a catalog definition's connector signs in on with the one OAuth2 its package declares; None for any other.

    A side whose operator chooses how it signs in is `sign_in_choices.choice_side`'s. The
    declaration was checked when its package version was recorded.
    """
    spelled = connector.get("sign_in")
    side = side_of(connector)
    connection = connector.get("connection")
    if spelled is None or "kinds" in spelled or side is None or not isinstance(connection, str):
        return None
    schema = cast(Schema, connector.get("settings_schema") or {})
    return SideSignIn(connection, side, OAuth2.from_json(spelled, connection), schema)


def addresses_fingerprint(token_url: str, base_url: str) -> str:
    """The fingerprint of the token and base addresses a sign-in secret is saved under (C1)."""
    return hashlib.sha256(json.dumps([token_url, base_url]).encode()).hexdigest()


def failed_message(code: Failure) -> str:
    """What a task fails saying for a side whose sign-in failed for `code` (point 5)."""
    fixed_in = "settings" if code in _FIX_SETTINGS else "secrets"
    return f"sign-in failed: {oauth2.failure_words(code)}. Fix the connection's {fixed_in}"


@dataclass(frozen=True)
class _Held:
    """A side's sign-in setting or secret as the snapshot reads it: a setting's value, or a secret's sealed bytes."""

    name: str
    value: str | None
    sealed: bytes | None
    key_id: str | None
    addresses_fingerprint: str | None
    row_version: int


# The side's sign-in settings and secrets, in one statement (C1).
_SNAPSHOT = """
    SELECT setting AS name, value, NULL::bytea AS sealed, NULL AS key_id, NULL AS addresses_fingerprint, row_version
    FROM fcon.connection_setting
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND setting = ANY(%(settings)s)
        AND value IS NOT NULL
    UNION ALL
    SELECT secret, NULL, sealed, key_id, addresses_fingerprint, row_version
    FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND secret = ANY(%(secrets)s)
"""


@dataclass(frozen=True)
class SideValues:
    """A side's sign-in as read: each part's value (None when not set), its secret parts, and two fingerprints' findings.

    `fingerprint` is of the effective sign-in settings and the secrets' versions: a token got with
    another is not used (A5). `saved_for_other_addresses` says a sign-in secret was saved under
    other token or base addresses, or before the addresses were kept, so under none known (C1).
    """

    parts: dict[str, str | None] = field(repr=False)
    secret_parts: frozenset[str]
    fingerprint: str
    saved_for_other_addresses: bool


def stored_names(side: SideSignIn) -> dict[str, tuple[str, bool]]:
    """Each part the declaration names: the side's setting or secret name on the server, and whether it is a secret."""
    properties = cast(Mapping[str, Schema], side.schema.get("properties", {}))
    named: dict[str, tuple[str, bool]] = {}
    for part, field_name in side.declaration.fields().items():
        secret = properties.get(field_name, {}).get("x-fcon-secret")
        stored = field_name if secret is None else str(secret)
        named[part] = (side_name(side.side, stored), secret is not None)
    return named


def code_default(side: SideSignIn, part: str) -> str | None:
    """A plain part's default in the pinned definition, as text; None when it has none, or none but an empty text."""
    properties = cast(Mapping[str, Schema], side.schema.get("properties", {}))
    default = properties.get(side.declaration.fields()[part], {}).get("default")
    return default if isinstance(default, str) and default else None


def opened(place: Place, sealed: bytes, key_id: str, key: EncryptionKey | None) -> str | None:
    """The value of the sign-in secret kept at `place`; None, with a warning, when the worker has no key or it does not open."""
    if key is None:
        log.warning(
            "the secret %s of %s is not signed in with: the worker has no FCON_ENCRYPTION_KEY",
            place.secret,
            place.connection,
        )
        return None
    try:
        return key.open(bytes(sealed), key_id, place)
    except CannotOpenError as refused:
        log.warning("the secret %s of %s is not signed in with: %s", place.secret, place.connection, refused)
        return None


def _opened(context: Context, side: SideSignIn, held: _Held, key: EncryptionKey | None) -> str | None:
    """The value of a side's sign-in secret as the snapshot read it (`opened`)."""
    place = Place(context.tenant_id, side.connection, held.name)
    return opened(place, cast(bytes, held.sealed), cast(str, held.key_id), key)


def _read_client_names(side: SideSignIn) -> dict[str, tuple[str, bool]]:
    """The read side's stored names of the client parts this side may take (`read_client`); none for a side that takes none."""
    if not takes_read_client(side.side, side.declaration):
        return {}
    named = stored_names(replace(side, side="read"))
    return {part: named[part] for part in CLIENT_PARTS if part in named}


def _setting_value(side: SideSignIn, part: str, own: _Held | None, read: _Held | None) -> str | None:
    """A plain part's value: the side's own, else the read side's where the side takes it, else the code's default."""
    default = code_default(side, part)
    if read is not None and takes_read_setting(own_is_set=own is not None, has_default=default is not None):
        return read.value
    return default if own is None else own.value


def _secret_row(own: _Held | None, read: _Held | None, addresses: str) -> _Held | None:
    """The row a secret part is opened from: the side's own, else the read side's where the side takes it (C1)."""
    read_saved_for = None if read is None else read.addresses_fingerprint
    takes_read = takes_read_secret(own_is_set=own is not None, read_saved_for=read_saved_for, write_addresses=addresses)
    return read if takes_read else own


def read_side_values(tx: Transaction, context: Context, side: SideSignIn, key: EncryptionKey | None) -> SideValues:
    """The side's sign-in values from one snapshot of its settings and secrets, its defaults filling unset settings.

    A write side whose package declares it takes the read side's client where it has none, read
    in the same snapshot (`read_client`); the fingerprint then names the read side's secret's
    version, and only the secrets used count as saved for other addresses.
    """
    named = stored_names(side)
    from_read = _read_client_names(side)
    every = [*named.values(), *from_read.values()]
    query = {
        "connection": side.connection,
        "settings": [stored for stored, is_secret in every if not is_secret],
        "secrets": [stored for stored, is_secret in every if is_secret],
    }
    held = {row.name: row for row in tx.fetch_all(_Held, _SNAPSHOT, query)}

    def read_row(part: str) -> _Held | None:
        """The read side's row of a client part this side may take; None when it takes none or it is not set."""
        return held.get(from_read[part][0]) if part in from_read else None

    secret_parts = frozenset(part for part, (_, is_secret) in named.items() if is_secret)
    plain = {
        part: _setting_value(side, part, held.get(stored), read_row(part))
        for part, (stored, _) in named.items()
        if part not in secret_parts
    }
    addresses = addresses_fingerprint(plain.get("token_url") or "", plain.get("base_url") or "")
    used = {part: _secret_row(held.get(named[part][0]), read_row(part), addresses) for part in secret_parts}
    opened_parts = {part: None if row is None else _opened(context, side, row, key) for part, row in used.items()}
    versions = {named[part][0]: 0 for part in secret_parts} | {
        row.name: row.row_version for row in used.values() if row is not None
    }
    spelled = {"sign_in": side.declaration.as_json(), "settings": plain, "secrets": versions}
    saved = {row.addresses_fingerprint for row in used.values() if row is not None} - {addresses}
    return SideValues(
        {part: (plain | opened_parts)[part] for part in named},
        secret_parts,
        hashlib.sha256(json.dumps(spelled, sort_keys=True).encode()).hexdigest(),
        bool(saved),
    )


@dataclass(frozen=True)
class _Stored:
    """Whether a side's sign-in has any value stored."""

    is_stored: bool


_STORED = """
    SELECT EXISTS (
        SELECT 1 FROM fcon.connection_setting
        WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND setting = ANY(%(settings)s)
            AND value IS NOT NULL
    ) OR EXISTS (
        SELECT 1 FROM fcon.connection_secret
        WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND secret = ANY(%(secrets)s)
    ) AS is_stored
"""


def is_sign_in_stored(tx: Transaction, side: SideSignIn) -> bool:
    """Whether the operator stored any of the side's sign-in settings or secrets, no secret opened (A14)."""
    named = stored_names(side)
    query = {
        "connection": side.connection,
        "settings": [stored for stored, is_secret in named.values() if not is_secret],
        "secrets": [stored for stored, is_secret in named.values() if is_secret],
    }
    found = tx.fetch_one(_Stored, _STORED, query)
    return found is not None and found.is_stored


@dataclass(frozen=True)
class _Address:
    """An operator's value of one of a side's address settings."""

    setting: str
    value: str


_ADDRESSES = """
    SELECT setting, value FROM fcon.connection_setting
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND setting = ANY(%(settings)s)
        AND value IS NOT NULL
"""


def addresses_now(tx: Transaction, side: SideSignIn) -> str:
    """The fingerprint of the side's token and base addresses in force: the operator's, else the pinned definition's (C1)."""
    named = stored_names(side)
    stored = {part: named[part][0] for part in ("token_url", "base_url")}
    held = {
        row.setting: row.value
        for row in tx.fetch_all(
            _Address, _ADDRESSES, {"connection": side.connection, "settings": list(stored.values())}
        )
    }
    token_url, base_url = (held.get(stored[part], code_default(side, part)) or "" for part in ("token_url", "base_url"))
    return addresses_fingerprint(token_url, base_url)


@dataclass(frozen=True)
class NotReady:
    """A failure found before any call: the code recorded on the side's row, and what the task says."""

    code: Failure
    message: str


def listed(words: Sequence[str]) -> str:
    """Words as a sentence lists them: "client id, client secret and refresh token"."""
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _not_set_message(missing: list[str], secret_parts: frozenset[str]) -> str:
    """What a task says when parts of the sign-in aren't set: "the client secret and refresh token aren't set"."""
    verb = "isn't" if len(missing) == 1 else "aren't"
    fixed_in = "secrets" if secret_parts & set(missing) else "settings"
    return (
        f"sign-in failed: the {listed([PARTS[part] for part in missing])} {verb} set. Fix the connection's {fixed_in}"
    )


def ready(values: SideValues, declaration: OAuth2, *, allow_http: bool) -> SignInValues | NotReady:
    """What the side signs in with; or the failure its values show before any call.

    A part not set (the scope may be, and the refresh token for client credentials), a secret
    saved for other addresses, a token address that isn't https unless `allow_http`, the
    development setting, and it is plain http.
    """
    optional = {"scope"} | (set[str]() if declaration.grant == "refresh_token" else {"refresh_token"})
    missing = [part for part, value in values.parts.items() if not value and part not in optional]
    if missing:
        return NotReady("not_set", _not_set_message(missing, values.secret_parts))
    if values.saved_for_other_addresses:
        return NotReady("other_address", failed_message("other_address"))
    parts = cast(dict[str, str], values.parts)  # every part needed is set
    scheme = urlsplit(parts["token_url"]).scheme
    if scheme != "https" and not (allow_http and scheme == "http"):
        return NotReady("address", NOT_HTTPS)
    return SignInValues(
        parts["token_url"], parts["client_id"], parts["client_secret"], parts.get("refresh_token"), parts.get("scope")
    )
