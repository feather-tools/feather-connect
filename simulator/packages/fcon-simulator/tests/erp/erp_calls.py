"""A program calling ERP 1 in its inner tests, as a connector would.

Imported by name by the tests (simulator/pyproject.toml's pytest paths). The program signs in with
made-up client details and makes ERP 1's calls under `/api/`, carrying its bearer token.
"""

from decimal import Decimal

import httpx2
from fastapi.testclient import TestClient

CLIENT = ("a-client", "a-secret")  # any client id and secret are accepted


def sale(bill: str, *lines: tuple[str, int, str]) -> dict[str, object]:
    """A sale of `bill` as a program posts it: each line a material, a quantity and a price."""
    posted = [
        {
            "line": number,
            "material": material,
            "quantity": quantity,
            "price": price,
            "amount": str(quantity * Decimal(price)),
        }
        for number, (material, quantity, price) in enumerate(lines, start=1)
    ]
    total = sum((Decimal(str(line["amount"])) for line in posted), Decimal("0.00"))
    return {"bill": bill, "sold_at": "2027-01-31T09:15:00Z", "currency": "INR", "total": str(total), "lines": posted}


class Program:
    """A program calling ERP 1 through a test client: its bearer token and its calls."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.token = ""

    def sign_in(self) -> str:
        """Get a bearer token with client details and keep it for the calls that follow."""
        answer = self.client.post("/oauth/token", data={"grant_type": "client_credentials"}, auth=CLIENT)
        self.token = answer.json()["access_token"]
        return self.token

    def get(self, path: str, **params: str) -> httpx2.Response:
        """A read under `/api/`, with the query `params`, carrying the token."""
        return self.client.get(f"/api/{path}", params=params, headers={"Authorization": f"Bearer {self.token}"})

    def put(self, path: str, body: object) -> httpx2.Response:
        """A write under `/api/` of the JSON `body`, carrying the token."""
        return self.client.put(f"/api/{path}", json=body, headers={"Authorization": f"Bearer {self.token}"})
