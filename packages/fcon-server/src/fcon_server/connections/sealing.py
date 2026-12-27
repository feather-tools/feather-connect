"""Sealing a connection's secret with Fernet under FCON_ENCRYPTION_KEY (connection-secrets decision 3, ADR 0036).

FCON_ENCRYPTION_KEY is a Fernet key: 32 random bytes in URL-safe base64, 44 characters. Fernet
encrypts with AES-128-CBC and authenticates with HMAC-SHA256, and each token takes a fresh IV.
Fernet has no associated data, so the sealed text starts with the secret's tenant, connection and
name, and `open` refuses a value whose place is not the row's: a sealed value copied to another
row does not open. The key id, kept on the row, tells a value sealed under another key apart from
a broken or moved one. FCON_ENCRYPTION_KEY_PREVIOUS, when given, still opens what it sealed, so
the key can be replaced the way FCON_SECRET_KEY is; setting a secret again seals it under the
current key, and `fcon secrets reseal` seals them all again (`fcon_server.resealing`). `keyed_hash` gives a value's HMAC-SHA256 under a key derived from the current one for
a purpose, so equal values can be found without keeping them (a refresh token's, oauth2-tokens
design decision 4). Never logs, and no error carries, a secret's or a key's value.
"""

import base64
import hashlib
import hmac
import json
import os
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

_KEY_ID_LABEL = b"fcon key id"  # what the key id is an HMAC of


def new_key_text() -> str:
    """A new random Fernet key, as FCON_ENCRYPTION_KEY takes it."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


@dataclass(frozen=True)
class Place:
    """Where a secret belongs: its tenant, connection and name, sealed with its value."""

    tenant_id: str
    connection: str
    secret: str

    def names(self) -> list[str]:
        """The place's three names, in the order they are sealed."""
        return [self.tenant_id, self.connection, self.secret]


class NotAFernetKeyError(Exception):
    """A key's text is not a Fernet key (32 bytes in URL-safe base64)."""

    def __init__(self) -> None:
        super().__init__("a key for secrets must be a Fernet key: 32 random bytes in URL-safe base64")


class CannotOpenError(Exception):
    """A sealed secret does not open under this key at this place: broken, or moved from another row."""

    def __init__(self, place: Place, why: str = "cannot be opened: set it again") -> None:
        super().__init__(f"the secret {place.secret} of {place.connection} {why}")
        self.place = place


class SealedUnderAnotherKeyError(CannotOpenError):
    """A sealed secret's key id is neither this key's nor the previous key's: another key sealed it."""

    def __init__(self, place: Place) -> None:
        super().__init__(place, "was sealed under another key: give the key it was sealed with, or set it again")


def _fernet(text: str) -> tuple[Fernet, str]:
    """The Fernet `text` gives, and its key id; raises `NotAFernetKeyError` when it is not a Fernet key."""
    try:
        fernet = Fernet(text)
    except ValueError:  # not base64, or not 32 bytes
        raise NotAFernetKeyError from None
    return fernet, hmac.new(text.encode(), _KEY_ID_LABEL, hashlib.sha256).hexdigest()[:16]


def _keyed_hash(text: bytes, value: str, purpose: bytes) -> str:
    """The value's HMAC-SHA256, in hex, under a key derived from the key `text` for `purpose`."""
    derived = hmac.new(text, purpose, hashlib.sha256).digest()
    return hmac.new(derived, value.encode(), hashlib.sha256).hexdigest()


class EncryptionKey:
    """FCON_ENCRYPTION_KEY, and FCON_ENCRYPTION_KEY_PREVIOUS if any, with their key ids; never shows a value."""

    def __init__(self, text: str, previous: str | None = None) -> None:
        """The key `text` gives, opening also what `previous` sealed; raises `NotAFernetKeyError` for either."""
        current, self.key_id = _fernet(text)
        keys = [current]
        self._texts = {self.key_id: text.encode()}  # by key id: the current key's, then the previous one's
        if previous is not None:
            older, older_id = _fernet(previous)
            keys.append(older)
            self._texts.setdefault(older_id, previous.encode())
        self._fernet = MultiFernet(keys)

    def __repr__(self) -> str:  # never in a log or a traceback's locals
        return f"EncryptionKey(key_id={self.key_id!r})"

    def seal(self, value: str, place: Place) -> bytes:
        """The value sealed for `place` under the current key: a Fernet token of the place's names and the value."""
        return self._fernet.encrypt(json.dumps([*place.names(), value]).encode())

    def keyed_hash(self, value: str, purpose: bytes) -> str:
        """The value's HMAC-SHA256, in hex, under a key derived from the current key for `purpose`; its key id is `key_id`."""
        return _keyed_hash(self._texts[self.key_id], value, purpose)

    def is_hash_of(self, hashed: str, key_id: str, value: str, purpose: bytes) -> bool:
        """Whether `hashed` is the value's keyed hash for `purpose` under the key `key_id` names; no for an unknown key."""
        text = self._texts.get(key_id)
        return text is not None and hmac.compare_digest(hashed, _keyed_hash(text, value, purpose))

    def open(self, sealed: bytes, key_id: str, place: Place) -> str:
        """The value `sealed` holds, sealed for `place` under the key `key_id` names.

        Raises `SealedUnderAnotherKeyError` when `key_id` is neither the current nor the previous
        key's, and `CannotOpenError` when the bytes are broken or were sealed for another place.
        """
        if key_id not in self._texts:
            raise SealedUnderAnotherKeyError(place)
        try:
            opened: list[str] = json.loads(self._fernet.decrypt(sealed))
        except InvalidToken as broken:
            raise CannotOpenError(place) from broken
        if opened[:-1] != place.names():
            raise CannotOpenError(place)
        return opened[-1]
