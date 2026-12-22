"""the POS's sign-in: the refresh token it starts with, traded for access tokens kept with its state (design decisions 2, 3).

`AccessTokens` holds the access tokens given and when each expires, on the kit's clock; `SignIn`
answers the token address and checks the access token each call carries, and applies the POS's two
sign-in scenarios: `refresh-refused` at the token address alone, `access-tokens-expired` at the
first POS 1 call after a test switches it on (the kit tells a plug-in of no scenario switched
on, so the switch takes effect at that call). Tokens are random text from `secrets`, never from
the system's seeded random numbers, so refreshes change no automatic round (R13.9). Neither token
is ever logged: the call log keeps no header, query or body.

A reset keeps the access tokens, by choice (design decision 2): a program signed in keeps
working after a test resets the data, as a hub stays signed in to POS 1 whatever happens to its
records; a test that wants them gone switches `access-tokens-expired` on. They are kept with the
system's state (`state.keep`, as "access-tokens"), so they last across a restart too: the state
forgets what it keeps at a reset, so a reset listener keeps them again.
"""

import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import cast

from fastapi.responses import JSONResponse

from fcon_simulator.kit import SystemState
from fcon_simulator.pos.answers import not_authorized
from fcon_simulator.pos.scenarios import ACCESS_TOKENS_EXPIRED, REFRESH_REFUSED

REFRESH_TOKEN = "1000.simulated-refresh-token"  # noqa: S105  # made up: the one refresh token POS 1 starts with
TOKEN_LIFETIME = timedelta(seconds=3600)  # an access token's hour, as the POS's accounts server gives it
MAX_TOKENS = 1000  # access tokens kept, the newest: refreshing in a loop cannot exhaust memory
TOKEN_SCHEME = "Zoho-oauthtoken "  # noqa: S105  # not a secret: the scheme of `Authorization: Zoho-oauthtoken <token>`
KEPT = "access-tokens"  # the name the access tokens are kept under in the system's state


class AccessTokens:
    """The access tokens given, oldest first, each with when it expires; only the MAX_TOKENS newest are kept.

    Each is kept with the system's state too, and those it kept are taken up.
    """

    def __init__(self, state: SystemState) -> None:
        self._state = state
        with state.lock:
            kept = state.kept(KEPT)
            self._expires_at = {token: datetime.fromisoformat(cast(str, at)) for token, at in kept.items()}
            state.reset_listeners.append(self._keep_all)

    def give(self, now: datetime) -> str:
        """A new access token, lasting TOKEN_LIFETIME from `now`; the oldest is forgotten past MAX_TOKENS."""
        token = f"1000.{secrets.token_hex(16)}.{secrets.token_hex(16)}"
        self._expires_at[token] = now + TOKEN_LIFETIME
        self._keep(token)
        if len(self._expires_at) > MAX_TOKENS:
            oldest = next(iter(self._expires_at))
            del self._expires_at[oldest]
            self._state.forget(KEPT, oldest)
        return token

    def is_current(self, token: str, now: datetime) -> bool:
        """Whether `token` was given, is still kept and has not expired by `now`."""
        expires_at = self._expires_at.get(token)
        return expires_at is not None and now < expires_at

    def expire_all(self) -> None:
        """Make every access token given so far expire."""
        for token in self._expires_at:
            self._state.forget(KEPT, token)
        self._expires_at.clear()

    def _keep(self, token: str) -> None:
        """Keep `token` and its expiry with the state."""
        self._state.keep(KEPT, token, self._expires_at[token].isoformat())

    def _keep_all(self) -> None:
        """Keep every token again after a reset, which forgot what the state kept."""
        for token in self._expires_at:
            self._keep(token)


class ExpirySwitch:
    """Notices each time a test switches `access-tokens-expired` on, at the next POS 1 call (design decision 3).

    The kit has no hook for a scenario switched on, so this looks at each call: the state counts the
    times the scenario was switched on (`SystemState.times_switched_on`), and a count other than the
    one seen at the last call means it was switched on since: off and on again, or on once more,
    even with no call between. Saving every scenario at once with it left on counts nothing
    (simulator-fixes, design decision 3), so a fresh access token keeps working.
    """

    def __init__(self) -> None:
        self._seen = 0

    def switched_on_since(self, in_effect: bool, times_switched_on: int) -> bool:
        """Whether the scenario, `in_effect` now and switched on `times_switched_on` times, was switched on since the last call."""
        switched_on = in_effect and times_switched_on != self._seen
        self._seen = times_switched_on
        return switched_on


class SignIn:
    """POS 1's sign-in on one system's state: the token address's answers, and each call's token check."""

    def __init__(self, state: SystemState) -> None:
        self.state = state
        self.tokens = AccessTokens(state)
        self.expiry = ExpirySwitch()

    def trade(self, form: Mapping[str, object]) -> JSONResponse:
        """The token address's answer to `form`: an access token for the refresh token, or the POS's error.

        Any client id and secret are taken and none is kept. While `refresh-refused` hits, the refresh
        token is refused as an unknown one is.
        """
        self.note_expiry()
        if form.get("grant_type") != "refresh_token":
            return _token_error("unsupported_grant_type")
        if form.get("refresh_token") != REFRESH_TOKEN or self.state.hits(REFRESH_REFUSED.name):
            return _token_error("invalid_code")
        token = self.tokens.give(self.state.clock())
        expires_in = int(TOKEN_LIFETIME.total_seconds())
        return JSONResponse({"access_token": token, "expires_in": expires_in, "token_type": "Bearer"})

    def check(self, authorization: str | None) -> None:
        """Refuse (401, code 57) a call whose `Authorization` header carries no current access token."""
        self.note_expiry()
        if authorization is None or not authorization.startswith(TOKEN_SCHEME):
            raise not_authorized()
        if not self.tokens.is_current(authorization.removeprefix(TOKEN_SCHEME), self.state.clock()):
            raise not_authorized()

    def note_expiry(self) -> None:
        """Make every access token given so far expire, when a test has switched `access-tokens-expired` on since.

        Every call notes it, the token address's too; the scenario's share does not apply. While
        POS 1's flaky calls are off it is not in effect, and switching them back on with it set
        is switching it on.
        """
        name = ACCESS_TOKENS_EXPIRED.name
        with self.state.lock:
            in_effect, times = self.state.in_effect(name).on, self.state.times_switched_on(name)
        if self.expiry.switched_on_since(in_effect, times):
            self.tokens.expire_all()


def _token_error(error: str) -> JSONResponse:
    """A refusal of the token address, as the POS's accounts server answers it: 400 `{"error": ...}`."""
    return JSONResponse({"error": error}, status_code=400)
