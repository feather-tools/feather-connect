"""What the tests of the connector packages in use share: a flow package that uses the till connector package.

`shop` gives the definitions of a flow package (by default "shop-flows") whose dataset `invoices`
reads through the till package's stream "invoices", whose route `prices` writes through its
operation "prices", both on the connection "shop-till", and whose flow `prices-out` goes between
them; beside it, a dataset `counts` read from the flow's own code, and a flow `nightly` over it.
Its definitions list the till package as `TILL_ITEM` describes it, as the catalog writer writes
it; given no till, the package reads only from its own code.
"""

from typing import Any

from fcon_server.catalog.definitions import PackageDefinitions, read_definitions

TILL = "fcon-connector-till"
TILL_ITEM: dict[str, Any] = {
    "name": TILL,
    "version": "1.2",
    "display_name": "Connector for Till",
    "capabilities": {
        "read_modes": ["cursor"],
        "repeat_safe": "update_by_key",
        "deletes": "apply",
        "calls_per_minute": 100,
        "calls_per_day": None,
    },
    "streams": [
        {
            "name": "invoices",
            "key": "invoice_id",
            "change": {"kind": "cursor", "field": "updated_at"},
            "shape": None,
            "overridable": ["lookback"],
        }
    ],
    "operations": [
        {
            "name": "prices",
            "key": "sku",
            "shape": None,
            "repeat_safe": "update_by_key",
            "deletes": "apply",
            "overridable": ["price_list"],
        },
        {"name": "stock", "key": "sku", "shape": None, "repeat_safe": None, "deletes": "skip", "overridable": []},
    ],
}


def bound(package: str, version: str, kind: str, name: str, connection: str | None = "shop-till") -> dict[str, Any]:
    """A connector bound from a package's stream or operation, as the catalog writer writes it; with no connection, none."""
    binding: dict[str, Any] = {"package": package, "version": version, kind: name, "own": False, "based_on": None}
    side = "read" if kind == "stream" else "write"
    connector: dict[str, Any] = {"class": "till.Part", "described": {}, "settings_schema": {}}
    named = {} if connection is None else {"connection": connection}
    return connector | named | {"binding": binding, "side": side}


def shop(
    version: str = "1.0", till: dict[str, Any] | None = TILL_ITEM, package: str = "shop-flows"
) -> PackageDefinitions:
    """A flow package at `version`, using the till package as `till` describes it; with no till, its own code only."""
    own: dict[str, Any] = {"class": "shop.Own", "described": {}, "settings_schema": {}}
    if till is None:
        return read_definitions(
            {"package": package, "version": version, "datasets": [{"name": f"{package}.invoices", "source": own}]}
        )
    till_version = str(till["version"])
    definitions: dict[str, Any] = {
        "package": package,
        "version": version,
        "flows": [
            {"name": f"{package}.prices-out", "dataset": f"{package}.invoices", "routes": [f"{package}.prices"]},
            {"name": f"{package}.nightly", "dataset": f"{package}.counts", "routes": []},
        ],
        "datasets": [
            {"name": f"{package}.invoices", "source": bound(TILL, till_version, "stream", "invoices")},
            {"name": f"{package}.counts", "source": own},
        ],
        "routes": [
            {
                "name": f"{package}.prices",
                "dataset": f"{package}.invoices",
                "destination": bound(TILL, till_version, "operation", "prices"),
            }
        ],
        "connector_packages": [till],
    }
    return read_definitions(definitions)
