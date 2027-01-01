"""The connector packages the oauth2-sign-in scenarios install: their code, which signs in with OAuth2
to the simulator's systems (openspec/changes/oauth2-tokens, design decisions 1 and 7).

- The POS 1 connector package, `fcon-connector-pos-one`: the connection class `PosConnection` (the
  token address and the base address, by default the scenario's POS 1; the client id; the secrets
  "client-secret" and "refresh-token"), signing in by refresh token with the client's details in
  the form and the access token sent as `Bearer <token>`, as POS 1 asks; the stream "bills" (key
  `bill`, read whole from `api/bills`, a page at a time), the operation "prices" (key `material`:
  each record's `amount` put to `api/prices/<material>`), and a sign-in `check` reading one page
  of one bill. Its variants for the refusals: the client secret declared as a plain setting, the
  connection declaring a secret of its own for the access token, or the token address held in
  another setting (so the package signs in to "shop-pos" another way).
- The ERP 1 connector package, `fcon-connector-erp-one`: the connection class `ErpConnection` (the
  token address and the base address, by default the scenario's ERP 1; the client id; the secret
  "client-secret"), signing in with its client details in a basic header, the access token sent
  as `Bearer <token>`; the stream "prices" (key `material`, read whole from `api/prices`, a page at
  a time) and the operation "sales" (key `bill`: each sale put to `api/sales/<bill>`). Its write side
  signs in with the read side's client unless the operator sets its own (the kit's
  `write_uses_read_client`, issue 218), so one client may serve both sides.

Every call is a signed-in call (`ctx.http.signed_in`): the package's code never holds a token.
Each task notes, in the scenario's notes folder (`given.jsonl`), what it was given of each of its
connection's fields as the SHA-256 digest of the value, or null for one it was not given, never a
value: so a step can tell it was never given the client secret or the refresh token. A switches
file there (`switches.json`) can make the bills read first ask for a page at another address.
Every name, code text and phrase of the packages that the steps rely on lives here.
"""

import hashlib
import json

from pages import erp_program as erp
from pages import pos_program as pos

# -- the POS 1 connector package -----------------------------------------------------------

POS_PACKAGE = "fcon-connector-pos-one"
POS_MODULE = "fcon_connector_pos_one"
POS_SYSTEM = "POS 1"
POS_VERSION = "1.0"
OTHER_WAY_VERSION = "1.1"  # the version whose token address is held in another setting
POS_CONNECTION = "shop-pos"
BILLS = "bills"
BILL_KEY = "bill"
PRICES = "prices"
PRICE_KEY = "material"
AMOUNT = "amount"
POS_SCHEME = "Bearer"

# The fields of a side's connection, and the secrets' names, as `fcon connections` names them.
TOKEN_URL, BASE_URL, CLIENT_ID = "token_url", "base_url", "client_id"
CLIENT_SECRET, REFRESH_TOKEN = "client_secret", "refresh_token"
OTHER_TOKEN_URL = "accounts_url"  # where the other way of signing in keeps its token address
CLIENT_SECRET_NAME, REFRESH_TOKEN_NAME = "client-secret", "refresh-token"
ACCESS_TOKEN_NAME = "access-token"  # the secret a refused variant declares for the access token
REFRESH_GRANT, CLIENT_GRANT = "refresh_token", "client_credentials"

# The variants of the POS 1 package, by what the scenario's words say of it.
AS_POS_ASKS = "as POS 1 asks"
PLAIN_CLIENT_SECRET = "its client secret declared as a plain setting"
OWN_ACCESS_TOKEN = "also declares a secret named for the access token"
ANOTHER_TOKEN_ADDRESS = "at another token address"
POS_VARIANTS = (AS_POS_ASKS, PLAIN_CLIENT_SECRET, OWN_ACCESS_TOKEN, ANOTHER_TOKEN_ADDRESS)

# -- the ERP 1 connector package -----------------------------------------------------------

ERP_PACKAGE = "fcon-connector-erp-one"
ERP_MODULE = "fcon_connector_erp_one"
ERP_SYSTEM = "ERP 1"
ERP_VERSION = "1.0"
ERP_CONNECTION = "shop-erp"
ERP_PRICES = "prices"
ERP_PRICE_KEY = "material"
ERP_SALES = "sales"
ERP_SALE_KEY = "bill"

# -- the notes the packages' code leaves -----------------------------------------------------

GIVEN_FILE = "given.jsonl"  # one line per task: {"task": ..., "given": {field: digest or null}}
SWITCHES_FILE = "switches.json"
ASK_ELSEWHERE = "ask_elsewhere"  # the address the bills read first asks for a page at
READ_BILLS, WRITE_PRICE, CHECK_SIGN_IN, READ_PRICES = "read bills", "write price", "check", "read prices"
WRITE_SALE = "write sale"
PAGE_SIZE = 200  # the largest page the light systems give

_POS_MODULE = '''"""The connector for POS 1, written by the acceptance suite: version %(version)s.

The hub signs in for it with OAuth2, by refresh token, and sends POS 1 the access token as
`Bearer <token>`; every call is signed in, so this code never holds a token. Each task
notes, in the suite's notes folder, the SHA-256 digest of what it was given of each field of its
connection (null for one it was not given), never a value.
"""

import hashlib
import json
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Operation, Stream

NOTES = Path(%(notes)r)


class PosConnection(fc.Settings):
    """What an operator sets for each side of a connection to POS 1."""

    %(token_field)s: str = %(token_url)r
    base_url: str = %(base_url)r
    client_id: str
    client_secret: %(client_secret_type)s
    refresh_token: fc.Secret = fc.Secret("%(refresh_token_name)s")
%(access_token_line)s


def _note(ctx, task):
    """Notes what the task was given of each field of its connection: a value's SHA-256 digest, or null."""
    given = {}
    for each in type(ctx.settings).setting_fields:
        value = getattr(ctx.settings, each.name, None)
        if isinstance(value, fc.Secret):
            try:
                value = value.reveal()
            except fc.FlowCodeError:
                value = None
        given[each.name] = None if value is None else hashlib.sha256(str(value).encode("utf-8")).hexdigest()
    with (NOTES / "%(given_file)s").open("a", encoding="utf-8") as notes:
        notes.write(json.dumps({"task": task, "given": given}) + "\\n")


def _switches():
    """What the suite has switched on for this package's code."""
    path = NOTES / "%(switches_file)s"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _url(ctx, path, query=""):
    """The address of `path` under the side's base address, with `query` when one is given."""
    return "%%s/%%s%%s" %% (ctx.settings.base_url.rstrip("/"), path, "?" + query if query else "")


def _answered(answer):
    """POS 1's JSON answer to a signed-in call; a refusal other than a token turned down fails the task."""
    if answer.status != 200:
        raise fc.Fail("POS 1 answered %%d" %% answer.status)
    return json.loads(answer.body)


def check(ctx):
    """Signs in to POS 1 with the side's access token: one page of one bill."""
    _note(ctx, "%(check)s")
    _answered(ctx.http.signed_in("GET", _url(ctx, "api/bills", "per_page=1")))


class Bills(fc.Source):
    """POS 1's bills, each with its lines, read whole a page at a time."""

    def read(self, ctx, pos, partition=None):
        """Every bill POS 1 holds, in one block; first a page at another address, when the suite says so."""
        _note(ctx, "%(read_bills)s")
        elsewhere = _switches().get("%(ask_elsewhere)s")
        if elsewhere:
            ctx.http.signed_in("GET", elsewhere)
        bills, page, more = [], 1, True
        while more:
            answer = _answered(ctx.http.signed_in("GET", _url(ctx, "api/bills", "page=%%d&per_page=%(page_size)d" %% page)))
            bills, page, more = bills + answer["bills"], page + 1, answer["has_more"]
        yield fc.Block(bills, last=True)


class Prices(fc.Destination):
    """POS 1's selling prices: each record's amount put to its material's price."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        """Puts the record's amount, in rupees, to the price of the material it names."""
        _note(ctx, "%(write_price)s")
        body = json.dumps({"amount": str(change.record["%(amount)s"]), "currency": "INR"}).encode("utf-8")
        url = _url(ctx, "api/prices/%%s" %% change.record["%(price_key)s"])
        _answered(ctx.http.signed_in("PUT", url, headers={"Content-Type": "application/json"}, body=body))
        return fc.Outcome("applied")


package = ConnectorPackage(
    "%(package)s",
    system="%(system)s",
    connection=PosConnection,
    check=check,
    capabilities=Capabilities(read_modes=("full",), repeat_safe="update_by_key"),
    streams=[Stream("%(bills)s", Bills, key="%(bill_key)s", change=fc.Full())],
    operations=[Operation("%(prices)s", Prices, key="%(price_key)s")],
    sign_in=OAuth2(
        grant="%(grant)s",
        token_url="%(token_field)s",
        client_id="client_id",
        client_secret="client_secret",
        refresh_token="refresh_token",
        client_auth="body",
        auth_scheme="%(scheme)s",
        base_url="base_url",
    ),
)
'''

_ERP_MODULE = '''"""The connector for ERP 1, written by the acceptance suite: version %(version)s.

The hub signs in for it with OAuth2, by its client details in a basic header, and sends ERP 1
the access token as `Bearer <token>`; every call is signed in. The write side signs in with the
read side's client unless the operator sets its own. Each task notes, in the suite's notes folder,
the SHA-256 digest of what it was given of each field of its connection.
"""

import hashlib
import json
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Operation, Stream

NOTES = Path(%(notes)r)


class ErpConnection(fc.Settings):
    """What an operator sets for each side of a connection to ERP 1."""

    token_url: str = %(token_url)r
    base_url: str = %(base_url)r
    client_id: str
    client_secret: fc.Secret = fc.Secret("%(client_secret_name)s")


def _note(ctx, task):
    """Notes what the task was given of each field of its connection: a value's SHA-256 digest, or null."""
    given = {}
    for each in type(ctx.settings).setting_fields:
        value = getattr(ctx.settings, each.name, None)
        if isinstance(value, fc.Secret):
            try:
                value = value.reveal()
            except fc.FlowCodeError:
                value = None
        given[each.name] = None if value is None else hashlib.sha256(str(value).encode("utf-8")).hexdigest()
    with (NOTES / "%(given_file)s").open("a", encoding="utf-8") as notes:
        notes.write(json.dumps({"task": task, "given": given}) + "\\n")


class Prices(fc.Source):
    """ERP 1's prices, one per material, read whole a page at a time."""

    def read(self, ctx, pos, partition=None):
        """Every price ERP 1 holds, in one block."""
        _note(ctx, "%(read_prices)s")
        prices, page, more = [], 1, True
        while more:
            url = ctx.settings.base_url.rstrip("/") + "/api/prices?page=%%d&per_page=%(page_size)d" %% page
            answer = ctx.http.signed_in("GET", url)
            if answer.status != 200:
                raise fc.Fail("ERP 1 answered %%d" %% answer.status)
            body = json.loads(answer.body)
            prices, page, more = prices + body["prices"], page + 1, body["has_more"]
        kept = ("material", "amount", "currency")
        yield fc.Block([{name: each.get(name) for name in kept} for each in prices], last=True)


class Sales(fc.Destination):
    """ERP 1's sales: each record put whole to its bill's sale."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        """Puts the sale to ERP 1 by its bill number."""
        _note(ctx, "%(write_sale)s")
        url = ctx.settings.base_url.rstrip("/") + "/api/sales/%%s" %% change.record["%(sale_key)s"]
        body = json.dumps(change.record).encode("utf-8")
        answer = ctx.http.signed_in("PUT", url, headers={"Content-Type": "application/json"}, body=body)
        if answer.status != 200:
            raise fc.Fail("ERP 1 answered %%d" %% answer.status)
        return fc.Outcome("applied")


package = ConnectorPackage(
    "%(package)s",
    system="%(system)s",
    connection=ErpConnection,
    capabilities=Capabilities(read_modes=("full",), repeat_safe="update_by_key"),
    streams=[Stream("%(prices)s", Prices, key="%(price_key)s", change=fc.Full())],
    operations=[Operation("%(sales)s", Sales, key="%(sale_key)s")],
    sign_in=OAuth2(
        grant="%(grant)s",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        client_auth="basic",
        auth_scheme="Bearer",
        base_url="base_url",
        write_uses_read_client=True,
    ),
)
'''


def pos_code(variant, version, simulator_address, notes_folder):
    """The POS 1 connector package's module, as the variant the words name says, for the scenario's POS 1."""
    if variant not in POS_VARIANTS:
        raise AssertionError("the suite's POS 1 package has the variants %r, not %r" % (POS_VARIANTS, variant))
    plain = variant == PLAIN_CLIENT_SECRET
    names = {
        "version": version, "notes": str(notes_folder),
        "token_field": OTHER_TOKEN_URL if variant == ANOTHER_TOKEN_ADDRESS else TOKEN_URL,
        "token_url": simulator_address + pos.TOKEN_PATH, "base_url": simulator_address + pos.ADDRESS,
        "client_secret_type": 'str = ""' if plain else 'fc.Secret = fc.Secret("%s")' % CLIENT_SECRET_NAME,
        "refresh_token_name": REFRESH_TOKEN_NAME,
        "access_token_line": ('    access_token: fc.Secret = fc.Secret("%s")\n' % ACCESS_TOKEN_NAME
                              if variant == OWN_ACCESS_TOKEN else ""),
        "given_file": GIVEN_FILE, "switches_file": SWITCHES_FILE, "ask_elsewhere": ASK_ELSEWHERE,
        "check": CHECK_SIGN_IN, "read_bills": READ_BILLS, "write_price": WRITE_PRICE, "amount": AMOUNT,
        "package": POS_PACKAGE, "system": POS_SYSTEM, "bills": BILLS, "bill_key": BILL_KEY, "prices": PRICES,
        "price_key": PRICE_KEY, "grant": REFRESH_GRANT, "scheme": POS_SCHEME, "page_size": PAGE_SIZE,
    }  # fmt: skip
    return _POS_MODULE % names


def erp_code(simulator_address, notes_folder):
    """The ERP 1 connector package's module, for the scenario's ERP 1."""
    names = {
        "version": ERP_VERSION, "notes": str(notes_folder), "token_url": simulator_address + erp.TOKEN_PATH,
        "base_url": simulator_address + erp.ADDRESS, "client_secret_name": CLIENT_SECRET_NAME,
        "given_file": GIVEN_FILE, "read_prices": READ_PRICES, "page_size": PAGE_SIZE,
        "package": ERP_PACKAGE, "system": ERP_SYSTEM, "prices": ERP_PRICES, "price_key": ERP_PRICE_KEY,
        "grant": CLIENT_GRANT, "write_sale": WRITE_SALE, "sales": ERP_SALES, "sale_key": ERP_SALE_KEY,
    }  # fmt: skip
    return _ERP_MODULE % names


def digest(value):
    """The SHA-256 digest of a value, as the packages note what they were given."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class PackageNotes:
    """What the packages' code noted, and what the suite switched on for it: a folder of the scenario's own."""

    def __init__(self, folder):
        self.folder = folder

    def make(self):
        """The folder, with nothing noted and nothing switched on."""
        self.folder.mkdir(parents=True, exist_ok=True)

    def ask_elsewhere(self, address):
        """From now on, the bills read first asks for a page at `address`, with the side's access token."""
        (self.folder / SWITCHES_FILE).write_text(json.dumps({ASK_ELSEWHERE: address}), encoding="utf-8")

    def given(self):
        """Every task's note, in order: {"task": ..., "given": {field: digest or None}}."""
        path = self.folder / GIVEN_FILE
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [json.loads(line) for line in lines if line.strip()]

    def tasks_given(self, value):
        """The notes of the tasks that were given `value` in one of their fields."""
        wanted = digest(value)
        return [note for note in self.given() if wanted in note["given"].values()]
