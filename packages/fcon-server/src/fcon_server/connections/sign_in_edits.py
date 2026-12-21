"""What an operator's edit of a side's sign-in does to its shared token (oauth2-tokens design decision 9).

Called by `changing` inside the transaction that changes one of a side's sign-in settings or
secrets, the page's and `fcon connections set`, `set-secret` and `clear` alike. `edited_part`
says which side and part of a sign-in a setting's or secret's name is. `hold` locks the side's
token row first, so every edit of a side, and the address an edit of its secrets reads, take
their turn (C1); then:

- every edit moves the side to a new generation and clears its access token, its failure, its
  pause and its lease, so a refresh under way writes nothing and the next task signs in with
  the new values (B5); the calls' times stay, as the system counts them;
- a new refresh token also clears the one the system gave, and is kept as its keyed hash, which
  a refresh token another side already holds meets and is refused (A4, B3, C3);
- a new token or base address clears the side's client secret and refresh token, and the
  refresh token the system gave, audited "the address changed": no secret goes to an address it
  was not entered for (B1);
- a sign-in secret is saved with the fingerprint of the addresses in force (`addresses`, C1).

The token row's clearing is audited, with the edit's reason. Never reads or logs a secret's value.
"""

from dataclasses import dataclass, replace
from uuid import UUID

from fcon_server.connections.named import NamedConnection
from fcon_server.connections.refusals import RefreshTokenInUseError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_values import SideSignIn, addresses_now, side_sign_in, stored_names
from fcon_server.connections.tokens import REFRESH_HASH
from fcon_server.store.errors import AlreadyExistsError
from fcon_server.store.tables import CONNECTION_SECRET, CONNECTION_TOKEN
from fcon_server.store.transaction import Transaction

ADDRESS_CHANGED = "the address changed"  # the reason on the audit record of the secrets an address change clears
_ADDRESSES = frozenset({"token_url", "base_url"})
_CLEARED_BY_AN_ADDRESS = ("client_secret", "refresh_token")  # the secrets a new address asks for again (B1)

# What every edit clears on the side's row (B5).
_AFRESH: dict[str, object] = {
    "fingerprint": None,
    "token_id": None,
    "access_sealed": None,
    "access_key_id": None,
    "expires_at": None,
    "stale_token_id": None,
    "lease_id": None,
    "lease_until": None,
    "next_attempt_at": None,
    "backoff_s": None,
    "failed_at": None,
    "failure": None,
    "paused_until": None,
    "paused_token_id": None,
}
# The refresh token the system gave, and the hash of the refresh token in force.
_NO_REFRESH: dict[str, object] = {
    "refresh_sealed": None,
    "refresh_key_id": None,
    "refresh_hash": None,
    "refresh_hash_key_id": None,
}


@dataclass(frozen=True)
class EditedPart:
    """The side and part of a sign-in a setting's or secret's name is: `token_url`, `client_secret` and so on."""

    side: SideSignIn
    part: str


def edited_part(connection: NamedConnection | None, name: str) -> EditedPart | None:
    """Which side's sign-in part `name`, a setting's or secret's name on the server, is; None when it is none's.

    None too for a connection the code no longer names, or one no connector signs in to.
    """
    signs_in = None if connection is None or connection.sign_in is None else side_sign_in(connection.sign_in)
    if signs_in is None:
        return None
    side = replace(signs_in, side=name.partition(".")[0])
    found = [part for part, (stored, _) in stored_names(side).items() if stored == name]
    return EditedPart(side, found[0]) if found else None


@dataclass(frozen=True)
class HeldSide:
    """A side whose sign-in an edit changes: the part, its token row locked, and the addresses in force before it."""

    edited: EditedPart
    id: UUID
    generation: int
    row_version: int
    addresses: str


@dataclass(frozen=True)
class _SideRow:
    """The side's token row: its id, generation and version."""

    id: UUID
    generation: int
    row_version: int


_SIDE_ROW = """
    SELECT id, generation, row_version FROM fcon.connection_token
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND side = %(side)s
    FOR UPDATE
"""


def hold(tx: Transaction, edited: EditedPart) -> HeldSide:
    """Locks the side's token row, made once if need be, and reads the addresses in force: before the edit writes."""
    side = edited.side
    tx.insert_if_absent(CONNECTION_TOKEN, {"connection": side.connection, "side": side.side})
    row = tx.fetch_one(_SideRow, _SIDE_ROW, {"connection": side.connection, "side": side.side})
    assert row is not None  # noqa: S101 - made above, and never removed
    return HeldSide(edited, row.id, row.generation, row.row_version, addresses_now(tx, side))


def _afresh(tx: Transaction, held: HeldSide, changes: dict[str, object]) -> None:
    """Moves the side to a new generation, its token, failure, pause and lease cleared, and `changes` made; audited."""
    values = {**_AFRESH, **changes, "generation": held.generation + 1}
    tx.update(CONNECTION_TOKEN, {"id": held.id}, values, held.row_version)


def setting_edited(tx: Transaction, held: HeldSide) -> None:
    """Starts the side afresh after one of its sign-in settings was set or cleared, in the edit's transaction.

    When the token or base address in force changed, the side's client secret and refresh token
    are removed, audited saying so, and the refresh token the system gave cleared too (B1).
    """
    side = held.edited.side
    if held.edited.part not in _ADDRESSES or addresses_now(tx, side) == held.addresses:
        _afresh(tx, held, {})
        return
    named = stored_names(side)
    for part in _CLEARED_BY_AN_ADDRESS:
        if part in named:
            _remove_secret(tx, side.connection, named[part][0])
    _afresh(tx, held, _NO_REFRESH)


@dataclass(frozen=True)
class _SecretRow:
    """A secret's row id."""

    id: UUID


_STORED_ROW = """
    SELECT id FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND secret = %(secret)s
    FOR UPDATE
"""


def _remove_secret(tx: Transaction, connection: str, secret: str) -> None:
    """Removes the connection's secret, when it is set, audited saying the address changed."""
    found = tx.fetch_one(_SecretRow, _STORED_ROW, {"connection": connection, "secret": secret})
    if found is not None:
        tx.delete(CONNECTION_SECRET, {"id": found.id}, reason=ADDRESS_CHANGED)


@dataclass(frozen=True)
class _Holder:
    """The side that holds a refresh token."""

    connection: str
    side: str


_HOLDER = """
    SELECT connection, side FROM fcon.connection_token
    WHERE tenant_id = %(tenant_id)s AND refresh_hash = %(hash)s AND id <> %(id)s
"""


def secret_edited(tx: Transaction, held: HeldSide, value: str, key: EncryptionKey) -> None:
    """Starts the side afresh as one of its sign-in secrets is set to `value`, before the secret is written.

    A new refresh token clears the one the system gave and is kept as its keyed hash under `key`;
    raises `RefreshTokenInUseError` when another side holds it already, or took it in the same
    moment, which the hash's unique index finds once that side's edit commits (B3, C3).
    """
    if held.edited.part != "refresh_token":
        _afresh(tx, held, {})
        return
    hashed = key.keyed_hash(value, REFRESH_HASH)
    holder = tx.fetch_one(_Holder, _HOLDER, {"hash": hashed, "id": held.id})
    if holder is not None:
        raise RefreshTokenInUseError(holder.side, holder.connection)
    try:
        _afresh(tx, held, {**_NO_REFRESH, "refresh_hash": hashed, "refresh_hash_key_id": key.key_id})
    except AlreadyExistsError:
        raise RefreshTokenInUseError from None
