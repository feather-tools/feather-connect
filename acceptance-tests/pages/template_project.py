"""A project started from a template: the project-commands scenarios of `fcon new --template` and the
SAP product feed template's (openspec/changes/template-sap-product-feed).

The project is started in the scenario's own empty folder (pages/project_commands.py) with
`fcon new --template <name>`, checked with `fcon check`, its tests run with `fcon test` and its flows
with `fcon run`, each with the workspace's `fcon`, as the template's README has a developer run them.
Before each start the folder's files are noted, so a refusal can be shown to have written nothing.

"The project keeps the example settings it came with": the copy's `fcon.toml` is left as it came;
its example values are for a developer's machine, so, as a developer copies
`fcon.local.example.toml` to `fcon.local.toml` and fills it in, the scenario writes the copy's
`fcon.local.toml` (git-ignored, laid over `fcon.toml`) pointing each SAP setting table at the
scenario's ERP 1 (support/simulator.py) and each Postgres setting table at the scenario's shop
database (pages/shop_database.py), with their secrets. The shop's database is made with the
Postgres package's record of changes, and its tables with the copy's own SQL (`sql/tables.sql`),
run as an operator runs it; its write user is let write them.

What the shop's tables hold is read straight from its database. Every file, table, column, setting
and phrase the steps rely on lives here.
"""

import hashlib
import tomllib
from datetime import date
from decimal import Decimal

from pages import erp_program as erp
from pages import project_commands as pc
from pages import shop_database as db

TEMPLATE_FLAG = "--template"
TEMPLATE = "sap-product-feed"

# The copy's files (design decision 2).
PROJECT_SETTINGS, LOCAL_SETTINGS, LOCAL_EXAMPLE = "fcon.toml", "fcon.local.toml", "fcon.local.example.toml"
TABLES_SQL = "sql/tables.sql"

# What the commands say, as the steps check it.
NO_TEMPLATE = "no template %s"
HOLDS_PROJECT = "already holds the project %s"
CHECKED = "checked %s "  # the check's line naming the package, then its version and flows

# The settings tables a local run reads (docs/project-commands.md), and the connectors' settings and secrets.
SETTINGS = "settings"
SECRETS = "secrets"
SAP_BASE_URL, SAP_TOKEN_URL, SAP_CLIENT_ID = "base_url", "token_url", "client_id"
SAP_CLIENT_SECRET = "client-secret"  # SapS4CpiSettings.client_secret's secret
PG_HOST, PG_PORT, PG_DATABASE, PG_USER, PG_TLS = "host", "port", "database", "user", "tls_mode"
PG_PASSWORD = "password"  # PostgresSettings.password's secret
NO_TLS = "disable"  # the shop's database server offers none

# The shop's tables, as the template's SQL makes them (design decision 3).
PRODUCTS, PRICES = "products", "prices"
PRODUCT, NAME, BARCODE = "product", "name", "barcode"
SALES_ORG, CHANNEL = "sales_organization", "distribution_channel"
VALID_FROM, VALID_TO, AMOUNT, CURRENCY = "valid_from", "valid_to", "amount", "currency"
RUPEES = "INR"


def _toml_value(value):
    """A setting's value written as TOML: a number as it is, anything else as a basic string."""
    if isinstance(value, int):
        return str(value)
    return '"%s"' % str(value).replace("\\", "\\\\").replace('"', '\\"')


def _day(value):
    """A day the table holds (a date, or its text), as a date."""
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


class TemplateProject:
    """The scenario's project started from a template: started, its settings pointed, run; the shop's tables read."""

    def __init__(self, world, project_commands, simulator):
        self.world = world
        self.commands = project_commands
        self.simulator = simulator
        self.shop = db.ShopDatabase(world)
        self.files_before = None  # the folder's files and their checksums, before the latest start
        self.runs = []  # the answers of the runs of the copy's flows

    # -- starting it ------------------------------------------------------------------

    def start(self, template):
        """`fcon new --template <template>` in the scenario's folder, its files noted first: the answer."""
        self.files_before = self.files()
        return self.commands.fcon("new", TEMPLATE_FLAG, template)

    def started(self, template, folder):
        """A project started from `template` in an empty folder named `folder`; fails unless it was."""
        self.commands.empty_folder(folder)
        answer = self.start(template)
        assert answer.exit_code == pc.FINE, answer

    def files(self):
        """The folder's files, each by its path inside it, with the checksum of its contents."""
        folder = self.commands.folder
        if folder is None:
            return {}
        return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(folder.rglob("*")) if path.is_file()}  # fmt: skip

    # -- its settings, ERP 1 and the shop's database --------------------------------------

    def keep_example_settings(self):
        """The copy's example settings pointed at the scenario's ERP 1 and shop database, whose tables it makes."""
        folder = self.commands.folder
        tables = tomllib.loads((folder / PROJECT_SETTINGS).read_text(encoding="utf-8")).get(SETTINGS, {})
        example = tomllib.loads((folder / LOCAL_EXAMPLE).read_text(encoding="utf-8"))
        address = self.simulator.start()
        self.shop.ensure_made()  # with the Postgres package's record of changes
        self.shop.run_statements((folder / TABLES_SQL).read_text(encoding="utf-8"), (PRODUCTS, PRICES))
        sap = {SAP_BASE_URL: address + erp.ADDRESS, SAP_TOKEN_URL: address + erp.TOKEN_PATH, SAP_CLIENT_ID: erp.CLIENT_ID}
        postgres = {PG_HOST: self.shop.host, PG_PORT: int(self.shop.port), PG_DATABASE: self.shop.name,
                    PG_USER: self.shop.users["write"], PG_TLS: NO_TLS}  # fmt: skip
        lines = []
        for name, values in {**example.get(SETTINGS, {}), **tables}.items():
            given = sap if SAP_BASE_URL in values else postgres if PG_HOST in values else {}
            if given:
                lines.append('[%s."%s"]' % (SETTINGS, name))
                lines.extend("%s = %s" % (key, _toml_value(value)) for key, value in given.items())
                lines.append("")
        secrets = {SAP_CLIENT_SECRET: erp.CLIENT_SECRET, PG_PASSWORD: self.shop.passwords["write"]}
        lines.append("[%s]" % SECRETS)
        lines.extend('"%s" = %s' % (key, _toml_value(value)) for key, value in secrets.items())
        if not any(line.startswith("[%s." % SETTINGS) for line in lines):
            raise AssertionError("the copy's %s names no SAP or Postgres settings: %r" % (PROJECT_SETTINGS, tables))
        (folder / LOCAL_SETTINGS).write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.world.screen.note("%s points at ERP 1 (%s) and the shop's database %s, its tables made with %s"
                               % (LOCAL_SETTINGS, address, self.shop.name, TABLES_SQL))  # fmt: skip

    # -- runs -----------------------------------------------------------------------------

    def run(self, *flows):
        """`fcon run <flow>` for each flow, in turn; every answer kept."""
        for flow in flows:
            self.runs.append(self.commands.fcon("run", flow))

    def runs_failed(self):
        """Why a run of the copy's flows did not end well (the latest command's, when no run was kept), if one did not."""
        answers = self.runs or [self.commands.answer]
        failed = [answer for answer in answers if answer.exit_code != pc.FINE]
        return None if not failed else "a run failed: %r" % failed

    # -- what came back -------------------------------------------------------------------

    def says_no_template(self, template, known):
        """Why the answer is not a refusal naming no template `template` and listing `known`, if it is not."""
        return self.commands.exited(pc.USED_WRONGLY) or self.commands.says(NO_TEMPLATE % template, known)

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

    def products(self):
        """The shop's products, by product number."""
        return {row[PRODUCT]: row for row in self.shop.all_rows(PRODUCTS)}

    def prices_of(self, product):
        """The shop's prices of `product`, each (sales area, amount, valid from, valid to, currency), sorted."""
        return sorted(("%s/%s" % (row[SALES_ORG], row[CHANNEL]), Decimal(str(row[AMOUNT])), _day(row[VALID_FROM]),
                       _day(row[VALID_TO]), row[CURRENCY])
                      for row in self.shop.all_rows(PRICES) if row[PRODUCT] == product)  # fmt: skip

    def amounts(self):
        """Every amount the shop's prices hold."""
        return [Decimal(str(row[AMOUNT])) for row in self.shop.all_rows(PRICES)]

    def close(self):
        """The scenario's shop database dropped, with its users."""
        self.shop.close()
