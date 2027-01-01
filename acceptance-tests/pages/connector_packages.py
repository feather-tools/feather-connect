"""The connector packages the connector-packages scenarios install, and the till
system the till package talks to.

- The till connector package, `fcon-connector-till` (generic, convention 9): the
  connection class `TillConnection` (the till's address, by default the
  scenario's till, and the secret "api-key"), the stream "invoices" (key
  `invoice_id`, its changes found by `updated_at`; a flow may set its
  look-back), the operations "prices" (key `sku`; a flow may set its price
  list, not its batch size) and "stock" (key `sku`), a sign-in `check` (the
  package's `check=`) and, for "prices" only, a `check_write` that asks the
  till to check a price without keeping it (the operation's `check_write=`),
  which the self-check runs; the general stream "report" (the flow names the
  report, its key and its change column) and the general operation "sheet"
  (the flow names the sheet and its key), whose `general=` makes their key
  from the flow's options and whose `needs=` refuses a use without them
  (connector-postgres, design decision 1); versions 1.2 and 1.3.
- The customer's own loyalty connector package, `loyalty-connector`, which the
  product does not ship: the stream "members" (key `member_id`) on a
  connection class of its own.

Each is a distribution of its own, registered under the `fcon.connectors`
entry point (`write_connector` writes its folder; pages/connector_project.py
installs it). The till is a folder the scenario owns (`TillSystem`): its
invoices, prices and stock (JSON files), the keys it accepts, and one line per
call it answered (`calls.jsonl`: what was called and the SHA-256 digest of the
key it was called with, never the key). Every name, code text and phrase of
the packages and the till that the steps rely on lives here.
"""

import hashlib
import json

# -- the till connector package ---------------------------------------------------------

TILL_PACKAGE = "fcon-connector-till"
TILL_MODULE = "fcon_connector_till"
TILL_SYSTEM = "Till"  # shown as "Connector for Till"
TILL_VERSION = "1.2"
TILL_VERSIONS = ("1.2", "1.3")
TILL_CONNECTION = "shop-till"
TILL_SECRET = "api-key"
TILL_CALLS_PER_MINUTE = 100
INVOICES = "invoices"
INVOICE_KEY = "invoice_id"
INVOICE_NUMBER = "invoice_number"  # a field every invoice has, which a dataset may key by instead
INVOICE_CHANGE = "updated_at"
IS_TEST = "is_test"  # an invoice the till marks as a test
PRICES = "prices"
STOCK = "stock"
PRICE_KEY = "sku"
TILL_STREAMS = (INVOICES,)
TILL_OPERATIONS = (PRICES, STOCK)
REPORT = "report"  # the general stream: the flow names the report, its key and its change column
SHEET = "sheet"  # the general operation: the flow names the sheet and its key
GENERAL_STREAMS = (REPORT,)
GENERAL_OPERATIONS = (SHEET,)
# What each general part needs from the flow, and what a flow may set on it, by the keyword of its class.
GENERAL_NEEDS = {REPORT: ("report", "key"), SHEET: ("sheet", "key")}
GENERAL_OVERRIDABLE = {REPORT: ("report", "key", "cursor"), SHEET: ("sheet", "key")}
WITHOUT_HARMLESS_WRITE = (STOCK,)  # the operations with no write that changes nothing

# The options of the till's streams and operations, as the scenario's words name them,
# by the keyword of their class; and those a flow may set.
OPTIONS = {"look-back": "lookback", "page size": "page_size", "price list": "price_list", "batch size": "batch_size"}
OVERRIDABLE = {INVOICES: ("lookback",), PRICES: ("price_list",), STOCK: ()}

# The keys the till accepts, and what it answers any other.
READ_KEY = "r34d-k3y"
WRITE_KEY = "wr1te-k3y"
ACCEPTED_KEYS = (READ_KEY, WRITE_KEY)
TILL_REFUSED = "the till refused the key"
SHARED_KEY = READ_KEY  # what both sides are given when a scenario gives them one key

# The prices the till holds before a scenario checks or sends a price, by SKU.
STARTING_PRICES = {"SKU-1": {PRICE_KEY: "SKU-1", "price": "4.50"}}

# The till system's files, and the calls it notes.
TILL_FOLDER = "till"
INVOICES_FILE = "invoices.json"
PRICES_FILE = "prices.json"
STOCK_FILE = "stock.json"
KEYS_FILE = "keys.json"
CALLS_FILE = "calls.jsonl"
CALL = "call"
CALL_KEY_DIGEST = "key_sha256"
SIGN_IN, READ_INVOICES, WRITE_PRICE, CHECK_PRICE, WRITE_STOCK = (
    "sign in", "read invoices", "write price", "check price", "write stock")  # fmt: skip

# -- the customer's own loyalty connector package --------------------------------------

LOYALTY_PACKAGE = "loyalty-connector"
LOYALTY_MODULE = "loyalty_connector"
LOYALTY_SYSTEM = "Loyalty"
LOYALTY_VERSION = "0.4"
LOYALTY_CONNECTION = "shop-loyalty"
MEMBERS = "members"
MEMBER_KEY = "member_id"

# -- the packages' files -----------------------------------------------------------------

_CONNECTOR_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "%(description)s"
requires-python = ">=3.14"
dependencies = ["fcon-sdk"]

[project.entry-points."fcon.connectors"]
%(entry)s = "%(module)s:package"

[build-system]
requires = ["uv_build>=0.13.8,<0.14"]
build-backend = "uv_build"
"""

_TILL_MODULE = '''"""The connector for a shop's till, written by the acceptance suite: version %(version)s.

The till is a folder: its invoices, prices and stock as JSON files, the keys it accepts, and
one line per call it answered, naming the call and the SHA-256 digest of the key it was called
with. Every call is made with the key of the connection's side in use, and refused unless the
till accepts that key.
"""

import hashlib
import json
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, General, Operation, Stream


class TillConnection(fc.Settings):
    """What an operator sets for each side of a till connection: the till's address and its key."""

    address: str = %(till)r
    api_key: fc.Secret = fc.Secret("%(secret)s")


def _till(ctx, call):
    """The till's folder, once it accepted the side's key; the call is noted either way."""
    folder = Path(ctx.settings.address)
    key = ctx.settings.api_key.reveal()
    line = {"%(call)s": call, "%(digest)s": hashlib.sha256(key.encode("utf-8")).hexdigest()}
    with (folder / "%(calls_file)s").open("a", encoding="utf-8") as calls:
        calls.write(json.dumps(line) + "\\n")
    if key not in json.loads((folder / "%(keys_file)s").read_text(encoding="utf-8")):
        raise fc.Fail("%(refused)s")
    return folder


def _keep(folder, name, key, record):
    """Keeps a record in one of the till's files, by its key."""
    path = folder / name
    held = json.loads(path.read_text(encoding="utf-8"))
    held[key] = record
    path.write_text(json.dumps(held, indent=2), encoding="utf-8")


def check(ctx):
    """Signs in to the till with the side's key: refused unless the till accepts it."""
    _till(ctx, "%(sign_in)s")


class Invoices(fc.Source):
    """The till's invoices, all of them, by the time each last changed."""

    def __init__(self, lookback="10m", page_size=100):
        self.lookback = lookback
        self.page_size = page_size

    def read(self, ctx, pos, partition=None):
        """Every invoice the till holds, in one block."""
        folder = _till(ctx, "%(read_invoices)s")
        invoices = json.loads((folder / "%(invoices_file)s").read_text(encoding="utf-8"))
        cursor = max((each["%(change)s"] for each in invoices), default=pos)
        yield fc.Block(invoices, cursor=cursor, last=True)


class Prices(fc.Destination):
    """The till's prices, by SKU, in a price list."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def __init__(self, name, price_list="Store", batch_size=100):
        super().__init__(name)
        self.price_list = price_list
        self.batch_size = batch_size

    def write_each(self, ctx, change):
        """Keeps the record as the SKU's price."""
        _keep(_till(ctx, "%(write_price)s"), "%(prices_file)s", change.key, change.record)
        return fc.Outcome("applied")


def check_price(ctx):
    """Asks the till to check a price without keeping it: a write that changes nothing."""
    _till(ctx, "%(check_price)s")


class Stock(fc.Destination):
    """The till's stock counts, by SKU: it has no write that changes nothing."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        """Keeps the record as the SKU's stock count."""
        _keep(_till(ctx, "%(write_stock)s"), "%(stock_file)s", change.key, change.record)
        return fc.Outcome("applied")


class Report(fc.Source):
    """One of the till's reports, as the flow names it, with the key and the change column the flow gives."""

    def __init__(self, report, key, cursor=None):
        self.report = report
        self.key = key
        self.cursor = cursor

    def read(self, ctx, pos, partition=None):
        """No row: the scenarios only declare this read."""
        yield fc.Block(last=True)


def report_general(options):
    """The report's key, and its changes found by the flow's cursor column, else by full reads."""
    cursor = options.get("cursor")
    return General(options["key"], fc.Cursor(cursor) if cursor else fc.Full())


class Sheet(fc.Destination):
    """One of the till's sheets, as the flow names it, written by the key the flow gives."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def __init__(self, name, sheet, key):
        super().__init__(name)
        self.sheet = sheet
        self.key = key

    def write_each(self, ctx, change):
        """Keeps nothing: the scenarios only declare this write."""
        return fc.Outcome("applied")


def sheet_general(options):
    """The sheet's key, as the flow gives it."""
    return General(options["key"])


package = ConnectorPackage(
    "%(package)s",
    system="%(system)s",
    connection=TillConnection,
    check=check,
    capabilities=Capabilities(
        read_modes=("cursor",), repeat_safe="update_by_key", calls_per_minute=%(calls_per_minute)d
    ),
    streams=[
        Stream(
            "%(invoices)s",
            Invoices,
            key="%(invoice_key)s",
            change=fc.Cursor("%(change)s"),
            defaults={"page_size": 200},
            overridable=%(invoices_overridable)r,
        ),
        Stream("%(report)s", Report, general=report_general, needs=%(report_needs)r, overridable=%(report_overridable)r),
    ],
    operations=[
        Operation("%(prices)s", Prices, key="%(price_key)s", defaults={"price_list": "Store"}, overridable=%(prices_overridable)r,
                  check_write=check_price),
        Operation("%(stock)s", Stock, key="%(price_key)s", overridable=%(stock_overridable)r),
        Operation("%(sheet)s", Sheet, general=sheet_general, needs=%(sheet_needs)r, overridable=%(sheet_overridable)r),
    ],
)
'''

_LOYALTY_MODULE = '''"""The customer's own connector for their loyalty system, written by the acceptance suite: version %(version)s.

The product does not ship it: it is installed like any library and registered under the
fcon.connectors entry point, as a built-in connector package is.
"""

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, Stream


class LoyaltyConnection(fc.Settings):
    """What an operator sets for each side of a loyalty connection: its address and its key."""

    address: str = "https://loyalty.example.test"
    api_key: fc.Secret = fc.Secret("loyalty-key")


class Members(fc.Source):
    """The loyalty system's members, read whole."""

    def read(self, ctx, pos, partition=None):
        """No member: the scenarios only declare this read."""
        yield fc.Block(last=True)


package = ConnectorPackage(
    "%(package)s",
    system="%(system)s",
    connection=LoyaltyConnection,
    capabilities=Capabilities(read_modes=("full",)),
    streams=[Stream("%(members)s", Members, key="%(member_key)s", change=fc.Full())],
)
'''



def write_connector(parent, package, module, version, code, entry):
    """A connector package's folder under `parent`: its pyproject.toml, registering it under fcon.connectors, and its
    module holding `code`. Returns the folder."""
    folder = parent / ("%s-%s" % (package, version))
    code_folder = folder / "src" / module
    code_folder.mkdir(parents=True, exist_ok=True)
    names = {"package": package, "version": version, "module": module, "entry": entry,
             "description": "A connector package of the acceptance suite."}  # fmt: skip
    (folder / "pyproject.toml").write_text(_CONNECTOR_PYPROJECT % names, encoding="utf-8")
    (code_folder / "__init__.py").write_text(code, encoding="utf-8")
    return folder


def till_code(version, till_folder):
    """The till connector package's module at `version`, its address by default `till_folder`."""
    names = {
        "version": version, "till": str(till_folder), "secret": TILL_SECRET, "call": CALL,
        "digest": CALL_KEY_DIGEST, "calls_file": CALLS_FILE, "keys_file": KEYS_FILE, "refused": TILL_REFUSED,
        "sign_in": SIGN_IN, "read_invoices": READ_INVOICES, "write_price": WRITE_PRICE, "check_price": CHECK_PRICE,
        "write_stock": WRITE_STOCK, "invoices_file": INVOICES_FILE, "prices_file": PRICES_FILE,
        "stock_file": STOCK_FILE, "change": INVOICE_CHANGE, "package": TILL_PACKAGE, "system": TILL_SYSTEM,
        "calls_per_minute": TILL_CALLS_PER_MINUTE, "invoices": INVOICES, "invoice_key": INVOICE_KEY,
        "invoices_overridable": OVERRIDABLE[INVOICES], "prices": PRICES, "price_key": PRICE_KEY,
        "prices_overridable": OVERRIDABLE[PRICES], "stock": STOCK, "stock_overridable": OVERRIDABLE[STOCK],
        "report": REPORT, "report_needs": GENERAL_NEEDS[REPORT], "report_overridable": GENERAL_OVERRIDABLE[REPORT],
        "sheet": SHEET, "sheet_needs": GENERAL_NEEDS[SHEET], "sheet_overridable": GENERAL_OVERRIDABLE[SHEET],
    }  # fmt: skip
    return _TILL_MODULE % names


def loyalty_code():
    """The loyalty connector package's module."""
    names = {"version": LOYALTY_VERSION, "package": LOYALTY_PACKAGE, "system": LOYALTY_SYSTEM, "members": MEMBERS,
             "member_key": MEMBER_KEY}  # fmt: skip
    return _LOYALTY_MODULE % names


def offers_stream(name, key=None, change=None):
    """Why the till package does not offer that stream, so keyed and its changes so found, if it does not."""
    if name not in TILL_STREAMS:
        return "the suite's till package offers the streams %r, not %s" % (TILL_STREAMS, name)
    if (key or INVOICE_KEY, change or INVOICE_CHANGE) != (INVOICE_KEY, INVOICE_CHANGE):
        return "the stream %s is keyed by %s, its changes found by %s" % (name, INVOICE_KEY, INVOICE_CHANGE)
    return None


def offers_general_stream(name):
    """Why the till package does not offer that general stream, if it does not."""
    return None if name in GENERAL_STREAMS else "the suite's till package offers the general streams %r" % (GENERAL_STREAMS,)


def offers_general_operation(name):
    """Why the till package does not offer that general operation, if it does not."""
    if name in GENERAL_OPERATIONS:
        return None
    return "the suite's till package offers the general operations %r" % (GENERAL_OPERATIONS,)


def offers_no_stream(name):
    """Why the till package offers that stream, if it does."""
    return None if name not in TILL_STREAMS else "the suite's till package offers the stream %s" % name


def offers_operation(name, key=None):
    """Why the till package does not offer that operation, so keyed, if it does not."""
    if name not in TILL_OPERATIONS:
        return "the suite's till package offers the operations %r, not %s" % (TILL_OPERATIONS, name)
    return None if key in (None, PRICE_KEY) else "the operation %s is keyed by %s" % (name, PRICE_KEY)


def lets_set(operation, option):
    """Whether the till package lets a flow set the option, as the words name it, of the operation."""
    return OPTIONS[option] in OVERRIDABLE[operation]


def digest(key):
    """The SHA-256 digest of a key, as the till notes the calls made with it."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class TillSystem:
    """The fake till system: a folder of the scenario's own, which the till package reads and writes."""

    def __init__(self, folder):
        self.folder = folder

    def make(self):
        """The till, as it starts: no invoice, price or stock, accepting the suite's keys, no call answered."""
        self.folder.mkdir(parents=True, exist_ok=True)
        self._write(INVOICES_FILE, [])
        self._write(PRICES_FILE, {})
        self._write(STOCK_FILE, {})
        self._write(KEYS_FILE, list(ACCEPTED_KEYS))

    def _write(self, name, data):
        (self.folder / name).write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _read(self, name):
        return json.loads((self.folder / name).read_text(encoding="utf-8"))

    def holds_invoices(self, numbers, tests=()):
        """The till's invoices: one per number, those in `tests` marked as tests, each changed at its own time."""
        invoices = [
            {INVOICE_KEY: str(number), INVOICE_NUMBER: "INV-%d" % number, INVOICE_CHANGE: "2026-12-01T10:%02d:00+00:00" % at,
             IS_TEST: number in tests, "total": "10.00"}
            for at, number in enumerate(numbers)
        ]  # fmt: skip
        self._write(INVOICES_FILE, invoices)

    def holds_prices(self, prices):
        """The till's prices, by SKU."""
        self._write(PRICES_FILE, prices)

    def prices(self):
        """The prices the till holds, by SKU."""
        return self._read(PRICES_FILE)

    def calls(self):
        """The calls the till answered, in order: each its call and the digest of its key."""
        path = self.folder / CALLS_FILE
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [json.loads(line) for line in lines if line.strip()]

    def calls_with(self, key):
        """The calls the till answered that were made with `key`, in order: each its call's name."""
        return [each[CALL] for each in self.calls() if each[CALL_KEY_DIGEST] == digest(key)]
