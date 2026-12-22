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
Python. Every name, code text and phrase of the flow package the steps rely on lives here.
"""

import shutil
import subprocess
import time
import tomllib
import zipfile
from decimal import Decimal

from pages import data_commands as dc
from pages import erp_control_api as api
from pages import erp_program as erp
from pages import shop_webhook as sw
from pages.connector_project import FIRST_VERSION, MODULE, PACKAGE, ConnectorProject
from pages.database_commands import Result
from pages.scheduling import ENVIRONMENT
from support import stack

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

Read through the SAP S4 CPI connector package, by the names of its streams.
"""

from datetime import timedelta

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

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
        self.in_use = False  # whether the scenario's words set the read side of "shop-erp"
        self.condition_type = None  # the read side's condition type, when the scenario sets one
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
        self.condition_type = condition_type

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
            self._set_read_side()

    def _start_engine(self):
        """The scenario's server, ERP 1 pushing the prices to its webhook, the read side, a worker, the flows on."""
        self.server_commands.start(ENVIRONMENT)
        if self.simulator.base_url is not None:
            raise AssertionError("ERP 1 was started before the hub's webhook address was known to it")
        if PRICES in self.pushed:  # ERP 1 pushes the prices to their webhook, signed with the secret set in the hub
            self.erp_api.start(self.world.base_url + sw.HOOKS_PATH % self.full_name(PRICES), alone=False)
            self.connections.has_set_secret(CONNECTION, WEBHOOK_SECRET, api.WEBHOOK_SECRET)
        self._set_read_side()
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

    def _set_read_side(self):
        """As the operator: the read side of "shop-erp" set to ERP 1's addresses and client details."""
        address = self.simulator.start()
        settings = {BASE_URL: address + erp.ADDRESS, TOKEN_URL: address + erp.TOKEN_PATH, CLIENT_ID: erp.CLIENT_ID}
        if self.condition_type is not None:
            settings[CONDITION_TYPE] = self.condition_type
        for setting, value in settings.items():
            self.connections.has_set_side_setting(CONNECTION, READ, setting, value)
        self.connections.has_set_side_secret(CONNECTION, READ, CLIENT_SECRET, erp.CLIENT_SECRET)
        self.sides_set = True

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
    def allow_lists(archive):
        """{entry point's parameter: set of the calls it lets through}, from the archive's parameters file."""
        with zipfile.ZipFile(archive) as opened:
            names = [name for name in opened.namelist() if name.rsplit("/", 1)[-1] == PARAMETERS_FILE]
            if len(names) != 1:
                raise AssertionError("expected one %s in the archive, it holds %r" % (PARAMETERS_FILE, opened.namelist()))
            text = opened.read(names[0]).decode("utf-8")
        values = {}
        for line in text.splitlines():
            if line.strip() and not line.lstrip().startswith(("#", "!")) and "=" in line:
                name, _, value = line.partition("=")
                values[name.strip()] = _unescaped(value.strip())
        return {name: {call.strip() for call in values.get(name, "").split(ALLOW_LIST_SEPARATOR) if call.strip()}
                for name in (READ_ALLOW_LIST, WRITE_ALLOW_LIST)}  # fmt: skip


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
