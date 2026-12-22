"""A clock a test moves, and a small made-up system, shared by the simulator's inner tests.

The shop system serves products (code, name, price) and receives orders (code, quantity); its
starting set holds two products. Its routes read and send them as a connector would.
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request

from fcon_simulator.kit import Entry, EntryKind, Field, SystemState, json_object

START = datetime(2027, 1, 31, 8, 0, tzinfo=UTC)

PRODUCTS = EntryKind(
    name="products",
    label="Products",
    key="code",
    fields=(Field("code", "Code"), Field("name", "Name"), Field("price", "Price", kind="decimal")),
)
ORDERS = EntryKind(
    name="orders",
    label="Orders",
    key="code",
    fields=(Field("code", "Code"), Field("quantity", "Quantity", kind="integer")),
)
STARTING_SET = {
    "products": [
        {"code": "P-1", "name": "Kettle", "price": "30.00"},
        {"code": "P-2", "name": "Toaster", "price": "45.00"},
    ]
}


class Clock:
    """A clock that stands still until a test moves it."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def shop_routes(state: SystemState) -> APIRouter:
    """The shop's own API: read its products, take an order."""
    router = APIRouter()

    @router.get("/products")
    async def read_products() -> dict[str, object]:
        return {"products": state.served("products")}

    @router.put("/orders/{code}")
    async def take_order(code: str, request: Request) -> Entry:
        return state.receive("orders", {**(await json_object(request)), "code": code})

    return router
