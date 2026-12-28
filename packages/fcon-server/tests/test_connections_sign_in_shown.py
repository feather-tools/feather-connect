"""Each side's Sign-in line, for a connection that signs in with OAuth2 (spec: oauth2-sign-in, "The connection's page shows each side's sign-in").

Issue 88, point 5 and the UI checklist. A side's token row says where its sign-in stands: paused
until a time, its last sign-in failed at a time and why (in the hub's words), signed in until its
token's expiry, or not signed in yet. The page and `fcon connections show` say it in the same
words, each with its own time format.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fcon_server.connections.sign_in_shown import ShownSignIn, TokenState, shown_sign_in, sign_in_words

NOW = datetime(2026, 12, 21, 10, 50, tzinfo=UTC)
TOKEN = uuid4()


def row(**given: object) -> TokenState:
    held: dict[str, object] = {
        "side": "read",
        "token_id": None,
        "stale_token_id": None,
        "expires_at": None,
        "failed_at": None,
        "failure": None,
        "paused_until": None,
        "now": NOW,
    }
    return TokenState(**(held | given))  # pyright: ignore[reportArgumentType] - the test's own values


def at(moment: datetime) -> str:
    return f"{moment:%H:%M}"


def test_a_side_holding_a_good_token_is_signed_in_until_it_expires():
    until = NOW + timedelta(minutes=50)

    assert shown_sign_in("read", row(token_id=TOKEN, expires_at=until)) == ShownSignIn("read", "signed_in", until)


def test_a_side_whose_last_sign_in_failed_says_when_and_why():
    failed = NOW - timedelta(minutes=8)

    shown = shown_sign_in("write", row(side="write", failed_at=failed, failure="refused"))

    assert shown == ShownSignIn("write", "failed", failed, "the system refused the sign-in")


def test_a_failure_since_the_token_was_got_is_shown_over_the_token():
    failed = NOW - timedelta(minutes=1)
    held = row(token_id=TOKEN, expires_at=NOW + timedelta(hours=1), failed_at=failed, failure="invalid_client")

    assert shown_sign_in("read", held).state == "failed"


def test_a_paused_side_says_until_when_and_why():
    until = NOW + timedelta(minutes=5)

    shown = shown_sign_in("read", row(paused_until=until, failed_at=NOW, failure="rejected"))

    assert shown == ShownSignIn("read", "paused", until, "the system turned down its new access token too")


def test_a_pause_that_has_passed_is_not_shown():
    held = row(paused_until=NOW - timedelta(seconds=1), token_id=TOKEN, expires_at=NOW + timedelta(hours=1))

    assert shown_sign_in("read", held).state == "signed_in"


def test_a_side_with_no_row_is_not_signed_in_yet():
    assert shown_sign_in("read", None) == ShownSignIn("read", "not_yet")


def test_a_side_whose_token_expired_is_not_signed_in_yet():
    assert shown_sign_in("read", row(token_id=TOKEN, expires_at=NOW)).state == "not_yet"


def test_a_side_whose_token_was_turned_down_is_not_signed_in_yet():
    held = row(token_id=TOKEN, stale_token_id=TOKEN, expires_at=NOW + timedelta(hours=1))

    assert shown_sign_in("read", held).state == "not_yet"


def test_each_state_in_words():
    until = NOW + timedelta(minutes=50)

    assert [
        sign_in_words(ShownSignIn("read", "signed_in", until), at),
        sign_in_words(ShownSignIn("read", "failed", NOW, "the system refused the sign-in"), at),
        sign_in_words(ShownSignIn("read", "paused", until, "the system turned down its new access token too"), at),
        sign_in_words(ShownSignIn("read", "not_yet"), at),
    ] == [
        "signed in until 11:40",
        "sign-in failed at 10:50: the system refused the sign-in",
        "paused until 11:40: the system turned down its new access token too",
        "not signed in yet",
    ]


def test_a_write_side_signing_in_with_the_read_sides_client_says_so():
    shown = ShownSignIn("write", "not_yet", same_client=True)

    assert sign_in_words(shown, str) == "not signed in yet, same client as the read side"
