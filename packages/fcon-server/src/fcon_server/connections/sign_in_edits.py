"""What an operator's edit of a side's one OAuth2 sign-in does to its shared token (oauth2-tokens design decision 9).

Called by `changing` inside the transaction that changes one of a side's sign-in settings or
secrets, the page's and `fcon connections set`, `set-secret` and `clear` alike; a side whose
operator chooses how it signs in is `choice_edits`', which locks and clears the row the same way. `edited_part`
says which side and part of a sign-in a setting's or secret's name is. `hold` locks the side's
token row (`lock_side`) first, so every edit of a side, and the address an edit of its secrets reads, take
their turn (C1); then:

- every edit moves the side to a new generation and clears its access token, its failure, its
  pause and its lease, so a refresh under way writes nothing and the next task signs in with
  the new values (B5); the calls' times stay, as the system counts them;
- a new refresh token also clears the one the system gave, and is kept as its keyed hash, which
  a refresh token another side already holds meets and is refused (A4, B3, C3);
- a new token or base address clears the side's client secret and refresh token, and the
  refresh token the system gave, audited "the address changed": no secret goes to an address it
  was not entered for (B1);
- a sign-in secret is saved with the fingerprint of the addresses in force (`addresses`, C1);
- a new read side client id or client secret, where the write side takes the read side's client
  (`read_client`), starts the write side afresh too, its row locked after the read side's
  (write-side-read-client design decision 3).

The token row's clearing is audited, with the edit's reason. Never reads or logs a secret's value.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from uuid import UUID

from fcon_server.connections.named import NamedConnection
from fcon_server.connections.read_client import CLIENT_PARTS, takes_read_client
from fcon_server.connections.refusals import RefreshTokenInUseError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_values import SideSignIn, addresses_now, side_sign_in, stored_names
from fcon_server.connections.tokens import NO_NEW_REFRESH, REFRESH_HASH, refresh_holder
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
class SideRow:
    """A side's token row, locked: its id, generation and version."""

    id: UUID
    generation: int
    row_version: int


_SIDE_ROW = """
    SELECT id, generation, row_version FROM fcon.connection_token
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND side = %(side)s
    FOR UPDATE
"""


def lock_side(tx: Transaction, connection: str, side: str) -> SideRow:
    """Locks the side's token row, made once if need be, so every edit of the side's sign-in takes its turn (C1)."""
    tx.insert_if_absent(CONNECTION_TOKEN, {"connection": connection, "side": side})
    row = tx.fetch_one(SideRow, _SIDE_ROW, {"connection": connection, "side": side})
    assert row is not None  # noqa: S101 - made above, and never removed
    return row


def start_afresh(tx: Transaction, row: SideRow, changes: Mapping[str, object]) -> None:
    """Moves the side to a new generation, its token, failure, pause and lease cleared, and `changes` made; audited."""
    values = {**_AFRESH, **changes, "generation": row.generation + 1}
    tx.update(CONNECTION_TOKEN, {"id": row.id}, values, row.row_version)


def take_refresh_token(tx: Transaction, row: SideRow, value: str, key: EncryptionKey) -> None:
    """Starts the side afresh with the refresh token `value`: the one the system gave cleared, its keyed hash kept.

    Raises `RefreshTokenInUseError` when another side holds it already, or took it in the same
    moment, which the hash's unique index finds once that side's edit commits (B3, C3).
    """
    hashed = key.keyed_hash(value, REFRESH_HASH)
    holder = refresh_holder(tx, hashed, row.id)
    if holder is not None:
        raise RefreshTokenInUseError(holder.side, holder.connection)
    try:
        start_afresh(tx, row, {**NO_NEW_REFRESH, "refresh_hash": hashed, "refresh_hash_key_id": key.key_id})
    except AlreadyExistsError:
        raise RefreshTokenInUseError from None


@dataclass(frozen=True)
class HeldSide:
    """A side whose sign-in an edit changes: the part, its token row locked, and the addresses in force before it.

    `taker` is the write side's token row, locked too, when the edit is of the read side's client
    and the write side takes it (`read_client`); None otherwise.
    """

    edited: EditedPart
    row: SideRow
    addresses: str
    taker: SideRow | None = None

    def _start_taker_afresh(self, tx: Transaction) -> None:
        """Starts afresh the write side that takes the read side's client, when there is one."""
        if self.taker is not None:
            start_afresh(tx, self.taker, {})

    def setting_edited(self, tx: Transaction) -> None:
        """Starts the side afresh after one of its sign-in settings was set or cleared, in the edit's transaction.

        When the token or base address in force changed, the side's client secret and refresh token
        are removed, audited saying so, and the refresh token the system gave cleared too (B1).
        """
        side = self.edited.side
        if self.edited.part not in _ADDRESSES or addresses_now(tx, side) == self.addresses:
            start_afresh(tx, self.row, {})
            self._start_taker_afresh(tx)
            return
        named = stored_names(side)
        for part in _CLEARED_BY_AN_ADDRESS:
            if part in named:
                remove_secret(tx, side.connection, named[part][0], ADDRESS_CHANGED)
        start_afresh(tx, self.row, NO_NEW_REFRESH)

    def secret_edited(self, tx: Transaction, value: str, key: EncryptionKey) -> None:
        """Starts the side afresh as one of its sign-in secrets is set to `value`, before the secret is written.

        A new refresh token is taken as `take_refresh_token` does.
        """
        if self.edited.part == "refresh_token":
            take_refresh_token(tx, self.row, value, key)
        else:
            start_afresh(tx, self.row, {})
            self._start_taker_afresh(tx)

    def secret_cleared(self, tx: Transaction) -> None:
        """Starts the side afresh as one of its sign-in secrets is cleared, before the secret's row goes."""
        start_afresh(tx, self.row, {})


def hold(tx: Transaction, edited: EditedPart) -> HeldSide:
    """Locks the side's token row and reads the addresses in force: before the edit writes.

    An edit of the read side's client also locks the write side's row, after the read side's,
    where the write side takes that client.
    """
    side = edited.side
    row = lock_side(tx, side.connection, side.side)
    is_read_client = side.side == "read" and edited.part in CLIENT_PARTS
    takes = is_read_client and takes_read_client("write", side.declaration)
    taker = lock_side(tx, side.connection, "write") if takes else None
    return HeldSide(edited, row, addresses_now(tx, side), taker)


@dataclass(frozen=True)
class _SecretRow:
    """A secret's row id."""

    id: UUID


_STORED_ROW = """
    SELECT id FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND secret = %(secret)s
    FOR UPDATE
"""


def remove_secret(tx: Transaction, connection: str, secret: str, reason: str) -> None:
    """Removes the connection's secret, when it is set, audited with `reason`: why an edit of something else removes it."""
    found = tx.fetch_one(_SecretRow, _STORED_ROW, {"connection": connection, "secret": secret})
    if found is not None:
        tx.delete(CONNECTION_SECRET, {"id": found.id}, reason=reason)
