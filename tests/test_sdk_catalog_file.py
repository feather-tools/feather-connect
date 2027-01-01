"""The catalog file the flow library writes is one the server records as it is (sdk-core design decision 2; ADR 0019)."""

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Literal

import fcon_sdk as fc
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.known_settings import Kind


class Shop(fc.Source):
    """A source that reads nothing."""

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        yield fc.Block(last=True)


class CrmSettings(fc.Settings):
    """A destination's settings, with a secret."""

    region: Literal["eu", "in"] = "in"
    token: fc.Secret = fc.Secret("crm_token")


class Crm(fc.Destination):
    """A destination that writes each change."""

    write_mode = "upsert"
    repeat_safe = "idempotency_key"
    settings = CrmSettings

    def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
        return fc.Outcome("applied")


def test_the_server_reads_the_flow_librarys_catalog_with_the_codes_settings():
    orders = fc.Dataset("orders", Shop(), key="order_id", change=fc.Cursor("updated_at", overlap=timedelta(days=1)))
    flow = fc.Flow("orders-sync", orders, to=[Crm("crm")], schedule="0 6 * * *")
    written = fc.catalog_definitions(
        fc.Declarations((flow,), (orders,), flow.routes), package="shop-flows", version="1.0"
    )

    read = read_definitions(json.loads(json.dumps(written)))

    assert [(each.kind, each.name, each.settings) for each in read.definitions] == [
        (Kind.FLOW, "shop-flows.orders-sync", {"schedule": "0 6 * * *"}),
        (Kind.DATASET, "shop-flows.orders", {"look-back": "1d"}),
        (Kind.ROUTE, "shop-flows.crm", {}),
    ]
