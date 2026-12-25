"""What the connections' tests share: a package whose dataset and route reach an ERP through connections.

`shop` gives the definitions of "shop-flows": its dataset `PRICES` reads through `ERP`, with a
base address the code gives, a client id it does not, a batch size and the secret `API_KEY`; its
route `PRICES_TO_ERP` writes through `ERP_ORDERS` unless told otherwise. `till_shop` gives a
version whose dataset reads and whose route writes through `TILL`, a connector package's
connection (ADR 0041): the source on its read side, the destination on its write side, both
with the package's one settings class. `operator`, `viewer` and `recorder` are callers; an
operator's change gives a reason unless told otherwise.
"""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from fcon_sdk.settings import Secret, Settings
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.store.context import Context
from fcon_server.users.rights import Caller, Role

ERP = "erp-prices"
ERP_ORDERS = "erp-orders"
PRICES = "shop-flows.prices"
PRICES_TO_ERP = "shop-flows.prices-to-erp"
API_KEY = "erp-api-key"
WRITE_KEY = "erp-write-key"
CODE_BASE_ADDRESS = "https://erp.example.test/api"
OTHER_BASE_ADDRESS = "https://other.example.test/api"
KEY_TEXT = "dGVzdC1rZXktZm9yLWNvbm5lY3Rpb24tc2VjcmV0cyE="  # a Fernet key: "test-key-for-connection-secrets!" in base64
OTHER_KEY_TEXT = "YW5vdGhlci10ZXN0LWtleS1mb3ItdGhlLXNlY3JldHM="  # "another-test-key-for-the-secrets" in base64
SECRET_VALUE = "k3y-0f-the-trial"
REASON = "point the trial at the test system"
AT = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)  # in a month the audit log has


class ErpSettings(Settings):
    """The ERP's settings as the prices' source names them."""

    base_address: str = CODE_BASE_ADDRESS
    client_id: str
    batch_size: int = 500
    api_key: Secret = Secret(API_KEY)


class ErpWriteSettings(Settings):
    """The ERP's settings as the route's destination names them: the base address too, with a default of its own."""

    base_address: str = OTHER_BASE_ADDRESS
    timeout_s: int = 30
    write_key: Secret = Secret(WRITE_KEY)


def shop(version: str = "1.0", *, source: str | None = ERP, destination: str | None = ERP_ORDERS) -> PackageDefinitions:
    """The definitions of shop-flows at `version`, its source and destination naming those connections."""

    def connector(name: str | None, settings: type[Settings]) -> dict[str, Any]:
        found: dict[str, Any] = {"class": "shop.Erp", "described": {}, "settings_schema": settings.schema()}
        return found | ({} if name is None else {"connection": name})

    return read_definitions(
        {
            "package": "shop-flows",
            "version": version,
            "flows": [{"name": "shop-flows.daily"}],
            "datasets": [{"name": PRICES, "key": ["sku"], "source": connector(source, ErpSettings)}],
            "routes": [
                {"name": PRICES_TO_ERP, "dataset": PRICES, "destination": connector(destination, ErpWriteSettings)}
            ],
        }
    )


TILL = "shop-till"
TILL_PACKAGE = "fcon-connector-till"
INVOICES = "shop-flows.invoices"
READ_KEY = "r34d-k3y-0f-the-till"
WRITE_KEY_VALUE = "wr1te-k3y-0f-the-till"


def till_shop(version: str = "1.0") -> PackageDefinitions:
    """shop-flows at `version`: its invoices read, and its prices written, through the till package's `TILL`."""

    def bound(side: str, kind: str, name: str) -> dict[str, Any]:
        binding = {"package": TILL_PACKAGE, "version": "1.2", kind: name, "own": False, "based_on": None}
        schema = ErpSettings.schema()
        return {"class": "till.Part", "described": {}, "settings_schema": schema, "connection": TILL} | {
            "binding": binding,
            "side": side,
        }

    return read_definitions(
        {
            "package": "shop-flows",
            "version": version,
            "flows": [{"name": "shop-flows.daily"}],
            "datasets": [{"name": INVOICES, "key": ["invoice_id"], "source": bound("read", "stream", "invoices")}],
            "routes": [{"name": PRICES, "dataset": INVOICES, "destination": bound("write", "operation", "prices")}],
        }
    )


def operator(context: Context, reason: str | None = REASON) -> Caller:
    """An operator of the tenant, whose changes give `reason`."""
    return Caller(replace(context, reason=reason), Role.OPERATOR)


def viewer(context: Context) -> Caller:
    """A viewer of the tenant."""
    return Caller(context, Role.VIEWER)


def recorder(context: Context) -> Caller:
    """An operator of the tenant who records the package, giving no reason."""
    return Caller(context, Role.OPERATOR)
