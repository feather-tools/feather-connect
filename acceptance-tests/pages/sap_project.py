"""The SAP S4 CPI connector's scenarios' project: the flow package "shop-flows", which reads ERP 1's
products and prices (the simulated SAP S/4HANA, support/simulator.py) through the built-in SAP S4
CPI connector package and the connection "shop-erp" (openspec/changes/connector-sap-s4-cpi).

It builds on the connector-packages scenarios' project (pages/connector_project.py), as the
Postgres connector's does (pages/postgres_project.py): the workspace's
`packages/connectors/fcon-connector-sap-s4-cpi` installed into the flow package's `src` with
`uv pip install --target`, the definitions written by the flow library and recorded with
`fcon catalog record`, and runs on a worker for the flow package's folder.

The flow package declares the dataset "products" (the stream "products") and the dataset "prices"
(the stream "prices"), each read by a flow into memory ("products-in", "prices-in"), both polled
by SAP's change time unless the scenario says otherwise:

- the prices split per store as a table of slices, a row per store reading its own sales area
  (`sales_area="1000/10"`): the hub plans no dataset split by a value it reads (design decision 9);
- the prices pushed by ERP 1 (`fc.Events(secret=fc.Secret(...), signature="hmac-sha256")`, its
  key named in each push), their flow on a schedule for the full comparison;
- the products compared in full on their flow's schedule: a dataset the hub treats as pushed
  (`fc.Events()`, no webhook), since the hub runs `list_all` only for pushed datasets until #164.

The schedule is daily at 03:00, so it never comes round in a scenario: the comparison is a run of
the flow queued by hand, as the scheduler queues it. A pushed or compared dataset runs on the
scenario's own server (its webhook, its scheduler) and a worker started at once, its flow switched
on; ERP 1 is then started pushing to that server's webhook address for the prices, signed with the
secret the operator sets on "shop-erp" (pages/erp_control_api.py WEBHOOK_SECRET).

The connection's read side is set as an operator sets it (`fcon connections set shop-erp
read.base_url ...`, the client secret with `set-secret`), with ERP 1's addresses and client
details, and its condition type when the scenario names one; it is set once the flow package is
recorded, when the first run or test needs it, so that a scenario's later Givens can still shape
the flow package and the simulator's start. What the datasets hold is read from the scenario's
database (support/engine_work.py `stored`, `sealed-by-slice`); their versions and the records each
changed or deleted from `fcon data versions <dataset> --records`. The iFlow archive is built as a
developer builds it, `python -m fcon_connector_sap_s4_cpi.iflow <out.zip>`, with the workspace's
Python.

For the postings (openspec/changes/sap-s4-cpi-writes) the flow package also declares the dataset
"sales", a shop's sales (bills) read from a file the scenario fills in its folder (`sales.jsonl`,
one sale a line: its invoice number, its day, its plant and storage location and its lines, each a
product, a quantity, a unit and the price charged with its condition type), compared in full at each
run, so a sale changed in the file is a changed record. The flow "sales-out" sends it to the
route "sales-orders" (the package's operation "sales_orders") and the route "goods-movements"
(the operation "goods_movements"), each with a route transform mapping a sale to SAP's document in
SAP's names (design decision 1): a sales order (`A_SalesOrder` with its items under `to_Item`, each
priced by `to_PricingElement`) and a goods issue (`A_MaterialDocumentHeader`, goods movement code
03, its items under `to_MaterialDocumentItem` with movement type 251). The connector sets the
reference itself from the sale's key. The write side is set as the operator sets it, like the read
side; a run of "sales-out" is waited for until its deliveries to both routes have ended, the
engine's waits before a delivery's next try skipped as time passing would (its first is a
minute). The scenario's workers then take one task at a time, so a run's sales order is posted
before its goods movement, never at the same moment: ERP 1's "answer lost after posting" loses the
next document made, and a scenario that names the sales order's lost answer must get that one, not
the goods movement's (issue 228). What each delivery answered for each sale is read with `fcon data follow <invoice> --route
<route> --json`; a failed delivery's reason from the scenario's database. Every name, code text
and phrase of the flow package the steps rely on lives here.

The write side may instead be set with ERP 1's addresses only, its client then the read side's
(openspec/changes/write-side-read-client); with a client of its own, another client id and secret
ERP 1 takes, as it takes any; or with ERP 1's base address and another token address, one of the
scenario's own that keeps every call it gets (support/token_address.py), so a step can say it was
never called. The read side is always set first.
"""

import json
import shutil
import subprocess
import time
import tomllib
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from xml.etree import ElementTree

import psycopg
from pages import data_commands as dc
from pages import sap_erp_control_api as api
from pages import sap_erp_program as erp
from pages import shop_webhook as sw
from pages.connector_project import FIRST_VERSION, MODULE, PACKAGE, ConnectorProject
from pages.database_commands import Result
from pages.scheduling import ENVIRONMENT
from pages.workers import DELIVERY_ENDED_STATES as DELIVERY_ENDED
from support import stack
from support.token_address import TokenAddress

SAP_PACKAGE = "fcon-connector-sap-s4-cpi"
SAP_MODULE = "fcon_connector_sap_s4_cpi"
SAP_FOLDER = stack.REPO_ROOT / "packages" / "connectors" / SAP_PACKAGE
IFLOW_BUILDER = SAP_MODULE + ".iflow"  # `python -m` it with the archive's path
CONNECTION = "shop-erp"
READ, WRITE = "read", "write"
# The connection's fields and secret, as `fcon connections` names them (SapS4CpiSettings).
BASE_URL, TOKEN_URL, CLIENT_ID, CONDITION_TYPE = "base_url", "token_url", "client_id", "condition_type"
CLIENT_SECRET = "client-secret"
DEFAULT_CONDITION_TYPE = "PPR0"
WEBHOOK_SECRET = "erp_webhook"  # the secret of "shop-erp" the prices' webhook is signed with
WEBHOOK_SIGNATURE = "hmac-sha256"
SCHEDULE = "0 3 * * *"  # the full comparison's: never comes round in a scenario

PRODUCTS, PRICES = "products", "prices"  # the datasets, named as the streams they read
PRODUCTS_IN, PRICES_IN = "products-in", "prices-in"  # the flows reading them into memory
FLOW_OF = {PRODUCTS: PRODUCTS_IN, PRICES: PRICES_IN}
STORE = "store"  # the table of slices' field: a store's name
PRICES_SALES_AREA = "1000/10"  # the sales area of FG-1001's prices the words name no sales area for

# A product record and a price record (design decision 2).
PRODUCT, DESCRIPTION, BARCODES = "Product", "ProductDescription", "Barcodes"
BARCODE, UNIT = "ProductStandardID", "AlternativeUnit"  # of each of a product's barcodes
SALES_AREAS, SALES_TAXES, TAX_CLASS = "SalesAreas", "SalesTaxes", "TaxClassification"
SALES_ORG, CHANNEL, SALES_STATUS = "SalesOrganization", "DistributionChannel", "ProductSalesStatus"
PRICE_KEY, MATERIAL, PRICE_CONDITION = "PriceKey", "Material", "ConditionType"
SPECIAL_FOR, CUSTOMER = "SpecialFor", "Customer"  # what a special price is for: {"Customer": "4711"}; empty when general
CUSTOMER_PRICE_RECORD = "0000009001"  # the condition record of the customer's price a scenario adds to ERP 1
PRICE_CURSOR = "NumberOfDaysSinceLastChange"  # the field the stream "prices" names as its cursor: SAP's day count
AMOUNT, CURRENCY, VALID_FROM, VALID_TO = "ConditionRateValue", "ConditionCurrency", "ConditionValidityStartDate", "ConditionValidityEndDate"  # fmt: skip

# What the package says (fcon_connector_sap_s4_cpi), as the steps check it.
CPI_REFUSED_ALLOW_LIST = "SAP Integration Suite refused reading the %s, because its allow-list does not let the call through"
SAP_REFUSED = "SAP refused reading the %s"
OLD_IFLOW = "the iFlow is version %s and the package needs %s: import the archive of this package version"
# The archive: each entry point's allow-list, in its parameters (design decision 7).
PARAMETERS_FILE = "parameters.prop"
READ_ALLOW_LIST, WRITE_ALLOW_LIST = "READ_ALLOW_LIST", "WRITE_ALLOW_LIST"
ALLOW_LIST_SEPARATOR = ";"
METADATA = "$metadata"  # SAP's account of what an API holds
PRODUCT_SERVICE, PRICE_SERVICE = erp.PRODUCTS.rsplit("/", 1)[0], erp.PRICES.rsplit("/", 1)[0]
READ_CALLS = {erp.READ_CALL % erp.PRODUCTS, erp.READ_CALL % erp.PRICES, erp.READ_CALL % erp.PRICE_RECORDS,
              erp.READ_CALL % ("%s/%s" % (PRODUCT_SERVICE, METADATA)),
              erp.READ_CALL % ("%s/%s" % (PRICE_SERVICE, METADATA))}  # fmt: skip

POLL_S = 2.0
FOLLOW, ROUTE_FLAG, JSON_FLAG = "follow", "--route", "--json"  # `fcon data follow <key> --route <route> --json`

# The postings (writes' design decisions 1 to 5): the dataset of sales, its flow, its routes, the package's operations.
SALES, SALES_OUT = "sales", "sales-out"
SALES_FILE = "sales.jsonl"  # in the scenario's folder: one sale a line, read afresh at each run
SALE_KEY = "invoice"  # a sale's key: its invoice number, which the connector makes the document's reference
SALE_DAY, SALE_PLANT, SALE_LOCATION, SALE_LINES = "sold_on", "plant", "storage_location", "lines"
LINE_PRODUCT, LINE_QUANTITY, LINE_UNIT, LINE_PRICE, LINE_CONDITION = "product", "quantity", "unit", "price", "condition"
SALES_ORDER_ROUTE, GOODS_MOVEMENT_ROUTE = "sales-orders", "goods-movements"
POSTING_ROUTES = (SALES_ORDER_ROUTE, GOODS_MOVEMENT_ROUTE)
FLOW_OF[SALES] = SALES_OUT
SALES_ORDERS_OPERATION, GOODS_MOVEMENTS_OPERATION = "sales_orders", "goods_movements"
DEFAULT_PRICE = ("349.00", DEFAULT_CONDITION_TYPE)  # what a sale the words give no price for was charged
DEFAULT_PLACE = erp.DEFAULT_PLACE  # where a sale the words place nowhere was sold from: plant 1010, storage location 101A
TEST_ORDER_LINES = [(2, "PC", "FG-1001")]  # the sales order a test posts in ERP 1 as setup
# What the hub's ledger says of a change (`fcon data follow --json`).
FOLLOW_ANSWER, OUTCOME, DEST_ID, REASON = "answer", "outcome", "dest_id", "reason"
APPLIED, REFUSED = "applied", "refused"
POSTINGS_END_WITHIN_S = 120  # after the run: both routes' deliveries, a retry's included

# What the package says of a posting (fcon_connector_sap_s4_cpi), as the steps check it.
POSTING_WHAT = {SALES_ORDER_ROUTE: "posting the sales orders", GOODS_MOVEMENT_ROUTE: "posting the goods movements"}
CPI_REFUSED_POSTING = "SAP Integration Suite refused %s, because its allow-list does not let the call through"
TOKEN_REFUSED_TWICE = "SAP refused the security token for %s, after fetching it again"  # noqa: S105 - a message
POSTED_ALREADY = "posted as sales order %s: change or cancel it in SAP"
REFERENCE_TOO_LONG = "SAP's reference document holds at most 16 characters"  # a goods movement's reference
TWO_FOUND = "SAP holds two sales orders for %s, %s and %s"  # a sale that may have been sent, found twice
NO_SUCH_MATERIAL = "does not exist"  # SAP's message for a material it does not hold, beside the material
# The archive's write entry point: the calls it lets through, and the users each entry point calls SAP as.
POST_CALL = "POST %s"
WRITE_CALLS = {erp.READ_CALL % erp.SALES_ORDERS, POST_CALL % erp.SALES_ORDERS,
               erp.READ_CALL % erp.MATERIAL_DOCUMENTS, POST_CALL % erp.MATERIAL_DOCUMENTS}  # fmt: skip
IFLOW_FILE = "fcon.iflw"  # the iFlow's BPMN2 flow, in the archive
READ_ENTRY_POINT, WRITE_ENTRY_POINT = "Read entry point", "Write entry point"  # its processes, by their names
CREDENTIAL_PROPERTY = "credentialName"  # a receiver's property: the CPI credential it calls SAP with
READ_USER, WRITE_USER = "FCON_S4_READ", "FCON_S4_WRITE"  # the credentials' names the archive starts out with
BPMN = "{http://www.omg.org/spec/BPMN/20100524/MODEL}"

# How the operator sets the write side (openspec/changes/write-side-read-client): with ERP 1's client details, with
# ERP 1's addresses only (its client then the read side's), with a client of its own, or at another token address.
WRITE_IN_FULL, WRITE_ADDRESSES_ONLY, WRITE_OWN_CLIENT, WRITE_OTHER_TOKEN = "in full", "addresses", "own", "other token"
OWN_WRITE_CLIENT = ("fcon-acceptance-write", "any-write-secret")  # ERP 1 takes any client; these say whose call it was
SIGN_IN_SALE = "INV-000009"  # a sale posted as setup, so that the write side has signed in
NEW_READ_CLIENT_SECRET = "any-secret-renewed"  # noqa: S105 - what the operator replaces the read side's with

_FLOW_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "A shop's flows through its ERP: a package of the acceptance suite."
requires-python = ">=3.14"
dependencies = ["fcon-sdk", "%(sap)s"]
"""
_FCON_TOML = "# The contract of the flow library this package is written for.\ncontract = 1\n"
_FLOW_INIT = '"""A shop\'s flows through its ERP: written by the acceptance suite."""\n'
_FLOWS_HEAD = '''"""A shop's flows through its ERP: version %(version)s.

Read through the SAP S4 CPI connector package, by the names of its streams; its sales posted through
the package's operations.
"""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

from fcon_connector_sap_s4_cpi import package as sap
'''
_STREAM = 'sap.stream("%(stream)s", connection="%(connection)s"%(options)s)'
_POLLED = '\n%(variable)s = fc.Dataset("%(dataset)s", source=%(source)s)\n'
_PUSHED = '\n%(variable)s = fc.Dataset("%(dataset)s", source=%(source)s, change=fc.Events(%(webhook)s), allow_empty=True)\n'
_WEBHOOK = 'secret=fc.Secret("%s"), signature="%s"' % (WEBHOOK_SECRET, WEBHOOK_SIGNATURE)
_BY_STORE = ('\nprices = fc.Dataset("%(dataset)s", source=fc.Slices("%(field)s", [\n%(rows)s]), key="%(key)s", '
             'change=fc.Cursor("%(cursor)s", overlap=timedelta(minutes=10)))\n')  # fmt: skip
_STORE_ROW = '    fc.Slice("%(store)s", source=%(source)s),\n'
_FLOW = '%(variable)s_in = fc.Flow("%(flow)s", %(variable)s, to=[MemoryDestination("%(copies)s")]%(schedule)s)\n'
# The sales, read from the scenario's file, and their flow to the two operations, each route mapping a sale to
# SAP's document in SAP's names (design decision 1): the customer's set-up, so the flow's, not the connector's.
_SALES = '''

SALES_FILE = Path(%(file)r)
SALES_AREA = {"SalesOrderType": "OR", "SalesOrganization": "1010", "DistributionChannel": "10",
              "OrganizationDivision": "00", "SoldToParty": "10100001"}


class SalesFile(MemorySource):
    """The sales the scenario wrote to its file, read afresh at each read."""

    def read(self, ctx, pos, partition=None):
        """Every sale of the file, as the memory source reads its own."""
        lines = SALES_FILE.read_text(encoding="utf-8").splitlines() if SALES_FILE.exists() else []
        self.put(*(json.loads(line) for line in lines if line.strip()))
        yield from super().read(ctx, pos, partition)


def _sap_day(day):
    """A day as SAP's OData V2 takes it: "/Date(<ms>)/" at midnight UTC."""
    return "/Date(%%d)/" %% (datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp() * 1000)


def sales_order(sale):
    """The sale as a sales order: its items at the prices charged, each as the condition the till named."""
    items = [{"Material": line["%(product)s"], "RequestedQuantity": str(line["%(quantity)s"]),
              "RequestedQuantityUnit": line["%(unit)s"],
              "to_PricingElement": [{"ConditionType": line["%(condition)s"], "ConditionRateValue": line["%(price)s"],
                                     "ConditionCurrency": "INR"}]}
             for line in sale["%(lines)s"]]
    return {**SALES_AREA, "SalesOrderDate": _sap_day(sale["%(day)s"]), "to_Item": items}


def goods_movement(sale):
    """The sale as a goods issue: its products leaving the storage location they were sold from."""
    items = [{"Material": line["%(product)s"], "Plant": sale["%(plant)s"], "StorageLocation": sale["%(location)s"],
              "GoodsMovementType": "251", "QuantityInEntryUnit": str(line["%(quantity)s"]),
              "EntryUnit": line["%(unit)s"]}
             for line in sale["%(lines)s"]]
    return {"GoodsMovementCode": "03", "PostingDate": _sap_day(sale["%(day)s"]), "to_MaterialDocumentItem": items}


sales = fc.Dataset("%(dataset)s", source=SalesFile(key="%(key)s"), key="%(key)s", change=fc.Full())
sales_out = fc.Flow("%(flow)s", sales, to=[
    fc.Route(sap.operation("%(orders_operation)s", connection="%(connection)s"), name="%(orders_route)s"),
    fc.Route(sap.operation("%(movements_operation)s", connection="%(connection)s"), name="%(movements_route)s"),
])


@sales_out.route("%(orders_route)s").transform
def to_sales_order(change, ctx):
    """Each sale is posted as a sales order."""
    return change if change.op == "delete" else replace(change, record=sales_order(change.record))


@sales_out.route("%(movements_route)s").transform
def to_goods_movement(change, ctx):
    """Each sale's goods leave stock as a goods issue."""
    return change if change.op == "delete" else replace(change, record=goods_movement(change.record))
'''
# "Time passes": the engine's wait before a posting's next try (its first is a minute), skipped.
_TRY_DELIVERIES_NOW = """
    UPDATE fcon.task SET not_before = statement_timestamp()
    WHERE delivery_id = ANY(%(ids)s) AND state = 'queued' AND not_before > statement_timestamp()
"""


def sap_version():
    """The version of the workspace's SAP S4 CPI connector package."""
    return tomllib.loads((SAP_FOLDER / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def _stream(stream, sales_area=None):
    options = ', sales_area="%s"' % sales_area if sales_area else ""
    return _STREAM % {"stream": stream, "connection": CONNECTION, "options": options}


def _flow(dataset, scheduled=False):
    schedule = ', schedule="%s"' % SCHEDULE if scheduled else ""
    return _FLOW % {"variable": dataset, "flow": FLOW_OF[dataset], "copies": dataset + "-copies", "schedule": schedule}


def _latest_by_key(records, key):
    """The records, the latest of each key: what the dataset holds of it, deletes aside."""
    latest = {}
    for record in records:
        latest[str(record.get(key))] = record
    return latest


def amount(record):
    """A price record's amount, as a Decimal."""
    return Decimal(str(record.get(AMOUNT)))


def day(record, field):
    """A record's date field as an ISO day ("2029-12-31"), however it was stored."""
    return str(record.get(field))[:10]


def sales_area(record):
    """A price record's sales area: "1000/10"."""
    return "%s/%s" % (record.get(SALES_ORG), record.get(CHANNEL))


def sale(invoice, lines, price=DEFAULT_PRICE, place=DEFAULT_PLACE):
    """A sale as the dataset of sales holds it, sold today: one line per (quantity, unit, product) of `lines`,
    each charged `price` (amount, condition type), from `place` (plant, storage location)."""
    amount, condition = price
    plant, location = place
    return {SALE_KEY: invoice, SALE_DAY: datetime.now(UTC).date().isoformat(), SALE_PLANT: plant, SALE_LOCATION: location,
            SALE_LINES: [{LINE_PRODUCT: product, LINE_QUANTITY: quantity, LINE_UNIT: unit, LINE_PRICE: amount,
                          LINE_CONDITION: condition} for quantity, unit, product in lines]}  # fmt: skip


class SapProject(ConnectorProject):
    """The scenario's flow package reading ERP 1 through the SAP S4 CPI package: declared, recorded, run, tested."""

    def __init__(self, world, catalog, workers, connections, simulator, server_commands):  # noqa: PLR0913 - the page objects it drives
        super().__init__(world, catalog, workers, connections)
        self.simulator = simulator
        self.server_commands = server_commands
        self.erp_api = api.ErpControlApi(simulator)
        self.sap_installed = False
        self.declared = {PRODUCTS: _POLLED % {"variable": PRODUCTS, "dataset": PRODUCTS, "source": _stream(PRODUCTS)}
                         + _flow(PRODUCTS),
                         PRICES: _POLLED % {"variable": PRICES, "dataset": PRICES, "source": _stream(PRICES)}
                         + _flow(PRICES)}  # fmt: skip
        self.in_use = False  # whether the scenario's words set a side of "shop-erp"
        self.sides = set()  # the sides of "shop-erp" the scenario's words set (the read side when they set none)
        self.write_as = WRITE_IN_FULL  # how the operator sets the write side, when the words set it
        self.other_token = None  # the other token address the write side may be set at (support/token_address.py)
        self.condition_type = None  # the read side's condition type, when the scenario sets one
        self.sales = {}  # {invoice: the sale}: what the scenario's file of sales holds
        self.posting_started_at = None  # when the latest run of the flow that posts the sales was queued
        self.posting_problem = None  # why the latest run that posts the sales or its deliveries did not end
        self.pushed = set()  # the datasets pushed or compared in full: they need the server and a worker
        self.engine_started = False
        self.sides_set = False
        self.runs = []  # (flow, run id) of every run, in order
        self.versions_before = 0  # the products' versions before the latest run
        self.run_problem = None  # why the latest run the steps waited for did not succeed, if it did not

    # -- the flow package -------------------------------------------------------------

    def ensure_installed(self):
        """The SAP S4 CPI connector package installed where the flow's code finds it, unless it is."""
        if not self.sap_installed:
            self._install(SAP_FOLDER, SAP_PACKAGE, sap_version())
            self.sap_installed = True

    def _installed_note(self):
        return "with the SAP S4 CPI connector package %s" % sap_version()

    def _write_flow_package(self):
        names = {"package": PACKAGE, "version": self.version, "sap": SAP_PACKAGE}
        code = self.site / MODULE
        code.mkdir(parents=True, exist_ok=True)
        (self.folder / "pyproject.toml").write_text(_FLOW_PYPROJECT % names, encoding="utf-8")
        (self.folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (code / "__init__.py").write_text(_FLOW_INIT, encoding="utf-8")
        (code / "flows.py").write_text(_FLOWS_HEAD % names + "".join(self.declared.values()), encoding="utf-8")

    # -- what the developer declares, and the operator sets -----------------------------

    def use_read_side(self, condition_type=None):
        """The read side of "shop-erp" is to be set with ERP 1's client details (and that condition type)."""
        self.in_use = True
        self.sides.add(READ)
        self.condition_type = condition_type

    def use_write_side(self, how=WRITE_IN_FULL):
        """The write side of "shop-erp" is to be set with ERP 1's client details, or as `how` says (WRITE_*)."""
        self.in_use = True
        self.sides.add(WRITE)
        self.write_as = how

    def other_token_address(self):
        """A token address of the scenario's own that is not ERP 1's: it answers nothing a sign-in could use, and
        keeps every call it gets, so a step can say it was never called."""
        if self.other_token is None:
            self.other_token = TokenAddress()
        return self.other_token

    def close(self):
        """The scenario's flow package and its folder removed, the other token address stopped."""
        if self.other_token is not None:
            self.other_token.close()
        super().close()

    @property
    def posts_sales(self):
        """Whether the scenario's flow package posts the sales (the flow "sales-out" is declared)."""
        return SALES in self.declared

    def hold_sales(self, *sales):
        """The scenario's file of sales holds these sales (and those it held of other invoices); the flow that posts
        them declared, its routes delivered one after the other (the module's description says why)."""
        if not self.posts_sales:
            self.workers.one_task_at_a_time()
            self.declared[SALES] = _SALES % {
                "file": str(self.scenario_folder / SALES_FILE), "dataset": SALES, "key": SALE_KEY, "flow": SALES_OUT,
                "day": SALE_DAY, "plant": SALE_PLANT, "location": SALE_LOCATION, "lines": SALE_LINES,
                "product": LINE_PRODUCT, "quantity": LINE_QUANTITY, "unit": LINE_UNIT, "price": LINE_PRICE,
                "condition": LINE_CONDITION, "connection": CONNECTION, "orders_operation": SALES_ORDERS_OPERATION,
                "movements_operation": GOODS_MOVEMENTS_OPERATION, "orders_route": SALES_ORDER_ROUTE,
                "movements_route": GOODS_MOVEMENT_ROUTE}  # fmt: skip
        for one in sales:
            self.sales[one[SALE_KEY]] = one
        (self.scenario_folder / SALES_FILE).write_text(
            "".join(json.dumps(one) + "\n" for one in self.sales.values()), encoding="utf-8")  # fmt: skip

    def prices_by_store(self, stores):
        """The prices read one slice per store: {store: its sales area}."""
        rows = "".join(_STORE_ROW % {"store": store, "source": _stream(PRICES, area)} for store, area in stores.items())
        self.declared[PRICES] = _BY_STORE % {"dataset": PRICES, "field": STORE, "rows": rows, "key": PRICE_KEY,
                                         "cursor": PRICE_CURSOR} + _flow(PRICES)

    def prices_pushed(self):
        """The prices pushed by ERP 1 through the hub's webhook, signed; their flow on a schedule, for the comparison."""
        source = _stream(PRICES)
        self.declared[PRICES] = _PUSHED % {"variable": PRICES, "dataset": PRICES, "source": source,
                                           "webhook": _WEBHOOK} + _flow(PRICES, scheduled=True)  # fmt: skip
        self.pushed.add(PRICES)

    def products_compared(self):
        """The products compared in full on their flow's schedule (a pushed dataset no system pushes to)."""
        source = _stream(PRODUCTS)
        self.declared[PRODUCTS] = _PUSHED % {"variable": PRODUCTS, "dataset": PRODUCTS, "source": source,
                                             "webhook": ""} + _flow(PRODUCTS, scheduled=True)  # fmt: skip
        self.pushed.add(PRODUCTS)

    # -- recording, the engine, the read side ---------------------------------------------

    def ensure_ready(self):
        """The flow package recorded; the server, ERP 1 and a worker started for a pushed dataset; the read side set."""
        if not self.recorded:
            self.write_catalog("%s %s" % (PACKAGE, FIRST_VERSION))
        if self.pushed and not self.engine_started:
            self._start_engine()
        if not self.sides_set:
            self._set_sides()

    def _start_engine(self):
        """The scenario's server, ERP 1 pushing the prices to its webhook, the read side, a worker, the flows on."""
        self.server_commands.start(ENVIRONMENT)
        if self.simulator.base_url is not None:
            raise AssertionError("ERP 1 was started before the hub's webhook address was known to it")
        if PRICES in self.pushed:  # ERP 1 pushes the prices to their webhook, signed with the secret set in the hub
            self.erp_api.start(self.world.base_url + sw.HOOKS_PATH % self.full_name(PRICES), alone=False)
            self.connections.has_set_secret(CONNECTION, WEBHOOK_SECRET, api.WEBHOOK_SECRET)
        self._set_sides()
        version = self.recorded[-1]
        self.workers.folders[(PACKAGE, version)] = self.folder
        self.workers.latest[PACKAGE] = version
        why = self.workers.running((PACKAGE, version))  # started, and seen hosting the version
        if why:
            raise AssertionError(why)
        for dataset in self.pushed:
            result = self.catalog.set(self.full_name(FLOW_OF[dataset]), "switch", "on")
            if not result.ended_well():
                raise AssertionError("the flow %s was not switched on: %r" % (FLOW_OF[dataset], result))
        self.engine_started = True

    def _set_sides(self):
        """As the operator: each side of "shop-erp" the scenario names (the read side when it names none) set to
        ERP 1's addresses and client details."""
        address = self.simulator.start()
        for side in sorted(self.sides or {READ}):  # the read side first: the write side may use its client
            settings, client_secret = self._side_values(side, address)
            for setting, value in settings.items():  # the token address before the secret, which is kept for it
                self.connections.has_set_side_setting(CONNECTION, side, setting, value)
            if client_secret is not None:
                self.connections.has_set_side_secret(CONNECTION, side, CLIENT_SECRET, client_secret)
        self.sides_set = True

    def _side_values(self, side, address):
        """The settings the operator sets on the side, in order, and its client secret (None: the operator sets none)."""
        base_url, token_url = address + erp.ADDRESS, address + erp.TOKEN_PATH
        if side == READ:
            settings = {BASE_URL: base_url, TOKEN_URL: token_url, CLIENT_ID: erp.CLIENT_ID}
            if self.condition_type is not None:
                settings[CONDITION_TYPE] = self.condition_type
            return settings, erp.CLIENT_SECRET
        if self.write_as == WRITE_ADDRESSES_ONLY:
            return {BASE_URL: base_url, TOKEN_URL: token_url}, None
        if self.write_as == WRITE_OTHER_TOKEN:
            return {BASE_URL: base_url, TOKEN_URL: self.other_token_address().address()}, None
        client_id, client_secret = OWN_WRITE_CLIENT if self.write_as == WRITE_OWN_CLIENT else (
            erp.CLIENT_ID, erp.CLIENT_SECRET)  # fmt: skip
        return {BASE_URL: base_url, TOKEN_URL: token_url, CLIENT_ID: client_id}, client_secret

    def replace_read_client_secret(self, reason):
        """The operator replaces the read side's client secret (with one ERP 1 takes, as it takes any)."""
        self.ensure_ready()
        result = self.connections.set_side_secret(CONNECTION, READ, CLIENT_SECRET, NEW_READ_CLIENT_SECRET, reason)
        if not result.ended_well():
            raise AssertionError("replacing the read side's client secret did not work: %r" % result)

    @staticmethod
    def is_connection(name):
        """Whether a connection the words name is ERP 1's, read through the SAP S4 CPI package."""
        return name == CONNECTION

    def test(self):
        """The operator tests the connection "shop-erp" with the flow package's code."""
        self.ensure_ready()
        return self.connections.test(CONNECTION, folder=self.folder)

    # -- runs ---------------------------------------------------------------------------

    def queue(self, dataset):
        """A run of the flow reading the dataset, queued (a worker for the flow package started unless one runs): its id."""
        self.ensure_ready()
        self.versions_before = len(self.versions(dataset)) if self.runs else 0  # for what the next run changed
        flow = FLOW_OF[dataset]
        if self.workers.is_running():
            run_id = self.workers.queue_project_flow(self.folder, PACKAGE, flow, self.recorded[-1])
        else:
            run_id = self.workers.run_project_flow(self.folder, PACKAGE, flow, self.recorded[-1])
        self.runs.append((flow, run_id))
        return run_id

    def run(self, dataset):
        """A run of the flow reading the dataset, to its successful end."""
        why = self.workers.run_succeeded(self.queue(dataset))
        if why:
            raise AssertionError(why)

    def run_to_end(self, dataset):
        """A run of the flow reading the dataset, waited for until it ends; why it did not succeed is kept for the
        steps that read what it stored (a scenario's run may be meant to fail)."""
        self.run_problem = self.workers.run_succeeded(self.queue(dataset))

    def read_failed_saying(self, *texts):
        """Why the latest run did not fail, a task of it saying every one of `texts`, if it did not."""
        return self.workers.run_failed_saying(self.runs[-1][1], *texts)

    # -- the postings ---------------------------------------------------------------------

    def post_sales(self):
        """A run of the flow that posts the sales, waited for until it and its deliveries to both routes have ended;
        why it or they did not end is kept for the steps that read what the deliveries said."""
        self.ensure_ready()  # recorded, so the scenario's database exists
        before = {route: len(self._deliveries(route)) for route in POSTING_ROUTES}
        self.posting_started_at = datetime.now(UTC)
        self.posting_problem = self.workers.run_succeeded(self.queue(SALES)) or self._postings_ended(before)

    def _deliveries(self, route):
        return self.workers.deliveries_of(self.full_name(route))

    def _postings_ended(self, before):
        """Why the routes' deliveries made after the first `before` of each did not all end, if they did not; the
        engine's waits before their next tries skipped meanwhile."""
        deadline = time.monotonic() + POSTINGS_END_WITHIN_S
        while True:
            made = {route: self._deliveries(route)[before[route]:] for route in POSTING_ROUTES}
            every = [each for deliveries in made.values() for each in deliveries]
            if all(made.values()) and all(each["state"] in DELIVERY_ENDED for each in every):
                return None
            if time.monotonic() > deadline:
                return "the deliveries of the run that posts the sales did not end within %d s: %r\n%s" % (
                    POSTINGS_END_WITHIN_S, made, self.workers.output()[-3000:])  # fmt: skip
            ids = [each["id"] for each in every]
            with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
                connection.execute(_TRY_DELIVERIES_NOW, {"ids": ids})
            time.sleep(POLL_S)

    def answered(self, invoice, route=SALES_ORDER_ROUTE):
        """What the route's latest delivery of the sale answered for it: {"outcome", "dest_id", "reason"}."""
        result = self._fcon([dc.DATA, FOLLOW, invoice, ROUTE_FLAG, self.full_name(route), JSON_FLAG])
        if not result.ended_well():
            raise AssertionError("`fcon data follow` did not end well: %r" % result)
        answer = json.loads(result.output).get(FOLLOW_ANSWER)
        if answer is None:
            raise AssertionError("the route %s answered nothing for %s; %s" % (route, invoice, self.posting_problem))
        return answer

    def posted_as(self, invoice, number):
        """Why the sales orders' delivery did not say the sale was posted as sales order `number`, if it did not."""
        answer = self.answered(invoice)
        if (answer.get(OUTCOME), answer.get(DEST_ID)) != (APPLIED, number):
            return "expected %s posted as sales order %s, the delivery answered %r; %s" % (
                invoice, number, answer, self.posting_problem)  # fmt: skip
        return None

    def refused_saying(self, invoice, texts, route=SALES_ORDER_ROUTE):
        """Why the route's delivery did not refuse the sale saying every one of `texts`, if it did not."""
        answer = self.answered(invoice, route)
        reason = answer.get(REASON) or ""
        if answer.get(OUTCOME) != REFUSED or not all(text in reason for text in texts):
            return "expected %s refused, saying %r; the delivery answered %r" % (invoice, texts, answer)
        return None

    def posting_failed_saying(self, *texts, route=SALES_ORDER_ROUTE):
        """Why no delivery of the route ended failed, saying every one of `texts`, if none did."""
        return self.workers.route_delivery_failed_saying(self.full_name(route), *texts)

    # -- what the datasets hold -----------------------------------------------------------

    def stored(self, dataset):
        """The records the dataset's sealed versions hold, version by version; fails when the latest run failed."""
        if self.run_problem is not None:
            raise AssertionError(self.run_problem)
        asked = {"package": PACKAGE, "dataset": dataset, "state": "sealed"}
        return self.workers.engine_work("stored", asked)["records"]

    def products(self):
        """{product number: its latest record} of the products."""
        return _latest_by_key(self.stored(PRODUCTS), PRODUCT)

    def prices(self):
        """{price key: its latest record} of the prices."""
        return _latest_by_key(self.stored(PRICES), PRICE_KEY)

    def prices_by_slice(self):
        """{store: {price key: its latest record}} of the prices read one slice per store."""
        asked = {"package": PACKAGE, "dataset": PRICES, "field": STORE}
        slices = self.workers.engine_work("sealed-by-slice", asked)["slices"]
        return {store: _latest_by_key(records, PRICE_KEY) for store, records in slices.items()}

    def price_within(self, key, wanted, seconds):
        """Why the prices did not come to hold the price `key` at the amount `wanted` within `seconds`, if not."""
        deadline = time.monotonic() + seconds
        while True:
            held = self.prices().get(key)
            if held is not None and amount(held) == Decimal(wanted):
                return None
            if time.monotonic() > deadline:
                return "the prices did not come to hold %s at %s within %d s; they hold %r\n%s" % (
                    key, wanted, seconds, held, self.workers.output()[-3000:])  # fmt: skip
            time.sleep(POLL_S)

    def deleted_within(self, dataset, key, seconds):
        """Why the dataset did not come to delete the record `key` within `seconds`, if it did not."""
        deadline = time.monotonic() + seconds
        while True:
            if (key, "deleted") in [record for version in self.versions(dataset) for record in version.records]:
                return None
            if time.monotonic() > deadline:
                return "%s was not deleted from %s within %d s; its versions: %r\n%s" % (
                    key, dataset, seconds, self.versions(dataset), self.workers.output()[-3000:])  # fmt: skip
            time.sleep(POLL_S)

    def versions(self, dataset):
        """The dataset's sealed versions, every slice's, oldest commit first, with what each changed and deleted."""
        result = self._fcon([dc.DATA, dc.VERSIONS, self.full_name(dataset), dc.RECORDS_FLAG])
        if not result.ended_well():
            raise AssertionError("`fcon data versions` did not end well: %r" % result)
        versions = []
        for line in result.output.splitlines():
            if version := dc.VERSION_LINE.match(line):
                number, commit, kind, *counts = version.groups()
                versions.append(dc.Version(int(number), int(commit), kind, tuple(int(n) for n in counts)))
            elif (record := dc.RECORD_LINE.match(line)) and versions:
                versions[-1].records.append(record.groups())
        return sorted(versions, key=lambda version: version.commit)

    def new_versions(self, dataset):
        """The dataset's versions the latest run sealed."""
        return self.versions(dataset)[self.versions_before:]

    def _fcon(self, arguments):
        """An `fcon` command on the scenario's database, as the developer runs it."""
        settings = {"FCON_DATABASE_URL": self.world.scenario_database, **dc.PIPE_ENCODING}
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon(arguments, settings))
        self.world.screen.command("fcon " + " ".join(arguments), out + err, code)
        return Result(" ".join(arguments), code, out, err, timed_out)

    # -- the iFlow archive ------------------------------------------------------------------

    def build_iflow(self):
        """The developer builds the iFlow archive: `python -m fcon_connector_sap_s4_cpi.iflow <out.zip>`. Its path."""
        archive = self.scenario_folder / "fcon-iflow.zip"
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", "-m", IFLOW_BUILDER,
                   str(archive)]  # fmt: skip
        done = subprocess.run(  # noqa: S603 - our own uv, the package's own module
            command, cwd=str(self.scenario_folder), env=stack.fcon_environment({"PYTHONIOENCODING": "utf-8"}),
            capture_output=True, text=True, encoding="utf-8", timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip
        self.world.screen.command("python -m %s %s" % (IFLOW_BUILDER, archive.name), done.stdout + done.stderr,
                                  done.returncode)  # fmt: skip
        if done.returncode != 0 or not archive.exists():
            raise AssertionError("the iFlow archive was not built: exit %s\n%s%s" % (done.returncode, done.stdout,
                                                                                    done.stderr))  # fmt: skip
        return archive

    @staticmethod
    def users(archive):
        """{entry point's process name: the CPI credential its call to SAP names}, as the archive starts out."""
        with zipfile.ZipFile(archive) as opened:
            flows = [name for name in opened.namelist() if name.rsplit("/", 1)[-1] == IFLOW_FILE]
            parameters = [name for name in opened.namelist() if name.rsplit("/", 1)[-1] == PARAMETERS_FILE]
            if len(flows) != 1 or len(parameters) != 1:
                raise AssertionError("expected one %s and one %s in the archive, it holds %r" % (
                    IFLOW_FILE, PARAMETERS_FILE, opened.namelist()))  # fmt: skip
            flow = ElementTree.fromstring(opened.read(flows[0]))  # noqa: S314 - the package's own archive, just built
            values = _properties(opened.read(parameters[0]).decode("iso-8859-1"))
        return {name: values.get(placeholder.strip("{} "), placeholder)
                for name, placeholder in _credentials(flow).items()}  # fmt: skip

    @staticmethod
    def allow_lists(archive):
        """{entry point's parameter: set of the calls it lets through}, from the archive's parameters file."""
        with zipfile.ZipFile(archive) as opened:
            names = [name for name in opened.namelist() if name.rsplit("/", 1)[-1] == PARAMETERS_FILE]
            if len(names) != 1:
                raise AssertionError("expected one %s in the archive, it holds %r" % (PARAMETERS_FILE, opened.namelist()))
            text = opened.read(names[0]).decode("utf-8")
        values = _properties(text)
        return {name: {call.strip() for call in values.get(name, "").split(ALLOW_LIST_SEPARATOR) if call.strip()}
                for name in (READ_ALLOW_LIST, WRITE_ALLOW_LIST)}  # fmt: skip


def _properties(text):
    """{name: value} of a Java properties file's lines."""
    values = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith(("#", "!")) and "=" in line:
            name, _, value = line.partition("=")
            values[name.strip()] = _unescaped(value.strip())
    return values


def _credentials(flow):
    """{entry point's process name: the credential placeholder ("{{S4_CREDENTIAL}}") of the receiver its call to SAP
    goes through}: each process's service task, the message flow leaving it, that flow's `credentialName`."""
    processes = {each.get("id"): each.get("name") for each in flow.iter(BPMN + "process")}
    tasks = {task.get("id"): processes[process.get("id")]
             for process in flow.iter(BPMN + "process") for task in process.iter(BPMN + "serviceTask")}  # fmt: skip
    found = {}
    for message_flow in flow.iter(BPMN + "messageFlow"):
        if message_flow.get("sourceRef") in tasks:
            for prop in message_flow.iter():
                if prop.tag.endswith("property") and (prop.findtext("key") or "") == CREDENTIAL_PROPERTY:
                    found[tasks[message_flow.get("sourceRef")]] = prop.findtext("value") or ""
    return found


def _unescaped(value):
    """A Java properties value with its backslash escapes undone ("\\:" is ":")."""
    out, escaped = [], False
    for char in value:
        if escaped or char != "\\":
            out.append(char)
            escaped = False
        else:
            escaped = True
    return "".join(out)
