"""A small connector package for the kit's inner tests: a shop's till, with the stream "invoices" and the operation "prices".

`till` is the package object as a package's own code would declare it; `installed` puts its
distribution, `fcon-connector-till` 1.2, on the path the way installing it would, so the kit reads
its version from what is installed (ADR 0041). Generic names only (convention 9).
"""

from collections.abc import Iterator
from pathlib import Path

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, Operation, Stream

TILL = "fcon-connector-till"


class TillConnection(fc.Settings):
    """What an operator sets for a till: its address and its key."""

    address: str = "https://till.example.test"
    api_key: fc.Secret = fc.Secret("api-key")


class Invoices(fc.Source):
    """The till's invoices, read a page at a time over a look-back."""

    def __init__(self, page_size: int = 100, lookback: str = "10m") -> None:
        self.page_size = page_size
        self.lookback = lookback

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        yield fc.Block(last=True)


class Prices(fc.Destination):
    """The till's prices, written by SKU to a price list, in batches."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def __init__(self, name: str, pricebook: str = "Store", batch_size: int = 50) -> None:
        super().__init__(name)
        self.pricebook = pricebook
        self.batch_size = batch_size

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        return fc.Outcomes.all_applied(block)


def till_package() -> ConnectorPackage:
    return ConnectorPackage(
        TILL,
        system="Till",
        connection=TillConnection,
        capabilities=Capabilities(
            read_modes=("cursor",), repeat_safe="update_by_key", deletes="skip", calls_per_minute=100
        ),
        streams=[
            Stream(
                "invoices",
                Invoices,
                key="invoice_id",
                change=fc.Cursor("updated_at"),
                shape={"invoice_id": str, "total": float},
                defaults={"page_size": 200},
                overridable=("lookback",),
            )
        ],
        operations=[
            Operation("prices", Prices, key="sku", defaults={"pricebook": "Retail"}, overridable=("pricebook",))
        ],
    )


@pytest.fixture
def till() -> ConnectorPackage:
    return till_package()


def install(where: Path, name: str, version: str) -> None:
    """Writes a distribution's metadata under `where`, as installing it would."""
    info = where / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The till package's distribution, 1.2, installed on the path for the test."""
    install(tmp_path, TILL, "1.2")
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType] - pytest leaves path untyped
    return tmp_path
