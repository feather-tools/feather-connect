"""A program that uses the light POS 1 at its own address, as a connector would
(openspec/changes/light-simulator, design decisions 2 to 4): it trades POS 1's refresh token for
an access token, reads the bills with their lines (a page at a time, changed since a time, or one
alone) and sends items and prices by material number. Every address, field and status it relies
on lives here; the steps only ask questions.

Under the system's address /systems/pos-1/:

- `POST oauth/token`, a form with `grant_type=refresh_token` and `refresh_token` (the made-up
  `pos-1-refresh-token`; a client id and secret may come too, any taken): 200 `{"access_token",
  "token_type": "Bearer", "expires_in": 3600}`; another or a refused refresh token: 400
  `{"error": "invalid_grant"}`.
- Every call under `api/` carries `Authorization: Bearer <token>`; without a current one: 401
  `{"error"}`.
- `GET api/bills?changed_since=&page=&per_page=`: `{"bills": [...], "has_more"}`, each bill
  `{"bill", "sold_at", "currency", "total", "changed_at", "lines": [{"line", "material", "name",
  "quantity", "price", "amount"}]}`; `GET api/bills/<bill>`: one bill, or 404 `{"error"}`.
- `PUT api/items/<material>` with `{"name", "unit"}` and `PUT api/prices/<material>` with
  `{"amount", "currency"}`: kept by material number, a repeat replacing it.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode

from playwright.sync_api import Error as PlaywrightError

ADDRESS = "/systems/pos-1/"
TOKEN_PATH = ADDRESS + "oauth/token"
API = ADDRESS + "api/"
BILLS_PATH = API + "bills"
BILL_PATH = API + "bills/%s"
ITEM_PATH = API + "items/%s"
PRICE_PATH = API + "prices/%s"

REFRESH_TOKEN = "pos-1-refresh-token"  # noqa: S105 - made up in POS 1's code, not a secret: the one it takes
CLIENT_ID = "fcon-acceptance-client"  # any client id and secret are taken
CLIENT_SECRET = "acceptance-secret"  # noqa: S105 - any value is taken
REFRESH_GRANT = "refresh_token"
JSON = "application/json"
RUPEES, UNIT = "INR", "PC"

BILLS, HAS_MORE = "bills", "has_more"
BILL, TOTAL, LINES = "bill", "total", "lines"
MATERIAL, NAME, QUANTITY, PRICE, AMOUNT, CURRENCY = "material", "name", "quantity", "price", "amount", "currency"
ACCESS_TOKEN, EXPIRES_IN, ERROR = "access_token", "expires_in", "error"
INVALID_GRANT = "invalid_grant"

OK, UNAUTHORIZED, NOT_FOUND = 200, 401, 404
CALL_TIMEOUT_MS = 15_000  # no slow call is on in these scenarios: an answer comes at once
MAX_PAGES = 20  # a read page by page stops here, whatever has_more says


def as_decimal(value):
    """A money value as POS 1 serves it ("120.00") as a Decimal, or None."""
    try:
        return Decimal(str(value))
    except InvalidOperation, ValueError:
        return None


@dataclass
class Answer:
    """What one call to POS 1 got: its status and JSON body, or no answer at all."""

    status: int | None  # None: no answer (the connection failed)
    body: object = None  # the JSON body, when it was JSON
    said: str = ""  # the body as text, or why there was none

    @property
    def json(self):
        """The JSON body when it is an object, else an empty one."""
        return self.body if isinstance(self.body, dict) else {}

    @property
    def error(self):
        """What a refusal says (`{"error": ...}`), or None."""
        error = self.json.get(ERROR)
        return error if isinstance(error, str) else None

    def __repr__(self):
        if self.status is None:
            return "no answer: %s" % self.said
        return "%d %s" % (self.status, self.said[:400])


def lines_of(bill):
    """A bill's lines, each as (quantity, material, price as a Decimal)."""
    return [(line.get(QUANTITY), line.get(MATERIAL), as_decimal(line.get(PRICE))) for line in bill.get(LINES) or []]


@dataclass
class BillsRead:
    """A read of the bills: every page's answer, in order."""

    pages: list = field(default_factory=list)  # Answers

    @property
    def last(self):
        """The last page's answer."""
        return self.pages[-1]

    def answered(self):
        """Whether every page came back with bills (200)."""
        return bool(self.pages) and all(page.status == OK for page in self.pages)

    def bills(self):
        """Every bill of every page, in order."""
        return [bill for page in self.pages for bill in page.json.get(BILLS, []) if isinstance(bill, dict)]

    def page_sizes(self):
        """How many bills each page held."""
        return [len(page.json.get(BILLS, [])) for page in self.pages]

    def more_follow(self):
        """Whether the last page said more follow."""
        return self.last.json.get(HAS_MORE) is True

    def numbers(self):
        """The bill numbers read, in order."""
        return [bill.get(BILL) for bill in self.bills()]

    def totals_of(self, number):
        """The totals read for the bill numbered `number`, as Decimals."""
        return [as_decimal(bill.get(TOTAL)) for bill in self.bills() if bill.get(BILL) == number]

    def __repr__(self):
        return " | ".join(repr(page) for page in self.pages) or "no page read"


class PosProgram:
    """A program calling POS 1 at its address on the scenario's simulator."""

    def __init__(self, simulator):
        self.simulator = simulator
        self.access_token = None  # the last access token it got
        self.token_answer = None  # the last answer of the token address
        self.noted_time = None  # the time it noted, for a read of what changed since
        self.last = None  # the last Answer of a call for one bill, item or price
        self.read = None  # the last BillsRead

    @staticmethod
    def _answer(response):
        """The Answer of a Playwright response."""
        text = response.text()
        try:
            body = json.loads(text) if text else None
        except ValueError:
            body = None
        return Answer(status=response.status, body=body, said=text)

    def _call(self, method, path, body=None):
        """One call under api/ carrying the access token it holds (none when it holds none); its Answer."""
        headers = {"Accept": JSON}
        if self.access_token is not None:
            headers["Authorization"] = "Bearer %s" % self.access_token
        if body is not None:
            headers["Content-Type"] = JSON
        try:
            response = self.simulator.http().fetch(
                path, method=method, headers=headers, data=None if body is None else json.dumps(body),
                timeout=CALL_TIMEOUT_MS)  # fmt: skip
        except PlaywrightError as err:
            return Answer(status=None, said=str(err).splitlines()[0])
        return self._answer(response)

    def get_access_token(self):
        """Trades POS 1's refresh token for an access token; keeps and returns the answer (the token kept when one came)."""
        form = {"grant_type": REFRESH_GRANT, "refresh_token": REFRESH_TOKEN, "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET}  # fmt: skip
        try:
            answer = self._answer(self.simulator.http().post(TOKEN_PATH, form=form, timeout=CALL_TIMEOUT_MS))
        except PlaywrightError as err:
            answer = Answer(status=None, said=str(err).splitlines()[0])
        self.token_answer = answer
        if answer.status == OK and isinstance(answer.json.get(ACCESS_TOKEN), str):
            self.access_token = answer.json[ACCESS_TOKEN]
        return answer

    def has_access_token(self):
        """Gets an access token unless it has one; fails the step when none is given."""
        if self.access_token is None:
            answer = self.get_access_token()
            if self.access_token is None:
                raise AssertionError("the program got no access token from POS 1: %r" % answer)
        return self.access_token

    def forget_access_token(self):
        """From now on it holds no access token, until it trades its refresh token again."""
        self.access_token = None

    def token_lifetime(self):
        """The seconds the last token answer said the access token lasts, or None."""
        return self.token_answer.json.get(EXPIRES_IN) if self.token_answer else None

    def token_refusal(self):
        """(the error the token address answered, whether it gave an access token)."""
        answer = self.token_answer
        return answer.json.get(ERROR), ACCESS_TOKEN in answer.json

    def note_time(self):
        """Notes the time now (UTC), for a read of the bills changed since it."""
        self.noted_time = datetime.now(UTC)
        return self.noted_time

    def read_bills(self, changed_since=None, per_page=None):
        """Reads the bills, page by page until no more follow (one page without `per_page`); keeps and returns the
        BillsRead."""
        read = BillsRead()
        query = {}
        if changed_since is not None:
            query["changed_since"] = changed_since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        for page in range(1, MAX_PAGES + 1):
            if per_page is not None:
                query.update(page=str(page), per_page=str(per_page))
            answer = self._call("GET", BILLS_PATH + ("?%s" % urlencode(query) if query else ""))
            read.pages.append(answer)
            if per_page is None or answer.status != OK or not read.more_follow():
                break
        self.read = read
        return read

    def read_bills_changed_since_noted(self):
        """Reads the bills changed since the time it noted."""
        if self.noted_time is None:
            raise RuntimeError("the program noted no time in this scenario")
        return self.read_bills(changed_since=self.noted_time)

    def read_bill(self, number):
        """Reads the bill `number` alone, with its lines; keeps and returns the Answer."""
        self.last = self._call("GET", BILL_PATH % quote(number, safe=""))
        return self.last

    def send_item(self, material, name):
        """Sends the item `material` named `name`; keeps and returns the Answer."""
        self.last = self._call("PUT", ITEM_PATH % quote(material, safe=""), {NAME: name, "unit": UNIT})
        return self.last

    def send_price(self, material, amount):
        """Sends the price of `material` as `amount` ("135.00") in rupees; keeps and returns the Answer."""
        self.last = self._call("PUT", PRICE_PATH % quote(material, safe=""), {AMOUNT: amount, CURRENCY: RUPEES})
        return self.last

    def sent(self, answer, what):
        """Fails the step unless `answer`, to sending `what`, kept it (200)."""
        if answer.status != OK:
            raise AssertionError("POS 1 did not keep %s: %r" % (what, answer))
