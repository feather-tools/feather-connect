"""The oauth2-sign-in scenarios' project: the flow package "shop-flows", which reads POS 1's bills
through the connection "shop-pos", ERP 1's prices through "shop-erp", and sends a price to POS 1
through the write side of "shop-pos", with the connector packages of pages/oauth2_packages.py,
which sign in with OAuth2 (openspec/changes/oauth2-tokens).

This page object writes, into a folder of the scenario's own, the connector packages' folders, a
notes folder their code writes to, and one folder per version of the flow package
(`shop-flows-1.0/`, laid out as `fcon new` lays out a project), the connector packages installed
into its `src` with `uv pip install --target`, as pages/connector_project.py does for the till.
The flow library writes the version's definitions and `fcon catalog record` records them; a
refusal by either is kept, as its message. "stock-flows 1.0" is a second flow package reading
POS 1 through "shop-pos" with a version of the POS 1 package that keeps its token address in
another setting. For the connections scenario of one client by the package's choice, "shop-flows"
also posts a sale of its own to ERP 1 through the write side of "shop-erp" (the flow
"sales-to-erp"), so the connection has a write side; the ERP 1 package's write side signs in with
the read side's client unless the operator sets its own. Those sides are set when the connection is
first tested, the read side first, as the scenario's words said: with ERP 1's client details, or
with ERP 1's addresses only.

The connection's sides are set as an operator sets them (`fcon connections set` and
`set-secret`, through pages/connection_commands.py): the client details and refresh token POS 1
takes, or ERP 1's client details. Each side of "shop-pos" signs in at a token address of the
scenario's own (support/token_address.py), set first since changing it clears the sign-in's
secrets: it passes the calls on to POS 1's, or answers as the scenario sets it, and keeps the
tokens it gave back, which the steps look for where none may be held in plain. A run of a flow is queued with its plan task and taken by a worker for the
version's folder, one worker per version (pages/workers.py); what it read is read from its tasks.
POS 1 and ERP 1 run in the scenario's simulator (support/simulator.py); what they gave is counted
from a mark taken once the flow package is recorded (pages/connection_token.py), so the access
token a test's own program got first is never counted.

Every name, code text and value of the flow package the steps rely on lives here.
"""

import json
import shutil
import subprocess
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import psycopg

from pages import erp_program as erp
from pages import oauth2_packages as o2
from pages import pos_program as pos
from pages.connection_token import ERP_SYSTEM, POS_SYSTEM
from pages.connector_packages import write_connector
from support import stack
from support.token_address import FORWARD, TokenAddress

# -- the flow packages -------------------------------------------------------------------

PACKAGE = "shop-flows"
MODULE = "shop_flows"
FIRST_VERSION, SECOND_VERSION = "1.0", "1.1"
OTHER_PACKAGE = "stock-flows"  # signs in to "shop-pos" another way
OTHER_MODULE = "stock_flows"
BILLS = "bills"
BILLS_FLOW = "bills-in"  # reads the bills of "shop-pos" into a copy of its own
ERP_PRICES = "erp-prices"
ERP_PRICES_FLOW = "prices-in"  # reads the prices of "shop-erp" into a copy of its own
PRICE_LIST = "price-list"  # the shop's own price list, written in the flow's code
PRICES_FLOW = "prices-to-pos"  # sends it through the write side of "shop-pos"
PRICES_ROUTE = "%s.%s" % (PACKAGE, o2.PRICES)
SALE_LIST = "sale-list"  # the shop's own sale, written in the flow's code
SALES_FLOW = "sales-to-erp"  # posts it through the write side of "shop-erp"
SALE = {"bill": "B-0090", "sold_at": "2027-01-04T09:30:00Z", "currency": "INR", "total": "120.00",
        "lines": [{"line": 1, "material": "TEA-001", "quantity": 1, "price": "120.00", "amount": "120.00"}]}
# How the operator sets a side of "shop-erp": with ERP 1's client details, or with its addresses only.
ERP_CLIENT_DETAILS, ERP_ADDRESSES_ONLY = "client details", "addresses only"
POS_BILLS = 5  # the bills POS 1 starts with (openspec/changes/light-simulator, pos-simulator)
READ, WRITE = "read", "write"
SETUP_REASON = "set up by the acceptance suite"
LOCAL_FILE = "fcon.local.toml"

# The token rows, as the audit log names them, and the hub's code for a refresh token the system did not accept
# (POS 1 refusing it answers the standard OAuth2 reason `invalid_grant`).
TOKEN_TABLE = "fcon.connection_token"
REFRESH_TOKEN_NOT_ACCEPTED = "invalid_grant"

# What a run's tasks and its delivery record.
SUCCEEDED, FAILED = "succeeded", "failed"
DELIVERY_ENDED = ("applied", "failed", "skipped", "superseded", "reversed", "lost", "held")
DELIVERY_ENDS_WITHIN_S = 60
RUN_STARTS_WITHIN_S = 120  # a worker's first start may sync uv's environment
CLOCK_SLACK = timedelta(seconds=2)  # between the database's clock and the times the steps compute from it
POLL_S = 1.0

_DEFINITION = """
SELECT d.definition FROM fcon.catalog_definition d
JOIN fcon.package_version v ON v.tenant_id = d.tenant_id AND v.id = d.package_version_id
WHERE v.package = %(package)s AND v.version = %(version)s AND d.name = %(name)s
"""
_DELIVERY_TRIES = """
SELECT 'task' AS what, task.state, task.tries_spent AS tries, NULL::boolean AS chargeable
FROM fcon.task AS task WHERE task.delivery_id = ANY(%(ids)s)
UNION ALL
SELECT 'attempt', attempt.state, attempt.number, attempt.is_chargeable
FROM fcon.delivery_attempt AS attempt WHERE attempt.delivery_id = ANY(%(ids)s)
"""

_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "A shop's flows through POS 1 and ERP 1: a package of the acceptance suite."
requires-python = ">=3.14"
dependencies = ["fcon-sdk", "%(connectors)s"]
"""
_FCON_TOML = "# The contract of the flow library this package is written for.\ncontract = 1\n"
_INIT = '"""A shop\'s flows through POS 1 and ERP 1: written by the acceptance suite."""\n'
_FLOWS_HEAD = '''"""A shop's flows through POS 1 and ERP 1, which sign in with OAuth2: version %(version)s."""

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

from %(pos)s import package as pos
'''
_BILLS = '''
bills = fc.Dataset("%(bills)s", source=pos.stream("%(bills)s", connection="%(connection)s"))
bills_in = fc.Flow("%(flow)s", bills, to=[MemoryDestination("bill-copies")])
'''
_OTHER_BILLS = '\nbills = fc.Dataset("%(bills)s", source=pos.stream("%(bills)s", connection="%(connection)s"))\n'
_ERP_PRICES = '''
from %(erp)s import package as erp

erp_prices = fc.Dataset("%(dataset)s", source=erp.stream("%(stream)s", connection="%(connection)s"))
prices_in = fc.Flow("%(flow)s", erp_prices, to=[MemoryDestination("price-copies")])
'''
_PRICE_LIST = '''

class PriceList(fc.Source):
    """The shop's own price list, written in the flow's code: one price, of a material POS 1 sells."""

    def read(self, ctx, pos_, partition=None):
        """The one price, in one block."""
        yield fc.Block([%(record)r], last=True)


price_list = fc.Dataset("%(dataset)s", source=PriceList(), key="%(key)s", change=fc.Full())
prices_to_pos = fc.Flow("%(flow)s", price_list, to=[pos.operation("%(operation)s", connection="%(connection)s")])
'''
_ERP_SALES = '''

class SaleList(fc.Source):
    """The shop's own sale, written in the flow's code: one bill, posted to ERP 1."""

    def read(self, ctx, pos_, partition=None):
        """The one sale, in one block."""
        yield fc.Block([%(record)r], last=True)


sale_list = fc.Dataset("%(dataset)s", source=SaleList(), key="%(key)s", change=fc.Full())
sales_to_erp = fc.Flow("%(flow)s", sale_list, to=[erp.operation("%(operation)s", connection="%(connection)s")])
'''

# The flow library's side, run with the workspace's Python: write a version's definitions.
_LIBRARY_SCRIPT = """
import json
import sys

import fcon_sdk as fc

module, path, package, version = sys.argv[1:5]
try:
    fc.write_catalog(path, fc.import_declarations(module), package=package, version=version)
    print(json.dumps({"ok": True}))
except fc.FlowCodeError as err:
    print(json.dumps({"ok": False, "code": err.code, "message": err.message, "fix": err.fix}))
    sys.exit(1)
"""


class OAuth2Project:
    """The scenario's connector packages, its flow packages, its connections' sides, and its runs."""

    def __init__(self, world, catalog, workers, connections, simulator, tokens, given_tokens):
        self.world = world
        self.catalog = catalog
        self.workers = workers
        self.connections = connections
        self.simulator = simulator
        self.tokens = tokens  # the token rows (pages/connection_token.py)
        self.given_tokens = given_tokens  # what the simulated systems gave
        self._parent = None
        self.variant = o2.AS_POS_ASKS  # the POS 1 package as the words describe it
        self.described = False  # whether the scenario's words described the POS 1 package
        self.with_erp = False
        self.erp_writes = False  # whether "shop-flows" posts a sale to ERP 1 through the write side of "shop-erp"
        self.erp_sides = {}  # {side: how the operator sets it}, for the sides of "shop-erp" set when first tested
        self.erp_sides_set = False
        self.price_record = None  # the price the flow's own price list holds, once a scenario sends one
        self.recorded = []  # (package, version) recorded, in order
        self.refusal = None  # the message of the latest recording refused
        self.sides_set = set()  # the sides of "shop-pos" the operator has set
        self.workers_started = set()  # the versions a worker runs for
        self.runs = []  # the ids of the runs queued, in order
        self._stand_ins = {}  # each side's token address, of the scenario's own
        self._elsewhere = None  # another address, which counts what it was sent
        self.local_answer = None

    # -- the scenario's folders and the simulator ---------------------------------------

    @property
    def scenario_folder(self):
        if self._parent is None:
            self._parent = Path(tempfile.mkdtemp(prefix="fcon-oauth2-"))
            self.notes.make()
        return self._parent

    @property
    def notes(self):
        """What the connector packages' code noted, and what the suite switched on for it."""
        return o2.PackageNotes(self.scenario_folder / "notes")

    def folder(self, version=FIRST_VERSION, package=PACKAGE):
        """The flow package's folder at that version: a worker runs on it."""
        return self.scenario_folder / ("%s-%s" % (package, version))

    def simulator_address(self):
        """The scenario's simulator, with POS 1 and ERP 1, started once: its address."""
        return self.simulator.start()

    def close(self):
        for stand_in in [*self._stand_ins.values(), self._elsewhere]:
            if stand_in is not None:
                stand_in.close()
        if self._parent is not None:
            shutil.rmtree(self._parent, ignore_errors=True)

    # -- the connector packages ------------------------------------------------------------

    def describe_package(self, variant):
        """The POS 1 package as the words describe it (one of pages/oauth2_packages.POS_VARIANTS)."""
        self.variant = variant
        self.described = True

    @staticmethod
    def is_connection(name):
        """Whether a connection the words name is one of this project's, which sign in with OAuth2."""
        return name in (o2.POS_CONNECTION, o2.ERP_CONNECTION)

    def uses_erp(self):
        """The flow package reads ERP 1's prices too, through "shop-erp"."""
        self.with_erp = True

    def _install(self, site, folder, what):
        """`uv pip install --target <site> --no-deps <folder>`: a connector package where the flow's code finds it."""
        site.mkdir(parents=True, exist_ok=True)
        command = [shutil.which("uv") or "uv", "pip", "install", "--quiet", "--no-deps", "--python", "3.14",
                   "--target", str(site), str(folder)]  # fmt: skip
        done = subprocess.run(  # noqa: S603 - our own uv, our own package
            command, cwd=str(self.scenario_folder), env=stack.fcon_environment({}), capture_output=True, text=True,
            encoding="utf-8", timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip
        self.world.screen.command("uv pip install %s" % what, done.stdout + done.stderr, done.returncode)
        if done.returncode != 0:
            raise AssertionError("%s was not installed:\n%s%s" % (what, done.stdout, done.stderr))

    def _install_pos(self, site, variant, version):
        address = self.simulator_address()
        code = o2.pos_code(variant, version, address, self.notes.folder)
        parent = self.scenario_folder / "connectors" / version
        folder = write_connector(parent, o2.POS_PACKAGE, o2.POS_MODULE, version, code, "pos_one")
        self._install(site, folder, "%s==%s" % (o2.POS_PACKAGE, version))

    def _install_erp(self, site):
        code = o2.erp_code(self.simulator_address(), self.notes.folder)
        folder = write_connector(self.scenario_folder / "connectors", o2.ERP_PACKAGE, o2.ERP_MODULE, o2.ERP_VERSION,
                                 code, "erp_one")  # fmt: skip
        self._install(site, folder, "%s==%s" % (o2.ERP_PACKAGE, o2.ERP_VERSION))

    # -- what the developer declares, and the price it sends --------------------------------

    def send_price(self, material, amount):
        """The flow's own price list holds `amount` ("135.00") for `material`, in the second version of the flow package,
        recorded; a run of the flow sending it through the write side of "shop-pos", to its end."""
        self.price_record = {o2.PRICE_KEY: material, o2.AMOUNT: amount}
        return self.run(PRICES_FLOW, SECOND_VERSION)

    def _flows_code(self, package, version):
        names = {"version": version, "pos": o2.POS_MODULE, "bills": BILLS, "connection": o2.POS_CONNECTION,
                 "flow": BILLS_FLOW}  # fmt: skip
        code = _FLOWS_HEAD % names
        if package == OTHER_PACKAGE:
            return code + _OTHER_BILLS % names
        code += _BILLS % names
        if self.with_erp:
            code += _ERP_PRICES % {"erp": o2.ERP_MODULE, "dataset": ERP_PRICES, "stream": o2.ERP_PRICES,
                                   "connection": o2.ERP_CONNECTION, "flow": ERP_PRICES_FLOW}  # fmt: skip
        if self.erp_writes:
            code += _ERP_SALES % {"record": SALE, "dataset": SALE_LIST, "key": o2.ERP_SALE_KEY, "flow": SALES_FLOW,
                                  "operation": o2.ERP_SALES, "connection": o2.ERP_CONNECTION}  # fmt: skip
        if self.price_record is not None:
            code += _PRICE_LIST % {"record": self.price_record, "dataset": PRICE_LIST, "key": o2.PRICE_KEY,
                                   "flow": PRICES_FLOW, "operation": o2.PRICES, "connection": o2.POS_CONNECTION}  # fmt: skip
        return code

    def _write(self, package, version):
        """The flow package's folder at that version, its connector packages installed into its `src`."""
        folder = self.folder(version, package)
        module = OTHER_MODULE if package == OTHER_PACKAGE else MODULE
        site = folder / "src"
        connectors = [o2.POS_PACKAGE] + ([o2.ERP_PACKAGE] if self.with_erp and package == PACKAGE else [])
        if package == OTHER_PACKAGE:
            self._install_pos(site, o2.ANOTHER_TOKEN_ADDRESS, o2.OTHER_WAY_VERSION)
        else:
            self._install_pos(site, self.variant, o2.POS_VERSION)
            if self.with_erp:
                self._install_erp(site)
        (site / module).mkdir(parents=True, exist_ok=True)
        names = {"package": package, "version": version, "connectors": '", "'.join(connectors)}
        (folder / "pyproject.toml").write_text(_PYPROJECT % names, encoding="utf-8")
        (folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (site / module / "__init__.py").write_text(_INIT, encoding="utf-8")
        (site / module / "flows.py").write_text(self._flows_code(package, version), encoding="utf-8")
        return folder, module

    def _library(self, folder, module, path, package, version):
        """The flow library writes the version's definitions to `path`: its answer, or its refusal's message."""
        script = self.scenario_folder / "flow_library.py"
        script.write_text(_LIBRARY_SCRIPT, encoding="utf-8")
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", str(script), module,
                   str(path), package, version]  # fmt: skip
        env = stack.fcon_environment({"PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(folder / "src")})
        done = subprocess.run(  # noqa: S603 - our own uv, our own script
            command, cwd=str(self.scenario_folder), env=env, capture_output=True, text=True, encoding="utf-8",
            timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip
        self.world.screen.command("python flow_library.py %s %s %s" % (module, package, version),
                                  done.stdout + done.stderr, done.returncode)  # fmt: skip
        lines = done.stdout.strip().splitlines()
        try:
            answer = json.loads(lines[-1]) if lines else {}
        except ValueError:
            answer = {}
        if done.returncode == 0 and answer.get("ok") is True:
            return None
        return answer.get("message") or "the flow library ended %s:\n%s%s" % (done.returncode, done.stdout, done.stderr)

    def record(self, package_version):
        """The flow library writes that version's definitions ("shop-flows 1.0") and `fcon catalog record` records
        them. Returns whether it was recorded; a refusal's message is kept in `refusal`."""
        package, version = package_version.split(" ")
        if package not in (PACKAGE, OTHER_PACKAGE):
            raise AssertionError("the oauth2-sign-in scenarios' flow packages are %s and %s" % (PACKAGE, OTHER_PACKAGE))
        folder, module = self._write(package, version)
        path = self.scenario_folder / ("%s-%s.definitions.json" % (package, version))
        self.refusal = self._library(folder, module, path, package, version)
        if self.refusal is None:
            result = self.catalog.record(json.loads(path.read_text(encoding="utf-8")))
            if not result.ended_well():
                self.refusal = result.output + result.errors
        if self.refusal is not None:
            self.world.screen.note("recording %s refused: %s" % (package_version, self.refusal))
            return False
        self.recorded.append((package, version))
        if package == PACKAGE and len(self.recorded) == 1:  # what the hub signs in for is counted from here
            self.given_tokens.mark(*((POS_SYSTEM, ERP_SYSTEM) if self.with_erp else (POS_SYSTEM,)))
        return True

    def ensure_recorded(self, *versions):
        """Those versions of "shop-flows" recorded (the first, by default), unless they are."""
        for version in versions or (FIRST_VERSION,):
            if (PACKAGE, version) not in self.recorded and not self.record("%s %s" % (PACKAGE, version)):
                raise AssertionError("%s %s was not recorded: %s" % (PACKAGE, version, self.refusal))

    def refused_saying(self, *phrases):
        """Why the latest recording was not refused, its message holding every one of `phrases`, if it was not."""
        if self.refusal is None:
            return "the latest recording was not refused"
        missing = [phrase for phrase in phrases if phrase not in self.refusal]
        return None if not missing else "the refusal does not say %r: %s" % (missing, self.refusal)

    # -- what the recorded catalog holds ---------------------------------------------------

    def definition(self, name, package=PACKAGE, version=FIRST_VERSION):
        """What the recorded catalog holds for a dataset or route of that version, by its local name."""
        asked = {"package": package, "version": version, "name": "%s.%s" % (package, name)}
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            row = connection.execute(_DEFINITION, asked).fetchone()
        if row is None:
            raise AssertionError("the catalog holds no %s in %s %s" % (name, package, version))
        return row[0]

    def shows_sign_in(self, grant):
        """Why the catalog does not show the bills' connection signing in with `grant`, at the token address a
        setting of the connection gives, if it does not."""
        source = self.definition(BILLS).get("source") or {}
        sign_in = source.get("sign_in") or {}
        properties = (source.get("settings_schema") or {}).get("properties") or {}
        token_field = sign_in.get("token_url")
        if source.get("connection") != o2.POS_CONNECTION or sign_in.get("grant") != grant:
            return "expected the source to read through %s, signing in with %s: %r" % (o2.POS_CONNECTION, grant, source)
        if token_field not in properties or not properties[token_field].get("x-fcon-sign-in"):
            return "expected the token address to be the setting %r, marked as the sign-in's: %r" % (token_field, source)
        return None

    # -- the connection's sides ------------------------------------------------------------

    def stand_in(self, side=READ):
        """The side's token address, of the scenario's own: passes calls on to POS 1's unless set otherwise, and keeps
        what it gave back. Started once per side."""
        if side not in self._stand_ins:
            self._stand_ins[side] = TokenAddress(self.simulator_address() + pos.TOKEN_PATH, pos.REFRESH_TOKEN)
        return self._stand_ins[side]

    def elsewhere(self):
        """Another address than any side's token or base address, which counts what it was sent."""
        if self._elsewhere is None:
            self._elsewhere = TokenAddress()
        return self._elsewhere

    def set_side(self, side, mode=FORWARD, refresh_token=pos.REFRESH_TOKEN, client_id=pos.CLIENT_ID):
        """As setup: the side of "shop-pos" set by the operator with client details and a refresh token, its token
        address its own one answering as `mode` says, set first (a new token address clears the sign-in's secrets).
        A refresh token other than POS 1's is one its token address takes in place of POS 1's."""
        self.ensure_recorded()
        stand_in = self.stand_in(side)
        stand_in.answer_as(mode)
        if refresh_token != pos.REFRESH_TOKEN:
            stand_in.takes(refresh_token)
        commands, name = self.connections, o2.POS_CONNECTION
        commands.has_set_side_setting(name, side, o2.TOKEN_URL, stand_in.address())
        commands.has_set_side_setting(name, side, o2.CLIENT_ID, client_id)
        commands.has_set_side_secret(name, side, o2.CLIENT_SECRET_NAME, pos.CLIENT_SECRET)
        commands.has_set_side_secret(name, side, o2.REFRESH_TOKEN_NAME, refresh_token)
        self.sides_set.add(side)

    def ensure_side(self, side=READ):
        """The side of "shop-pos" set with the client details and refresh token POS 1 takes, unless it is set."""
        if side not in self.sides_set:
            self.set_side(side)

    def access_tokens(self):
        """Every access token the sides' token addresses gave back."""
        return [token for stand_in in self._stand_ins.values() for token in stand_in.access_tokens_given()]

    def set_erp_read_side(self):
        """As setup: the read side of "shop-erp" set by the operator with ERP 1's client details."""
        self.uses_erp()
        self.ensure_recorded()
        self._set_erp_side(READ, ERP_CLIENT_DETAILS)

    def use_erp_side(self, side, how):
        """The side of "shop-erp" is to be set by the operator as `how` says (ERP_CLIENT_DETAILS or ERP_ADDRESSES_ONLY)
        when the connection is first tested; a write side brings the flow that posts a sale to ERP 1."""
        self.uses_erp()
        if side == WRITE:
            self.erp_writes = True
        self.erp_sides[side] = how

    def _set_erp_side(self, side, how):
        """As the operator: the side of "shop-erp" set with ERP 1's client details, or with its addresses only."""
        commands, name = self.connections, o2.ERP_CONNECTION
        if how == ERP_ADDRESSES_ONLY:
            address = self.simulator_address()
            commands.has_set_side_setting(name, side, o2.BASE_URL, address + erp.ADDRESS)
            commands.has_set_side_setting(name, side, o2.TOKEN_URL, address + erp.TOKEN_PATH)
            return
        commands.has_set_side_setting(name, side, o2.CLIENT_ID, erp.CLIENT_ID)
        commands.has_set_side_secret(name, side, o2.CLIENT_SECRET_NAME, erp.CLIENT_SECRET)

    def _ensure_erp_sides(self):
        """The sides of "shop-erp" the scenario's words set, set once the flow package is recorded, the read side first:
        the write side may sign in with its client."""
        if self.erp_sides_set:
            return
        self.ensure_recorded()
        for side in (READ, WRITE):
            if side in self.erp_sides:
                self._set_erp_side(side, self.erp_sides[side])
        self.erp_sides_set = True

    def set_side_secret(self, side, secret, value, reason):
        """The operator sets the side's secret of "shop-pos": the command's result."""
        return self.connections.set_side_secret(o2.POS_CONNECTION, side, secret, value, reason=reason)

    def set_side_setting(self, side, setting, value, reason):
        """The operator sets the side's setting of "shop-pos": the command's result."""
        return self.connections.set_side_setting(o2.POS_CONNECTION, side, setting, value, reason=reason)

    def test(self, name=o2.POS_CONNECTION):
        """The operator tests the connection with the flow package's code ("shop-erp"'s sides set first, as the words
        said)."""
        if name == o2.ERP_CONNECTION and self.erp_sides:
            self._ensure_erp_sides()
        return self.connections.test(name, folder=self.folder())

    def signed_in(self, side=READ):
        """As setup: the side holds an access token, got by testing the connection (the self-check signs each side in)."""
        self.ensure_side(side)
        self.test()
        problem = self.tokens.holds_good_token(o2.POS_CONNECTION, side)
        if problem is not None:
            raise AssertionError("%s after testing the connection: %r" % (problem, self.connections.test_result))

    # -- runs ------------------------------------------------------------------------------

    def refuse_http(self):
        """The scenario's workers run on a server not set up for development: they never sign in over http."""
        self.workers.settings.update(stack.SIGN_IN_HTTP_REFUSED)

    def start_worker(self, version):
        """A worker for that version of "shop-flows", started once."""
        if version in self.workers_started:
            return
        self.workers.folders[(PACKAGE, version)] = self.folder(version)
        self.workers.start_versions((PACKAGE, version))
        self.workers_started.add(version)

    def queue(self, flow, version=FIRST_VERSION):
        """A run of the flow at that version queued, a worker for it running: the run's id."""
        self.ensure_recorded(version)
        run_id = self.workers.queue_project_flow(self.folder(version), PACKAGE, flow, version)
        self.start_worker(version)
        self.runs.append(run_id)
        return run_id

    def run(self, flow=BILLS_FLOW, version=FIRST_VERSION):
        """A run of the flow at that version, to its end (or the workers' time limit): the run's id."""
        run_id = self.queue(flow, version)
        self.workers.run_ended(run_id)
        return run_id

    def wait_until_rescheduled(self, run_id, seconds):
        """Waits until a worker has taken the run's read once (within the workers' time limit), then `seconds` more,
        watching what it does meanwhile."""
        deadline = time.monotonic() + RUN_STARTS_WITHIN_S
        while time.monotonic() < deadline and not any(task["claim_count"] for task in self.tokens.read_tasks(run_id)):
            time.sleep(POLL_S)
        time.sleep(seconds)

    def waits_until_problem(self, run_id, earliest):
        """Why the run's read is not put off until `earliest` or later, if it is not."""
        tasks = self.tokens.read_tasks(run_id)
        early = [task for task in tasks if task["not_before"] < earliest - CLOCK_SLACK]
        if not tasks or early:
            return "expected the run's read put off until %s; its read tasks: %r" % (earliest, tasks)
        return None

    def spent_no_try_problem(self, run_id):
        """Why the run's read, put off, has spent a try or ended, if it has."""
        tasks = self.tokens.read_tasks(run_id)
        state = self.workers.run_state(run_id)
        ended = [task for task in tasks if task["state"] in ("done", "failed", "cancelled") or task["tries_spent"]]
        if not tasks or ended or state in (SUCCEEDED, FAILED):
            return "expected the run (%s) put off, no try spent; its read tasks: %r" % (state, tasks)
        return None

    def read_problem(self, run_id, count=POS_BILLS):
        """Why the run did not succeed reading `count` records, if it did not."""
        why = self.workers.run_succeeded(run_id)
        if why is not None:
            return why
        read = sum(task["records_read"] or 0 for task in self.tokens.read_tasks(run_id))
        return None if read == count else "the run read %d records, not %d; its read tasks: %r" % (
            read, count, self.tokens.read_tasks(run_id))  # fmt: skip

    def tries_spent_problem(self, run_id):
        """Why the run's read spent a try, if it did."""
        tasks = self.tokens.read_tasks(run_id)
        spent = [task for task in tasks if task["tries_spent"]]
        return None if tasks and not spent else "the run's read tasks spent tries: %r" % tasks

    def failed_problem(self, run_id, *texts):
        """Why the run did not fail saying every one of `texts`, if it did not."""
        return self.workers.run_failed_saying(run_id, *texts)

    def erp_prices_held(self):
        """How many prices ERP 1 holds."""
        response = self.simulator.http().get("/api/systems/%s" % ERP_SYSTEM)
        return len(response.json()["serves"]["prices"])

    # -- a price delivered -------------------------------------------------------------------

    def deliveries(self):
        """The deliveries of the price to POS 1, once one ended or DELIVERY_ENDS_WITHIN_S passed."""
        deadline = time.monotonic() + DELIVERY_ENDS_WITHIN_S
        while time.monotonic() < deadline:
            found = self.workers.deliveries_of(PRICES_ROUTE)
            if any(each["state"] in DELIVERY_ENDED for each in found):
                return found
            time.sleep(POLL_S)
        return self.workers.deliveries_of(PRICES_ROUTE)

    def delivery_tries_problem(self):
        """Why the price's delivery spent a try, or did not end applied, if it did either."""
        deliveries = self.deliveries()
        if not deliveries or any(each["state"] != "applied" for each in deliveries):
            return "expected the price's delivery applied: %r" % deliveries
        ids = [each["id"] for each in deliveries]
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            rows = connection.execute(_DELIVERY_TRIES, {"ids": ids}).fetchall()
        spent = [row for row in rows if (row[0] == "task" and row[2]) or (row[0] == "attempt" and row[1] != "succeeded"
                                                                          and row[3] is not False)]  # fmt: skip
        return None if not spent else "the delivery spent tries: %r (task or attempt, state, tries, chargeable)" % rows

    # -- a local run ---------------------------------------------------------------------------

    def local_settings(self):
        """The project's local settings hold the client details and refresh token POS 1 takes, for the read side."""
        self.ensure_recorded()
        text = ('[settings.%s]\n%s = "%s"\n\n[secrets]\n%s = "%s"\n%s = "%s"\n'
                % (BILLS, o2.CLIENT_ID, pos.CLIENT_ID, o2.CLIENT_SECRET_NAME, pos.CLIENT_SECRET,
                   o2.REFRESH_TOKEN_NAME, pos.REFRESH_TOKEN))  # fmt: skip
        (self.folder() / LOCAL_FILE).write_text(text, encoding="utf-8")

    def run_locally(self, project_commands):
        """`fcon run bills-in --json` in the flow package's folder, as the developer runs it."""
        project_commands.folder = self.folder()
        self.local_answer = project_commands.fcon("run", BILLS_FLOW, "--json")
        return self.local_answer

    def local_read_problem(self, count=POS_BILLS):
        """Why the local run did not end well reading `count` records, if it did not."""
        answer = self.local_answer
        try:
            read = answer.json().get("counts", {}).get("read")
        except AssertionError:
            read = None
        return None if answer.exit_code == 0 and read == count else "expected the run to read %d: %r" % (count, answer)

    # -- what the package's code was given -------------------------------------------------------

    def sign_in_secrets(self):
        """Every value of the sign-in's secrets the scenario gave or a token address gave back."""
        values = [pos.CLIENT_SECRET, pos.REFRESH_TOKEN]
        for stand_in in self._stand_ins.values():
            values += stand_in.refresh_tokens_given()
        return values

    def never_given_problem(self):
        """Why the package's code was given the client secret or a refresh token, or noted no task, if either."""
        notes = self.notes.given()
        if not notes:
            return "the package's code noted no task"
        given = [note for value in self.sign_in_secrets() for note in self.notes.tasks_given(value)]
        held = [note for note in notes if note["given"].get(o2.CLIENT_SECRET) or note["given"].get(o2.REFRESH_TOKEN)]
        output = self.workers.output() + (self.local_answer.output if self.local_answer else "")
        if given or held:
            return "the package's code was given a sign-in secret: %r" % (given or held)
        return "the run's output holds a sign-in secret" if any(v in output for v in self.sign_in_secrets()) else None

    # -- the audit log -----------------------------------------------------------------------------

    def _token_records(self):
        """The audit records of the token rows, oldest first."""
        return [record for record in self.connections.audit_log.records() if record.get("table_name") == TOKEN_TABLE]

    def audit_failure_problem(self, side, failure=REFRESH_TOKEN_NOT_ACCEPTED):
        """Why the audit log has no record of the side of "shop-pos" failing its sign-in for `failure`, if it has none."""
        for record in self._token_records():
            after = record.get("after") if isinstance(record.get("after"), dict) else {}
            text = json.dumps([record.get("row_key"), after], default=str)
            if (o2.POS_CONNECTION in text and '"%s"' % side in text and after.get("failed_at")
                    and after.get("failure") == failure):  # fmt: skip
                return None
        return "no audit record of the %s side of %s failing its sign-in (%s)\n%s" % (
            side, o2.POS_CONNECTION, failure, self.connections.audit_log._show(self.connections.audit_log.records()))  # fmt: skip

    def audit_holds_secret_problem(self, access_tokens):
        """Why an audit record of the token rows holds a sign-in secret or one of `access_tokens`, if one does."""
        records = self._token_records()
        values = self.sign_in_secrets() + list(access_tokens)
        held = [record.get("action") for record in records for value in values if value in json.dumps(record, default=str)]
        return None if records and not held else "the token rows' audit records hold a token or secret: %r" % (
            held or "no record")  # fmt: skip
