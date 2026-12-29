"""A project started from a template: the project-commands scenarios of `fcon new --template`, and the
scenarios of the two example templates, "erp-materials-to-pos" and "pos-sales-posting"
(openspec/changes/light-simulator).

The project is started in the scenario's own empty folder (pages/project_commands.py) with
`fcon new --template <name>`, checked with `fcon check` and its tests run with `fcon test`, each with
the workspace's `fcon`, as the template's README has a developer run them. Before each start the
folder's files are noted, so a refusal can be shown to have written nothing. A scenario that uses
both templates starts the second beside the first, in a sibling folder.

"The project keeps the example settings it came with": the copy's `fcon.toml` is left as it came. Its
example values are for a developer's machine, so, as a developer copies `fcon.local.example.toml` to
`fcon.local.toml` and fills it in (the README's step 6), the scenario writes the copy's
`fcon.local.toml` with each settings table of `fcon.toml` and of the example: ERP 1's and POS 1's
addresses moved to the scenario's simulator (support/simulator.py), the Postgres tables pointed at
the scenario's shop database (pages/shop_database.py) and its write user, and the sales report's
DuckDB file given its full path in the project's folder (the DuckDB connector refuses a relative
one); the example's secrets are kept, the database user's password given. The shop's tables are made
with the copy's own `sql/tables.sql`, run as an operator runs it, and the report's file with the
copy's `sql/report.sql` and the DuckDB package's record of changes.

A flow is run as the developer runs it on their machine, `fcon run <flow>`, unless the scenario needs
what only the hub keeps between runs: the versions a later run compares with ("only a changed price
is sent again") or a hold an approver approves. Those scenarios run the project on the hub as its
README's second part says: recorded in the catalog from its code (pages/workers.py), its
connections set as an operator sets them (pages/connection_commands.py) with the same values as the
local file, a worker on its folder kept running, and each run queued and waited for until its
deliveries have ended. A hold is approved with `fcon holds approve` on the scenario's own server
(pages/approvals.py).

What reached POS 1 and ERP 1 is read through the simulator's control API (pages/pos_control_api.py,
pages/erp_control_api.py, the call log through pages/connection_token.py); what reached the shop's
tables, the sales report and the price check straight from the database and the file. Every file,
table, column, setting and phrase the steps rely on lives here.
"""

import hashlib
import time
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlsplit

import duckdb

from pages import project_commands as pc
from pages import shop_database as db
from pages.approvals import Approvals
from pages.connection_token import POS_SYSTEM
from pages.delivery_commands import DeliveryCommands
from support import stack

TEMPLATE_FLAG = "--template"

# The copy's files.
PROJECT_SETTINGS, LOCAL_SETTINGS, LOCAL_EXAMPLE = "fcon.toml", "fcon.local.toml", "fcon.local.example.toml"
PYPROJECT = "pyproject.toml"
TABLES_SQL, REPORT_SQL, PRICE_CHECK_SQL = "sql/tables.sql", "sql/report.sql", "sql/price_check.sql"
REPORT_FILE = "sales-report.duckdb"  # the sales report's file, in the project's folder (README, step 5)
DUCKDB_CHANGE_TABLE_SQL = stack.REPO_ROOT / (
    "packages/connectors/fcon-connector-duckdb/src/fcon_connector_duckdb/change_table.sql")  # fmt: skip

# What the commands say, as the steps check it.
NO_TEMPLATE = "no template %s"
HOLDS_PROJECT = "already holds the project %s"
CHECKED = "checked %s "  # the check's line naming the package, then its version and flows

# The settings tables a local run reads, the connectors' settings and the secrets' names.
SETTINGS, SECRETS = "settings", "secrets"
SIGN_IN, BASE_URL, TOKEN_URL = "sign_in", "base_url", "token_url"
REFRESH_TOKEN_SIGN_IN = "refresh_token"
PG_HOST, PG_PORT, PG_DATABASE, PG_USER, PG_TLS = "host", "port", "database", "user", "tls_mode"
NO_TLS = "disable"  # the shop's database server offers none
DUCKDB_DATABASE = "database"
CLIENT_SECRET, REFRESH_TOKEN, PASSWORD = "client-secret", "refresh-token", "password"
READ, WRITE = "read", "write"

# The shop's tables and views, as the templates' SQL makes them (design decision 5).
MATERIALS, PRICES, MATERIAL_PRICES = "materials", "prices", "material_prices"
BILLS, BILL_LINES = "bills", "bill_lines"
MATERIAL, NAME, AMOUNT, BILL, LINE, QUANTITY, PRICE = "material", "name", "amount", "bill", "line", "quantity", "price"
SALES_BY_MATERIAL = "sales_by_material"  # the sales report
SOLD_AT_PRICE, ERP_PRICE = "sold_at_price", "erp_price"  # the price check's columns

# The hub: a version's deliveries end, a hold appears, a sale or a row arrives, within these.
DELIVERY_ENDED = ("applied", "failed", "skipped", "superseded", "reversed", "lost", "held")
ARRIVES_WITHIN_S = 90
POLL_S = 1.0
PUT, OK = "PUT", 200
POS_PRICES_PATH = "/systems/pos-1/api/prices/"  # each price sent to POS 1 is a PUT under it


@dataclass(frozen=True)
class Template:
    """What the suite knows of a template: its flows with their routes, the connection and side of each settings
    table (its README's second part), and the shop's tables its SQL makes."""

    flows: dict[str, tuple[str, ...]]
    sides: dict[str, tuple[str, str]]
    tables: tuple[str, ...]
    report: bool = False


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
        report=True,
    ),
}
SALES_TO_ERP = "sales-to-erp"  # the route a large sale waits on


def _toml_value(value):
    """A setting's value written as TOML: a number as it is, anything else as a basic string."""
    if isinstance(value, int):
        return str(value)
    return '"%s"' % str(value).replace("\\", "\\\\").replace('"', '\\"')


def _amount(value):
    """A money value as a table or the report holds it, as a Decimal with two places."""
    return Decimal(str(value)).quantize(Decimal("0.01"))


@dataclass
class Copy:
    """One project started from a template: its folder, its package and version, and how its flows run."""

    template: str
    folder: object
    package: str = ""
    version: str = ""
    on_hub: bool = False
    hub_ready: bool = False
    values: dict = field(default_factory=dict)  # {settings table: {setting: value}}, as the local file has them
    secrets: dict = field(default_factory=dict)  # the local file's secrets


class TemplateProject:
    """The scenario's projects started from a template: started, their settings pointed, run locally or on the hub;
    what POS 1, ERP 1, the shop's tables, the sales report and the price check then hold."""

    def __init__(  # noqa: PLR0913 - the page objects it drives
        self, world, project_commands, simulator, workers, connections, server_commands, data_commands, given_tokens
    ):
        self.world = world
        self.commands = project_commands
        self.simulator = simulator
        self.workers = workers
        self.connections = connections
        self.given_tokens = given_tokens
        self.shop = db.ShopDatabase(world)
        self.deliveries = DeliveryCommands(world, self, data_commands, server_commands)  # `fcon holds`
        self.approvals = Approvals(self, server_commands)
        self.copies = {}  # {template: Copy}, in the order started
        self.files_before = None  # the folder's files and their checksums, before the latest start
        self.runs = []  # the answers of the local runs of the copies' flows
        self.price_check_rows = None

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

    def _scenario_values(self, copy, values):
        """A settings table's values as the scenario gives them: the simulator's addresses, the shop's database, the
        report's full path; any other value as the example gives it."""
        given = dict(values)
        address = self.simulator.start()
        for setting in (BASE_URL, TOKEN_URL):
            if setting in given:
                given[setting] = address + urlsplit(str(given[setting])).path
        if PG_HOST in given:
            given.update({PG_HOST: self.shop.host, PG_PORT: int(self.shop.port), PG_DATABASE: self.shop.name,
                          PG_USER: self.shop.users[WRITE], PG_TLS: NO_TLS})  # fmt: skip
        elif DUCKDB_DATABASE in given:
            given[DUCKDB_DATABASE] = (copy.folder / REPORT_FILE).resolve().as_posix()
        return given

    def keep_example_settings(self, template=None):
        """The project's example settings pointed at the scenario's simulator, shop database and report file, whose
        tables it makes; the local settings file written as the developer fills it in."""
        copy = self._copy(template)
        folder = copy.folder
        tables = tomllib.loads((folder / PROJECT_SETTINGS).read_text(encoding="utf-8")).get(SETTINGS, {})
        example = tomllib.loads((folder / LOCAL_EXAMPLE).read_text(encoding="utf-8"))
        self.shop.ensure_made()  # with the Postgres package's record of changes
        self.shop.run_statements((folder / TABLES_SQL).read_text(encoding="utf-8"), TEMPLATES[copy.template].tables)
        if TEMPLATES[copy.template].report:
            self._make_report(copy)
        merged = {name: {**tables.get(name, {}), **example.get(SETTINGS, {}).get(name, {})}
                  for name in [*tables, *example.get(SETTINGS, {})]}  # fmt: skip
        copy.values = {name: self._scenario_values(copy, values) for name, values in merged.items()}
        copy.secrets = {**example.get(SECRETS, {}), PASSWORD: self.shop.passwords[WRITE]}
        lines = []
        for name, values in copy.values.items():
            lines.append('[%s."%s"]' % (SETTINGS, name))
            lines.extend("%s = %s" % (key, _toml_value(value)) for key, value in values.items())
            lines.append("")
        lines.append("[%s]" % SECRETS)
        lines.extend('"%s" = %s' % (key, _toml_value(value)) for key, value in copy.secrets.items())
        (folder / LOCAL_SETTINGS).write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.world.screen.note("%s points at the simulator (%s) and the shop's database %s, its tables made with %s"
                               % (LOCAL_SETTINGS, self.simulator.base_url, self.shop.name, TABLES_SQL))  # fmt: skip

    def ensure_settings(self, template=None):
        """The project's example settings kept, unless they are."""
        copy = self._copy(template)
        if not copy.values:
            self.keep_example_settings(copy.template)

    def _make_report(self, copy):
        """The sales report's DuckDB file, with the copy's table and view and the DuckDB package's record of changes."""
        path = copy.folder / REPORT_FILE
        with duckdb.connect(str(path)) as report:
            report.execute((copy.folder / REPORT_SQL).read_text(encoding="utf-8"))
            report.execute(DUCKDB_CHANGE_TABLE_SQL.read_text(encoding="utf-8"))

    # -- runs -----------------------------------------------------------------------------

    def on_hub(self, template=None):
        """The project's flows run on the hub from now on."""
        self._copy(template).on_hub = True

    def run(self, *flows):
        """Each flow run, in turn, as its project runs: `fcon run <flow>` in its folder, or on the hub to the end of its
        deliveries."""
        for flow in flows:
            copy = self._copy_of_flow(flow)
            if copy is None:
                raise AssertionError("no project of the scenario's has the flow %s" % flow)
            self.ensure_settings(copy.template)
            if copy.on_hub:
                self._run_on_hub(copy, flow)
            else:
                self.commands.folder = copy.folder
                self.runs.append(self.commands.fcon("run", flow))

    def runs_failed(self):
        """Why a local run of the copies' flows did not end well, if one did not."""
        failed = [answer for answer in self.runs if answer.exit_code != pc.FINE]
        return None if not failed else "a run failed: %r" % failed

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
                self.connections.has_set_side_secret(connection, side, secret, copy.secrets[secret])
        copy.hub_ready = True

    @staticmethod
    def _secrets_of(values):
        """The secrets a settings table's connection side signs in with: by its kind of sign-in, or a database's."""
        if SIGN_IN in values:
            return (CLIENT_SECRET, REFRESH_TOKEN) if values[SIGN_IN] == REFRESH_TOKEN_SIGN_IN else (CLIENT_SECRET,)
        return (PASSWORD,) if PG_HOST in values else ()

    def _run_on_hub(self, copy, flow):
        """A run of the flow queued on the hub, a worker on the copy's folder running, waited for until it succeeded and
        its routes' new deliveries have ended."""
        self._ensure_on_hub(copy)
        routes = ["%s.%s" % (copy.package, route) for route in TEMPLATES[copy.template].flows[flow]]
        before = {route: len(self.workers.deliveries_of(route)) for route in routes}
        running = self.workers.is_running()
        run_id = self.workers.queue_project_flow(copy.folder, copy.package, flow, copy.version)
        if not running:
            self.workers.start_versions((copy.package, copy.version))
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

        A local run has ended by then; a hub's approved delivery may still be on its way."""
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

    def report_sold(self, material):
        """The sales report's line of `material` (quantity, amount), and every bill's quantity of it in the report's
        bills, by bill number."""
        path = self._copy("pos-sales-posting").folder / REPORT_FILE
        with duckdb.connect(str(path), read_only=True) as report:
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
        """The scenario's shop database dropped, with its users."""
        self.shop.close()
