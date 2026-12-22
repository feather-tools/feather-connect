"""The connector-packages scenarios' project: the flow package "shop-flows",
which binds the till connector package and the customer's own loyalty
connector package (pages/connector_packages.py), installed, recorded and run.

This page object writes, into a folder of the scenario's own, the till the till
package talks to (`till/`), each connector package's folder, and `shop-flows/`,
laid out as `fcon new` lays out a project, whose `src/shop_flows/flows.py`
holds what the scenario's words say the developer declared.

The connector packages are installed with `uv pip install --target` into the
flow package's `src`, the one folder a worker's package host imports from (the
product installs no package into a host yet, #64), so the flow library finds
them as installed distributions: their versions and entry points. The flow
library writes the package version's definitions from its code
(`fcon_sdk.write_catalog`, run by a script with the workspace's Python), and
`fcon catalog record` records them through the catalog's page object on the
scenario's own database. What the recorded catalog holds for a dataset or a
route is read from that database (`fcon.catalog_definition`): no command shows a
definition yet. "Loading the flow" is the flow library importing the package's
code (`fcon_sdk.import_declarations`), as the catalog writer, `fcon check` and
a package host do; a refusal comes back as its code, message and fix.

A flow that reads runs on a worker for the flow package's folder
(pages/workers.py), the till connection's read side given a key the till
accepts first (`fcon connections set-secret`, through the connections' page
object, which names a side's secret as the server keeps it, `read.api-key`,
design decision 4); what the read stored is read back through
support/engine_work.py.

The connections scenarios use one version of the flow package
(`ensure_recorded`): the dataset "invoices" reading the till's stream and the
flow "invoices-in" copying it into memory; the dataset "price-list", read from
the flow's own code (not from the till), and the flow "prices-to-till" sending
it through the till's operation "prices". The till connection's sides are set
through the connections' page object, and the connection is tested with
`fcon connections test --package <the flow package's folder>`. Whether the till
was called, and with which side's key, is read from the calls it noted.

The till's general stream "report" is read by the dataset "daily-takings" for
the report, key and change column the words give, and its general operation
"sheet" written by the flow "takings-out" for the sheet and key they give; what
the flow named is read back from the catalog's `described` of the source or
destination, beside its binding.

Every name, code text and phrase of the flow package and the recorded catalog
that the steps rely on lives here.
"""

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import psycopg

from pages.connector_packages import (
    INVOICE_KEY,
    INVOICES,
    IS_TEST,
    LOYALTY_CONNECTION,
    LOYALTY_MODULE,
    LOYALTY_PACKAGE,
    LOYALTY_VERSION,
    MEMBERS,
    OPTIONS,
    OVERRIDABLE,
    PRICES,
    PRICE_KEY,
    READ_KEY,
    REPORT,
    SHARED_KEY,
    SHEET,
    STARTING_PRICES,
    TILL_CONNECTION,
    TILL_FOLDER,
    TILL_MODULE,
    TILL_PACKAGE,
    TILL_SECRET,
    TILL_VERSION,
    TILL_VERSIONS,
    WRITE_KEY,
    TillSystem,
    loyalty_code,
    till_code,
    write_connector,
)
from support import stack

# -- the flow package ---------------------------------------------------------------

PACKAGE = "shop-flows"
MODULE = "shop_flows"
FIRST_VERSION = "1.0"
REFUNDS = "refunds"  # the flow's own stream on the till's connection
REFUND_KEY = "refund_id"
PRICES_FLOW = "prices-out"
INVOICES_FLOW = "invoices-in"  # reads the invoices, built on the till's stream, into a copy of the flow's own
INVOICE_COPIES = "invoice-copies"
PRICE_LIST = "price-list"  # the flow's own prices, read from its code, not from the till
PRICES_TO_TILL = "prices-to-till"  # sends the price list through the till's operation "prices"
DAILY_TAKINGS = "daily-takings"  # reads the till's general stream "report"
TAKINGS_FLOW = "takings-out"  # sends the daily takings through the till's general operation "sheet"
# What the daily takings are read by when a scenario declares them only to send them on.
TAKINGS_REPORT, TAKINGS_KEY, TAKINGS_CHANGE = "takings", "day", "closed_at"

# How the binding of a bound source or destination is kept in the catalog (fcon_sdk.catalog).
BINDING = "binding"
BOUND_PACKAGE, BOUND_VERSION, OWN, BASED_ON = "package", "version", "own", "based_on"
BOUND_STREAM, BOUND_OPERATION = "stream", "operation"
CONNECTION = "connection"
SOURCE, DESTINATION = "source", "destination"
KEY, CHANGE, CHANGE_FIELD = "key", "change", "field"
DESCRIBED = "described"  # what a source or destination says of itself: for a general one, what the flow named

# A connection's sides, and the reason a scenario's setup gives for setting one.
READ, WRITE = "read", "write"
SETUP_REASON = "set up by the acceptance suite"

_DEFINITION = """
SELECT d.definition
FROM fcon.catalog_definition d
JOIN fcon.package_version v ON v.tenant_id = d.tenant_id AND v.id = d.package_version_id
WHERE v.package = %(package)s AND v.version = %(version)s AND d.name = %(name)s
"""

_FLOW_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "A shop's flows through its till and its loyalty system: a package of the acceptance suite."
requires-python = ">=3.14"
dependencies = ["fcon-sdk", "%(till)s", "%(loyalty)s"]
"""

_FCON_TOML = "# The contract of the flow library this package is written for.\ncontract = 1\n"
_FLOW_INIT = '"""A shop\'s flows through its till and its loyalty system: written by the acceptance suite."""\n'

_FLOWS_HEAD = '''"""A shop's flows through its till and its loyalty system: version %(version)s.

Uses the till connector package and the customer's own loyalty connector package by the names
of their streams and operations.
"""

import fcon_sdk as fc
from fcon_sdk.kit import Stream
from fcon_sdk.testing import MemoryDestination

from %(till)s import Invoices
from %(till)s import package as till
from %(loyalty)s import package as loyalty
'''

# What the developer declares, by what the scenario's words say.
_INVOICES = '\ninvoices = fc.Dataset("%(invoices)s", source=till.stream("%(invoices)s", connection="%(connection)s")%(key)s)\n'
_PRICES_ROUTE = ('\nprices_out = fc.Flow("%(flow)s", invoices, to=[till.operation("%(prices)s", connection="%(connection)s"'
                 '%(options)s)])\n')  # fmt: skip
_REFUNDS = '''

class Refunds(fc.Source):
    """The till's refunds: the flow's own read, which the till package does not offer."""

    def read(self, ctx, pos, partition=None):
        """No refund: the scenarios only declare this read."""
        yield fc.Block(last=True)


refunds = fc.Dataset(
    "%(refunds)s",
    source=till.own_stream(Stream("%(refunds)s", Refunds, key="%(refund_key)s", change=fc.Full()), connection="%(connection)s"),
)
'''
_LIVE_INVOICES = '''

class LiveInvoices(Invoices):
    """The till's invoices without its test invoices: the flow's own, built on the till package's."""

    def read(self, ctx, pos, partition=None):
        """The till package's read, each block without the invoices the till marks as tests."""
        for block in super().read(ctx, pos, partition):
            kept = [each for each in block.records if not each.get("%(is_test)s")]
            yield fc.Block(kept, cursor=block.cursor, deletes=block.deletes, last=block.last)


invoices = fc.Dataset(
    "%(invoices)s",
    source=till.own_stream(Stream("%(invoices)s", LiveInvoices, based_on="%(invoices)s"), connection="%(connection)s"),
)
invoices_in = fc.Flow("%(flow)s", invoices, to=[MemoryDestination("%(copies)s")])
'''
_DAILY_TAKINGS = ('\ndaily_takings = fc.Dataset("%(dataset)s", source=till.stream("%(report)s", connection="%(connection)s"'
                  '%(options)s))\n')  # fmt: skip
_TAKINGS_OUT = ('\ntakings_out = fc.Flow("%(flow)s", daily_takings, to=[till.operation("%(sheet)s", connection="%(connection)s"'
                '%(options)s)])\n')  # fmt: skip
_MEMBERS = '\nmembers = fc.Dataset("%(members)s", source=loyalty.stream("%(members)s", connection="%(connection)s"))\n'
_INVOICES_COPIED = '\ninvoices_in = fc.Flow("%(flow)s", invoices, to=[MemoryDestination("%(copies)s")])\n'
_PRICE_LIST = '''

class PriceList(fc.Source):
    """The shop's own price list, written in the flow's code: one price."""

    def read(self, ctx, pos, partition=None):
        """The one price, in one block."""
        yield fc.Block([{"%(price_key)s": "SKU-2", "price": "7.25"}], last=True)


price_list = fc.Dataset("%(price_list)s", source=PriceList(), key="%(price_key)s", change=fc.Full())
prices_to_till = fc.Flow("%(flow)s", price_list, to=[till.operation("%(prices)s", connection="%(connection)s")])
'''

# The flow library's side, run with the workspace's Python: write the definitions, or only load the code.
_LIBRARY_SCRIPT = """
import json
import sys

import fcon_sdk as fc

what, module = sys.argv[1], sys.argv[2]
try:
    declared = fc.import_declarations(module)
    if what == "catalog":
        path, package, version = sys.argv[3:6]
        fc.write_catalog(path, declared, package=package, version=version)
    print(json.dumps({"ok": True}))
except fc.FlowCodeError as err:
    print(json.dumps({"ok": False, "error": {"code": err.code, "where": err.where, "message": err.message,
                                             "fix": err.fix}}))
    sys.exit(1)
"""
LOAD, CATALOG = "load", "catalog"

# What the flow library says of an option the package does not let a flow set, and of one a general part needs.
NEEDS_OPTION = "needs-option"
NEEDS_FROM_THE_FLOW = "the %s %s needs a %s from the flow"
NOT_SETTABLE = "option-not-overridable"
DOES_NOT_LET = "the operation %s does not let a flow set %s"
CAN_SET = "A flow can set: %s."


class LibraryAnswer:
    """What one run of the flow library's script printed, and how it ended."""

    def __init__(self, what, exit_code, out, err):
        self.what = what
        self.exit_code = exit_code
        self.out = out
        self.err = err
        lines = out.strip().splitlines()
        try:
            self.answer = json.loads(lines[-1]) if lines else {}
        except ValueError:
            self.answer = {}

    def ended_well(self):
        return self.exit_code == 0 and self.answer.get("ok") is True

    def refusal(self):
        """The refusal's code, message and fix, or None when the library refused nothing."""
        return None if self.answer.get("ok", True) else self.answer.get("error")

    def __repr__(self):
        return "flow library %s: exit %s\n%s%s" % (self.what, self.exit_code, self.out, self.err)


class ConnectorProject:
    """The scenario's connector packages, its till, and its flow package: written, installed, recorded and run."""

    def __init__(self, world, catalog, workers, connections):
        self.world = world
        self.catalog = catalog
        self.workers = workers
        self.connections = connections
        self._parent = None
        self._till = None
        self.till_version = None  # the till package's version installed
        self.loyalty_installed = False
        self.version = FIRST_VERSION  # the flow package's version written next
        self.declared = {}  # what the developer declared, by its variable in the flows module
        self.installed_fingerprint = None  # the till package's installed files when it was installed
        self.library_answer = None  # the latest run of the flow library
        self.recorded = []  # the flow package's versions recorded, in order
        self.read_side_set = False
        self.prices_before = None  # what the till held before the scenario's test
        self.latest_dataset = INVOICES  # the dataset the developer declared last

    # -- the scenario's folder ---------------------------------------------------------

    @property
    def scenario_folder(self):
        if self._parent is None:
            self._parent = Path(tempfile.mkdtemp(prefix="fcon-connector-packages-"))
        return self._parent

    @property
    def folder(self):
        """The flow package's folder: a worker runs on it."""
        return self.scenario_folder / PACKAGE

    @property
    def site(self):
        """Where the connector packages are installed: the flow package's `src`, which a package host imports from."""
        return self.folder / "src"

    @property
    def till(self):
        """The fake till system, made the first time it is asked for."""
        if self._till is None:
            self._till = TillSystem(self.scenario_folder / TILL_FOLDER)
            self._till.make()
        return self._till

    def close(self):
        if self._parent is not None:
            shutil.rmtree(self._parent, ignore_errors=True)

    @staticmethod
    def full_name(local):
        """A name of the flow package, as the catalog keeps it: "shop-flows.invoices"."""
        return "%s.%s" % (PACKAGE, local)

    # -- the connector packages ---------------------------------------------------------

    def _install(self, folder, package, version):
        """`uv pip install --target <src> --no-deps <folder>`: the package installed where the flow's code finds it."""
        self.site.mkdir(parents=True, exist_ok=True)
        command = [shutil.which("uv") or "uv", "pip", "install", "--quiet", "--no-deps", "--python", "3.14",
                   "--target", str(self.site), str(folder)]  # fmt: skip
        done = subprocess.run(  # noqa: S603 - our own uv, our own package
            command, cwd=str(self.scenario_folder), env=stack.fcon_environment({}), capture_output=True, text=True,
            encoding="utf-8", timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip
        self.world.screen.command("uv pip install %s==%s" % (package, version), done.stdout + done.stderr,
                                  done.returncode)  # fmt: skip
        if done.returncode != 0:
            raise AssertionError("%s %s was not installed:\n%s%s" % (package, version, done.stdout, done.stderr))

    def install_till(self, version=TILL_VERSION):
        """The till connector package at `version`, written and installed; any other version installed is replaced."""
        if version not in TILL_VERSIONS:
            raise AssertionError("the suite's till package has the versions %r, not %s" % (TILL_VERSIONS, version))
        code = till_code(version, self.till.folder)
        folder = write_connector(self.scenario_folder, TILL_PACKAGE, TILL_MODULE, version, code, "till")
        self._install(folder, TILL_PACKAGE, version)
        self.till_version = version
        self.installed_fingerprint = self.till_fingerprint()

    def install_loyalty(self):
        """The customer's own loyalty connector package, written and installed."""
        folder = write_connector(self.scenario_folder, LOYALTY_PACKAGE, LOYALTY_MODULE, LOYALTY_VERSION, loyalty_code(),
                                 "loyalty")  # fmt: skip
        self._install(folder, LOYALTY_PACKAGE, LOYALTY_VERSION)
        self.loyalty_installed = True

    def ensure_installed(self):
        """Both connector packages installed, the till at its first version, unless the scenario installed them."""
        if self.till_version is None:
            self.install_till()
        if not self.loyalty_installed:
            self.install_loyalty()

    def till_fingerprint(self):
        """The SHA-256 of each file the till package installed, by its path; byte code the imports write left out."""
        roots = [self.site / TILL_MODULE, *self.site.glob("%s-*.dist-info" % TILL_MODULE)]
        files = [path for root in roots for path in sorted(root.rglob("*")) if path.is_file()]
        return {
            str(path.relative_to(self.site)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files
            if "__pycache__" not in path.parts
        }

    def till_unchanged(self):
        """Why the till package's installed files differ from when it was installed, if they do."""
        now = self.till_fingerprint()
        if now == self.installed_fingerprint:
            return None
        changed = sorted(set(now.items()) ^ set(self.installed_fingerprint.items()))
        return "the installed till connector package changed: %r" % (changed,)

    # -- what the developer declares ----------------------------------------------------

    def _names(self, **more):
        return {"invoices": INVOICES, "connection": TILL_CONNECTION, **more}

    def declare_invoices(self, key=None):
        """The dataset "invoices" reading the till's stream "invoices", keyed by `key` when the words give one."""
        given = ', key="%s"' % key if key else ""
        self.declared["invoices"] = _INVOICES % self._names(key=given)

    def send_invoices_to_prices(self, options=None):
        """A flow sending the dataset "invoices" to the till's operation "prices", with the options the words name."""
        if "invoices" not in self.declared:
            self.declare_invoices()
        given = "".join(", %s=%r" % (OPTIONS[name], value) for name, value in (options or {}).items())
        self.declared["prices_out"] = _PRICES_ROUTE % self._names(flow=PRICES_FLOW, prices=PRICES, options=given)

    def add_own_refunds(self):
        """The flow's own stream "refunds", on the till's connection, and the dataset reading it."""
        self.declared["refunds"] = _REFUNDS % self._names(refunds=REFUNDS, refund_key=REFUND_KEY)

    def build_on_invoices_skipping_tests(self):
        """The flow's own stream "invoices", built on the till's, skipping test invoices; and a flow reading it."""
        names = self._names(is_test=IS_TEST, flow=INVOICES_FLOW, copies=INVOICE_COPIES)
        self.declared["invoices"] = _LIVE_INVOICES % names

    @staticmethod
    def _options(**given):
        """The options a flow binds a general part with, in the code's words: ', report="takings", key="day"'."""
        return "".join(", %s=%r" % (name, value) for name, value in given.items() if value is not None)

    def declare_daily_takings(self, report, key, cursor):
        """The dataset "daily-takings" reading the till's general stream "report" for `report`, keyed by `key` (left out
        when None), its changes found by `cursor`."""
        options = self._options(report=report, key=key, cursor=cursor)
        self.declared["daily_takings"] = _DAILY_TAKINGS % self._names(dataset=DAILY_TAKINGS, report=REPORT,
                                                                      options=options)  # fmt: skip
        self.latest_dataset = DAILY_TAKINGS

    def send_takings_to_sheet(self, sheet, key):
        """The flow "takings-out" sending the daily takings to the till's general operation "sheet" for `sheet`, by `key`;
        the daily takings declared first, unless the scenario declared them."""
        if "daily_takings" not in self.declared:
            self.declare_daily_takings(TAKINGS_REPORT, TAKINGS_KEY, TAKINGS_CHANGE)
        options = self._options(sheet=sheet, key=key)
        self.declared["takings_out"] = _TAKINGS_OUT % self._names(flow=TAKINGS_FLOW, sheet=SHEET, options=options)

    def declare_members(self):
        """The dataset "members" reading the loyalty package's stream "members"."""
        self.declared["members"] = _MEMBERS % {"members": MEMBERS, "connection": LOYALTY_CONNECTION}

    def declare_for_connections(self):
        """What the connections scenarios use: the invoices read and copied, the price list sent to the till."""
        self.declare_invoices()
        self.declared["invoices_in"] = _INVOICES_COPIED % self._names(flow=INVOICES_FLOW, copies=INVOICE_COPIES)
        names = self._names(price_key=PRICE_KEY, price_list=PRICE_LIST, flow=PRICES_TO_TILL, prices=PRICES)
        self.declared["price_list"] = _PRICE_LIST % names

    # -- writing, loading and recording the flow package --------------------------------

    def _write_flow_package(self):
        names = {"package": PACKAGE, "version": self.version, "till": TILL_PACKAGE, "loyalty": LOYALTY_PACKAGE}
        code = self.site / MODULE
        code.mkdir(parents=True, exist_ok=True)
        (self.folder / "pyproject.toml").write_text(_FLOW_PYPROJECT % names, encoding="utf-8")
        (self.folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (code / "__init__.py").write_text(_FLOW_INIT, encoding="utf-8")
        head = _FLOWS_HEAD % {"version": self.version, "till": TILL_MODULE, "loyalty": LOYALTY_MODULE}
        (code / "flows.py").write_text(head + "".join(self.declared.values()), encoding="utf-8")

    def _library(self, what, *arguments):
        """The flow library's script on the flow package's code: what it answered."""
        self.ensure_installed()
        self._write_flow_package()
        script = self.scenario_folder / "flow_library.py"
        script.write_text(_LIBRARY_SCRIPT, encoding="utf-8")
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", str(script), what,
                   MODULE, *arguments]  # fmt: skip
        env = stack.fcon_environment({"PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(self.site)})
        done = subprocess.run(  # noqa: S603 - our own uv, our own script
            command, cwd=str(self.scenario_folder), env=env, capture_output=True, text=True, encoding="utf-8",
            timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip
        shown = "python flow_library.py %s %s" % (what, " ".join(arguments))
        self.world.screen.command(shown, done.stdout + done.stderr, done.returncode)
        self.library_answer = LibraryAnswer(what, done.returncode, done.stdout, done.stderr)
        return self.library_answer

    def load(self):
        """The flow library loads the flow package's code, as the catalog writer and a package host do."""
        return self._library(LOAD)

    def write_catalog(self, package_version):
        """The flow library writes the definitions of that version ("shop-flows 1.0"); `fcon catalog record` records them."""
        package, version = package_version.split(" ")
        if package != PACKAGE:
            raise AssertionError("the connector-packages scenarios' flow package is %s, not %s" % (PACKAGE, package))
        self.version = version
        path = self.scenario_folder / ("%s-%s.definitions.json" % (PACKAGE, version))
        answer = self._library(CATALOG, str(path), PACKAGE, version)
        if not answer.ended_well():
            raise AssertionError("the flow library did not write the definitions of %s: %r" % (package_version, answer))
        result = self.catalog.record(json.loads(path.read_text(encoding="utf-8")))
        if not result.ended_well():
            raise AssertionError("%s was not recorded: %r" % (package_version, result))
        self.recorded.append(version)
        self.world.screen.note("%s recorded, %s" % (package_version, self._installed_note()))

    def _installed_note(self):
        """What the screen notes was installed when a version is recorded."""
        return "with the till connector package %s" % self.till_version

    # -- what the recorded catalog holds ------------------------------------------------

    def definition(self, name, version=None):
        """What the recorded catalog holds for a dataset or route of that version (the latest recorded, by default)."""
        version = version or self.recorded[-1]
        asked = {"package": PACKAGE, "version": version, "name": name}
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            row = connection.execute(_DEFINITION, asked).fetchone()
        if row is None:
            raise AssertionError("the catalog holds no %s in %s %s" % (name, PACKAGE, version))
        return row[0]

    def _bound(self, name, side, version=None):
        """The dataset's source, or the route's destination, as the catalog holds it, and its binding."""
        connector = self.definition(name, version).get(side) or {}
        return connector, connector.get(BINDING) or {}

    @staticmethod
    def _expected(held, wanted):
        """Why what the catalog holds (a binding, or what a connector describes) lacks one of `wanted`'s values, if it does."""
        missing = {field: value for field, value in wanted.items() if held.get(field) != value}
        return None if not missing else "expected the catalog to hold %r; it holds %r" % (missing, held)

    def reads_stream(self, dataset, stream, package=TILL_PACKAGE, version=None, package_version=None):
        """Why the dataset is not recorded reading the package's stream (at that package version, when given)."""
        _source, binding = self._bound(dataset, SOURCE, version)
        wanted = {BOUND_PACKAGE: package, BOUND_STREAM: stream, OWN: False}
        if package_version is not None:
            wanted[BOUND_VERSION] = package_version
        return self._expected(binding, wanted)

    def writes_operation(self, route, operation):
        """Why the route is not recorded writing through the till package's operation, if it is not."""
        _destination, binding = self._bound(route, DESTINATION)
        return self._expected(binding, {BOUND_PACKAGE: TILL_PACKAGE, BOUND_OPERATION: operation, OWN: False})

    def reads_own_stream(self, dataset, stream, connection=None, based_on=None):
        """Why the dataset is not recorded reading the flow's own stream on the till's connection, if it is not."""
        source, binding = self._bound(dataset, SOURCE)
        wanted = {BOUND_PACKAGE: TILL_PACKAGE, BOUND_STREAM: stream, OWN: True, BASED_ON: based_on}
        why = self._expected(binding, wanted)
        if why is None and connection is not None and source.get(CONNECTION) != connection:
            return "the dataset reads through %r, not %s" % (source.get(CONNECTION), connection)
        return why

    def reads_general(self, dataset, stream, named):
        """Why the dataset is not recorded reading the till package's general stream for what the flow named (option ->
        value), if it is not."""
        source, binding = self._bound(dataset, SOURCE)
        why = self._expected(binding, {BOUND_PACKAGE: TILL_PACKAGE, BOUND_STREAM: stream, OWN: False})
        return why or self._expected(source.get(DESCRIBED) or {}, named)

    def writes_general(self, route, operation, named):
        """Why the route is not recorded writing through the till package's general operation for what the flow named
        (option -> value), if it is not."""
        destination, binding = self._bound(route, DESTINATION)
        why = self._expected(binding, {BOUND_PACKAGE: TILL_PACKAGE, BOUND_OPERATION: operation, OWN: False})
        return why or self._expected(destination.get(DESCRIBED) or {}, named)

    def keyed(self, dataset, key, change=None):
        """Why the dataset is not recorded keyed by `key` (and its changes found by `change`), if it is not."""
        item = self.definition(dataset)
        found = (item.get(KEY), (item.get(CHANGE) or {}).get(CHANGE_FIELD))
        wanted = (key, change if change is not None else found[1])
        return None if found == wanted else "the dataset is keyed by %r, its changes found by %r: %r" % (*found, item)

    def package_version_shown(self, dataset, version):
        """The till package's version the dataset's binding records in that version of the flow package."""
        _source, binding = self._bound(dataset, SOURCE, version)
        return binding.get(BOUND_VERSION)

    # -- loading refused ----------------------------------------------------------------

    def refused_option(self, operation, option):
        """Why loading the flow was not refused for that option of the operation (as the words name it), if it was not."""
        refusal = self.library_answer.refusal() if self.library_answer else None
        if refusal is None:
            return "loading the flow was not refused: %r" % (self.library_answer,)
        wanted = DOES_NOT_LET % (operation, OPTIONS[option])
        if refusal.get("code") != NOT_SETTABLE or refusal.get("message") != wanted:
            return "expected the refusal %s %r; it is %r" % (NOT_SETTABLE, wanted, refusal)
        return None

    def refused_needing(self, kind, name, option):
        """Why loading the flow was not refused because the general `kind` `name` needs `option` from the flow, if it was
        not."""
        refusal = self.library_answer.refusal() if self.library_answer else None
        wanted = NEEDS_FROM_THE_FLOW % (kind, name, option)
        if refusal is None or refusal.get("code") != NEEDS_OPTION or refusal.get("message") != wanted:
            return "expected the refusal %s %r; the flow library answered %r" % (NEEDS_OPTION, wanted, self.library_answer)
        return None

    def refusal_says_settable(self, operation, option):
        """Why the refusal does not say a flow can set that option of the operation, if it does not."""
        refusal = (self.library_answer.refusal() if self.library_answer else None) or {}
        wanted = CAN_SET % ", ".join(OVERRIDABLE[operation])
        if OPTIONS[option] not in OVERRIDABLE[operation] or refusal.get("fix") != wanted:
            return "expected the refusal to say %r; it is %r" % (wanted, refusal)
        return None

    # -- the till connection's sides ----------------------------------------------------

    @staticmethod
    def is_connection(name):
        """Whether a connection the words name is the till's."""
        return name == TILL_CONNECTION

    def ensure_recorded(self):
        """The connections scenarios' version of the flow package recorded, unless the scenario recorded one."""
        if not self.recorded:
            self.declare_for_connections()
            self.write_catalog("%s %s" % (PACKAGE, FIRST_VERSION))

    def give_side(self, side, key):
        """As setup: the till connection's side given `key` for its secret, by the operator."""
        self.ensure_recorded()
        self.connections.has_set_side_secret(TILL_CONNECTION, side, TILL_SECRET, key, reason=SETUP_REASON)
        if side == READ:
            self.read_side_set = True

    def give_read_side(self, key=READ_KEY):
        """As setup: the till connection's read side given a key the till accepts, by the operator."""
        if not self.read_side_set:
            self.give_side(READ, key)

    def give_both_sides(self, shared=False):
        """As setup: both sides given keys the till accepts, one each or the same; the till holding its first prices."""
        self.give_side(READ, SHARED_KEY if shared else READ_KEY)
        self.give_side(WRITE, SHARED_KEY if shared else WRITE_KEY)
        self.till.holds_prices(STARTING_PRICES)
        self.prices_before = self.till.prices()

    def set_side_secret(self, side, value, reason):
        """The operator sets the side's secret of the till connection to `value`."""
        self.ensure_recorded()
        return self.connections.set_side_secret(TILL_CONNECTION, side, TILL_SECRET, value, reason=reason)

    def test(self):
        """The operator tests the till connection with the flow package's code."""
        return self.connections.test(TILL_CONNECTION, folder=self.folder)

    def prices_unchanged(self):
        """Why the till's prices differ from before the scenario's test, if they do."""
        now = self.till.prices()
        return None if now == self.prices_before else "the till's prices were %r, now %r" % (self.prices_before, now)

    # -- runs ------------------------------------------------------------------------------

    def _run(self, flow):
        """A run of the flow at the latest version recorded, on a worker for the flow package's folder: its id."""
        return self.workers.run_project_flow(self.folder, PACKAGE, flow, self.recorded[-1])

    def run_read(self):
        """The flow reading the invoices recorded at the latest version, run on a worker to its end."""
        self.give_read_side()
        why = self.workers.run_succeeded(self._run(INVOICES_FLOW))
        if why:
            raise AssertionError(why)

    def run_prices(self):
        """A run of the flow sending the price list through the till's operation "prices", queued and on a worker."""
        self.ensure_recorded()
        return self._run(PRICES_TO_TILL)

    def delivery_failed_saying(self, *texts):
        """Why no delivery of the prices ended failed saying every one of `texts`, if none did."""
        return self.workers.route_delivery_failed_saying(self.full_name(PRICES), *texts)

    def till_not_called(self):
        """Why the till answered a call, if it did."""
        calls = self.till.calls()
        return None if not calls else "the till was called: %r" % calls

    def read_used_key(self, key):
        """Why the invoices read did not call the till with `key`, and with it only, if it did not."""
        calls = self.till.calls()
        with_key = self.till.calls_with(key)
        if not with_key or len(with_key) != len(calls):
            return "expected every call to the till made with the key %s; the calls: %r" % (key, calls)
        return None

    def read_never_given(self, key):
        """Why the till was called with `key`, or the worker's output holds it, if either did."""
        if self.till.calls_with(key):
            return "the till was called with the key %s: %r" % (key, self.till.calls())
        return "the worker's output holds the key" if key in self.workers.output() else None

    def stored_invoices(self):
        """The invoice ids the dataset "invoices" holds, as the run sealed them, in order."""
        asked = {"package": PACKAGE, "dataset": INVOICES, "state": "sealed"}
        records = self.workers.engine_work("stored", asked)["records"]
        return sorted(str(record.get(INVOICE_KEY)) for record in records)
