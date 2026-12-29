"""A program calling POS 1 in its inner tests, as a connector would.

Imported by name by the tests (simulator/pyproject.toml's pytest paths). The program trades POS 1's
refresh token for an access token and makes its calls under `/api/`, carrying that token.
"""

import httpx2
from fastapi.testclient import TestClient

REFRESH_TOKEN = "pos-1-refresh-token"  # POS 1's made-up refresh token


class Program:
    """A program calling POS 1 through a test client: its access token and its calls."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.token = ""

    def ask_for_token(self, **form: str) -> httpx2.Response:
        """Trade the refresh token at the token address, `form` changing what is sent."""
        return self.client.post(
            "/oauth/token", data={"grant_type": "refresh_token", "refresh_token": REFRESH_TOKEN, **form}
        )

    def sign_in(self) -> str:
        """Get an access token and keep it for the calls that follow."""
        self.token = self.ask_for_token().json()["access_token"]
        return self.token

    def get(self, path: str, **params: str) -> httpx2.Response:
        """A read under `/api/`, with the query `params`, carrying the token."""
        return self.client.get(f"/api/{path}", params=params, headers={"Authorization": f"Bearer {self.token}"})

    def put(self, path: str, body: object) -> httpx2.Response:
        """A write under `/api/` of the JSON `body`, carrying the token."""
        return self.client.put(f"/api/{path}", json=body, headers={"Authorization": f"Bearer {self.token}"})
