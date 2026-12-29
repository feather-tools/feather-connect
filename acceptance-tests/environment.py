"""behave hooks for the acceptance suite: boot the app once, one browser for
the run, one World per scenario (support/world.py)."""

import base64
import os

from pages.accessibility import AccessibilityCheck
from pages.administration_pages import AuditPages, RegistryPages, TokensPage, UsersPages
from pages.another_site import AnotherSite
from pages.approvals import Approvals
from pages.audit_log import AuditLog
from pages.budget_commands import BudgetCommands
from pages.budget_project import BudgetProject
from pages.catalog_commands import CatalogCommands
from pages.choose_password_page import ChoosePasswordPage
from pages.connection_commands import ConnectionCommands
from pages.connection_pages import ConnectionPage, ConnectionsListPage, Dashboard
from pages.connection_project import ConnectionProject
from pages.connection_token import ConnectionTokens, GivenTokens
from pages.connector_listing import ConnectorListing
from pages.connector_project import ConnectorProject
from pages.container_host import ContainerHost
from pages.crashes import Crashes
from pages.data_commands import DataCommands
from pages.data_pages import DataPages
from pages.database_commands import DatabaseCommands
from pages.delivery_commands import DeliveryCommands
from pages.event_commands import EventCommands
from pages.events_project import EventsProject
from pages.first_admin import FirstAdministrator
from pages.flow_code import FlowCode
from pages.flow_pages import FlowPage, FlowsPage
from pages.flow_tests import FlowTests
from pages.hold_pages import HoldPages
from pages.project_commands import ProjectCommands
from pages.readiness import Readiness
from pages.record_sync import RecordSync
from pages.form_expired_page import FormExpiredPage
from pages.host_isolation import HostIsolation
from pages.http_project import HttpProject
from pages.monitor import Monitor
from pages.not_found_page import NotFoundPage
from pages.oauth2_project import OAuth2Project
from pages.order_ledger_project import OrderLedgerProject
from pages.overview_page import OverviewPage
from pages.overview_pages import BudgetsPage, FlowPicturePage, ReadinessPage, RecordCountsPage, SearchPage
from pages.package_installing import PackageInstalling
from pages.package_pages import PackagePage, PackagesPage
from pages.package_publishing import PackagePublishing
from pages.secrets_key import SecretsKey
from pages.package_switching import PackageSwitching
from pages.own_product import OwnProduct
from pages.postgres_project import PostgresProject
from pages.price_project import PriceProject
from pages.sap_project import SapProject
from pages.route_pages import DeliveryPage, RoutePage, RoutesPage
from pages.run_actions import RunActions
from pages.run_monitoring import RunMonitoring
from pages.duckdb_project import DuckDBProject
from pages.erp_control_api import ErpControlApi
from pages.erp_control_page import ErpControlPage
from pages.erp_program import ErpProgram
from pages.server_commands import ServerCommands
from pages.scenario_engine import ScenarioEngine
from pages.retired_role import RetiredRole
from pages.scheduling import Scheduling
from pages.server_log import ServerLog
from pages.sidebar import Sidebar
from pages.shop_webhook import ShopWebhook
from pages.sign_in_card import SignInCard
from pages.sign_in_page import SignInPage
from pages.simulator_control_api import SimulatorControlApi
from pages.simulator_control_page import SimulatorControlPage
from pages.release_rehearsal import ReleaseRehearsal
from pages.standard_setup import StandardSetup
from pages.template_project import TemplateProject
from pages.terminal import Terminal
from pages.user_commands import UserCommands
from pages.store_table import StoreTable
from pages.sync_pages import SyncPage
from pages.waits_pages import WhatWaitsPage, WhatWasSent
from pages.workers import Workers
from pages.workers_page import WorkersPage
from pages.pos_control_api import PosControlApi
from pages.pos_control_page import PosControlPage
from pages.pos_program import PosProgram
from support import auth, captions, docker, run_database, stack, world
from support.hub_receiver import HubReceiver
from support.simulator import Simulator


# Capabilities whose scenarios open no web page: with VIDEO=1 they are shown on
# a terminal-like page of the test's own (support/screen.py).
SCREEN_FEATURES = (
    "Project Commands",
    "Catalog and Settings",
    "Database upgrades",
    "Flow Library",
    "Flow Testing",
    "Logs and health",
    "Stored data",
    "Running Work",
    "Server Commands",
    "Crash Recovery",
    "Deliveries",
    "Approvals",
    "Connections",
    "Events and Readiness",
    "Connector Packages",
    "Postgres Connector",
    "DuckDB Connector",
    "Call Budgets",
    "SAP S4 CPI Connector",
    "http-connector",
    "Package Registry",
    "Package Install",
    "Package Switch",
    "Host Isolation",
    # The simulator's own: most of their scenarios drive its control API alone; a control-page
    # scenario records its page beside this one.
    "Simulator",
    "ERP 1 simulator",
    "POS 1 simulator",
)


def before_all(context):
    if not os.environ.get("OPENSPEC_ACCEPTANCE"):
        raise RuntimeError(
            "Run the suite via `python run_acceptance.py` (not plain `behave`).\n"
            "The wrapper extracts Gherkin from openspec/**/spec.md and composes the effective spec."
        )
    if stack.PRODUCT:  # ACCEPTANCE_PRODUCT=off: no product, no database (README)
        stack.start_all()
    context.suite = world.Run()


def after_all(context):
    suite = getattr(context, "suite", None)
    try:
        if suite is not None:
            suite.close()
    finally:
        try:
            docker.stop_all()  # the run's containers, networks and image
        finally:
            stack.stop_all()  # whatever closing the browser did, the app does not outlive the run


def before_scenario(context, scenario):
    # The run's database starts every scenario with no users, sessions or
    # sign-in attempts; the sign-ins kept for the run go with them.
    if stack.PRODUCT:
        run_database.reset_users()
    context.suite.signed_in_states.clear()
    auth.dispose_api()
    context.world = world.World(context.suite, scenario.name)
    # The page objects the steps use, one per screen or flow.
    context.monitor = Monitor(context.world)
    context.sign_in_page = SignInPage(context.world)
    context.not_found_page = NotFoundPage(context.world)
    context.overview = OverviewPage(context.world)
    context.sidebar = Sidebar(context.world)
    context.choose_password = ChoosePasswordPage(context.world)
    context.form_expired = FormExpiredPage(context.world)
    context.another_site = AnotherSite(context.world)
    context.first_admin = FirstAdministrator(context.world)
    context.user_commands = UserCommands(context.world)
    context.audit_log = AuditLog(context.world)
    context.users_pages = UsersPages(context.world)
    context.tokens_page = TokensPage(context.world)
    context.audit_pages = AuditPages(context.world)
    context.registry_pages = RegistryPages(context.world)
    context.own_product = OwnProduct(context.world)
    context.accessibility = AccessibilityCheck()
    context.terminal = Terminal(context.world)
    context.database_commands = DatabaseCommands(context.world)
    context.catalog = CatalogCommands(context.world)
    context.data_commands = DataCommands(context.world)
    context.flow_code = FlowCode(context.world, context.catalog)
    context.flow_tests = FlowTests(context.world)
    context.project_commands = ProjectCommands(context.world)
    context.server_log = ServerLog(context.world)
    context.workers = Workers(context.world, context.catalog)
    context.run_monitoring = RunMonitoring(context.world, context.user_commands)
    context.host_isolation = HostIsolation(context.world, context.workers, context.run_monitoring)
    context.server_commands = ServerCommands(context.world, context.catalog, context.project_commands, context.user_commands)
    context.retired_role = RetiredRole(context.world, context.server_commands, context.audit_log)
    context.package_publishing = PackagePublishing(context.world, context.project_commands, context.server_commands,
                                                   context.audit_log, context.server_log)  # fmt: skip
    context.package_installing = PackageInstalling(context.world, context.package_publishing, context.workers,
                                                   context.audit_log)  # fmt: skip
    context.package_switching = PackageSwitching(context.world, context.package_installing, context.catalog)
    context.scheduling = Scheduling(context.world, context.catalog, context.workers, context.server_commands)
    context.store_table = StoreTable(context.world, context.catalog, context.workers, context.scheduling)
    # The deliveries project, which the events-and-readiness scenarios extend (pages/events_project.py).
    context.delivery_project = EventsProject(context.world, context.catalog)
    context.events_project = context.delivery_project
    context.scenario_engine = ScenarioEngine(context.world, context.catalog, context.workers, context.server_commands,
                                             context.events_project)  # fmt: skip
    context.readiness = Readiness(context.world, context.events_project, context.scenario_engine)
    context.deliveries = DeliveryCommands(context.world, context.delivery_project, context.data_commands,
                                          context.server_commands)  # fmt: skip
    context.price_project = PriceProject(context.world, context.catalog, context.data_commands, context.server_commands)
    context.approvals = Approvals(context.price_project, context.server_commands)
    context.order_ledger = OrderLedgerProject(context.world, context.catalog, context.data_commands,
                                              context.server_commands)  # fmt: skip
    context.ledger_approvals = Approvals(context.order_ledger, context.server_commands)
    context.event_commands = EventCommands(context.world, context.events_project, context.deliveries)
    context.connection_project = ConnectionProject(context.world, context.catalog)
    context.connections = ConnectionCommands(context.world, context.connection_project, context.audit_log,
                                             context.workers, scenario.feature.name)  # fmt: skip
    context.secrets_key = SecretsKey(context.world, context.connections, context.audit_log)
    context.shop_webhook = ShopWebhook(context.world, context.events_project, context.scenario_engine,
                                       context.connections, context.event_commands, context.server_log)  # fmt: skip
    context.crashes = Crashes(context.world, context.catalog, context.data_commands, context.workers,
                              context.server_commands, context.connections)  # fmt: skip
    context.connector_project = ConnectorProject(context.world, context.catalog, context.workers, context.connections)
    context.postgres_project = PostgresProject(context.world, context.catalog, context.workers, context.connections)
    context.duckdb_project = DuckDBProject(context.world, context.catalog, context.workers, context.connections)
    context.http_project = HttpProject(context.world, context.catalog, context.workers, context.connections)
    context.dashboard = Dashboard(context.world, context.user_commands)
    context.connections_list = ConnectionsListPage(context.world)
    context.connector_listing = ConnectorListing(context.world, context.connections, context.dashboard,
                                                 context.accessibility)  # fmt: skip
    context.connection_page = ConnectionPage(context.world)
    context.sign_in_card = SignInCard(context.world)
    context.packages_page = PackagesPage(context.world)
    context.package_page = PackagePage(context.world)
    context.flows_page = FlowsPage(context.world)
    context.flow_page = FlowPage(context.world)
    context.routes_page = RoutesPage(context.world)
    context.route_page = RoutePage(context.world)
    context.delivery_page = DeliveryPage(context.world)
    context.what_waits_page = WhatWaitsPage(context.world)
    context.what_was_sent = WhatWasSent(context.world)
    context.hold_pages = HoldPages(context.world, context.approvals, context.audit_log)
    context.workers_page = WorkersPage(context.world)
    context.data_pages = DataPages(context.world)
    context.record_sync = RecordSync(context.world, context.events_project, context.scenario_engine,
                                     context.event_commands, context.server_commands, context.deliveries,
                                     context.audit_log)
    context.sync_page = SyncPage(context.world, context.dashboard)
    context.flow_picture = FlowPicturePage(context.world)
    context.record_counts = RecordCountsPage(context.world)
    context.readiness_page = ReadinessPage(context.world)
    context.budgets_page = BudgetsPage(context.world)
    context.search_page = SearchPage(context.world)
    context.run_actions = RunActions(context.world, context.catalog, context.audit_log)
    context.container_host = ContainerHost(context.world)
    context.standard_setup = StandardSetup(context.world, context.container_host)
    context.release_rehearsal = ReleaseRehearsal(context.world, context.project_commands)
    context.simulator = Simulator(context.world)
    context.simulator_page = SimulatorControlPage(context.world, context.simulator, context.accessibility)
    context.simulator_api = SimulatorControlApi(context.simulator)
    context.erp_api = ErpControlApi(context.simulator)
    context.erp_program = ErpProgram(context.simulator)
    context.erp_page = ErpControlPage(context.world, context.simulator, context.accessibility)
    context.hub_receiver = HubReceiver()
    context.pos_program = PosProgram(context.simulator)
    context.pos_api = PosControlApi(context.simulator)
    context.pos_page = PosControlPage(context.world, context.simulator, context.accessibility)
    context.connection_tokens = ConnectionTokens(context.world)
    context.given_tokens = GivenTokens(context.simulator)
    context.oauth2_project = OAuth2Project(context.world, context.catalog, context.workers, context.connections,
                                           context.simulator, context.connection_tokens, context.given_tokens,
                                           context.pos_program)  # fmt: skip
    context.budget_project = BudgetProject(context.world, context.workers, context.catalog, context.server_commands)
    context.budgets = BudgetCommands(context.world, context.server_commands, context.audit_log)
    context.sap_project = SapProject(context.world, context.catalog, context.workers, context.connections,
                                     context.simulator, context.server_commands)  # fmt: skip
    context.template_project = TemplateProject(context.world, context.project_commands, context.simulator)
    if scenario.feature.name in SCREEN_FEATURES:
        context.world.screen.open()  # VIDEO=1 only: these scenarios open no web page


def after_scenario(context, scenario):
    terminal = getattr(context, "terminal", None)
    if terminal is not None:
        terminal.close()  # the other program lets go of its port
    catalog = getattr(context, "catalog", None)
    if catalog is not None:
        catalog.close()  # the scenario's definitions files
    flow_code = getattr(context, "flow_code", None)
    if flow_code is not None:
        flow_code.close()  # the scenario's package
    flow_tests = getattr(context, "flow_tests", None)
    if flow_tests is not None:
        flow_tests.close()  # the scenario's project
    scheduling = getattr(context, "scheduling", None)
    if scheduling is not None:
        scheduling.close()  # the scenario's second server
    workers = getattr(context, "workers", None)
    if workers is not None:
        workers.close()  # the scenario's workers, stopped, and its package folders
    crashes = getattr(context, "crashes", None)
    if crashes is not None:
        crashes.close()  # the shop and the warehouse outside, and the scenario's package
    budget_project = getattr(context, "budget_project", None)
    if budget_project is not None:
        budget_project.close()  # the scenario's stub shop and its package's folder
    host_isolation = getattr(context, "host_isolation", None)
    if host_isolation is not None:
        host_isolation.close()  # the run's worker running its hosts unisolated, stopped
    package_installing = getattr(context, "package_installing", None)
    if package_installing is not None:
        package_installing.close()  # the workers' cache of environments, once they have stopped
    server_commands = getattr(context, "server_commands", None)
    if server_commands is not None:
        server_commands.close()  # the scenario's listener and scratch folder
    delivery_project = getattr(context, "delivery_project", None)
    if delivery_project is not None:
        delivery_project.close()  # the scenario's project and its warehouse's folder
    price_project = getattr(context, "price_project", None)
    if price_project is not None:
        price_project.close()  # the scenario's price project and its tills
    order_ledger = getattr(context, "order_ledger", None)
    if order_ledger is not None:
        order_ledger.close()  # the scenario's project of orders and its ledger
    connection_project = getattr(context, "connection_project", None)
    if connection_project is not None:
        connection_project.close()  # the scenario's package folder
    connector_project = getattr(context, "connector_project", None)
    if connector_project is not None:
        connector_project.close()  # the scenario's connector packages, flow package and till
    oauth2_project = getattr(context, "oauth2_project", None)
    if oauth2_project is not None:
        oauth2_project.close()  # the scenario's connector packages, flow packages and token addresses
    sap_project = getattr(context, "sap_project", None)
    if sap_project is not None:
        sap_project.close()  # the scenario's flow package and its folder
    postgres_project = getattr(context, "postgres_project", None)
    if postgres_project is not None:
        postgres_project.close()  # the scenario's flow package, and its shop database with its users
    duckdb_project = getattr(context, "duckdb_project", None)
    if duckdb_project is not None:
        duckdb_project.close()  # the scenario's flow package, its shop file and the report program that has it open
    http_project = getattr(context, "http_project", None)
    if http_project is not None:
        http_project.close()  # the scenario's flow package, its shops and their accounts server
    package_publishing = getattr(context, "package_publishing", None)
    if package_publishing is not None:
        package_publishing.close()  # the team's own package index stops, the copies of package files go
    template_project = getattr(context, "template_project", None)
    if template_project is not None:
        template_project.close()  # the scenario's shop database, with its users
    project_commands = getattr(context, "project_commands", None)
    if project_commands is not None:
        project_commands.close()  # the scenario's project folder
    release_rehearsal = getattr(context, "release_rehearsal", None)
    if release_rehearsal is not None:
        release_rehearsal.close()  # the release's package index and folders
    simulator = getattr(context, "simulator", None)
    if simulator is not None:
        simulator.close()  # its HTTP client; the World stops it after the pages close
    hub_receiver = getattr(context, "hub_receiver", None)
    if hub_receiver is not None:
        hub_receiver.close()  # the stand-in for the hub lets go of its port
    standard_setup = getattr(context, "standard_setup", None)
    container_host = getattr(context, "container_host", None)
    try:
        if standard_setup is not None:
            standard_setup.close()  # `docker compose down -v`, before its Postgres and network go
    finally:
        if container_host is not None:
            container_host.close()  # the scenario's containers and network, their logs kept
    scenario_world = getattr(context, "world", None)
    if scenario_world is None:
        return
    failed = scenario.status.name in ("failed", "error", "hook_error")
    console_errors = list(scenario_world.console_errors)
    for shot in scenario_world.close(failed or bool(console_errors)):
        _embed_in_report(context, shot)
    # Any error in the browser's console fails the scenario, even when every
    # step passed: it is how a script or a style the content policy blocks shows.
    if console_errors and not failed:
        raise AssertionError(
            "the browser's console showed %d error(s):\n%s"
            % (len(console_errors), "\n".join("  %s: %s" % item for item in console_errors))
        )


def before_step(context, step):
    if world.VIDEO:
        captions.before_step(context.world, step)


def after_step(context, step):
    if world.VIDEO:
        captions.after_step(context.world, step)


def _embed_in_report(context, screenshot):
    """A failed scenario's screenshot goes into the HTML report, under its last
    step; the file stays in reports/screenshots/ either way."""
    data = base64.b64encode(screenshot.read_bytes()).decode("ascii")
    for formatter in context._runner.formatters:
        if hasattr(formatter, "embedding"):
            try:
                formatter.embedding("image/png", data, screenshot.name)
            except Exception:  # noqa: BLE001 - the report is a convenience; the file is the record
                pass
