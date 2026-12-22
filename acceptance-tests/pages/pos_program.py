"""A program that uses POS 1 at its own address, as a
connector would (openspec/changes/pos-simulator): it trades the POS's refresh
token for an access token, reads the invoices (changed since a time, page by
page) and creates items and changes their prices. Every address, header,
field and status it relies on lives here (the build contract of the change's
design, decisions 1 to 7, and /work/briefs/133-qa-binding.md); the steps only
ask questions.

POS 1's own API, under /systems/pos-1/:

- `POST oauth/v2/token`, a form with `grant_type=refresh_token`, `client_id`, `client_secret` and
  `refresh_token`, answers 200 `{"access_token", "expires_in": 3600, "token_type": "Bearer"}`; a
  refused refresh token answers 400 `{"error": "invalid_code"}`.
- Every other call is under `api/v1/`, names the organization in `?organization_id=60001` and
  carries `Authorization: Zoho-oauthtoken <access_token>`. It answers `{"code": 0, "message":
  "success", ...}`, or a refusal `{"code": <n>, "message": "..."}` with its HTTP status.
- `GET api/v1/invoices` (with `last_modified_time`, `page`, `per_page`) answers `invoices` and
  `page_context` (`page`, `per_page`, `has_more_page`).
- `GET api/v1/invoices/<invoice_id>` answers one `invoice` with its `line_items` (`item_id`,
  `sku`, `name`, `quantity`, `rate`, `item_total`); an id POS 1 does not hold answers 404, code
  1002 (design decision 8).
- `POST api/v1/items` (`name`, `sku`, `rate`) answers 201 with the `item` and its `item_id`;
  `PUT api/v1/items/<item_id>` with `rate` changes its price.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from playwright.sync_api import Error as PlaywrightError

ADDRESS = "/systems/pos-1/"
TOKEN_PATH = ADDRESS + "oauth/v2/token"
INVOICES_PATH = ADDRESS + "api/v1/invoices"
ITEMS_PATH = ADDRESS + "api/v1/items"
ITEM_PATH = ADDRESS + "api/v1/items/%s"
INVOICE_PATH = ADDRESS + "api/v1/invoices/%s"

ORGANIZATION = "60001"  # the one organization POS 1 has
REFRESH_TOKEN = "1000.simulated-refresh-token"  # the refresh token it starts with
CLIENT_ID = "1000.acceptance-client"  # any client id and secret are taken
CLIENT_SECRET = "acceptance-secret"
AUTHORIZATION = "Authorization"
TOKEN_SCHEME = "Zoho-oauthtoken %s"
RETRY_AFTER = "retry-after"

INVOICES, PAGE_CONTEXT, HAS_MORE_PAGE = "invoices", "page_context", "has_more_page"
INVOICE, INVOICE_ID, INVOICE_NUMBER, TOTAL = "invoice", "invoice_id", "invoice_number", "total"
LINE_ITEMS, QUANTITY, ITEM_TOTAL = "line_items", "quantity", "item_total"
ITEM, ITEM_ID = "item", "item_id"
NAME, SKU, RATE = "name", "sku", "rate"
CODE, MESSAGE = "code", "message"
ACCESS_TOKEN, EXPIRES_IN, ERROR = "access_token", "expires_in", "error"

CALL_TIMEOUT_MS = 15_000  # no slow call is on in these scenarios: an answer comes at once
MAX_PAGES = 20  # a read page by page stops here, whatever has_more_page says


def as_decimal(value):
    """A money value as POS 1 serves it (a JSON number or text) as a Decimal, or None."""
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


@dataclass
class Answer:
    """What one call to POS 1 got: its status, headers and JSON body, or no answer at all."""

    status: int | None  # None: no answer (the connection failed)
    body: object = None  # the JSON body, when it was JSON
    retry_after: str | None = None
    said: str = ""  # the body as text, or why there was none

    @property
    def json(self):
        """The JSON body when it is an object, else an empty one."""
        return self.body if isinstance(self.body, dict) else {}

    @property
    def code(self):
        """the POS's code in the body, or None."""
        return self.json.get(CODE)

    @property
    def message(self):
        """the POS's message in the body, or an empty text."""
        message = self.json.get(MESSAGE)
        return message if isinstance(message, str) else ""

    def __repr__(self):
        if self.status is None:
            return "no answer: %s" % self.said
        return "%d %s" % (self.status, self.said[:400])


@dataclass
class InvoicesRead:
    """A read of the invoices: every page's answer, in order."""

    pages: list = field(default_factory=list)  # Answers

    @property
    def last(self):
        """The last page's answer."""
        return self.pages[-1]

    @property
    def answered(self):
        """Whether every page came back with invoices (200, code 0)."""
        return bool(self.pages) and all(page.status == 200 and page.code == 0 for page in self.pages)

    def invoices(self):
        """Every invoice of every page, in order."""
        return [invoice for page in self.pages for invoice in page.json.get(INVOICES, [])]

    def page_sizes(self):
        """How many invoices each page held."""
        return [len(page.json.get(INVOICES, [])) for page in self.pages]

    def more_follow(self):
        """Whether the last page said more follow."""
        return bool(self.last.json.get(PAGE_CONTEXT, {}).get(HAS_MORE_PAGE))

    def numbers(self):
        """The invoice numbers read, in order."""
        return [invoice.get(INVOICE_NUMBER) for invoice in self.invoices()]

    def totals_of(self, number):
        """The totals read for the invoice numbered `number`, as Decimals."""
        return [as_decimal(invoice.get(TOTAL)) for invoice in self.invoices() if invoice.get(INVOICE_NUMBER) == number]

    def __repr__(self):
        return " | ".join(repr(page) for page in self.pages) or "no page read"


class PosProgram:
    """A program calling POS 1 at its address on the scenario's simulator."""

    def __init__(self, simulator):
        self.simulator = simulator
        self.access_token = None  # the last access token it got
        self.token_answer = None  # the last answer of the token address
        self.noted_time = None  # the time it noted, for a read of what changed since
        self.item_ids = {}  # the item_id of each item it created, by SKU
        self.last = None  # the last Answer of an item call
        self.read = None  # the last InvoicesRead

    def _answer(self, response):
        """The Answer of a Playwright response."""
        text = response.text()
        try:
            body = response.json() if text else None
        except (PlaywrightError, ValueError):
            body = None
        return Answer(status=response.status, body=body, retry_after=response.headers.get(RETRY_AFTER), said=text)

    def _call(self, method, path, query=None, body=None, token=None):
        """One call under api/v1 naming the organization and carrying the access token; its Answer."""
        query = {"organization_id": ORGANIZATION, **(query or {})}
        headers = {AUTHORIZATION: TOKEN_SCHEME % (token or self.access_token)}
        address = "%s?%s" % (path, urlencode(query))
        try:
            response = self.simulator.http().fetch(
                address, method=method, headers=headers, data=body, timeout=CALL_TIMEOUT_MS
            )
        except PlaywrightError as err:
            return Answer(status=None, said=str(err).splitlines()[0])
        return self._answer(response)

    def get_access_token(self):
        """Trades the POS's refresh token for an access token; keeps and returns the answer."""
        form = {"grant_type": "refresh_token", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                "refresh_token": REFRESH_TOKEN}  # fmt: skip
        try:
            response = self.simulator.http().post(TOKEN_PATH, form=form, timeout=CALL_TIMEOUT_MS)
            answer = self._answer(response)
        except PlaywrightError as err:
            answer = Answer(status=None, said=str(err).splitlines()[0])
        self.token_answer = answer
        if answer.status == 200 and isinstance(answer.json.get(ACCESS_TOKEN), str):
            self.access_token = answer.json[ACCESS_TOKEN]
        return answer

    def has_access_token(self):
        """Gets an access token unless it has one; fails the step when none is given."""
        if self.access_token is None:
            answer = self.get_access_token()
            if self.access_token is None:
                raise AssertionError("the program got no access token: %r" % answer)
        return self.access_token

    def token_lifetime(self):
        """The seconds the last token answer said the access token lasts, or None."""
        return self.token_answer.json.get(EXPIRES_IN) if self.token_answer else None

    def token_refusal(self):
        """(the error the token address answered, whether it gave an access token)."""
        answer = self.token_answer
        return answer.json.get(ERROR), ACCESS_TOKEN in answer.json

    def note_time(self):
        """Notes the time now (UTC), for a read of the invoices changed since it."""
        self.noted_time = datetime.now(UTC)
        return self.noted_time

    def read_invoices(self, organization=ORGANIZATION, changed_since=None, per_page=None):
        """Reads the invoices, page by page until no more follow (one page without `per_page`);
        keeps and returns the InvoicesRead."""
        read = InvoicesRead()
        query = {"organization_id": organization}
        if changed_since is not None:
            query["last_modified_time"] = changed_since.isoformat(timespec="microseconds")
        for page in range(1, MAX_PAGES + 1):
            if per_page is not None:
                query.update(page=str(page), per_page=str(per_page))
            answer = self._call("GET", INVOICES_PATH, query)
            read.pages.append(answer)
            if per_page is None or answer.status != 200 or not read.more_follow():
                break
        self.read = read
        return read

    def read_invoices_changed_since_noted(self):
        """Reads the invoices changed since the time it noted."""
        if self.noted_time is None:
            raise RuntimeError("the program noted no time in this scenario")
        return self.read_invoices(changed_since=self.noted_time)

    def read_invoice(self, invoice_id):
        """Reads the invoice `invoice_id` alone, with its line items; keeps and returns the Answer."""
        self.last = self._call("GET", INVOICE_PATH % invoice_id)
        return self.last

    def invoice_id_of(self, number):
        """The invoice_id of the invoice numbered `number` ("INV-000001"), as a read of the invoices shows it."""
        read = self.read_invoices()
        for invoice in read.invoices():
            if invoice.get(INVOICE_NUMBER) == number:
                return invoice[INVOICE_ID]
        raise AssertionError("no invoice numbered %r among the invoices read: %r" % (number, read))

    def create_item(self, name, sku, rate):
        """Creates the item `name` with `sku` at `rate` ("120.00"); keeps and returns the Answer."""
        self.has_access_token()
        answer = self._call("POST", ITEMS_PATH, body={NAME: name, SKU: sku, RATE: float(rate)})
        item = answer.json.get(ITEM)
        if answer.status == 201 and isinstance(item, dict) and ITEM_ID in item:
            self.item_ids[sku] = item[ITEM_ID]
        self.last = answer
        return answer

    def change_price(self, sku, rate):
        """Changes the price of the item it created with `sku` to `rate` ("135.00"); its Answer."""
        if sku not in self.item_ids:
            raise RuntimeError("the program created no item with the SKU %r in this scenario" % sku)
        answer = self._call("PUT", ITEM_PATH % self.item_ids[sku], body={RATE: float(rate)})
        self.last = answer
        return answer
