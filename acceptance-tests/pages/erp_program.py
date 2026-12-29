"""A program that uses the light ERP 1 at its own address, as a connector would
(openspec/changes/light-simulator, design decisions 2 and 3): it signs in with its client
details, reads the materials and the prices (a page at a time, changed since a time, or one
alone by material number) and posts a sale by its bill number. Every address, field and status
it relies on lives here; the steps only ask questions.

Under the system's address /systems/erp-1/:

- `POST oauth/token`, form `grant_type=client_credentials`, the client id and secret in a basic
  header (any values): 200 `{"access_token", "token_type": "Bearer", "expires_in"}`.
- Every call under `api/` carries `Authorization: Bearer <token>`; without a current one: 401
  `{"error"}`.
- `GET api/<kind>?changed_since=&page=&per_page=` for the kinds `materials` and `prices`:
  `{"<kind>": [...], "has_more"}`, each record with its `changed_at`; a material is
  `{"material", "name", "unit"}`, a price `{"material", "amount", "currency"}`.
- `GET api/<kind>/<material>`: the record alone, or 404 `{"error"}`.
- `PUT api/sales/<bill>` with `{"bill", "sold_at", "currency", "total", "lines": [{"line",
  "material", "quantity", "price", "amount"}]}`: 200 `{"sale"}`; a line naming a material ERP 1
  does not hold: 422 `{"error": "ERP 1 holds no material \"TEA-999\"."}`.
"""

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode

from playwright.sync_api import Error as PlaywrightError

ADDRESS = "/systems/erp-1/"
TOKEN_PATH = ADDRESS + "oauth/token"
API = ADDRESS + "api/"
MATERIALS, PRICES, SALES = "materials", "prices", "sales"

# Any client id and secret sign in (design decision 3).
CLIENT_ID, CLIENT_SECRET = "fcon-acceptance", "any-secret"
CLIENT_GRANT = "client_credentials"
JSON = "application/json"
RUPEES = "INR"

MATERIAL, NAME, AMOUNT, CURRENCY = "material", "name", "amount", "currency"
BILL, SOLD_AT, TOTAL, LINES = "bill", "sold_at", "total", "lines"
LINE, QUANTITY, PRICE = "line", "quantity", "price"
HAS_MORE, ERROR = "has_more", "error"
ACCESS_TOKEN, TOKEN_TYPE = "access_token", "token_type"

OK, UNAUTHORIZED, NOT_FOUND, UNPROCESSABLE = 200, 401, 404, 422
TOO_MANY_CALLS, SERVER_ERROR = 429, 500
CALL_TIMEOUT_MS = 15_000  # no slow call is on in these scenarios: an answer comes at once
MAX_PAGES = 20  # a read page by page stops here, whatever has_more says
SOLD_AT_DEFAULT = "2027-01-04T09:30:00Z"  # when a sale the words give no time for was made


def amount_of(value):
    """A money value as ERP 1 serves it ("349.00") as a Decimal; None when it is not one."""
    try:
        return Decimal(str(value))
    except InvalidOperation, ValueError:
        return None


@dataclass
class Answer:
    """One answer the program got: its status, headers (names in lower case) and body, or no
    answer at all (the connection failed)."""

    status: int | None  # None: no answer
    headers: dict
    body: str

    def json(self):
        """The body as JSON, or None when it is not JSON."""
        try:
            return json.loads(self.body)
        except ValueError:
            return None

    def records(self, kind):
        """The records of a list of `kind` (`{"<kind>": [...]}`), or [] when it is not one."""
        value = self.json()
        records = value.get(kind) if isinstance(value, dict) else None
        return [one for one in records if isinstance(one, dict)] if isinstance(records, list) else []

    def has_more(self):
        """Whether a page said more follow."""
        value = self.json()
        return isinstance(value, dict) and value.get(HAS_MORE) is True

    def error(self):
        """What a refusal says (`{"error": ...}`), or None when it is not one."""
        value = self.json()
        error = value.get(ERROR) if isinstance(value, dict) else None
        return error if isinstance(error, str) else None

    def header(self, name):
        """The value of the header `name` (any case), or None when it was not answered."""
        return self.headers.get(name.lower())

    def __repr__(self):
        if self.status is None:
            return "no answer: %s" % self.body
        return "%d %s" % (self.status, self.body[:400])


@dataclass
class ListRead:
    """A read of a list, page by page: every page's answer, in order."""

    kind: str
    pages: list  # Answers

    @property
    def last(self):
        """The last page's answer."""
        return self.pages[-1]

    @property
    def status(self):
        """The status of the last page (as a one-page read is judged)."""
        return self.last.status

    def answered(self):
        """Whether every page came back with records (200)."""
        return bool(self.pages) and all(page.status == OK for page in self.pages)

    def records(self):
        """Every record of every page, in order."""
        return [record for page in self.pages for record in page.records(self.kind)]

    def page_sizes(self):
        """How many records each page held."""
        return [len(page.records(self.kind)) for page in self.pages]

    def more_follow(self):
        """Whether the last page said more follow."""
        return self.last.has_more()

    def materials(self):
        """The material numbers read, in order."""
        return [record.get(MATERIAL) for record in self.records()]

    def names_of(self, material):
        """The names read for `material`."""
        return [record.get(NAME) for record in self.records() if record.get(MATERIAL) == material]

    def amounts_of(self, material):
        """The amounts read for `material`'s price, as Decimals."""
        return [amount_of(record.get(AMOUNT)) for record in self.records() if record.get(MATERIAL) == material]

    def prices(self):
        """The prices read, as sorted (material, amount) rows, amounts as Decimals."""
        return sorted((record.get(MATERIAL), amount_of(record.get(AMOUNT))) for record in self.records())

    def __repr__(self):
        return " | ".join(repr(page) for page in self.pages) or "no page read"


def sale_line(number, quantity, material, price):
    """One line of a sale, as a program posts it: its number, quantity, material, price and amount."""
    amount = Decimal(quantity) * Decimal(price)
    return {LINE: number, MATERIAL: material, QUANTITY: quantity, PRICE: "%.2f" % Decimal(price),
            AMOUNT: "%.2f" % amount}  # fmt: skip


class ErpProgram:
    """A program calling ERP 1 on the scenario's simulator; keeps its sign-in, the time it noted and its last answer."""

    def __init__(self, simulator):
        self.simulator = simulator
        self.access_token = None
        self.token_answer = None  # the last answer of the token address
        self.noted_time = None  # the time it noted, for a read of what changed since
        self.last = None  # the last Answer, or ListRead

    # -- calls ---------------------------------------------------------------

    def _call(self, method, path, form=None, data=None, headers=None):
        """Makes one call, with the access token when it holds one; returns its Answer."""
        sent = {"Accept": JSON, **(headers or {})}
        if self.access_token and "Authorization" not in sent:
            sent["Authorization"] = "Bearer %s" % self.access_token
        options = {"method": method, "headers": sent, "timeout": CALL_TIMEOUT_MS}
        if form is not None:
            options["form"] = form
        if data is not None:
            options["data"] = data
        try:
            response = self.simulator.http().fetch(path, **options)
        except PlaywrightError as err:
            return Answer(status=None, headers={}, body=str(err).splitlines()[0])
        headers = {name.lower(): value for name, value in response.headers.items()}
        return Answer(status=response.status, headers=headers, body=response.text())

    def try_to_sign_in(self):
        """Signs in with its client details in a basic header, keeping the token when one came and
        forgetting any earlier one when none did (a failure scenario may refuse the sign-in too). Returns the Answer."""
        self.access_token = None
        basic = base64.b64encode(("%s:%s" % (CLIENT_ID, CLIENT_SECRET)).encode("ascii")).decode("ascii")
        answer = self._call("POST", TOKEN_PATH, headers={"Authorization": "Basic %s" % basic},
                            form={"grant_type": CLIENT_GRANT})  # fmt: skip
        body = answer.json() if answer.status == OK else None
        if isinstance(body, dict) and isinstance(body.get(ACCESS_TOKEN), str):
            self.access_token = body[ACCESS_TOKEN]
        self.token_answer = answer
        return answer

    def sign_in(self):
        """Signs in with its client details and keeps the token, or fails the step."""
        answer = self.try_to_sign_in()
        if self.access_token is None:
            raise AssertionError("the program could not sign in to ERP 1: %r" % answer)
        if str(answer.json().get(TOKEN_TYPE, "")).lower() != "bearer":
            raise AssertionError("expected a bearer token, the sign-in answered %r" % answer)

    def forget_sign_in(self):
        """From now on its calls carry no access token."""
        self.access_token = None

    def note_time(self):
        """Notes the time now (UTC), for a read of what changed since it."""
        self.noted_time = datetime.now(UTC)
        return self.noted_time

    def read(self, kind, per_page=None, changed_since=None):
        """Reads the list of `kind`, page by page until no more follow (one page without `per_page`);
        keeps and returns the ListRead."""
        query = {}
        if changed_since is not None:
            query["changed_since"] = changed_since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        pages = []
        for page in range(1, MAX_PAGES + 1):
            if per_page is not None:
                query.update(page=str(page), per_page=str(per_page))
            address = API + kind + ("?%s" % urlencode(query) if query else "")
            answer = self._call("GET", address)
            pages.append(answer)
            if per_page is None or answer.status != OK or not answer.has_more():
                break
        self.last = ListRead(kind, pages)
        return self.last

    def read_changed_since_noted(self, kind):
        """Reads the records of `kind` changed since the time it noted."""
        if self.noted_time is None:
            raise RuntimeError("the program noted no time in this scenario")
        return self.read(kind, changed_since=self.noted_time)

    def read_signing_in(self, kind):
        """Signs in as it can, then reads the list of `kind`, with the token or, the sign-in failing, without one."""
        self.try_to_sign_in()
        return self.read(kind)

    def read_one(self, kind, material):
        """Reads one record of `kind` alone, by its material number; keeps and returns the Answer."""
        self.last = self._call("GET", API + "%s/%s" % (kind, quote(material, safe="")))
        return self.last

    def post_sale(self, bill, lines, sold_at=SOLD_AT_DEFAULT):
        """Posts the sale of `bill` with `lines` (each from sale_line), its total their sum; keeps and returns the Answer."""
        total = sum((Decimal(line[AMOUNT]) for line in lines), Decimal("0.00"))
        body = {BILL: bill, SOLD_AT: sold_at, CURRENCY: RUPEES, TOTAL: "%.2f" % total, LINES: lines}
        self.last = self._call("PUT", API + "%s/%s" % (SALES, quote(bill, safe="")), data=json.dumps(body),
                               headers={"Content-Type": JSON})  # fmt: skip
        return self.last
