"""ERP 1's sign-ins: OAuth 2.0 client credentials, each holding its security token (design decision 5).

A sign-in is a random bearer token, valid TOKEN_LIFETIME_S on the system's clock, holding the
security token (the ERP's CSRF token, A5) a write must send. Any client id and secret sign in, and neither
is kept. At most MAX_SIGN_INS are kept, the oldest dropped; all are forgotten at reset. They are kept
with the system's state (`state.keep`, as "sign-ins"), so a program signed in before a restart is
still signed in after it. iflows.py signs programs in and checks their calls here.
"""

import base64
import binascii
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from fcon_simulator.kit import SystemState

MAX_SIGN_INS = 1000  # sign-ins kept per system, the oldest dropped (design.md, Threats)
TOKEN_LIFETIME_S = 3600  # how long a sign-in lasts (A6): the integration layer's usual hour
KEPT = "sign-ins"  # the name the sign-ins are kept under in the system's state


@dataclass
class SignIn:
    """A sign-in held: its bearer token, when it expires, and the security token it holds."""

    token: str
    expires_at: datetime
    security_token: str


def has_client_credentials(authorization: str) -> bool:
    """Whether an Authorization header holds basic auth with a client id (any id and secret sign in)."""
    scheme, _, encoded = authorization.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        client_id, colon, _secret = base64.b64decode(encoded, validate=True).decode("utf-8").partition(":")
    except binascii.Error, UnicodeDecodeError:
        return False
    return bool(client_id and colon)


def bearer_token(authorization: str) -> str | None:
    """The token an Authorization header carries as `Bearer <token>`, or None."""
    scheme, _, token = authorization.partition(" ")
    return token.strip() or None if scheme.lower() == "bearer" else None


class SignIns:
    """ERP 1's sign-ins, on the system's clock, kept with its state under its lock."""

    def __init__(self, state: SystemState) -> None:
        self._state = state
        with state.lock:
            self._held = {token: _taken_up(token, value) for token, value in state.kept(KEPT).items()}

    def sign_in(self) -> str:
        """A new sign-in's bearer token; the oldest sign-in is dropped past MAX_SIGN_INS."""
        token = secrets.token_urlsafe(32)
        with self._state.lock:
            expires_at = self._state.clock() + timedelta(seconds=TOKEN_LIFETIME_S)
            self._keep(SignIn(token, expires_at, _new_security_token()))
            while len(self._held) > MAX_SIGN_INS:
                oldest = next(iter(self._held))
                del self._held[oldest]
                self._state.forget(KEPT, oldest)
        return token

    def signed_in(self, token: str | None) -> SignIn | None:
        """The sign-in whose bearer token is `token`, unless it is unknown or has expired."""
        with self._state.lock:
            held = self._held.get(token or "")
        if held is None or self._state.clock() >= held.expires_at:
            return None
        return held

    def renew_security_token(self, signed_in: SignIn) -> None:
        """Give `signed_in` a new security token, so the one it had is refused (an expired CSRF token)."""
        with self._state.lock:
            signed_in.security_token = _new_security_token()
            self._keep(signed_in)

    def forget_all(self) -> None:
        """Forget every sign-in (a reset: the state has forgotten what it kept already)."""
        with self._state.lock:
            self._held.clear()

    def _keep(self, signed_in: SignIn) -> None:
        """Hold `signed_in`, in memory and with the state (the lock is held)."""
        self._held[signed_in.token] = signed_in
        value = {"expires_at": signed_in.expires_at.isoformat(), "security_token": signed_in.security_token}
        self._state.keep(KEPT, signed_in.token, value)


def _taken_up(token: str, value: object) -> SignIn:
    """A sign-in as the state kept it."""
    kept = cast(Mapping[str, str], value)
    return SignIn(token, datetime.fromisoformat(kept["expires_at"]), kept["security_token"])


def _new_security_token() -> str:
    """A random security token (the ERP's CSRF token)."""
    return secrets.token_urlsafe(24)
