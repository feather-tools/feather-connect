"""`Source` and `Destination`: what a connector describes itself by, the default `write`, and which optional methods it has."""

from typing import Any, cast

import pytest

import fcon_sdk as fc
from fcon_sdk.connectors import RepeatSafe


def test_a_destination_without_bulk_writes_writes_each_change_in_turn(crm: fc.Destination, ctx: fc.Context):
    changes = tuple(fc.Change(f"{key}#0", "upsert", key, {}, "idem") for key in ("1001", "1002"))
    block = fc.ChangeBlock("d", 1, fc.Partition({}), "changes", "d:1", changes)

    outcomes = crm.write(ctx, block)

    assert outcomes == {"1001#0": fc.Outcome("applied", "crm-1001"), "1002#0": fc.Outcome("applied", "crm-1002")}


@pytest.mark.parametrize(
    ("method", "arguments"),
    [("read", (None,)), ("fetch", (["1001"],)), ("list_all", ())],
)
def test_a_sources_methods_it_does_not_have_are_not_implemented(
    method: str, arguments: tuple[Any, ...], ctx: fc.Context
):
    with pytest.raises(NotImplementedError):
        next(iter(getattr(fc.Source(), method)(ctx, *arguments)))


def test_a_source_that_cannot_check_its_reads_has_no_check_read(ctx: fc.Context):
    assert not fc.implements(fc.Source(), "check_read")
    with pytest.raises(NotImplementedError):
        fc.Source().check_read(ctx)


@pytest.mark.parametrize("method", ["write_each", "find"])
def test_a_destinations_methods_it_does_not_have_are_not_implemented(method: str, ctx: fc.Context):
    change = fc.Change("1001#0", "upsert", "1001", {}, "idem")

    with pytest.raises(NotImplementedError):
        getattr(fc.Destination("x"), method)(ctx, change)


def test_a_destination_that_cannot_be_read_has_no_current(ctx: fc.Context):
    assert not fc.implements(fc.Destination("x"), "current")
    with pytest.raises(NotImplementedError):
        fc.Destination("x").current(ctx, [])


def test_implements_tells_a_connectors_own_methods(shop_api: fc.Source, crm: fc.Destination, warehouse: fc.Destination):
    assert fc.implements(shop_api, "read") and fc.implements(shop_api, "fetch")
    assert not fc.implements(shop_api, "list_all")
    assert fc.implements(crm, "write_each") and not fc.implements(crm, "write")
    assert fc.implements(warehouse, "write")


def test_a_connector_describes_itself_by_its_plain_public_attributes():
    class Api(fc.Destination):
        write_mode = "upsert"
        repeat_safe = "external_id"

        def __init__(self, name: str) -> None:
            super().__init__(name)
            self.base_path = "/v2"
            self.page_size = 100
            self.token = fc.Secret("api_token").with_value("value-of-the-token")
            self._client = object()
            self.on_error = print

    api = Api("api")

    assert (api.base_path, api.page_size, api.on_error) == ("/v2", 100, print)
    assert api.describe() == {
        "name": "api",
        "base_path": "/v2",
        "page_size": 100,
        "token": {"secret": "api_token"},
    }


def test_a_plain_value_that_may_be_a_secret_is_never_described():
    class Careless(fc.Source):
        def __init__(self) -> None:
            self.table = "shop.orders"
            self.password = "hunter2"
            self.api_key = "k-123"
            self.address = "postgresql://shop:hunter2@db.example/shop"

    careless = Careless()

    assert (careless.password, careless.api_key, careless.address) != ("", "", "")
    assert careless.describe() == {"table": "shop.orders"}


def test_a_destination_cannot_reverse_unless_it_says_how(warehouse: fc.Destination):
    assert not fc.implements(warehouse, "reverse")
    with pytest.raises(NotImplementedError):
        warehouse.reverse(None, None)  # type: ignore[arg-type]  # the base's reverse, never called by the hub


def test_a_connector_names_no_connection_unless_it_says_one(crm: fc.Destination):
    class Erp(fc.Source):
        connection = "erp-prices"

    assert (crm.connection, Erp().connection) == (None, "erp-prices")


def test_a_connection_set_by_the_constructor_is_not_described_as_a_plain_attribute():
    class Erp(fc.Source):
        def __init__(self, connection: str) -> None:
            self.connection = connection
            self.table = "prices"

    assert Erp("erp-prices").describe() == {"table": "prices"}


def test_a_connector_without_a_test_cannot_be_tested(crm: fc.Destination, ctx: fc.Context):
    assert not fc.implements(crm, "test")
    with pytest.raises(NotImplementedError):
        crm.test(ctx)


def test_implements_tells_a_connector_that_has_a_test():
    class Erp(fc.Source):
        def test(self, ctx: fc.Context) -> None:
            return None

    assert fc.implements(Erp(), "test")


class EitherWay(fc.Destination):
    """A destination whose repeats are safe the way each one is told."""

    write_mode = "upsert"

    def __init__(self, name: str, repeat_safe: RepeatSafe) -> None:
        super().__init__(name)
        self.repeat_safe = repeat_safe

    def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
        return fc.Outcome("applied")


def test_each_destination_may_say_its_own_way_of_being_safe_to_repeat():
    orders = fc.Dataset("orders", fc.Source(), key="order_id", change=fc.Full())
    flow = fc.Flow("orders-out", orders, to=[EitherWay("by-id", "external_id"), EitherWay("by-key", "update_by_key")])

    definitions = fc.catalog_definitions(
        fc.Declarations((flow,), (orders,), tuple(flow.routes)), package="shop-flows", version="1.0"
    )

    listed = cast(list[dict[str, Any]], definitions["routes"])
    assert {route["destination"]["repeat_safe"] for route in listed} == {"external_id", "update_by_key"}


def test_a_source_has_no_note_for_the_check_of_its_own():
    assert fc.Source().deletes_note is None


def test_a_sources_note_for_the_check_is_not_part_of_what_it_describes():
    source = fc.Source()
    source.deletes_note = fc.CheckNote("missing-records-kept", "a record missing is kept", "Give one=.")

    assert source.describe() == fc.Source().describe()
