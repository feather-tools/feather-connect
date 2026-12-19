"""A program calling POS 1 in its inner tests, as a connector would, and a clock.

Imported by name by the tests (simulator/pyproject.toml's pytest paths). The program trades the
refresh token for an access token and makes the POS's calls under `/api/v1/`, naming the
organization and carrying its access token (design decisions 1 and 2).
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import httpx2
from fastapi.testclient import TestClient

REFRESH_TOKEN = "1000.simulated-refresh-token"
ORGANIZATION = "60001"
STARTED_AT = datetime(2027, 1, 4, 9, 30, tzinfo=UTC)


class Clock:
    """The time a test sets: starts at STARTED_AT and moves only when the test advances it."""

    def __init__(self) -> None:
        self.now = STARTED_AT

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        """Move the time on by `seconds`."""
        self.now += timedelta(seconds=seconds)


class Program:
    """A program calling POS 1 through a test client: its last access token and its calls."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.access_token = ""

    def ask_for_token(self, **form: str) -> httpx2.Response:
        """Ask the token address for an access token with the POS's refresh token, `form` changing what is sent."""
        sent = {
            "grant_type": "refresh_token",
            "client_id": "1000.test-client",
            "client_secret": "test-secret",
            "refresh_token": REFRESH_TOKEN,
            **form,
        }
        return self.client.post("/oauth/v2/token", data=sent)

    def sign_in(self) -> str:
        """Get an access token and keep it for the calls that follow."""
        self.access_token = self.ask_for_token().json()["access_token"]
        return self.access_token

    def call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: object = None,
    ) -> httpx2.Response:
        """One call under `/api/v1/`, naming the organization (unless `params` names another) with the access token."""
        query = {"organization_id": ORGANIZATION, **(params or {})}
        headers = {"Authorization": f"Zoho-oauthtoken {self.access_token}"}
        return self.client.request(method, f"/api/v1/{path}", params=query, json=body, headers=headers)

    def invoices(self, **params: str) -> httpx2.Response:
        """Read the invoices, with the query `params` add."""
        return self.call("GET", "invoices", params=params)
