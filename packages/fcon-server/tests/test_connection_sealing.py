"""Sealing a connection's secrets (connection-secrets decision 3, ADR 0036).

A secret is sealed with Fernet under FCON_ENCRYPTION_KEY, with its tenant, connection and name;
it opens only with the same key, or the previous one, at the same place, and a value sealed under
another key is told apart from a broken or moved one by the key id.
"""

import pytest
from cryptography.fernet import Fernet

from fcon_server.connections.sealing import (
    CannotOpenError,
    EncryptionKey,
    NotAFernetKeyError,
    Place,
    SealedUnderAnotherKeyError,
    new_key_text,
)

KEY_TEXT = "dGVzdC1rZXktZm9yLWNvbm5lY3Rpb24tc2VjcmV0cyE="  # a Fernet key: "test-key-for-connection-secrets!"
OTHER_TEXT = "YW5vdGhlci10ZXN0LWtleS1mb3ItdGhlLXNlY3JldHM="  # "another-test-key-for-the-secrets"
PLACE = Place(tenant_id="test-tenant", connection="erp-prices", secret="erp-api-key")
VALUE = "k3y-0f-the-trial"


@pytest.fixture
def key() -> EncryptionKey:
    return EncryptionKey(KEY_TEXT)


def test_a_sealed_secret_opens_to_its_value(key: EncryptionKey):
    sealed = key.seal(VALUE, PLACE)

    assert key.open(sealed, key.key_id, PLACE) == VALUE


def test_the_sealed_bytes_do_not_hold_the_value(key: EncryptionKey):
    assert VALUE.encode() not in key.seal(VALUE, PLACE)


def test_each_seal_differs(key: EncryptionKey):
    assert key.seal(VALUE, PLACE) != key.seal(VALUE, PLACE)


def test_the_sealed_bytes_are_a_fernet_token_of_the_key(key: EncryptionKey):
    assert VALUE in Fernet(KEY_TEXT).decrypt(key.seal(VALUE, PLACE)).decode()


def test_the_key_id_is_sixteen_hex_digits(key: EncryptionKey):
    assert len(key.key_id) == 16
    assert int(key.key_id, 16) >= 0


def test_the_same_text_gives_the_same_key_id(key: EncryptionKey):
    assert EncryptionKey(KEY_TEXT).key_id == key.key_id


def test_another_text_gives_another_key_id(key: EncryptionKey):
    assert EncryptionKey(OTHER_TEXT).key_id != key.key_id


@pytest.mark.parametrize(
    "text",
    ["not-a-fernet-key", "a-test-encryption-key-of-32-characters-or-more", "c2hvcnQ="],
    ids=["not base64", "32 characters of text", "too few bytes"],
)
def test_a_text_that_is_not_a_fernet_key_is_refused(text: str):
    with pytest.raises(NotAFernetKeyError, match="Fernet key"):
        EncryptionKey(text)


def test_a_previous_text_that_is_not_a_fernet_key_is_refused():
    with pytest.raises(NotAFernetKeyError):
        EncryptionKey(KEY_TEXT, "not-a-fernet-key")


def test_a_new_key_text_is_a_fernet_key_each_time_another():
    first, second = new_key_text(), new_key_text()

    assert EncryptionKey(first).key_id != EncryptionKey(second).key_id


def test_a_value_sealed_under_another_key_says_so(key: EncryptionKey):
    other = EncryptionKey(OTHER_TEXT)
    sealed = other.seal(VALUE, PLACE)

    with pytest.raises(SealedUnderAnotherKeyError, match="sealed under another key"):
        key.open(sealed, other.key_id, PLACE)


def test_the_previous_key_still_opens_what_it_sealed():
    old = EncryptionKey(OTHER_TEXT)
    sealed = old.seal(VALUE, PLACE)

    assert EncryptionKey(KEY_TEXT, OTHER_TEXT).open(sealed, old.key_id, PLACE) == VALUE


def test_with_a_previous_key_values_are_sealed_under_the_current_one():
    replaced = EncryptionKey(KEY_TEXT, OTHER_TEXT)

    assert replaced.key_id == EncryptionKey(KEY_TEXT).key_id
    assert EncryptionKey(KEY_TEXT).open(replaced.seal(VALUE, PLACE), replaced.key_id, PLACE) == VALUE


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
    sealed[-5] ^= 1

    with pytest.raises(CannotOpenError):
        key.open(bytes(sealed), key.key_id, PLACE)


@pytest.mark.parametrize("sealed", [b"", b"short"])
def test_a_value_too_short_to_be_a_token_does_not_open(key: EncryptionKey, sealed: bytes):
    with pytest.raises(CannotOpenError):
        key.open(sealed, key.key_id, PLACE)


def test_the_cannot_open_error_names_the_connection_and_secret_never_the_value(key: EncryptionKey):
    sealed = key.seal(VALUE, PLACE)

    with pytest.raises(CannotOpenError) as refused:
        key.open(sealed, key.key_id, Place("test-tenant", "erp-orders", "erp-api-key"))

    assert "erp-orders" in str(refused.value)
    assert "erp-api-key" in str(refused.value)
    assert VALUE not in str(refused.value)


def test_the_key_never_shows_its_text():
    assert KEY_TEXT not in repr(EncryptionKey(KEY_TEXT, OTHER_TEXT))
    assert OTHER_TEXT not in repr(EncryptionKey(KEY_TEXT, OTHER_TEXT))


def test_a_keyed_hash_of_one_value_under_one_key_is_the_same_each_time(key: EncryptionKey):
    assert key.keyed_hash(VALUE, b"fcon refresh token hash") == EncryptionKey(KEY_TEXT).keyed_hash(
        VALUE, b"fcon refresh token hash"
    )


def test_a_keyed_hash_under_another_key_differs(key: EncryptionKey):
    assert key.keyed_hash(VALUE, b"fcon refresh token hash") != EncryptionKey(OTHER_TEXT).keyed_hash(
        VALUE, b"fcon refresh token hash"
    )


def test_a_keyed_hash_for_another_purpose_differs(key: EncryptionKey):
    assert key.keyed_hash(VALUE, b"fcon refresh token hash") != key.keyed_hash(VALUE, b"another purpose")


def test_a_hash_made_before_the_key_changed_is_known_as_the_values():
    old, replaced = EncryptionKey(OTHER_TEXT), EncryptionKey(KEY_TEXT, OTHER_TEXT)
    hashed = old.keyed_hash(VALUE, b"a purpose")

    assert replaced.is_hash_of(hashed, old.key_id, VALUE, b"a purpose")
    assert not replaced.is_hash_of(hashed, old.key_id, "another value", b"a purpose")


def test_a_hash_under_a_key_not_given_is_no_values(key: EncryptionKey):
    lost = EncryptionKey(OTHER_TEXT)

    assert not key.is_hash_of(lost.keyed_hash(VALUE, b"a purpose"), lost.key_id, VALUE, b"a purpose")


def test_a_keyed_hash_does_not_hold_the_value(key: EncryptionKey):
    assert VALUE not in key.keyed_hash(VALUE, b"fcon refresh token hash")
