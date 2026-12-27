# fcon-connector-http

Feather Connect's connector for JSON web APIs, shown as "Connector for JSON web APIs": it reads
and writes the records of a system that answers JSON over a web API, with no connector written
for it (issue #210, R13.3). The flow describes the API; the operator gives its address and
chooses how each side signs in (ADR 0057). A flow package binds it through the
`fcon.connectors` entry point (ADR 0041).

**Support level: alpha.** It is built and tested against a stub shop's web API; what it offers
may still change.

## A flow from start to finish

Orders read from a shop, and prices and orders written to it:

```python
from datetime import timedelta

import fcon_connector_http as http
import fcon_connector_postgres as postgres
import fcon_sdk as fc

# Read: GET /orders?page=1, ?page=2, ... then ?updated_since=<the last change read, less 10 minutes>
orders = fc.Dataset(
    "orders",
    http.package.stream(
        "records",
        connection="shop-api",
        path="/orders",
        records="data.orders",
        key="id",
        pages=http.PageNumber("page", size=100),
        changed=http.ChangedSince("updated_since", field="updated_at"),
        overlap=timedelta(minutes=10),
        one="/orders/{key}",
        deleted=http.Marked("status", "archived"),
    ),
)
order_copy = postgres.package.operation("upsert", connection="reporting-db", table="orders", key="id")
orders_in = fc.Flow("orders-in", orders, to=[order_copy])

# Write: PUT /prices/<sku>, one call a price; DELETE /prices/<sku> for a deleted one
prices = fc.Dataset(
    "prices",
    postgres.package.stream("table", connection="price-db", table="prices", key="sku", cursor="changed_at"),
)
prices_to_shop = fc.Route(
    http.package.operation(
        "records",
        connection="shop-api",
        key="sku",
        set=http.Call("PUT", "/prices/{key}"),
        delete=http.Call("DELETE", "/prices/{key}"),
        repeat=http.SetById(),
    ),
    name="prices-to-shop",
)
prices_out = fc.Flow("prices-out", prices, to=[prices_to_shop])

# Write: POST /orders once for a new order, then PATCH /orders/<the id the shop gave it>
orders_to_shop = http.package.operation(
    "records",
    connection="shop-api",
    key="id",
    create=http.Call("POST", "/orders"),
    update=http.Call("PATCH", "/orders/{id}"),
    created_id="data.id",  # where the answer to the POST holds the shop's id for the order
    repeat=http.IdempotencyKey(),
)
```

Then, for each environment, an operator opens the connection `shop-api`, chooses how each side
signs in and gives its address and key (or by command: `fcon connections set shop-api
read.sign_in api_key --reason ...`, `read.base_url`, `fcon connections set-secret shop-api
read.api-key`), and tests the connection. The flow's code is the same everywhere.

## Reading: the stream `records`

| Option | What it says |
|---|---|
| `path`, `params` | the list's path under the connection's address, and its parameters; leave out one that has no value |
| `records` | where the list is in the answer, a dotted place such as `"data.orders"`; a function `(answer) -> list` for any other shape; left out when the answer is the list |
| `key` | the field that identifies a record |
| `pages` | how pages follow (below); left out for a list in one answer |
| `changed` | `ChangedSince(param, field=)`: the parameter that asks for what changed since a time, and the record's field that says when it changed |
| `overlap` | the dataset's look-back: how long before the last change read the next read starts. Give one, such as 10 minutes: a record the API shows late, or changed in the same second, is then still read |
| `one` | the path of one record, such as `"/orders/{key}"`, for a dataset told of changes by events |
| `deleted` | `Marked(field, value)`: the mark of a record the API keeps and says is deleted |

`path` and `key` are needed. Pages follow by one of:

- `PageNumber("page", size=100)`: a number, the first one `first=1`. `size` is the number asked for,
  which `size_param="per_page"` sends.
- `Offset("offset", size=100, size_param="limit")`: how many records to pass over, likewise.
- `CursorIn("meta.next_cursor", "cursor")`: a cursor at a place in the answer, sent in a parameter.
- `NextLink()`: the next link of the `Link` header, or `NextLink("links.next")`, one in the answer.
- a function `(request, answer) -> next request, or None` of your own:

```python
def after_the_last(request: http.Request, answer: http.Answer) -> http.Request | None:
    """The page after the last order given, while the shop says there are more."""
    return request.with_params(after=answer.records[-1]["id"]) if answer.body["more"] else None
```

A list paged by number or offset is asked on until a page has no records, so each read of a list makes
one call more than the list has pages. A short page is not taken for the end: an API may give fewer
records than it is asked for. Two other answers end the list as an empty page does:

- "not found" (404 or 410), in JSON or without a body and not after a redirect, for a page after the first;
- from the third page on, the page before it once more: some APIs give their last page for any later number.

None of them ends it when the page before said that there is more: the read then fails.

An `Answer` has the `status`, the `headers` (names in lower case), the `body` (its JSON) and, for
`pages`, the `records` found; a `Request` its `url` and `params`.

Null where the records should be, and an answer with no content (204), are an empty list. A read
fails, keeping none of its pages, when:

- a page can't be read, or a cursor, a link or a page comes a second time, but for the last page above;
- a page has records and none has the field `key` names;
- 20 pages in a row bring no record that the read didn't have, and the list goes on;
- the answer itself says there is more than the flow's way finds: a next link in its `Link` header,
  or a field such as `next`, `next_cursor` or `has_more`. A function of your own decides alone which
  page is the last.

With `changed`, the first read asks for everything. A read's position is the latest change it saw,
never later than its own start, and is kept only once the whole read is done. When the flow's
`path` or `params` change, the next read asks for everything again. Without `changed`, each read
asks for the whole list, and the hub keeps only what differs.

**A record missing from a list is asked for first.** A list read whole each time (no `changed`)
that gives the path of one record (`one=`) is a full read: the hub asks that path for each record
the list no longer gives, and deletes it only when the API answers "not found"; a record the path
still finds is kept, as it is now. Without `one=`, or with `changed`, a record missing from the
list is kept, since the hub can't ask for it, or a read of what changed never lists it; `fcon check`
says so. A record is also deleted when it carries the mark `deleted=` names, or when an event names
it and its own path answers "not found". "Not found" is 404 or 410, in JSON or without a body. That counts only when
the path finds another record: one fetched at the same time, else one from the list's first page.
A mistyped path finds none, so it deletes nothing and the fetch fails, saying so. When the list is
empty, there is no other to find, and the "not found" stands; testing the connection shows the path
works before that (below). An empty first page that others follow shows nothing, and the fetch fails. An error, a refusal, a web page, an
answer without the record or a "not found" after a redirect is never taken for a delete.

A list with both `changed` and `one=` stays a read of what changed: it is never read whole. Read
whole, the list would give only what changed since the last read, so every record that did not
change would look missing, and each read would fetch every one of them by its path.

The hub's scheduled comparison of data told of changes by events (a source's `list_all`, which
lists the source to find what the events missed) is not offered by this connector yet, even for a
stream with `one=`; it comes later.

## Writing: the operation `records`

Each record is one call. `key` is the field that holds the record's key. A flow gives:

- `set=Call("PUT", "/prices/{key}")`: one call that creates or updates the record by its key; or
- `create=Call("POST", "/orders")`, and `update=Call("PATCH", "/orders/{id}")` for a record the API
  has already. Without `update=`, a later change of the record is set aside, except with
  `ExternalId`, where the create is sent again; and
- `delete=Call("DELETE", "/orders/{id}")`, if deletes are sent; without it they are skipped.

A path has two places, each escaped whole, so what goes there never changes the path:

| Place | What goes there |
|---|---|
| `{key}` | always the record's own key, as the hub has it. Use it where the API takes your key: in `set=`, or in an address such as `/orders/ref:{key}` |
| `{id}` | the id the API gave the record when it created it, for `update=` and `delete=` |

The hub keeps `{id}` from the answer to the create, at the place `created_id=` names: `"id"` unless
given, a dotted place such as `"data.id"` for an answer that wraps the record. When the answer has none
there, or was lost, nobody knows the id: a change that needs it is set aside, saying so, and never
sent under the key, which may be another record's id. A path of `set=`, `update=` or `delete=`
without either place is refused when the code is loaded.

`repeat` is needed: it says how a call sent again, after an answer that was lost, does no harm.

| `repeat` | When |
|---|---|
| `SetById()` | the call sets the whole record by its key; not for a call that creates |
| `IdempotencyKey(header="Idempotency-Key")` | the API does the work of a key once; each change sends its own, the same on every try. A 409 is tried again when it has `Retry-After`, or when an earlier try may have reached the API; another is the record's refusal |
| `ExternalId("external_id")` | the API keeps one record for each id of ours, sent in that field: the record's key, unless it holds a value there. A 409 says it has the record already |
| `SearchFirst("/orders?reference={key}", records="data.orders", key="reference")` | the API can be searched: each create is preceded by a search |

`SearchFirst` looks only at `records`, the place of what was found (left out when the answer itself
is the list, or the one record), and only at the field `key` there (the operation's `key` unless
given). One record with the key there is the record; its id is in the field `created_id` ends with.
"Not found", null or an empty list means there is none, and it is created. Any other answer, such as
records of which none has the key, or two that have it, sets the record aside and creates nothing.

**A record the API has already is not a record written.** A 409 or a search may find an older version,
sent by a try whose answer was lost. So the hub sends `update=`, or sets the record aside when the
flow gives none, or when `update=` needs an `{id}` that was lost with the answer. Give `update=`
beside every `create=`; with `ExternalId`, by `{key}` where the API takes our id in a path: `{key}`
is then the id the record was sent with, its own value in that field when it holds one.

**From the answer to the outcome.** A record the API refuses (a 4xx answer) is set aside with the
API's own message, cut to 300 characters. No access (401, 403) or a wrong path or method fails the
delivery, since every record would get it. A deleted record the API answers "not found" for, in JSON
or without a body, is gone already; a web page there is a wrong path. A busy API, an error of its
own (5xx) or no answer is tried again.

**A delivery stops where the API stopped it.** What the API took is kept record by record, so the next
try starts at the record that failed, and sends none of those before it again. This is the route's
`batch-size`, 1 for this operation unless an operator sets another: with more, one busy answer sends
the whole batch again. For an API that allows only so many calls a minute, name a call budget on the
route (`budget=`): waiting for it spends none of the delivery's tries, as a "busy" answer does.

## The connection

Each side, read and write, is set apart. `sign_in` and `base_url` have no default.

| `sign_in` | What the side needs |
|---|---|
| `none` | nothing |
| `api_key` | the secret `api-key`, sent in `header` (`X-Api-Key` unless set) |
| `password` | `user` and the secret `password`, sent as HTTP Basic |
| `client_details` | OAuth2: `token_url`, `client_id`, the secret `client-secret`, `scope` if any, and `client_auth` (`basic` or `body`) |
| `refresh_token` | OAuth2: the same, and the secret `refresh-token` |

The hub signs in; the package's code is given the address alone. A call, a redirect and a next
link stay on that address's origin, over https. A write is never redirected: it fails, saying where the
address redirects it, so that the operator sets that address. Testing the connection asks each set
side's address: any answer says it was reached, "not found", 403 and a redirect included, since an API may
refuse its bare address to a side that signs in rightly; a refused sign-in (401) or no answer fails
it. Each dataset of the flow that names `one=` gets a line too: its list's first record is asked
for by that path, and a "not found" fails the test, "fetching record 1001 by its path answered not
found: check the one= path". An empty list can show nothing: its line is a warning, and the test
passes. Test the connection after a new version that changes `one=`.

## Testing a flow

A test that gives the flow a `MemorySource` and `MemoryDestination` calls no API and needs no
sign-in. One that calls a stub of the API gives the engine each side's address and way to sign in:
`EngineSettings(values={"orders": {"base_url": address}}, sign_ins={"orders": KeySignIn(...)})`, by
the dataset's or route's name, with `OpenSide`, `KeySignIn`, `PasswordSignIn` or `SignIn` (an OAuth2
token) of `fcon_sdk.boundary.signing_in`.

## Limits

- JSON only, one record in a call when writing; no GraphQL, XML, files or batches of records.
- Change times are ISO 8601 texts, a time or a day; a number of seconds since 1970 is not read.
- **A list paged by number or offset can skip a record.** When another record leaves an earlier page
  while the list is read, every later one moves up, and one moves from the next page to a page
  already read. Nothing says so. Without `changed`, the next read gives it; with `changed`, it is
  missing until its own next change, unless `overlap` still covers it. Use a cursor or a link where
  the API has one, or order the list by something that doesn't change.
- An API that gives its last page again for any later number fails the read of a list that fits on
  one page, since an API that ignores the page asked for answers the same: say how pages follow with
  a function of your own.
- An API that answers a page past the last with an error, such as 400, in place of an empty page or
  "not found", fails the read of a list paged by number or offset: use `NextLink()`, or a function.
- A page that comes again from the third on is taken for the last. So when exactly a page's worth of
  records joins the front of a list while it is read, the read ends early, as if one had been skipped.
- One record in a delivery's block is slow in the hub too, not only at the API. Where `set=` or `update=`
  names the record by `{key}`, an operator may raise the route's `batch-size` for a large first load.
- A list that no longer gives a record keeps it, unless the list is read whole and gives `one=`.
- The keys of a whole list are held in memory while it is read.
- `{id}` comes only from the body of the create's answer: an API that gives the new record's address in
  a `Location` header alone needs an `update=` by `{key}`.
- A search and the create after it are two calls: a record someone else creates between them is there
  twice. Where the API has idempotency keys or external ids, use those.
- `IdempotencyKey` holds as long as the API remembers a key: check how long before a failed delivery
  is retried days later.
- A route that splits a record gives each piece a key of its own, or `SetById`, `ExternalId` and
  `SearchFirst` set the pieces after the first aside.
- A delete carries no record, so its `{key}` is the hub's key of the record, the one it was read
  by; only `set=` keeps the key it wrote. A route that gives a record another key, or records that
  hold an external id of their own, give `delete=` by `{id}`, or write with `set=`.
- Each key fetched for an event is a call of its own, and a deleted one up to two more, to show that
  the path is right.
