"""Sealing a connection's secret with AES-256-GCM under FCON_ENCRYPTION_KEY (connection-secrets decision 3, ADR 0036).

HKDF-SHA256 turns the key's text (at least `SHORTEST_KEY` characters) into the 256-bit AES key.
Each value is sealed with a fresh 12-byte nonce, stored before the ciphertext and its tag, and
bound to its tenant, connection and secret's name as associated data, so a sealed value copied
to another row does not open. The key id, kept on the row, tells a value sealed under another key
apart from a broken or moved one. Never logs, and no error carries, a secret's or the key's value.
"""

import hashlib
import hmac
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SHORTEST_KEY = 32  # characters, as FCON_SECRET_KEY (design decision 3)
NONCE_BYTES = 12  # AES-GCM's standard nonce
_KEY_INFO = b"fcon connection secrets"  # HKDF's info: what the derived key is for
_KEY_ID_LABEL = b"fcon key id"  # what the key id is an HMAC of


@dataclass(frozen=True)
class Place:
    """Where a secret belongs: its tenant, connection and name, the associated data it is sealed with."""

    tenant_id: str
    connection: str
    secret: str

    def associated_data(self) -> bytes:
        """The place as bytes no other place gives: a JSON list of its three names."""
        return json.dumps([self.tenant_id, self.connection, self.secret]).encode()


class KeyTooShortError(Exception):
    """FCON_ENCRYPTION_KEY is shorter than `SHORTEST_KEY` characters."""

    def __init__(self) -> None:
        super().__init__(f"FCON_ENCRYPTION_KEY must be at least {SHORTEST_KEY} characters")


class CannotOpenError(Exception):
    """A sealed secret does not open under this key at this place: broken, or moved from another row."""

    def __init__(self, place: Place, why: str = "cannot be opened: set it again") -> None:
        super().__init__(f"the secret {place.secret} of {place.connection} {why}")
        self.place = place


class SealedUnderAnotherKeyError(CannotOpenError):
    """A sealed secret's key id is not this key's: it was sealed under another FCON_ENCRYPTION_KEY."""

    def __init__(self, place: Place) -> None:
        super().__init__(place, "was sealed under another key: give the key it was sealed with, or set it again")


class EncryptionKey:
    """The AES key derived from FCON_ENCRYPTION_KEY, and its key id; it never shows its value."""

    def __init__(self, derived: bytes) -> None:
        self._aes = AESGCM(derived)
        self.key_id = hmac.new(derived, _KEY_ID_LABEL, hashlib.sha256).hexdigest()[:16]

    @classmethod
    def from_text(cls, text: str) -> EncryptionKey:
        """The key FCON_ENCRYPTION_KEY's `text` gives; raises `KeyTooShortError` below `SHORTEST_KEY` characters."""
        if len(text) < SHORTEST_KEY:
            raise KeyTooShortError
        derive = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_KEY_INFO)
        return cls(derive.derive(text.encode()))

    def __repr__(self) -> str:  # never in a log or a traceback's locals
        return f"EncryptionKey(key_id={self.key_id!r})"

    def seal(self, value: str, place: Place) -> bytes:
        """The value sealed for `place`: a fresh nonce, then the ciphertext and its tag."""
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._aes.encrypt(nonce, value.encode(), place.associated_data())

    def open(self, sealed: bytes, key_id: str, place: Place) -> str:
        """The value `sealed` holds, sealed for `place` under the key `key_id` names.

        Raises `SealedUnderAnotherKeyError` when `key_id` is not this key's, and `CannotOpenError`
        when the bytes are broken or were sealed for another place.
        """
        if key_id != self.key_id:
            raise SealedUnderAnotherKeyError(place)
        nonce, ciphertext = sealed[:NONCE_BYTES], sealed[NONCE_BYTES:]
        try:
            return self._aes.decrypt(nonce, ciphertext, place.associated_data()).decode()
        except (InvalidTag, ValueError) as broken:  # a wrong tag, or too few bytes to hold a nonce
            raise CannotOpenError(place) from broken
