"""Sealing a connection's secrets (connection-secrets decision 3, ADR 0036).

A secret is sealed with AES-256-GCM under a key derived from FCON_ENCRYPTION_KEY, bound to its
tenant, connection and name; it opens only with the same key at the same place, and a value
sealed under another key is told apart from a broken or moved one by the key id.
"""

import pytest

from fcon_server.connections.sealing import (
    SHORTEST_KEY,
    CannotOpenError,
    EncryptionKey,
    KeyTooShortError,
    Place,
    SealedUnderAnotherKeyError,
)

KEY_TEXT = "a-test-encryption-key-of-32-characters-or-more"
OTHER_TEXT = "another-test-encryption-key-of-32-characters"
PLACE = Place(tenant_id="test-tenant", connection="erp-prices", secret="erp-api-key")
VALUE = "k3y-0f-the-trial"


@pytest.fixture
def key() -> EncryptionKey:
    return EncryptionKey.from_text(KEY_TEXT)


def test_a_sealed_secret_opens_to_its_value(key: EncryptionKey):
    sealed = key.seal(VALUE, PLACE)

    assert key.open(sealed, key.key_id, PLACE) == VALUE


def test_the_sealed_bytes_do_not_hold_the_value(key: EncryptionKey):
    assert VALUE.encode() not in key.seal(VALUE, PLACE)


def test_each_seal_takes_a_fresh_nonce(key: EncryptionKey):
    assert key.seal(VALUE, PLACE) != key.seal(VALUE, PLACE)


def test_the_sealed_bytes_are_the_nonce_then_the_ciphertext_and_its_tag(key: EncryptionKey):
    assert len(key.seal(VALUE, PLACE)) == 12 + len(VALUE.encode()) + 16


def test_the_key_id_is_sixteen_hex_digits(key: EncryptionKey):
    assert len(key.key_id) == 16
    assert int(key.key_id, 16) >= 0


def test_the_same_text_gives_the_same_key_id(key: EncryptionKey):
    assert EncryptionKey.from_text(KEY_TEXT).key_id == key.key_id


def test_another_text_gives_another_key_id(key: EncryptionKey):
    assert EncryptionKey.from_text(OTHER_TEXT).key_id != key.key_id


def test_a_key_text_shorter_than_32_characters_is_refused():
    with pytest.raises(KeyTooShortError, match=f"at least {SHORTEST_KEY} characters"):
        EncryptionKey.from_text("x" * (SHORTEST_KEY - 1))


def test_a_key_text_of_32_characters_is_taken():
    assert EncryptionKey.from_text("x" * SHORTEST_KEY).key_id


def test_a_value_sealed_under_another_key_says_so(key: EncryptionKey):
    other = EncryptionKey.from_text(OTHER_TEXT)
    sealed = other.seal(VALUE, PLACE)

    with pytest.raises(SealedUnderAnotherKeyError, match="sealed under another key"):
        key.open(sealed, other.key_id, PLACE)


@pytest.mark.parametrize(
    "moved",
    [
        Place("test-tenant", "erp-orders", "erp-api-key"),
        Place("test-other", "erp-prices", "erp-api-key"),
        Place("test-tenant", "erp-prices", "erp-client-secret"),
    ],
    ids=["another connection", "another tenant", "another name"],
)
def test_a_value_moved_to_another_place_does_not_open(key: EncryptionKey, moved: Place):
    sealed = key.seal(VALUE, PLACE)

    with pytest.raises(CannotOpenError, match="cannot be opened"):
        key.open(sealed, key.key_id, moved)


def test_a_broken_value_does_not_open(key: EncryptionKey):
    sealed = bytearray(key.seal(VALUE, PLACE))
    sealed[-1] ^= 1

    with pytest.raises(CannotOpenError):
        key.open(bytes(sealed), key.key_id, PLACE)


@pytest.mark.parametrize("sealed", [b"", b"short"])
def test_a_value_too_short_to_hold_a_nonce_does_not_open(key: EncryptionKey, sealed: bytes):
    with pytest.raises(CannotOpenError):
        key.open(sealed, key.key_id, PLACE)


def test_the_cannot_open_error_names_the_connection_and_secret_never_the_value(key: EncryptionKey):
    sealed = key.seal(VALUE, PLACE)

    with pytest.raises(CannotOpenError) as refused:
        key.open(sealed, key.key_id, Place("test-tenant", "erp-orders", "erp-api-key"))

    assert "erp-orders" in str(refused.value)
    assert "erp-api-key" in str(refused.value)
    assert VALUE not in str(refused.value)


def test_the_key_never_shows_its_text(key: EncryptionKey):
    assert KEY_TEXT not in repr(key)
