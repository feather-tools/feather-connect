"""A project started from a template: the project-commands scenarios of `fcon new --template`, the
scenarios of the two example templates, "erp-materials-to-pos" and "pos-sales-posting"
(openspec/changes/light-simulator), of the three generic ones, "table-to-warehouse",
"api-to-warehouse" and "webhook-to-api" (openspec/changes/generic-templates), and of "currency-rates"
(openspec/changes/currency-rates-example), whose public API support/rates_api.py stands in for.

The project is started in the scenario's own empty folder (pages/project_commands.py) with
`fcon new --template <name>`, checked with `fcon check` and its tests run with `fcon test`, each with
the workspace's `fcon`, as the template's README has a developer run them. Before each start the
folder's files are noted, so a refusal can be shown to have written nothing. A scenario that uses
both templates starts the second beside the first, in a sibling folder.

"The project keeps the example settings it came with": its connections are given the example values its
README names for them (part 2, "its connections"), as an operator sets them: EXAMPLE_VALUES here, since the
copy's `fcon.toml` holds no connector's values. The scenario's own values take the place of the example ones
where they must: ERP 1's and POS 1's addresses
moved to the scenario's simulator (support/simulator.py), the Postgres tables pointed at the scenario's
shop database (pages/shop_database.py) and its write user, and the sales report's or the warehouse's
DuckDB file given its full path in the project's folder. The secrets are those the README names, the
database user's password given. The shop's tables are made with the copy's own `sql/tables.sql` (the
table template's sample, `sql/sample.sql`, in a shop database made without its own orders table, whose
name it takes), run as an operator runs it, and the DuckDB file with the copy's `sql/report.sql` or
`sql/warehouse.sql` and the DuckDB package's record of changes.

A flow runs on the hub, the one way to run a flow (ADR 0065): the project recorded in the catalog from
its code (pages/workers.py), its connections set as an operator sets them (pages/connection_commands.py)
with the values above, one worker on every project of the scenario's kept running, and each run queued and
waited for until its deliveries have ended. "The developer runs the flow" is that same run: `fcon dev`,
which chains the hub's own steps, is the dev-loop capability's. A hold is approved with
`fcon holds approve` on the scenario's own server (pages/approvals.py). The webhook template's project has
its webhook's secret set on its connection and its flow switched on, with the scenario's server running; a
webhook is posted to the server, signed as pages/shop_webhook.py signs one.

What reached POS 1 and ERP 1 is read through the simulator's control API (pages/pos_control_api.py,
pages/erp_control_api.py, the call log through pages/connection_token.py); what reached the shop's
tables, the sales report, the warehouse and the price check straight from the database and the file. Every file,
table, column, setting and phrase the steps rely on lives here.
"""

import hashlib
import http.client
import json
import time
import tomllib
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlsplit

import duckdb

from pages import project_commands as pc
from pages import shop_database as db
from pages.approvals import Approvals
from pages.connection_token import POS_SYSTEM
from pages.delivery_commands import DeliveryCommands
from pages.scheduling import ENVIRONMENT
from pages.shop_webhook import CALL_TIMEOUT_S, CONTENT_TYPE, HOOKS_PATH, SIGNATURE_HEADER, signature
from support import stack
from support.rates_api import DOLLAR, RUPEE, RatesApi

TEMPLATE_FLAG = "--template"

# The copy's files.
PYPROJECT = "pyproject.toml"
TABLES_SQL, REPORT_SQL, PRICE_CHECK_SQL = "sql/tables.sql", "sql/report.sql", "sql/price_check.sql"
SAMPLE_SQL, WAREHOUSE_SQL = "sql/sample.sql", "sql/warehouse.sql"  # the generic templates' SQL
REPORT_FILE = "sales-report.duckdb"  # the sales report's file, in the project's folder (README, step 5)
WAREHOUSE_FILE = "warehouse.duckdb"  # the warehouse's file, likewise
DUCKDB_CHANGE_TABLE_SQL = stack.REPO_ROOT / (
    "packages/connectors/fcon-connector-duckdb/src/fcon_connector_duckdb/change_table.sql")  # fmt: skip

# What the commands say, as the steps check it.
NO_TEMPLATE = "no template %s"
HOLDS_PROJECT = "already holds the project %s"
CHECKED = "checked %s "  # the check's line naming the package, then its version and flows

# The connectors' settings and the secrets' names.
SIGN_IN, BASE_URL, TOKEN_URL = "sign_in", "base_url", "token_url"
REFRESH_TOKEN_SIGN_IN = "refresh_token"
PG_HOST, PG_PORT, PG_DATABASE, PG_USER, PG_TLS = "host", "port", "database", "user", "tls_mode"
NO_TLS = "disable"  # the shop's database server offers none
DUCKDB_DATABASE = "database"
NO_SIGN_IN = "none"
CLIENT_SECRET, REFRESH_TOKEN, PASSWORD = "client-secret", "refresh-token", "password"
READ, WRITE = "read", "write"

# The example values the templates' READMEs give each connection side, for the simulated ERP 1 and POS 1 and the
# checkout's Postgres: the kind of sign-in and the token address ahead of the secrets.
_ERP_1 = {SIGN_IN: "client_details", BASE_URL: "http://simulator:8131/systems/erp-1/",
          TOKEN_URL: "http://simulator:8131/systems/erp-1/oauth/token", "client_id": "fcon-erp-1"}  # fmt: skip
_POS_1 = {SIGN_IN: REFRESH_TOKEN_SIGN_IN, BASE_URL: "http://simulator:8131/systems/pos-1/",
          TOKEN_URL: "http://simulator:8131/systems/pos-1/oauth/token", "client_id": "fcon-pos-1"}  # fmt: skip
_SHOP_DB = {PG_HOST: "db", PG_PORT: 5432, PG_DATABASE: "shop", PG_USER: "shop_feed", PG_TLS: NO_TLS}
EXAMPLE_VALUES = {("erp", READ): _ERP_1, ("erp", WRITE): _ERP_1, ("pos", READ): _POS_1, ("pos", WRITE): _POS_1,
                  ("shop-db", READ): _SHOP_DB, ("shop-db", WRITE): _SHOP_DB,
                  ("rates-api", READ): {SIGN_IN: NO_SIGN_IN, BASE_URL: "https://api.frankfurter.dev"},
                  ("rates-db", WRITE): _SHOP_DB}  # fmt: skip

# The simulator's made-up secrets, as the READMEs give them, by connection and side. The hub refuses one refresh
# token for both sides of a connection, so the two templates that use "pos" give each side its own.
SIMULATOR_SECRETS = {
    ("erp", READ): {CLIENT_SECRET: "erp-1-client-secret"},
    ("erp", WRITE): {CLIENT_SECRET: "erp-1-client-secret"},
    ("pos", READ): {CLIENT_SECRET: "pos-1-client-secret", REFRESH_TOKEN: "pos-1-refresh-token-2"},
    ("pos", WRITE): {CLIENT_SECRET: "pos-1-client-secret", REFRESH_TOKEN: "pos-1-refresh-token"},
}

# The shop's tables and views, as the templates' SQL makes them (design decision 5).
MATERIALS, PRICES, MATERIAL_PRICES = "materials", "prices", "material_prices"
BILLS, BILL_LINES = "bills", "bill_lines"
MATERIAL, NAME, AMOUNT, BILL, LINE, QUANTITY, PRICE = "material", "name", "amount", "bill", "line", "quantity", "price"
SALES_BY_MATERIAL = "sales_by_material"  # the sales report
ORDERS = "orders"  # the table template's sample table, and the warehouse's
CURRENCY_RATE = "currency_rate"  # the table of the currency rates template
RATE_DATE, BASE, QUOTE, RATE = "rate_date", "base", "quote", "rate"
RATES_WRITTEN = "SELECT count(*) AS written FROM public.fcon_change WHERE op IN ('added', 'changed')"
SOLD_AT_PRICE, ERP_PRICE = "sold_at_price", "erp_price"  # the price check's columns

# The hub: a version's deliveries end, a hold appears, a sale or a row arrives, within these.
DELIVERY_ENDED = ("applied", "failed", "skipped", "superseded", "reversed", "lost", "held")
ARRIVES_WITHIN_S = 90
POLL_S = 1.0
PUT, OK = "PUT", 200
POS_PRICES_PATH = "/systems/pos-1/api/prices/"  # each price sent to POS 1 is a PUT under it
WEBHOOK_SECRET_VALUE = "erp-webhook-s3cret"  # the value the operator sets for the webhook template's secret
TAKEN = 202  # the hub's answer to a webhook it took


@dataclass(frozen=True)
class Template:
    """What the suite knows of a template: its flows with their routes, the connection and side of each dataset
    and route (its README's second part), and the shop's tables its SQL makes."""

    flows: dict[str, tuple[str, ...]]
    sides: dict[str, tuple[str, str]]
    tables: tuple[str, ...] = ()
    shop_sql: str | None = TABLES_SQL  # the copy's SQL run in the shop's database, if it uses one
    sample: bool = False  # the shop's SQL brings its own orders table, in place of the scenario's
    duckdb: tuple[str, str] | None = None  # the copy's DuckDB SQL and the file it is run in, if it writes one
    webhook: tuple[str, str] | None = None  # the dataset a signed webhook names records of, and its secret


TEMPLATES = {
    "erp-materials-to-pos": Template(
        flows={"materials-feed": ("materials-to-pos", "materials-to-postgres"),
               "prices-feed": ("prices-to-pos", "prices-to-postgres")},
        sides={"materials": ("erp", READ), "prices": ("erp", READ), "materials-to-pos": ("pos", WRITE),
               "prices-to-pos": ("pos", WRITE), "materials-to-postgres": ("shop-db", WRITE),
               "prices-to-postgres": ("shop-db", WRITE)},  # fmt: skip
        tables=(MATERIALS, PRICES),
    ),
    "pos-sales-posting": Template(
        flows={"sales-posting": ("sales-to-erp", "bills-to-postgres", "bills-to-duckdb")},
        sides={"bills": ("pos", READ), "sales-to-erp": ("erp", WRITE), "bills-to-postgres": ("shop-db", WRITE),
               "bills-to-duckdb": ("sales-report", WRITE)},  # fmt: skip
        tables=(BILLS,),
        duckdb=(REPORT_SQL, REPORT_FILE),
    ),
    "table-to-warehouse": Template(
        flows={"orders-to-warehouse": ("orders-to-duckdb",)},
        sides={"orders": ("shop-db", READ), "orders-to-duckdb": ("warehouse", WRITE)},
        tables=(ORDERS,),
        shop_sql=SAMPLE_SQL,
        sample=True,
        duckdb=(WAREHOUSE_SQL, WAREHOUSE_FILE),
    ),
    "api-to-warehouse": Template(
        flows={"materials-to-warehouse": ("materials-to-duckdb",)},
        sides={"materials": ("erp", READ), "materials-to-duckdb": ("warehouse", WRITE)},
        shop_sql=None,
        duckdb=(WAREHOUSE_SQL, WAREHOUSE_FILE),
    ),
    "webhook-to-api": Template(
        flows={"materials-to-pos": ("items-to-pos",)},
        sides={"materials": ("erp", READ), "items-to-pos": ("pos", WRITE)},
        shop_sql=None,
        webhook=("materials", "erp_webhook"),
    ),
    "currency-rates": Template(
        flows={"rates-to-postgres": ("rates-to-table",)},
        sides={"rates": ("rates-api", READ), "rates-to-table": ("rates-db", WRITE)},
        tables=(CURRENCY_RATE,),
    ),
}
DUCKDB_CONNECTIONS = ("sales-report", "warehouse")  # whose file's path the operator gives
SALES_TO_ERP = "sales-to-erp"  # the route a large sale waits on


def _amount(value):
    """A money value as a table or the report holds it, as a Decimal with two places."""
    return Decimal(str(value)).quantize(Decimal("0.01"))


@dataclass
class Copy:
    """One project started from a template: its folder, its package and version, and its settings."""

    template: str
    folder: object
    package: str = ""
    version: str = ""
    hub_ready: bool = False
    values: dict = field(default_factory=dict)  # {dataset or route: {setting: value}}, as the scenario gives them


class TemplateProject:
    """The scenario's projects started from a template: started, their settings pointed, run on the hub;
    what POS 1, ERP 1, the shop's tables, the sales report and the price check then hold."""

    def __init__(  # noqa: PLR0913 - the page objects it drives
        self, world, project_commands, simulator, workers, connections, server_commands, data_commands, given_tokens
    ):
        self.world = world
        self.commands = project_commands
        self.simulator = simulator
        self.workers = workers
        self.connections = connections
        self.server_commands = server_commands
        self.given_tokens = given_tokens
        self.shop = db.ShopDatabase(world)
        self.deliveries = DeliveryCommands(world, self, data_commands, server_commands)  # `fcon holds`
        self.approvals = Approvals(self, server_commands)
        self.copies = {}  # {template: Copy}, in the order started
        self.files_before = None  # the folder's files and their checksums, before the latest start
        self.price_check_rows = None
        self.rates_api = RatesApi()
        self.rates_written_before = 0  # how many rates were written before the latest run

    # -- starting it ------------------------------------------------------------------

    def start(self, template):
        """`fcon new --template <template>` in the scenario's folder, its files noted first: the answer."""
        self.files_before = self.files()
        return self.commands.fcon("new", TEMPLATE_FLAG, template)

    def started(self, template, folder):
        """A project started from `template` in an empty folder named `folder` (beside the scenario's first project,
        when it has one); fails unless it was."""
        if self.copies:
            self.commands.folder = self.commands.parent / folder
            self.commands.folder.mkdir()
        else:
            self.commands.empty_folder(folder)
        answer = self.start(template)
        assert answer.exit_code == pc.FINE, answer
        project = tomllib.loads((self.commands.folder / PYPROJECT).read_text(encoding="utf-8"))["project"]
        self.copies[template] = Copy(template, self.commands.folder, project["name"], project["version"])
        return self.copies[template]

    def ensure_started(self, template, folder):
        """The project of `template`, started in `folder` unless the scenario has one."""
        return self.copies.get(template) or self.started(template, folder)

    def files(self):
        """The folder's files, each by its path inside it, with the checksum of its contents."""
        folder = self.commands.folder
        if folder is None:
            return {}
        return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(folder.rglob("*")) if path.is_file()}  # fmt: skip

    def _copy(self, template=None):
        """The project of `template`, or the latest started."""
        if template is not None:
            return self.copies[template]
        if not self.copies:
            raise AssertionError("the scenario has started no project from a template")
        return list(self.copies.values())[-1]

    def _copy_of_flow(self, flow):
        """The project whose template has the flow."""
        for copy in reversed(self.copies.values()):
            if flow in TEMPLATES[copy.template].flows:
                return copy
        return None

    def runs_flow(self, flow):
        """Whether a project of the scenario's started from a template has the flow."""
        return self._copy_of_flow(flow) is not None

    def full_name(self, route):
        """The route's name in full, in the project that has it ("shop-sales.sales-to-erp")."""
        for copy in self.copies.values():
            if any(route in routes for routes in TEMPLATES[copy.template].flows.values()):
                return "%s.%s" % (copy.package, route)
        raise AssertionError("no project of the scenario's has the route %s" % route)

    # -- its settings, the simulator, the shop's database and the report ----------------------

    def _scenario_values(self, values):
        """A connection side's example values as the scenario gives them: the simulator's addresses, or the stand-in's
        for the public rates API; the shop's database; any other value as the example gives it."""
        given = dict(values)
        if given.get(SIGN_IN) == NO_SIGN_IN:
            return given | {BASE_URL: self.rates_api.address()}
        address = self.simulator.start()
        for setting in (BASE_URL, TOKEN_URL):
            if setting in given:
                given[setting] = address + urlsplit(str(given[setting])).path
        if PG_HOST in given:
            given.update({PG_HOST: self.shop.host, PG_PORT: int(self.shop.port), PG_DATABASE: self.shop.name,
                          PG_USER: self.shop.users[WRITE], PG_TLS: NO_TLS})  # fmt: skip
        return given

    def keep_example_settings(self, template=None):
        """The project's example settings pointed at the scenario's simulator, shop database and DuckDB file, whose
        tables it makes."""
        copy = self._copy(template)
        folder = copy.folder
        kind = TEMPLATES[copy.template]
        if kind.shop_sql is not None:
            self._make_shop(copy, kind)
        if kind.duckdb is not None:
            self._make_duckdb(copy, *kind.duckdb)
        copy.values = {}
        for name, side in kind.sides.items():
            if side[0] in DUCKDB_CONNECTIONS:  # the example gives no path: the file is the developer's own
                copy.values[name] = {DUCKDB_DATABASE: (folder / kind.duckdb[1]).resolve().as_posix()}
            else:
                copy.values[name] = self._scenario_values(EXAMPLE_VALUES[side])
        shop = "" if kind.shop_sql is None else " and the shop's database %s, its tables made with %s" % (
            self.shop.name, kind.shop_sql)  # fmt: skip
        self.world.screen.note("%s points at the simulator (%s)%s" % (copy.package, self.simulator.base_url, shop))

    def ensure_settings(self, template=None):
        """The project's example settings kept, unless they are."""
        copy = self._copy(template)
        if not copy.values:
            self.keep_example_settings(copy.template)

    def _make_shop(self, copy, kind):
        """The shop's database, with the Postgres package's record of changes, and the tables of the copy's SQL; for a
        sample that brings its own orders table, made without the scenario's."""
        if not self.shop.made:
            self.shop.make(with_own_tables=not kind.sample)
        self.shop.run_statements((copy.folder / kind.shop_sql).read_text(encoding="utf-8"), kind.tables)

    @staticmethod
    def _make_duckdb(copy, statements, file):
        """The copy's DuckDB file (the sales report or the warehouse), with the tables of its SQL and the DuckDB
        package's record of changes."""
        with duckdb.connect(str(copy.folder / file)) as made:
            made.execute((copy.folder / statements).read_text(encoding="utf-8"))
            made.execute(DUCKDB_CHANGE_TABLE_SQL.read_text(encoding="utf-8"))

    # -- runs -----------------------------------------------------------------------------

    def run(self, *flows):
        """Each flow run on the hub, in turn, to the end of its deliveries; fails unless each run succeeded."""
        for flow in flows:
            copy = self._copy_of_flow(flow)
            if copy is None:
                raise AssertionError("no project of the scenario's has the flow %s" % flow)
            self.ensure_settings(copy.template)
            self._run_on_hub(copy, flow)

    def _ensure_on_hub(self, copy):
        """The copy recorded in the catalog, its connections set as the operator sets them."""
        if copy.hub_ready:
            return
        why = self.workers.record_folder(copy.folder, copy.package, copy.version)
        if why:
            raise AssertionError(why)
        done = set()
        for name, values in copy.values.items():
            connection, side = TEMPLATES[copy.template].sides[name]
            if (connection, side) in done:
                continue
            done.add((connection, side))
            for setting, value in values.items():  # the kind of sign-in and the token address before the secrets
                self.connections.has_set_side_setting(connection, side, setting, str(value))
            for secret in self._secrets_of(values):
                value = self.shop.passwords[WRITE] if secret == PASSWORD else SIMULATOR_SECRETS[connection, side][secret]
                self.connections.has_set_side_secret(connection, side, secret, value)
        copy.hub_ready = True
        if self.workers.is_running():  # its worker hosts the scenario's other projects: one hosting this one too follows
            self.workers.stop()

    def _ensure_worker(self):
        """A worker running, on every project the hub has."""
        if not self.workers.is_running():
            self.workers.start_versions(*((copy.package, copy.version) for copy in self.copies.values() if copy.hub_ready))

    @staticmethod
    def _secrets_of(values):
        """The secrets a connection side signs in with: by its kind of sign-in, or a database's."""
        if values.get(SIGN_IN) == NO_SIGN_IN:
            return ()
        if SIGN_IN in values:
            return (CLIENT_SECRET, REFRESH_TOKEN) if values[SIGN_IN] == REFRESH_TOKEN_SIGN_IN else (CLIENT_SECRET,)
        return (PASSWORD,) if PG_HOST in values else ()

    def _run_on_hub(self, copy, flow):
        """A run of the flow queued on the hub, a worker running, waited for until it succeeded and
        its routes' new deliveries have ended."""
        self._ensure_on_hub(copy)
        routes = ["%s.%s" % (copy.package, route) for route in TEMPLATES[copy.template].flows[flow]]
        before = {route: len(self.workers.deliveries_of(route)) for route in routes}
        run_id = self.workers.queue_project_flow(copy.folder, copy.package, flow, copy.version)
        self._ensure_worker()
        why = self.workers.run_succeeded(run_id)
        if why:
            raise AssertionError(why)
        deadline = time.monotonic() + ARRIVES_WITHIN_S
        while time.monotonic() < deadline:
            found = {route: self.workers.deliveries_of(route) for route in routes}
            if all(len(found[route]) > before[route] and all(each["state"] in DELIVERY_ENDED for each in found[route])
                   for route in routes):  # fmt: skip
                return
            time.sleep(POLL_S)
        raise AssertionError("the deliveries of %s did not end within %d s: %r" % (flow, ARRIVES_WITHIN_S, found))

    # -- the webhook ------------------------------------------------------------------------

    def webhook_on_hub(self, template):
        """The project on the hub, as its README's second part says: recorded, its connections and its webhook's secret
        set, its flows switched on, the scenario's server and a worker on its folder running."""
        copy = self._copy(template)
        self.ensure_settings(template)
        self._ensure_on_hub(copy)
        dataset, secret = TEMPLATES[template].webhook
        self.connections.has_set_secret(TEMPLATES[template].sides[dataset][0], secret, WEBHOOK_SECRET_VALUE)
        for flow in TEMPLATES[template].flows:
            switched = self.workers.catalog.set("%s.%s" % (copy.package, flow), "switch", "on")
            assert switched.ended_well(), "the flow %s was not switched on: %r" % (flow, switched)
        self.server_commands.start(ENVIRONMENT)
        self._ensure_worker()

    def send_webhook(self, key, template):
        """A webhook naming the record `key`, signed with the secret the operator set, posted to the hub's address of
        the template's dataset; fails unless the hub took it."""
        copy = self._copy(template)
        path = HOOKS_PATH % ("%s.%s" % (copy.package, TEMPLATES[template].webhook[0]))
        body = json.dumps({"id": uuid.uuid4().hex, "key": key}).encode("utf-8")
        address = urlsplit(self.world.base_url)
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=CALL_TIMEOUT_S)
        try:
            connection.request("POST", path, body=body, headers={
                "Content-Type": CONTENT_TYPE, SIGNATURE_HEADER: signature(body, WEBHOOK_SECRET_VALUE)})  # fmt: skip
            response = connection.getresponse()
            status, text = response.status, response.read().decode("utf-8", errors="replace")
        finally:
            connection.close()
        self.world.screen.note("POST %s %s, signed with the secret -> %s %s" % (path, body.decode(), status, text))
        assert status == TAKEN, "the hub did not take the webhook: %s %s" % (status, text)

    def mark_pos_calls(self):
        """From now on, POS 1's calls are counted from here."""
        self.given_tokens.mark(POS_SYSTEM)

    def prices_put_since_mark(self):
        """The materials whose price was put to POS 1 since the mark, one per call, in order."""
        return [call["path"].rsplit("/", 1)[-1] for call in self.given_tokens.calls_since_mark(POS_SYSTEM)
                if call.get("method") == PUT and POS_PRICES_PATH in call.get("path", "") and call.get("status") == OK]  # fmt: skip

    # -- holds ------------------------------------------------------------------------------

    def hold_waits_with(self, key):
        """Why no hold waits on the route to the ERP with the record `key` among its changes, if none does, within
        ARRIVES_WITHIN_S."""
        deadline = time.monotonic() + ARRIVES_WITHIN_S
        keys = []
        while time.monotonic() < deadline:
            keys = [change.key for change in self.approvals.changes_waiting(SALES_TO_ERP)]
            if key in keys:
                return None
            time.sleep(POLL_S)
        return "no hold waits on %s with %s; the changes waiting: %r" % (SALES_TO_ERP, key, keys)

    def approve_hold(self):
        """The approver approves the one hold waiting on the route to the ERP."""
        self.approvals.approve(SALES_TO_ERP)

    # -- what came back -------------------------------------------------------------------

    def says_no_template(self, template, known):
        """Why the answer is not a refusal naming no template `template` and listing each of `known`, if it is not."""
        return self.commands.exited(pc.USED_WRONGLY) or self.commands.says(NO_TEMPLATE % template, *known)

    def says_holds_project(self, package):
        """Why the answer is not a refusal saying the folder holds the project `package`, if it is not."""
        return self.commands.exited(pc.USED_WRONGLY) or self.commands.says(HOLDS_PROJECT % package)

    def folder_empty(self):
        files = self.files()
        return None if not files else "the folder holds %r: %r" % (sorted(files), self.commands.answer)

    def files_unchanged(self):
        now = self.files()
        if now == self.files_before:
            return None
        changed = sorted(path for path in {*now, *self.files_before} if now.get(path) != self.files_before.get(path))
        return "the files %r changed: %r" % (changed, self.commands.answer)

    def check_lists(self, package, flows):
        """Why the check did not pass, listing `flows` of `package`, if it did not."""
        why = self.commands.exited(pc.FINE) or self.commands.says("the check passes")
        if why:
            return why
        line = next((each for each in self.commands.answer.output.splitlines() if each.startswith(CHECKED % package)), None)
        missing = [flow for flow in flows if line is None or flow not in line.split(": ", 1)[-1]]
        return None if not missing else "no line naming %s with the flows %r: %r" % (package, missing, self.commands.answer)

    @staticmethod
    def within(question, problem):
        """Asks `question` until `problem` of its answer is None, or ARRIVES_WITHIN_S passed: the last problem, or None.

        An approved delivery may still be on its way."""
        deadline = time.monotonic() + ARRIVES_WITHIN_S
        while True:
            why = problem(question())
            if why is None or time.monotonic() >= deadline:
                return why
            time.sleep(POLL_S)

    def material_prices(self):
        """The shop's materials with their current price, by material number: (name, amount or None)."""
        return {row[MATERIAL]: (row[NAME], None if row[AMOUNT] is None else _amount(row[AMOUNT]))
                for row in self.shop.all_rows(MATERIAL_PRICES)}  # fmt: skip

    def shop_prices(self):
        """The shop's prices, by material number."""
        return {row[MATERIAL]: _amount(row[AMOUNT]) for row in self.shop.all_rows(PRICES)}

    def shop_bills(self):
        """The shop's bills, by bill number: the number of each one's lines, as the view of the lines gives them."""
        bills = {row[BILL]: 0 for row in self.shop.all_rows(BILLS)}
        for row in self.shop.all_rows(BILL_LINES):
            bills[row[BILL]] = bills.get(row[BILL], 0) + 1
        return bills

    @staticmethod
    def _reading(path):
        """The DuckDB file open to read, once the hub's worker has let go of it."""
        deadline = time.monotonic() + ARRIVES_WITHIN_S
        while True:
            try:
                return duckdb.connect(str(path), read_only=True)
            except duckdb.IOException:
                if time.monotonic() >= deadline:
                    raise
            time.sleep(POLL_S)

    def report_sold(self, material):
        """The sales report's line of `material` (quantity, amount), and every bill's quantity of it in the report's
        bills, by bill number."""
        path = self._copy("pos-sales-posting").folder / REPORT_FILE
        with self._reading(path) as report:
            sold = report.execute("SELECT quantity, amount FROM %s WHERE material = ?" % SALES_BY_MATERIAL,
                                  [material]).fetchone()  # fmt: skip
            lines = report.execute(
                "SELECT bill, CAST(line ->> 'quantity' AS DECIMAL(18, 3)) FROM "
                "(SELECT bill, unnest(CAST(lines AS JSON[])) AS line FROM bills) WHERE line ->> 'material' = ?",
                [material]).fetchall()  # fmt: skip
        by_bill = {}
        for bill, quantity in lines:
            by_bill[bill] = by_bill.get(bill, 0) + Decimal(quantity)
        return (None if sold is None else (Decimal(sold[0]), _amount(sold[1]))), by_bill

    def warehouse_rows(self, table, key):
        """The rows of the warehouse's table, by the text of their `key` column, each a dict of its columns."""
        path = self._copy().folder / WAREHOUSE_FILE
        with self._reading(path) as warehouse:
            cursor = warehouse.execute("SELECT * FROM %s" % table)
            columns = [column[0] for column in cursor.description]
            rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
        return {str(row[key]): row for row in rows}

    def run_rates(self, flow):
        """The currency rates flow run on the hub, the rates written before it noted."""
        self.ensure_settings()
        self.rates_written_before = self._rates_written()
        self.run(flow)

    def _rates_written(self):
        """How many rates have been added or changed, as the Postgres package's record of changes says."""
        return self.shop.query(RATES_WRITTEN)[0]["written"]

    def rates_written(self):
        """How many rates the latest run added or changed."""
        return self._rates_written() - self.rates_written_before

    def rupee_rates(self):
        """What the database says 1 dollar is worth in rupees, by day ("2026-12-30")."""
        return {row[RATE_DATE].isoformat(): row[RATE] for row in self.shop.all_rows(CURRENCY_RATE)
                if (row[BASE], row[QUOTE]) == (DOLLAR, RUPEE)}  # fmt: skip

    def run_price_check(self):
        """The price check, the sales template's `sql/price_check.sql`, run in the shop's database as the developer runs
        it; its rows kept."""
        query = (self._copy("pos-sales-posting").folder / PRICE_CHECK_SQL).read_text(encoding="utf-8")
        self.price_check_rows = self.shop.query(query)
        self.world.screen.command("psql -d shop -f %s" % PRICE_CHECK_SQL,
                                  "\n".join(str(row) for row in self.price_check_rows), 0)  # fmt: skip

    def price_check_lines(self):
        """The price check's lines: (bill, material, sold at price, the ERP's price)."""
        return [(row[BILL], row[MATERIAL], _amount(row[SOLD_AT_PRICE]), _amount(row[ERP_PRICE]))
                for row in self.price_check_rows or []]  # fmt: skip

    def close(self):
        """The scenario's shop database dropped, with its users, and the rates API stopped."""
        self.rates_api.close()
        self.shop.close()
