"""The token desk: how a light simulated system signs a program in (light-simulator, design decision 3).

One desk per system's state answers `POST /oauth/token` for one OAuth 2.0 grant, with RFC 6749's
errors: client credentials (ERP 1: any non-empty client id and secret, in a Basic header or the
form, none of them kept) or a refresh token (POS 1: the made-up ones its module names). It
gives random bearer tokens from `secrets`, never from the seeded random numbers (R13.9), each
lasting TOKEN_LIFETIME on the kit's clock, and keeps the MAX_TOKENS newest with the state
(`state.keep`), so they last across a restart and a reset. A token is never logged: the call log
keeps no header or body.

Its two failure scenarios: `refresh-refused` (the refresh token answered as an unknown one; tokens
given keep working) and `access-tokens-expired` (every token given so far is turned away, noticed
at the next call after a test switches it on). Internal to the simulator package: not in the kit.
"""

import base64
import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import cast
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from fcon_simulator.json_api import NotSignedIn
from fcon_simulator.kit import Scenario, SystemState

TOKEN_LIFETIME = timedelta(seconds=3600)  # an access token's hour (design decision 3)
MAX_TOKENS = 1000  # tokens kept per system, the newest: signing in in a loop cannot exhaust memory
KEPT = "access-tokens"  # the name the tokens are kept under in the system's state
CLIENT_CREDENTIALS = "client_credentials"  # the grant names of RFC 6749
REFRESH_TOKEN_GRANT = "refresh_token"  # noqa: S105  # a grant's name, not a secret

ACCESS_TOKENS_EXPIRED = Scenario(
    "access-tokens-expired", "Access tokens expired", description="401 until a new access token is got"
)
REFRESH_REFUSED = Scenario(
    "refresh-refused", "Refresh token refused", description="400 invalid_grant from the token address"
)

_desks: WeakKeyDictionary[SystemState, TokenDesk] = WeakKeyDictionary()


def token_desk(state: SystemState, refresh_tokens: frozenset[str] = frozenset()) -> TokenDesk:
    """The system's one desk, made at the first ask: for `refresh_tokens` when any is given, else for client credentials.

    `routes(state)` runs each time an app is built on the state, so the desk is kept per state:
    every app on it shares the tokens given.
    """
    with state.lock:
        desk = _desks.get(state)
        if desk is None:
            desk = _desks[state] = TokenDesk(state, refresh_tokens)
        return desk


def add_token_route(router: APIRouter, desk: TokenDesk) -> None:
    """Add `POST /oauth/token`, the desk's token address, to `router`."""

    @router.post("/oauth/token")
    async def token(request: Request) -> JSONResponse:
        """An access token for the grant the form carries, or RFC 6749's error."""
        form = await request.form()
        sent = {name: value for name, value in form.items() if isinstance(value, str)}
        return desk.token_answer(sent, request.headers.get("Authorization"))


class TokenDesk:
    """One system's sign-in: the tokens given, each with when it expires, oldest first, and the checks on them."""

    def __init__(self, state: SystemState, refresh_tokens: frozenset[str]) -> None:
        self.state = state
        self.refresh_tokens = refresh_tokens
        self._times_seen_switched_on = 0
        with state.lock:
            kept = state.kept(KEPT)
            self._expires_at = {token: datetime.fromisoformat(cast(str, at)) for token, at in kept.items()}
            state.reset_listeners.append(self._keep_all)

    def token_answer(self, form: Mapping[str, str], authorization: str | None) -> JSONResponse:
        """The token address's answer to `form`: a new access token, or the grant's error."""
        self._note_expiry()
        problem = self._grant_problem(form, authorization)
        if problem is not None:
            return JSONResponse({"error": problem}, status_code=401 if problem == "invalid_client" else 400)
        expires_in = int(TOKEN_LIFETIME.total_seconds())
        return JSONResponse({"access_token": self._give(), "token_type": "Bearer", "expires_in": expires_in})

    def admit(self, authorization: str | None) -> None:
        """Refuse (NotSignedIn, 401) a call whose `Authorization` header carries no current bearer token."""
        self._note_expiry()
        scheme, _, token = (authorization or "").partition(" ")
        with self.state.lock:
            expires_at = self._expires_at.get(token.strip()) if scheme.lower() == "bearer" else None
            if expires_at is None or self.state.clock() >= expires_at:
                raise NotSignedIn("Sign in first: send Authorization: Bearer <access token> from POST /oauth/token.")

    def _grant_problem(self, form: Mapping[str, str], authorization: str | None) -> str | None:
        """What is wrong with the grant `form` makes, as RFC 6749 names it; None when it is good."""
        if not self.refresh_tokens:
            if form.get("grant_type") != CLIENT_CREDENTIALS:
                return "unsupported_grant_type"
            client_id, secret = _client(form, authorization)
            return None if client_id and secret else "invalid_client"
        if form.get("grant_type") != REFRESH_TOKEN_GRANT:
            return "unsupported_grant_type"
        if form.get("refresh_token") not in self.refresh_tokens or self.state.hits(REFRESH_REFUSED.name):
            return "invalid_grant"
        return None

    def _give(self) -> str:
        """A new token, lasting TOKEN_LIFETIME from now, kept with the state; the oldest is forgotten past MAX_TOKENS."""
        token = secrets.token_urlsafe(32)
        with self.state.lock:
            self._expires_at[token] = self.state.clock() + TOKEN_LIFETIME
            self.state.keep(KEPT, token, self._expires_at[token].isoformat())
            while len(self._expires_at) > MAX_TOKENS:
                oldest = next(iter(self._expires_at))
                del self._expires_at[oldest]
                self.state.forget(KEPT, oldest)
        return token

    def _note_expiry(self) -> None:
        """Forget every token given so far when a test has switched `access-tokens-expired` on since the last call.

        The kit tells a plug-in of no scenario switched on, so each call compares the times the
        state counts it switched on with the count seen last; saving every scenario with it left
        on counts nothing. Its share does not apply. While the flaky calls are off it is not in
        effect, and switching them back on with it set is switching it on.
        """
        name = ACCESS_TOKENS_EXPIRED.name
        with self.state.lock:
            in_effect, times = self.state.in_effect(name).on, self.state.times_switched_on(name)
            if in_effect and times != self._times_seen_switched_on:
                for token in self._expires_at:
                    self.state.forget(KEPT, token)
                self._expires_at.clear()
            self._times_seen_switched_on = times

    def _keep_all(self) -> None:
        """Keep every token again after a reset, which forgot what the state kept: a program stays signed in."""
        for token, expires_at in self._expires_at.items():
            self.state.keep(KEPT, token, expires_at.isoformat())


def _client(form: Mapping[str, str], authorization: str | None) -> tuple[str, str]:
    """The client id and secret a client-credentials grant sends: in a Basic header, else as form fields."""
    scheme, _, encoded = (authorization or "").partition(" ")
    if scheme.lower() != "basic":
        return form.get("client_id", ""), form.get("client_secret", "")
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except ValueError:  # not base64, or not UTF-8 (both are ValueErrors)
        return "", ""
    client_id, _, secret = decoded.partition(":")
    return client_id, secret
