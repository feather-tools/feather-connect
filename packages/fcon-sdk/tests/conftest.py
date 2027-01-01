"""Connectors and declarations the flow library's inner tests share: a source that reads nothing, destinations of each kind."""

import logging
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Literal

import pytest

import fcon_sdk as fc


class ShopDatabase(fc.Source):
    """A source that reads one empty block, from a table it names."""

    def __init__(self, table: str = "shop.orders") -> None:
        self.table = table

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        yield fc.Block(last=True)


class ShopApi(ShopDatabase):
    """A source that can also fetch records by key, for pushed datasets."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        yield fc.Block(deletes=[fc.Deleted(key) for key in keys])


class CrmSettings(fc.Settings):
    """The settings of the test's CRM."""

    batch_size: int = 500
    region: Literal["eu", "in"] = "in"
    token: fc.Secret = fc.Secret("crm_token")


class Crm(fc.Destination):
    """A destination that applies each change, one at a time, and keys it by idempotency key."""

    write_mode = "upsert"
    repeat_safe = "idempotency_key"
    settings = CrmSettings

    def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
        return fc.Outcome("applied", dest_id=f"crm-{change.key}")


class Warehouse(fc.Destination):
    """A destination that writes a whole block by key."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        return fc.Outcomes.all_applied(block)


class Context:
    """The context the tests hand a connector: no settings, a logger, a fixed clock, never cancelled."""

    settings: fc.Settings | None = None
    log = logging.getLogger("fcon.test")
    cancelled = False

    def clock(self) -> datetime:
        return datetime(2026, 10, 18, 9, 30, tzinfo=UTC)


@pytest.fixture
def ctx() -> fc.Context:
    return Context()


@pytest.fixture
def orders() -> fc.Dataset:
    return fc.Dataset(
        "orders", ShopDatabase(), key="order_id", partition=fc.ByDay("created_at"), change=fc.Cursor("updated_at")
    )


@pytest.fixture
def shop() -> ShopDatabase:
    return ShopDatabase()


@pytest.fixture
def shop_api() -> ShopApi:
    return ShopApi()


@pytest.fixture
def crm() -> Crm:
    return Crm("crm")


@pytest.fixture
def warehouse() -> Warehouse:
    return Warehouse("dw")
