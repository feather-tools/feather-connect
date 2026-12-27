"""The HTTP connector's scenarios' project: the flow package "shop-flows", which reads the orders of a
shop's JSON web API (support/json_shop.py) and writes prices and orders to it through the built-in
package `fcon-connector-http`, installed, recorded, run and delivered (specs: http-connector,
sign-in-choice, connections; openspec/changes/http-connector).

It builds on pages/flow_runs.py for running a flow package and on pages/connector_project.py for
installing the workspace's own `packages/connectors/fcon-connector-http` into the flow package's
`src` and recording its definitions. What the developer declares follows the scenario's words, in
the package's own names (`http.PageNumber`, `http.SetById` and so on):

- the dataset "orders", reading "/orders" through the connection "shop-api", and the flow
  "orders-in" reading it into memory;
- the route "prices-to-shop" of the flow "prices-out", or the route "orders-to-shop" of the flow
  "orders-out", each sending a dataset the flow's code reads whole from a file of the scenario's
  (`deliver` writes it), so a record taken out of the file is a delete.

The flow's code notes the settings each read was given in a file of the scenario's folder, secrets
revealed, for the steps to look for a key there; told to (`log_everything`), it also logs all it was
given, the web client's own insides among it. A second package, "fcon-connector-shop", is a
connector of the suite's own whose choice of sign-in keeps its key as a plain setting.

The connection's sides are set by the operator's commands (`fcon connections set shop-api
read.sign_in api_key` and so on, `choose`); pages/sign_in_card.py sets them on the page. A side a
scenario's words don't speak of is set to no sign-in, just before it is used.
"""

import json
import tomllib
from datetime import UTC, datetime
from decimal import Decimal

import psycopg

from pages import data_commands as dc
from pages.connection_commands import SECRET_TABLE
from pages.connector_packages import write_connector
from pages.connector_project import CATALOG, FIRST_VERSION, MODULE, PACKAGE, READ, WRITE
from pages.flow_runs import FlowRuns
from support import json_shop as shop_api
from support import stack
from support.json_shop import JsonShop
from support.token_address import TokenAddress

HTTP_PACKAGE = "fcon-connector-http"
HTTP_FOLDER = stack.REPO_ROOT / "packages" / "connectors" / HTTP_PACKAGE
CONNECTION = "shop-api"
SECOND_VERSION = "1.1"  # the flow package's, once the developer changed its code

# -- how a side signs in: the kinds by the words, and what the shop accepts of each ------------------

NO_SIGN_IN, API_KEY, PASSWORD = "none", "api_key", "password"
CLIENT_DETAILS, REFRESH_TOKEN = "client_details", "refresh_token"
KINDS = {"no sign-in": NO_SIGN_IN, "an API key": API_KEY, "a user and password": PASSWORD,
         "OAuth2 with client details": CLIENT_DETAILS, "OAuth2 with a refresh token": REFRESH_TOKEN}  # fmt: skip
KIND, BASE_URL, HEADER, USER = "sign_in", "base_url", "header", "user"
TOKEN_URL, CLIENT_ID = "token_url", "client_id"
KEY_SECRET, PASSWORD_SECRET = "api-key", "password"
CLIENT_SECRET, REFRESH_SECRET = "client-secret", "refresh-token"
DEFAULT_HEADER = "X-Api-Key"
SHOP_KEY, REFUSED_KEY = "sh0p-k3y-0f-the-trial", "n0t-the-sh0ps-k3y"
SHOP_USER, SHOP_PASSWORD = "feather", "p4ss-0f-the-trial"
SHOP_CLIENT, SHOP_CLIENT_SECRET = "feather-reads", "cl1ent-s3cret-0f-the-trial"
SHOP_REFRESH_TOKEN = "r3fresh-t0ken-0f-the-trial"

# -- the flow package --------------------------------------------------------------------------------

ORDERS, ORDERS_IN = "orders", "orders-in"
ORDER_COPIES = "order-copies"  # the route of the flow "orders-in", into memory
ONE_ORDER, MISTYPED_ONE = "/orders/{key}", "/order/{key}"  # one order's path, and one the shop's API doesn't have
PRICES_ROUTE, PRICES_OUT = "prices-to-shop", "prices-out"
ORDERS_ROUTE, ORDERS_OUT = "orders-to-shop", "orders-out"
CHANGED_PARAM, CHANGED_FIELD = shop_api.CHANGED_PARAM, shop_api.UPDATED_AT
NESTED = '"data.orders"'  # where the shop's answer holds its orders, as the flow's code says it
GIVEN_FILE, LOG_MARKER, RECORDS_FILE = "given.jsonl", "log-everything", "%s.jsonl"
GIVEN_LINE = "the read was given"  # the start of each line the flow logs of what it was given

# How the pages follow, by the words of the outline: the shop's way, and the flow's code for it.
_AFTER_LAST = "following"  # the flow's own function, in its code
WAYS = {
    "a page number": (shop_api.BY_PAGE, 'http.PageNumber("%s", size=%d)' % (shop_api.PAGE_PARAM, shop_api.PAGE_SIZE)),
    "an offset": (shop_api.BY_OFFSET, 'http.Offset("%s", size=%d, size_param="%s")' % (
        shop_api.OFFSET_PARAM, shop_api.PAGE_SIZE, shop_api.LIMIT_PARAM)),
    "a cursor in the answer": (shop_api.BY_CURSOR, 'http.CursorIn("%s", "%s")' % (
        shop_api.NEXT_CURSOR, shop_api.CURSOR_PARAM)),
    "a link to the next page": (shop_api.BY_LINK, "http.NextLink()"),
    "a function of the flow's own": (shop_api.BY_LAST, _AFTER_LAST),
}  # fmt: skip

# The calls that write an order or a price, as the flow's code gives them.
SET_PRICE, DELETE_PRICE = 'http.Call("PUT", "/prices/{key}")', 'http.Call("DELETE", "/prices/{key}")'
SET_ORDER, CREATE_ORDER = 'http.Call("PUT", "/orders/{key}")', 'http.Call("POST", "/orders")'
UPDATE_ORDER = 'http.Call("PATCH", "/orders/{id}")'  # by the shop's own id for an order it created, never the hub's
UPDATE_BY_OUR_ID = 'http.Call("PATCH", "%s{key}")' % shop_api.BY_REFERENCE  # by the number the hub knows it as
SET_BY_ID, SAME_KEY = "http.SetById()", "http.IdempotencyKey()"
# How a repeat does no harm, by the words of the outline: the flow's code for the calls and the way.
REPEATS = {
    "setting it by its id": {"set": SET_ORDER, "repeat": SET_BY_ID},
    "sending the same idempotency key": {"create": CREATE_ORDER, "repeat": SAME_KEY},
    "naming it by an external id": {"create": CREATE_ORDER, "update": UPDATE_BY_OUR_ID,
                                    "repeat": 'http.ExternalId("%s")' % shop_api.EXTERNAL_ID},
    "searching for it first": {"create": CREATE_ORDER, "update": UPDATE_ORDER,
                               "repeat": 'http.SearchFirst("%s?%s={key}", records=%s, key="%s")' % (
                                   shop_api.ORDERS_PATH, shop_api.NUMBER_PARAM, NESTED, shop_api.NUMBER)},
}

# -- what the hub says (the messages agreed with the product, design decisions 2 to 6) -----------------

NOT_SET = "the API key of the %s side of %s isn't set"
REFUSED = "%s's system refused the API key of the %s side: check the connection's sign-in"
ELSEWHERE = "a signed-in call may go only to the side's base address, not %s"
NO_LIST = 'the answer of %s has no list at "%s"'
MORE_PAGES = "the answer of %s has more pages, and the flow names no way they follow"
PATH_FINDS_NONE = "the path for one record, %s, finds none"
FETCHED_NOT_FOUND = "fetching record %d by its path answered not found: check the one= path"  # a test's failed line
PAGE_ANSWERED = "page %d of %s answered %d"
CURSOR_TWICE = "the cursor came back a second time"
KEY_NOT_SECRET = "the API key of the sign-in must be a secret"
NEEDS_REPEAT, NOT_FOR_CREATE = "needs-option", "repeat-not-safe-for-create"  # the refusals' codes
KEEPS_CREATES_SAFE = ("IdempotencyKey", "ExternalId", "SearchFirst")  # the ways that make a create safe to repeat
MISSING_KEPT = "missing-records-kept"  # the check's warning of a stream that names no path for one record
CHECK_PASSES, CHECK_FAILS = "the check passes", "the check fails"

REMOVED = "delete"  # the audit record's action for a row removed
SET_ASIDE_FLAG, JSON_FLAG = "set-aside", "--json"
EVENT_WAITS = "waiting"
_EVENTS = """
    SELECT event.state, event.tries FROM fcon.inbox_event AS event
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = event.tenant_id AND dataset.id = event.dataset_id
    WHERE dataset.name = %(dataset)s ORDER BY event.created_at
"""

# "Time passes": the wait before a delivery's next try (the first is up to a minute), skipped.
_TRY_DELIVERIES_NOW = """
    UPDATE fcon.task AS task SET not_before = statement_timestamp()
    FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE task.tenant_id = delivery.tenant_id AND task.delivery_id = delivery.id AND route.name = %(name)s
        AND task.state = 'queued' AND task.not_before > statement_timestamp()
"""

_FLOW_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "A shop's flows through its web API: a package of the acceptance suite."
requires-python = ">=3.14"
dependencies = ["fcon-sdk", "%(connector)s"]
"""
_FCON_TOML = "# The contract of the flow library this package is written for.\ncontract = 1\n"
_FLOW_INIT = '"""A shop\'s flows through its web API: written by the acceptance suite."""\n'
_FLOWS_HEAD = '''"""A shop's flows through its web API: version %(version)s.

Read and written through the connector for JSON web APIs, by its stream and operation "records".
"""

import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import %(module)s as http
import fcon_sdk as fc
from fcon_sdk.testing import FetchingMemorySource, MemoryDestination

FOLDER = Path(%(folder)r)


def _held(settings):
    """Every setting the code was given, by its name, a secret's value among them."""
    held = {}
    for name in dir(settings):
        value = getattr(settings, name, None)
        if name.startswith("_") or callable(value):
            continue
        try:
            held[name] = value.reveal() if isinstance(value, fc.Secret) else str(value)
        except fc.FlowCodeError:
            held[name] = None
    return held


def _everything(given, depth=3):
    """The text of an object and of what it holds inside, down to `depth`."""
    inside = getattr(given, "__dict__", None) or {}
    return "%%r %%s" %% (given, {name: _everything(each, depth - 1) for name, each in inside.items()} if depth else "")


def noting(source):
    """The source, each read of which first notes the settings it was given, and logs all it was given when told to."""
    read = source.read

    def noted(ctx, pos, partition=None):
        with (FOLDER / "%(given)s").open("a", encoding="utf-8") as file:
            file.write(json.dumps(_held(ctx.settings)) + "\\n")
        if (FOLDER / "%(log_marker)s").exists():
            ctx.log.warning("%(given_line)s %%s %%s %%s", _held(ctx.settings), _everything(ctx), (pos, partition))
        yield from read(ctx, pos, partition)

    source.read = noted
    return source


def orders_by_number(answer):
    """The orders of an answer that holds each under its number."""
    return list(answer.body["orders"].values())


def following(request, answer):
    """The next call for orders, from after the last one given, while the answer says there are more."""
    if not answer.body["%(more)s"]:
        return None
    return request.with_params(%(after)s=answer.body["data"]["orders"][-1]["id"])


class FileSource(FetchingMemorySource):
    """The records the scenario wrote to a file of its folder, read afresh each time, whole; a record the file
    no longer has is deleted when the hub asks for it by its key."""

    def __init__(self, name, key):
        super().__init__(key=key)
        self.name = name

    def _load(self):
        """The file's records, none kept of an earlier read, since the process that runs this code may be used again."""
        self.records.clear()
        text = (FOLDER / self.name).read_text(encoding="utf-8")
        self.put(*(json.loads(line, parse_float=Decimal) for line in text.splitlines()))

    def read(self, ctx, pos, partition=None):
        """Every record of the file, as the memory source reads its own."""
        self._load()
        yield from super().read(ctx, pos, partition)

    def fetch(self, ctx, keys):
        """The file's records of these keys, and a delete of each it no longer has."""
        self._load()
        yield from super().fetch(ctx, keys)
'''
_ORDERS = '''

orders = fc.Dataset(
    "%(dataset)s",
    source=noting(http.package.stream("records", connection="%(connection)s", %(options)s)),%(change)s
)
orders_in = fc.Flow("%(flow)s", orders, to=[MemoryDestination("%(copies)s")])
'''
_NAMED_BY_EVENTS = "\n    change=fc.Events(),"  # the dataset is told of changes by events, and fetches each
_ROUTE = '''

to_send = fc.Dataset("to-send", source=FileSource("%(records)s", "%(key)s"), key="%(key)s",
                     change=fc.Full(delete_cap=1.0), allow_empty=True)
sends = fc.Flow("%(flow)s", to_send, to=[fc.Route(
    http.package.operation("records", connection="%(connection)s", key="%(key)s", %(options)s),
    name="%(route)s",
)])
'''

# -- a connector package whose choice of sign-in keeps its key as a plain setting -------------------------

OWN_PACKAGE, OWN_MODULE, OWN_VERSION = "fcon-connector-shop", "fcon_connector_shop", "1.0.0"
_OWN_CONNECTOR = '''"""A connector for a shop's web API that offers an API key, its key declared as a plain setting."""

from typing import Literal

import fcon_sdk as fc
from fcon_sdk.kit import ApiKey, ConnectorPackage, NoSignIn, SignInChoice, Stream


class ShopSettings(fc.Settings):
    """The shop's address, how a side signs in, and its key: a plain setting, which the hub refuses."""

    sign_in: Literal["none", "api_key"]
    base_url: str
    header: str = "X-Api-Key"
    api_key: str | None = None


class Orders(fc.Source):
    """The shop's orders."""

    def read(self, ctx, pos, partition=None):
        """No order: the scenario only records this read."""
        yield fc.Block(last=True)


package = ConnectorPackage(
    name="%(package)s",
    system="the shop",
    connection=ShopSettings,
    streams=(Stream("orders", Orders, key="id", change=fc.Full()),),
    sign_in=SignInChoice(
        kind="sign_in", base_url="base_url",
        kinds={"none": NoSignIn(), "api_key": ApiKey(header="header", key="api_key")},
    ),
)
'''
_OWN_FLOWS = '''"""A shop's flows through a connector package of its own."""

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

from %(module)s import package as shop

orders = fc.Dataset("%(dataset)s", source=shop.stream("orders", connection="%(connection)s"))
orders_in = fc.Flow("%(flow)s", orders, to=[MemoryDestination("order-copies")])
'''


def http_version():
    """The version of the workspace's connector for JSON web APIs."""
    project = HTTP_FOLDER / "pyproject.toml"
    if not project.is_file():
        raise AssertionError("the workspace has no %s yet" % HTTP_PACKAGE)
    return tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"]


def clock(text):
    """The words' time of day ("09:50") on the scenarios' day, in UTC."""
    hours, minutes = (int(part) for part in text.split(":"))
    return datetime(2026, 12, 21, hours, minutes, tzinfo=UTC)


def changed_at(number, text, **more):
    """An order the shop changed at that time of the scenarios' day."""
    return shop_api.order(number, updated_at=clock(text).isoformat(), **more)


def _options(given):
    """Options as the flow's code gives them: 'path="/orders", key="id"'."""
    return ", ".join("%s=%s" % (name, code) for name, code in given.items() if code is not None)


class HttpProject(FlowRuns):
    """The scenario's shop, its flow package, its connection's sides, and what its runs read, wrote and noted."""

    def __init__(self, world, catalog, workers, connections):
        super().__init__(world, catalog, workers, connections)
        self.shop = JsonShop()
        self.other_shop = JsonShop()  # another address: where a redirect leads, or a side is moved to
        self.tokens = TokenAddress()  # the shop's accounts server, for a side that signs in with OAuth2
        self.http_installed = False
        self.in_use = False  # whether the scenario speaks of this project
        self.with_own_connector = False  # the flow reads through the suite's own connector package
        self.orders_options = {"path": '"/orders"', "records": NESTED, "key": '"id"'}  # the stream's, in code
        self.orders_change = ""  # the dataset's own way of finding changes, in the code's words
        self.sides_chosen = set()  # the sides the operator has chosen a kind for
        self.latest_order_named = None  # by an event whose fetch failed
        self.versions_before = 0  # how many versions the dataset had before the latest run

    def close(self):
        """The scenario's folders, its shops and its accounts server."""
        super().close()
        for server in (self.shop, self.other_shop, self.tokens):
            server.close()

    @staticmethod
    def is_connection(name):
        """Whether a connection the words name is the shop's web API."""
        return name == CONNECTION

    # -- the flow package -------------------------------------------------------------------

    def ensure_installed(self):
        """The connector package installed where the flow's code finds it, unless it is."""
        if self.http_installed:
            return
        if self.with_own_connector:
            folder = write_connector(self.scenario_folder, OWN_PACKAGE, OWN_MODULE, OWN_VERSION,
                                     _OWN_CONNECTOR % {"package": OWN_PACKAGE}, "shop")  # fmt: skip
            self._install(folder, OWN_PACKAGE, OWN_VERSION)
        else:
            self._install(HTTP_FOLDER, HTTP_PACKAGE, http_version())
        self.http_installed = True

    def _installed_note(self):
        return "with the connector for JSON web APIs %s" % http_version()

    def _flows_code(self):
        """The code of the flow package's module, as the scenario declared it."""
        if self.with_own_connector:
            return _OWN_FLOWS % {"module": OWN_MODULE, "dataset": ORDERS, "connection": CONNECTION, "flow": ORDERS_IN}
        head = _FLOWS_HEAD % {
            "version": self.version, "module": HTTP_PACKAGE.replace("-", "_"), "folder": str(self.scenario_folder),
            "given": GIVEN_FILE, "log_marker": LOG_MARKER, "given_line": GIVEN_LINE, "more": shop_api.MORE,
            "after": shop_api.AFTER_PARAM,
        }  # fmt: skip
        return head + "".join(self.declared.values())

    def _write_flow_package(self):
        connector = OWN_PACKAGE if self.with_own_connector else HTTP_PACKAGE
        names = {"package": PACKAGE, "version": self.version, "connector": connector}
        code = self.site / MODULE
        code.mkdir(parents=True, exist_ok=True)
        (self.folder / "pyproject.toml").write_text(_FLOW_PYPROJECT % names, encoding="utf-8")
        (self.folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (code / "__init__.py").write_text(_FLOW_INIT, encoding="utf-8")
        (code / "flows.py").write_text(self._flows_code(), encoding="utf-8")

    def write_for_check(self):
        """The flow package written, its connector package installed, for `fcon check` to run in its folder."""
        self.ensure_installed()
        self._write_flow_package()
        return self.folder

    # -- what the developer declares ---------------------------------------------------------

    def declare_orders(self, by_events=False, **options):
        """The dataset "orders" reading the shop's orders, and the flow "orders-in" reading it into memory: "the
        flow" from now on. `options` are the stream's in the code's words, over those given before; None leaves
        one out. With `by_events` the dataset is told of changes by events that only name an order."""
        self.in_use = True
        self.orders_options.update(options)
        self.orders_change = _NAMED_BY_EVENTS if by_events else self.orders_change
        self.declared[ORDERS] = _ORDERS % {"dataset": ORDERS, "connection": CONNECTION, "flow": ORDERS_IN,
                                           "options": _options(self.orders_options), "change": self.orders_change,
                                           "copies": ORDER_COPIES}  # fmt: skip
        self.latest_dataset, self.flow = ORDERS, ORDERS_IN

    def declare_changed_since(self, minutes):
        """The orders asked for by when they changed, looking back `minutes`."""
        self.declare_orders(changed='http.ChangedSince("%s", field="%s")' % (CHANGED_PARAM, CHANGED_FIELD),
                            overlap="timedelta(minutes=%d)" % minutes)  # fmt: skip

    def _declare_route(self, route, flow, key, options):
        """A route of its own flow, sending the records of a file through the operation "records"."""
        self.in_use = True
        self.declared[route] = _ROUTE % {"route": route, "flow": flow, "key": key, "connection": CONNECTION,
                                         "records": RECORDS_FILE % route, "options": _options(options)}  # fmt: skip
        self.latest_dataset, self.flow, self.route = "to-send", flow, route

    def declare_prices_route(self):
        """The route "prices-to-shop": a price set by its sku, and deleted."""
        self._declare_route(PRICES_ROUTE, PRICES_OUT, shop_api.SKU,
                            {"set": SET_PRICE, "delete": DELETE_PRICE, "repeat": SET_BY_ID})  # fmt: skip

    def declare_orders_route(self, **options):
        """The route "orders-to-shop", with these calls and this way to repeat, in the code's words."""
        self._declare_route(ORDERS_ROUTE, ORDERS_OUT, shop_api.ID, options)

    def use_own_connector(self):
        """The flow reads the orders through the suite's own connector package, its key a plain setting."""
        self.in_use = self.with_own_connector = True

    # -- recording -----------------------------------------------------------------------------

    def record(self):
        """The flow package recorded, unless it is; reading the orders when the scenario declared nothing."""
        self.in_use = True
        if not self.declared:
            self.declare_orders()
        if not self.recorded:
            self.write_catalog("%s %s" % (PACKAGE, FIRST_VERSION))

    def record_new_version(self):
        """The flow package as declared now recorded as its next version, which the worker started next runs: the one
        running the version before it is stopped."""
        if self.workers.is_running():
            self.workers.stop()
        self.write_catalog("%s %s" % (PACKAGE, SECOND_VERSION))

    def try_to_record(self, version=FIRST_VERSION):
        """The flow library writes that version's definitions: its answer, a refusal kept (`library_answer`)."""
        self.version = version
        path = self.scenario_folder / ("%s-%s.definitions.json" % (PACKAGE, version))
        return self._library(CATALOG, str(path), PACKAGE, version)

    def recording_refused_saying(self, text):
        """Why the latest recording was not refused by the flow library, saying `text`, if it was not."""
        refusal = self.library_answer.refusal() if self.library_answer else None
        if refusal is None or text not in refusal.get("message", ""):
            return "expected recording to be refused, saying %r; %r" % (text, self.library_answer)
        return None

    def ensure_recorded(self):
        """The flow package recorded, and each side it uses given no sign-in, unless the operator chose one."""
        self.record()
        for side, used in ((READ, ORDERS in self.declared), (WRITE, self.route is not None)):
            if used and side not in self.sides_chosen:
                self.choose(side, NO_SIGN_IN)

    # -- the connection's sides -------------------------------------------------------------------

    def shop_takes(self, kind):
        """From now on the shop signs a program in as `kind` says, with the values the scenarios give a side."""
        if kind in (CLIENT_DETAILS, REFRESH_TOKEN):
            self.tokens.signs_in(SHOP_CLIENT, SHOP_CLIENT_SECRET,
                                 SHOP_REFRESH_TOKEN if kind == REFRESH_TOKEN else None)  # fmt: skip
        self.shop.sign_in = {
            NO_SIGN_IN: shop_api.no_sign_in, API_KEY: lambda: shop_api.by_key(DEFAULT_HEADER, SHOP_KEY),
            PASSWORD: lambda: shop_api.by_password(SHOP_USER, SHOP_PASSWORD),
            CLIENT_DETAILS: lambda: shop_api.by_token(self.tokens),
            REFRESH_TOKEN: lambda: shop_api.by_token(self.tokens),
        }[kind]()  # fmt: skip

    def _values(self, kind):
        """The settings and secrets a side needs for `kind`, with the values the shop accepts."""
        oauth2 = {TOKEN_URL: self.tokens.address(), CLIENT_ID: SHOP_CLIENT} if "_" in kind and kind != API_KEY else {}
        settings = {API_KEY: {HEADER: DEFAULT_HEADER}, PASSWORD: {USER: SHOP_USER}}.get(kind, oauth2)
        secrets = {NO_SIGN_IN: {}, API_KEY: {KEY_SECRET: SHOP_KEY}, PASSWORD: {PASSWORD_SECRET: SHOP_PASSWORD},
                   CLIENT_DETAILS: {CLIENT_SECRET: SHOP_CLIENT_SECRET},
                   REFRESH_TOKEN: {CLIENT_SECRET: SHOP_CLIENT_SECRET, REFRESH_SECRET: SHOP_REFRESH_TOKEN}}[kind]  # fmt: skip
        return settings, secrets

    def choose(self, side, kind, address=None, header=None, key=SHOP_KEY):  # noqa: PLR0913 - what a side's words give
        """As setup: the operator chooses `kind` for the side with the command line, each value the shop accepts set,
        unless the words give another `address`, `header` or `key`; a `key` of None sets none. The addresses go
        first, since a new one clears the side's secrets."""
        self.record()
        settings, secrets = self._values(kind)
        if kind == API_KEY:
            settings = {HEADER: header or DEFAULT_HEADER}
            secrets = {KEY_SECRET: key} if key is not None else {}
        for setting, value in {BASE_URL: address or self.shop.address(), KIND: kind, **settings}.items():
            self.connections.has_set_side_setting(CONNECTION, side, setting, value)
        for secret, value in secrets.items():
            self.connections.has_set_side_secret(CONNECTION, side, secret, value)
        self.sides_chosen.add(side)

    def side_shows_key(self, side):
        """How `fcon connections show` shows the side's API key ("Set" or "Not set"), or None when it lists none."""
        row, _shown = self.connections.row(CONNECTION, self.connections.side_name(side, KEY_SECRET))
        return row.value if row else None

    def worker_hosting(self):
        """As setup: the flow package recorded, and a worker on its folder, seen live and hosting it."""
        self.ensure_recorded()
        version = self.recorded[-1]
        self.workers.folders[(PACKAGE, version)] = self.folder
        why = self.workers.running((PACKAGE, version))
        if why is not None:
            raise AssertionError(why)

    def test(self):
        """The operator tests the connection "shop-api" with the flow package's code."""
        self.record()
        return self.connections.test(CONNECTION, folder=self.folder)

    def key_removal_problem(self, side, key):
        """Why the audit log has no record of the side's API key removed, or a record holding `key`, if either."""
        records = self.connections.audit_log.records()
        name = self.connections.side_name(side, KEY_SECRET)
        removed = [record for record in records if record.get("table_name") == SECRET_TABLE
                   and record.get("action") == REMOVED and (record.get("before") or {}).get("secret") == name]  # fmt: skip
        if not removed:
            return "no audit record of %s removed\n%s" % (name, self.connections.audit_log._show(records))
        return "an audit record holds the key" if key in json.dumps(records, default=str) else None

    # -- runs -----------------------------------------------------------------------------------------

    def _queue(self):
        """A run of the flow, the dataset's versions counted before it."""
        self.ensure_recorded()
        self.versions_before = len(self.versions())
        return super()._queue()

    def run_to_end(self):
        """A run of the flow, to its end, well or not: the steps after it say which was meant."""
        self.workers.run_ended(self.run_failing())

    def read_failed_after_its_tries(self, *texts):
        """Why the latest run did not fail saying every one of `texts` once the hub gave its read every try, if it did
        not: "time passes" over the half hour of waits between them."""
        self.workers.run_ended_waits_skipped(self.runs_of_flow[-1])
        return self.read_failed_saying(*texts)

    def run_well(self):
        """A run of the flow, to its end: why it did not succeed, if it did not."""
        self.run_to_end()
        return self.workers.run_succeeded(self.runs_of_flow[-1])

    def read_while_shop_holds(self, *numbers):
        """The flow run well while the shop holds those orders alone: the dataset holds them; then the shop holds again
        what it held."""
        held, self.shop.orders = self.shop.orders, {}
        self.shop.holds_orders(*(shop_api.order(number) for number in numbers))
        self.run()
        self.shop.orders = held or self.shop.orders

    def deliver(self, *records):
        """The route's flow run with these records, and no other, to its deliveries' end, each applied."""
        lines = "".join(self._line(record) + "\n" for record in records)
        (self.scenario_folder / (RECORDS_FILE % self.route)).write_text(lines, encoding="utf-8")
        self.run()

    def between_looks_at_deliveries(self):
        """Skips the wait before a delivery's next try ("time passes"); the tries are the hub's own."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            connection.execute(_TRY_DELIVERIES_NOW, {"name": self.full_name(self.route)})

    @staticmethod
    def _line(record):
        """A record as a JSON line, an amount of money as the number it is ("135.00" stays 135.00)."""
        shown = ("%s: %s" % (json.dumps(name), value if isinstance(value, Decimal) else json.dumps(value))
                 for name, value in record.items())  # fmt: skip
        return "{%s}" % ", ".join(shown)

    # -- what the dataset holds ------------------------------------------------------------------------

    def versions(self):
        """The latest dataset's sealed versions, oldest first, each with how it changed each record."""
        if not self.recorded:
            return []
        result = self._fcon([dc.DATA, dc.VERSIONS, self.full_name(self.latest_dataset), dc.RECORDS_FLAG])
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

    def new_versions(self):
        """The versions the latest run sealed."""
        return self.versions()[self.versions_before :]

    def orders_held(self):
        """The orders the dataset holds now, by their number: the latest of each, those deleted left out."""
        held = {int(record[shop_api.ID]): record for record in self.stored(ORDERS)}
        last = {key: how for version in self.versions() for key, how in version.records}
        return {number: record for number, record in held.items() if last.get(str(number)) != "deleted"}

    def order_ids_stored(self, dataset):
        """The numbers of the orders the dataset holds now, sorted."""
        assert dataset == ORDERS, "the suite's dataset is %s" % ORDERS
        problem = self.workers.run_succeeded(self.runs_of_flow[-1]) if self.runs_of_flow else None
        assert problem is None, problem
        return sorted(self.orders_held())

    def holds_order(self, number, total=None):
        """Whether the dataset holds that order now (with that total, when given)."""
        held = self.orders_held().get(number)
        return held is not None and (total is None or Decimal(str(held[shop_api.TOTAL])) == total)

    def comes_to_hold(self, number):
        """Why the dataset did not come to hold the order in time, if it did not."""
        return self.comes_to(lambda: self.holds_order(number), "hold order %d" % number)

    def no_longer_holds(self, number):
        """Why the dataset did not come to drop the order in time, if it did not."""
        return self.comes_to(lambda: not self.holds_order(number), "drop order %d" % number)

    def _events(self):
        """The dataset's events in the inbox, oldest first: (state, how often its fetch was tried)."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(_EVENTS, {"dataset": self.full_name(ORDERS)}).fetchall()

    def fetch_has_failed(self):
        """Why the latest event's fetch did not come to fail once in time, if it did not."""
        return self.comes_to(lambda: self._events()[-1][1] > 0, "try the latest event's fetch, and fail")

    def latest_event_waits(self):
        """Why the latest event does not wait in the inbox to be tried again, if it does not."""
        state, tries = self._events()[-1]
        return None if state == EVENT_WAITS and tries else "the event is %s after %d tries" % (state, tries)

    # -- what the read was given, and what was set aside ---------------------------------------------------

    def log_everything(self):
        """From now on the flow's code logs all each read is given."""
        self.scenario_folder.joinpath(LOG_MARKER).touch()

    def settings_given(self):
        """The settings each read was given, by name, as the flow's code noted them."""
        path = self.scenario_folder / GIVEN_FILE
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [json.loads(line) for line in lines]

    def set_aside(self):
        """The records set aside on the scenario's route, the copies in memory when it declares none
        (`fcon data set-aside <route> --json`)."""
        result = self._fcon([dc.DATA, SET_ASIDE_FLAG, self.full_name(self.route or ORDER_COPIES), JSON_FLAG])
        if not result.ended_well():
            raise AssertionError("the records set aside could not be listed: %r" % result)
        return json.loads(result.output)

    def none_set_aside(self):
        """Which records are set aside on the route, if any."""
        held = self.set_aside()
        return "set aside: %r" % held if held else None

    def set_aside_saying(self, key, *texts):
        """Why the record of that key is not set aside on the route, saying every one of `texts`, if it is not."""
        found = [each for each in self.set_aside() if str(each.get("key")) == key]
        if len(found) == 1 and all(text in json.dumps(found[0], ensure_ascii=False) for text in texts):
            return None
        return "expected %s set aside, saying %r; set aside: %r" % (key, texts, found)
